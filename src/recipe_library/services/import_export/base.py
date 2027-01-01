"""Adapter contract: detect, preview, to_canonical, from_canonical and capabilities."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol

from recipe_library.errors import UnsupportedError

Record = dict[str, Any]

_ID_NAMESPACE = uuid.UUID("6c1f0a52-3d0b-4f5e-9a57-2f1f3f6f7a10")


def stable_id(adapter_id: str, key: str) -> str:
    """Deterministic recipe id for a source record, so importing the same file twice is detected."""
    return str(uuid.uuid5(_ID_NAMESPACE, f"{adapter_id}:{key}"))


@dataclass(frozen=True)
class Capabilities:
    id: str
    name: str
    can_import: bool
    can_export: bool
    lossless: bool
    notes: str
    extensions: tuple[str, ...] = ()
    format_version: str | None = None

    def as_dict(self) -> Record:
        return {
            "id": self.id,
            "name": self.name,
            "import": self.can_import,
            "export": self.can_export,
            "lossless": self.lossless,
            "format_version": self.format_version,
            "extensions": list(self.extensions),
            "notes": self.notes,
        }


@dataclass(frozen=True)
class ImportFile:
    filename: str
    path: Path

    @property
    def suffix(self) -> str:
        return Path(self.filename).suffix.lower()

    def read_bytes(self) -> bytes:
        return self.path.read_bytes()


@dataclass
class Converted:
    """One source record in canonical form, with an account of what happened to each of its fields."""

    label: str
    recipe: Record | None = None
    mapped_fields: list[str] = field(default_factory=list)
    unmapped_fields: list[str] = field(default_factory=list)
    conversions: list[str] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    missing_media: list[str] = field(default_factory=list)
    # library-relative media path -> file content, written only when the import is committed
    media: dict[str, bytes] = field(default_factory=dict)
    # Canonical records carry their own audit trail; third-party records are attributed to the importer.
    preserve_metadata: bool = False


class Inspector(Protocol):
    """What an adapter's preview needs from the library: validation and duplicate lookup."""

    def describe(self, index: int, converted: Converted) -> Record: ...


class Adapter(ABC):
    capabilities: ClassVar[Capabilities]

    @abstractmethod
    def detect(self, file: ImportFile) -> bool:
        """True when the file is in this adapter's format."""

    def read(self, file: ImportFile) -> tuple[list[Converted], list[str]]:
        """Convert every record in the file. Returns the records and file-level warnings."""
        raise UnsupportedError(self.capabilities.notes)

    def to_canonical(self, raw: Any) -> Converted:
        raise UnsupportedError(self.capabilities.notes)

    def from_canonical(self, recipe: Record) -> Any:
        raise UnsupportedError(self.capabilities.notes)

    def preview(self, file: ImportFile, inspector: Inspector) -> Record:
        """Report what importing the file would do. Nothing is written to the library."""
        records, file_warnings = self.read(file)
        described = [inspector.describe(index, converted) for index, converted in enumerate(records)]

        def collect(key: str) -> list[str]:
            return sorted({value for record in described for value in record[key]})

        return {
            "adapter": self.capabilities.as_dict(),
            "filename": file.filename,
            "record_count": len(described),
            "summary": {
                "importable": sum(1 for r in described if r["valid"] and not r["duplicates"]),
                "duplicates": sum(1 for r in described if r["duplicates"]),
                "invalid": sum(1 for r in described if not r["valid"]),
                "needs_review": sum(1 for r in described if r["review"]),
            },
            "mapped_fields": collect("mapped_fields"),
            "unmapped_fields": collect("unmapped_fields"),
            "conversions": [f"{r['name']}: {c}" for r in described for c in r["conversions"]],
            "review_flags": [f"{r['name']}: {c}" for r in described for c in r["review"]],
            "missing_media": [f"{r['name']}: {c}" for r in described for c in r["missing_media"]],
            "validation_errors": [f"{r['name']}: {c}" for r in described for c in r["errors"]],
            "warnings": file_warnings + [f"{r['name']}: {c}" for r in described for c in r["warnings"]],
            "records": described,
        }
