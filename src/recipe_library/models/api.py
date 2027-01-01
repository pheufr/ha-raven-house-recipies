"""Request bodies for the JSON API commands. Canonical records themselves are validated by JSON Schema."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScalePreviewRequest(Command):
    """Scale to a target yield (`servings`, in the recipe's own yield unit) or by a plain `factor`."""

    servings: float | None = Field(default=None, gt=0)
    factor: float | None = Field(default=None, gt=0)


class ShoppingListFromPlanRequest(Command):
    plan_id: str
    name: str | None = None
    start_date: str | None = None
    end_date: str | None = None


class ImportCommitRequest(Command):
    import_id: str
    # record index -> "skip" | "import" | "replace"; records left out take the safe default
    decisions: dict[int, str] = Field(default_factory=dict)


class RestoreCommitRequest(Command):
    """Name exactly one source: an uploaded archive (`token`) or a backup already on the device."""

    token: str | None = None
    backup: str | None = None
    confirm: bool = False
