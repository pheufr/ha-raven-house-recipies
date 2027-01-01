"""An import in progress: the source, how far extraction has got, and the drafts awaiting review."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from recipe_library.models.extraction_result import RecipeDraft

Record = dict[str, Any]

QUEUED = "queued"
RUNNING = "running"
READY = "ready"
FAILED = "failed"

STAGES = {
    "queued": "Waiting to start",
    "fetching": "Fetching the web page",
    "reading": "Reading the recipe data on the page",
    "extracting": "Asking the AI to read the source (this can take a minute)",
    "normalising": "Converting measurements and checking the result",
    "duplicates": "Looking for recipes you already have",
    "ready": "Ready to review",
    "failed": "Stopped",
}


@dataclass
class ImportSource:
    kind: str  # "url" | "text" | "image" | "pdf"
    label: str
    url: str | None = None
    page_title: str | None = None
    filenames: list[str] = field(default_factory=list)
    stored_files: list[str] = field(default_factory=list)  # names inside the job's temporary folder


@dataclass
class ImportJob:
    id: str
    created_at: str
    source: ImportSource
    multiple: bool = False
    created_by: str | None = None
    status: str = QUEUED
    stage: str = "queued"
    method: str | None = None
    model: str | None = None
    error: Record | None = None
    notices: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    drafts: list[RecipeDraft] = field(default_factory=list)

    @property
    def finished(self) -> bool:
        return self.status in {READY, FAILED}

    @property
    def stage_label(self) -> str:
        return STAGES.get(self.stage, self.stage)

    def as_dict(self) -> Record:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Record) -> ImportJob:
        return cls(
            id=data["id"],
            created_at=data["created_at"],
            source=ImportSource(**data["source"]),
            multiple=bool(data.get("multiple")),
            created_by=data.get("created_by"),
            status=data.get("status", FAILED),
            stage=data.get("stage", "failed"),
            method=data.get("method"),
            model=data.get("model"),
            error=data.get("error"),
            notices=data.get("notices", []),
            usage=data.get("usage", {}),
            drafts=[RecipeDraft.from_dict(draft) for draft in data.get("drafts", [])],
        )
