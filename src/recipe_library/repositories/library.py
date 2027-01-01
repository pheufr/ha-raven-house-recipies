"""On-disk layout of the canonical library and its manifest."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from recipe_library.repositories.files import atomic_write_json, read_json

Record = dict[str, Any]

MANIFEST_NAME = "library.json"
RECIPE_FOLDERS = ("mains", "sides", "desserts", "baking", "other")
DEFAULT_LIBRARY_NAME = "Household Recipe Library"


@dataclass(frozen=True)
class LibraryPaths:
    root: Path

    @property
    def manifest(self) -> Path:
        return self.root / MANIFEST_NAME

    @property
    def recipes(self) -> Path:
        return self.root / "recipes"

    @property
    def ingredients(self) -> Path:
        return self.root / "ingredients"

    @property
    def meal_plans(self) -> Path:
        return self.root / "plans" / "meal-plans"

    @property
    def shopping_lists(self) -> Path:
        return self.root / "plans" / "shopping-lists"

    @property
    def media(self) -> Path:
        return self.root / "media"

    @property
    def import_originals(self) -> Path:
        return self.root / "imports" / "originals"

    @property
    def recipe_history(self) -> Path:
        return self.root / "history" / "recipes"

    def ensure(self) -> None:
        for folder in RECIPE_FOLDERS:
            (self.recipes / folder).mkdir(parents=True, exist_ok=True)
        for directory in (
            self.ingredients,
            self.meal_plans,
            self.shopping_lists,
            self.media,
            self.import_originals,
            self.recipe_history,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()


def new_manifest(now: str, schema_version: str) -> Record:
    return {
        "schema_version": schema_version,
        "library_id": str(uuid.uuid4()),
        "name": DEFAULT_LIBRARY_NAME,
        "measurement_system": "metric",
        "default_language": "en",
        "recipes": [],
        "members": [],
        "created_at": now,
        "updated_at": now,
    }


def read_manifest(paths: LibraryPaths) -> Record | None:
    """The manifest as stored, or None when it is missing or not a JSON object."""
    try:
        manifest = read_json(paths.manifest)
    except (OSError, ValueError):
        return None
    return manifest if isinstance(manifest, dict) else None


def write_manifest(paths: LibraryPaths, manifest: Record) -> None:
    atomic_write_json(paths.manifest, manifest)
