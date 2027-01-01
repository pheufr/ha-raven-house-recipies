"""Recipe files, revision snapshots and conflict copies."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from recipe_library.repositories.files import atomic_write_json, is_temp_file, read_json
from recipe_library.repositories.library import LibraryPaths

Record = dict[str, Any]

_COURSE_FOLDERS = {"main": "mains", "side": "sides", "dessert": "desserts"}
_NON_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(text: str, fallback: str = "recipe") -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = _NON_SLUG.sub("-", ascii_text.lower()).strip("-")[:60].strip("-")
    return slug or fallback


def recipe_folder(recipe: Record) -> str:
    classification = recipe.get("classification") or {}
    categories = {str(category).casefold() for category in classification.get("categories") or []}
    if "baking" in categories:
        return "baking"
    return _COURSE_FOLDERS.get(classification.get("course", ""), "other")


class RecipeFiles:
    def __init__(self, paths: LibraryPaths) -> None:
        self.paths = paths

    def iter_paths(self) -> Iterator[Path]:
        if not self.paths.recipes.is_dir():
            return
        for path in sorted(self.paths.recipes.rglob("*.json")):
            if path.is_file() and not is_temp_file(path) and not path.name.startswith("."):
                yield path

    def new_path(self, recipe: Record) -> Path:
        """Pick a readable, unique file name. A recipe keeps its file for life; the manifest maps id to it."""
        directory = self.paths.recipes / recipe_folder(recipe)
        slug = slugify(recipe["name"])
        path = directory / f"{slug}-{recipe['id'][:8]}.json"
        return path if not path.exists() else directory / f"{slug}-{recipe['id']}.json"

    def read(self, relative: str) -> Record:
        record = read_json(self.paths.root / relative)
        if not isinstance(record, dict):
            raise ValueError(f"{relative} does not contain a JSON object")
        return record

    def write(self, relative: str, recipe: Record) -> None:
        atomic_write_json(self.paths.root / relative, recipe)

    def snapshot(self, recipe: Record) -> Path:
        """Keep the revision that is about to be replaced under history/recipes/<uuid>/<revision>.json."""
        folder: Path = self.paths.recipe_history / str(recipe["id"])
        target = folder / f"{recipe['metadata']['revision']}.json"
        if not target.exists():
            atomic_write_json(target, recipe)
        return target

    def save_conflict_copy(self, recipe_id: str, recipe: Record, expected: int | None, stamp: str) -> str:
        """Preserve a rejected edit so the work is not lost. Returns the path relative to the library."""
        safe_stamp = re.sub(r"[^0-9A-Za-z]", "", stamp)
        name = f"{safe_stamp}-based-on-r{expected if expected is not None else 'unknown'}.json"
        target = self.paths.recipe_history / recipe_id / "conflicts" / name
        atomic_write_json(target, recipe)
        return self.paths.relative(target)
