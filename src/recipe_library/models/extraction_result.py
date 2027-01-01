"""What an extraction produces: canonical recipe drafts with an account of where each part came from."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

Record = dict[str, Any]


@dataclass
class RowNote:
    """Review information for one ingredient or step: the source wording and anything to check."""

    original: str = ""
    flags: list[str] = field(default_factory=list)  # "converted", "as-written", "uncertain"
    note: str = ""


@dataclass
class RecipeDraft:
    """A proposed recipe awaiting review. `recipe` is canonical in shape but has no id or audit fields,
    and may be incomplete where the source was (for example, no yield)."""

    title: str
    recipe: Record
    ingredient_notes: list[list[RowNote]] = field(default_factory=list)
    step_notes: list[list[RowNote]] = field(default_factory=list)
    # field name -> {"status": extracted|normalised|uncertain|missing, "original": str, "note": str}
    provenance: dict[str, Record] = field(default_factory=dict)
    report: list[Record] = field(default_factory=list)
    duplicates: list[Record] = field(default_factory=list)
    source_reference: str = ""
    saved_recipe_id: str | None = None

    def as_dict(self) -> Record:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Record) -> RecipeDraft:
        def rows(groups: Any) -> list[list[RowNote]]:
            return [[RowNote(**row) for row in group] for group in groups or []]

        return cls(
            title=data.get("title", ""),
            recipe=data.get("recipe", {}),
            ingredient_notes=rows(data.get("ingredient_notes")),
            step_notes=rows(data.get("step_notes")),
            provenance=data.get("provenance", {}),
            report=data.get("report", []),
            duplicates=data.get("duplicates", []),
            source_reference=data.get("source_reference", ""),
            saved_recipe_id=data.get("saved_recipe_id"),
        )


@dataclass
class ExtractionResult:
    drafts: list[RecipeDraft]
    method: str  # "structured-data" or "ai"
    model: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    notices: list[str] = field(default_factory=list)
