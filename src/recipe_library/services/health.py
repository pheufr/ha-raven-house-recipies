"""Library health report for the settings screen."""

from __future__ import annotations

import shutil
from typing import Any

from recipe_library.errors import UnsafePathError
from recipe_library.repositories.files import is_temp_file, resolve_inside
from recipe_library.services import backup
from recipe_library.services.library import LibraryService
from recipe_library.services.validation import recipe_media_paths

Record = dict[str, Any]


def _tree_size(library: LibraryService) -> tuple[int, int, int]:
    """(library bytes, media bytes, media file count)."""
    total = media_total = media_count = 0
    media_root = library.paths.media
    for path in library.paths.root.rglob("*"):
        if path.is_symlink() or not path.is_file() or is_temp_file(path):
            continue
        size = path.stat().st_size
        total += size
        if path.is_relative_to(media_root):
            media_total += size
            media_count += 1
    return total, media_total, media_count


def library_health(library: LibraryService) -> Record:
    with library.lock:
        library.sync()
        index = library._index()
        invalid_recipes = index.invalid_files()
        duplicates = index.duplicates()
        status_counts = index.status_counts()
        recipe_entries = index.manifest_entries()

        missing_media: list[Record] = []
        for entry in recipe_entries:
            recipe = library.recipe_files.read(entry["path"])
            for _, media_path in recipe_media_paths(recipe):
                try:
                    present = resolve_inside(library.paths.root, media_path).is_file()
                except UnsafePathError:
                    present = False
                if not present:
                    missing_media.append(
                        {"recipe_id": recipe["id"], "recipe_name": recipe["name"], "path": media_path}
                    )

        plans, plan_problems = library.plans.scan()
        lists, list_problems = library.lists.scan()
        known_ids = {entry["id"] for entry in recipe_entries}
        dangling = [
            {
                "plan_id": plan["id"],
                "plan_name": plan["name"],
                "date": entry["date"],
                "recipe_id": entry["recipe_id"],
            }
            for plan in plans
            for entry in plan["entries"]
            if entry.get("recipe_id") and entry["recipe_id"] not in known_ids
        ]
        invalid_files = (
            invalid_recipes
            + [{"path": f"plans/meal-plans/{p['path']}", "error": p["error"]} for p in plan_problems]
            + [{"path": f"plans/shopping-lists/{p['path']}", "error": p["error"]} for p in list_problems]
        )
        library_bytes, media_bytes, media_files = _tree_size(library)
        backups = backup.list_backups(library.settings)

    problems = len(invalid_files) + len(duplicates) + len(missing_media) + len(dangling)
    return {
        "status": "ok" if problems == 0 else "attention",
        "library": {
            "id": library.manifest["library_id"],
            "name": library.manifest["name"],
            "path": str(library.paths.root),
        },
        "counts": {
            "recipes": sum(status_counts.values()),
            "recipes_by_status": status_counts,
            "meal_plans": len(plans),
            "shopping_lists": len(lists),
            "media_files": media_files,
        },
        "invalid_files": invalid_files,
        "duplicate_uuids": duplicates,
        "missing_media": missing_media,
        "dangling_plan_entries": dangling,
        "storage": {
            "library_bytes": library_bytes,
            "media_bytes": media_bytes,
            "free_bytes": shutil.disk_usage(library.settings.data_dir).free,
        },
        "backups": {"count": len(backups), "latest": backups[0] if backups else None},
        "search_index": {"path": str(index.db_path) if index.db_path else None},
    }
