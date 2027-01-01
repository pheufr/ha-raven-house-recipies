"""Meal plans and shopping lists: one JSON file per record, named by its UUID."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from recipe_library.errors import NotFoundError
from recipe_library.repositories.files import atomic_write_json, is_temp_file, read_json
from recipe_library.services.validation import SchemaRegistry, is_uuid

Record = dict[str, Any]


class DocumentStore:
    def __init__(self, directory: Path, kind: str, label: str, registry: SchemaRegistry) -> None:
        self.directory = directory
        self.kind = kind
        self.label = label
        self.registry = registry

    def scan(self) -> tuple[list[Record], list[dict[str, str]]]:
        """All valid records, newest first, and a description of every file that could not be used."""
        records: dict[str, Record] = {}
        problems: list[dict[str, str]] = []
        if not self.directory.is_dir():
            return [], []
        for path in sorted(self.directory.glob("*.json")):
            if is_temp_file(path) or path.name.startswith(".") or not path.is_file():
                continue
            try:
                record = read_json(path)
            except (OSError, ValueError) as error:
                problems.append({"path": path.name, "error": f"unreadable: {error}"})
                continue
            issues = self.registry.issues(self.kind, record)
            if issues:
                problems.append({"path": path.name, "error": "; ".join(str(issue) for issue in issues[:5])})
            elif record["id"] in records:
                problems.append({"path": path.name, "error": f"duplicate id {record['id']}"})
            else:
                records[record["id"]] = record
        ordered = sorted(records.values(), key=lambda r: r["metadata"]["updated_at"], reverse=True)
        return ordered, problems

    def get(self, identifier: str) -> Record:
        if is_uuid(identifier):
            for record in self.scan()[0]:
                if record["id"] == identifier:
                    return record
        raise NotFoundError(self.label, identifier)

    def exists(self, identifier: str) -> bool:
        return any(record["id"] == identifier for record in self.scan()[0])

    def write(self, record: Record) -> None:
        atomic_write_json(self._path(record["id"]), record)

    def delete(self, identifier: str) -> None:
        self.get(identifier)
        for path in self.directory.glob("*.json"):
            try:
                stored = read_json(path)
            except (OSError, ValueError):
                continue
            if isinstance(stored, dict) and stored.get("id") == identifier:
                path.unlink()

    def _path(self, identifier: str) -> Path:
        default = self.directory / f"{identifier}.json"
        if default.exists():
            return default
        # An externally added file may use another name; keep writing to it rather than forking the record.
        for path in self.directory.glob("*.json"):
            try:
                stored = read_json(path)
            except (OSError, ValueError):
                continue
            if isinstance(stored, dict) and stored.get("id") == identifier:
                return path
        return default
