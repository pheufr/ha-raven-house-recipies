"""Recipe index query."""

from __future__ import annotations

from dataclasses import dataclass, field

SORT_OPTIONS = ("name", "updated", "prep", "total")
STATUS_FILTERS = ("current", "active", "draft", "archived", "all")


@dataclass(frozen=True)
class RecipeQuery:
    text: str = ""
    category: str = ""
    tag: str = ""
    course: str = ""
    dietary: tuple[str, ...] = field(default_factory=tuple)
    # "current" hides archived recipes, which is what every listing wants by default.
    status: str = "current"
    sort: str = "name"
    limit: int | None = None
