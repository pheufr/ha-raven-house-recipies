"""Field provenance and the extraction quality report shown with every import preview."""

from __future__ import annotations

from typing import Any

from recipe_library.models.extraction_result import RowNote
from recipe_library.services.ai_import.normalisation import EXTRACTED, MISSING, NORMALISED, UNCERTAIN

Record = dict[str, Any]

STATUS_LABELS = {
    EXTRACTED: "extracted",
    NORMALISED: "converted",
    UNCERTAIN: "uncertain",
    MISSING: "not supplied by source",
}


class ProvenanceLog:
    """Collects, field by field, whether a value was extracted, converted, uncertain or missing."""

    def __init__(self) -> None:
        self.fields: dict[str, Record] = {}
        self.report: list[Record] = []

    def record(
        self, name: str, label: str, status: str, *, original: str = "", note: str = "", detail: str = ""
    ) -> None:
        self.fields[name] = {"status": status, "original": original, "note": note}
        text = detail or note or STATUS_LABELS[status]
        self.report.append({"field": name, "label": label, "status": status, "detail": text})

    def add_line(self, label: str, status: str, detail: str, field: str = "") -> None:
        self.report.append({"field": field, "label": label, "status": status, "detail": detail})


def summarise_rows(label: str, rows: list[list[RowNote]], noun: str) -> Record:
    flat = [row for group in rows for row in group]
    if not flat:
        return {
            "field": label.lower(),
            "label": label,
            "status": MISSING,
            "detail": f"no {noun} found in the source",
        }
    parts = [f"{len(flat)} identified"]
    for flag, words in (
        ("converted", "converted to metric"),
        ("as-written", "kept as written"),
        ("uncertain", "uncertain"),
    ):
        count = sum(1 for row in flat if flag in row.flags)
        if count:
            parts.append(f"{count} {words}")
    status = UNCERTAIN if any("uncertain" in row.flags for row in flat) else EXTRACTED
    return {"field": label.lower(), "label": label, "status": status, "detail": ", ".join(parts)}
