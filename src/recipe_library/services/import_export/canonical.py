"""Canonical JSON and library ZIP: the app's own formats, imported and exported without loss."""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from recipe_library.repositories.files import read_zip_member
from recipe_library.services.backup import LIBRARY_PREFIX
from recipe_library.services.import_export.base import Adapter, Capabilities, Converted, ImportFile
from recipe_library.services.validation import recipe_media_paths

Record = dict[str, Any]

_SIGNATURE = {"schema_version", "ingredients", "instructions", "metadata"}
_PLAN_PREFIXES = (LIBRARY_PREFIX + "plans/meal-plans/", LIBRARY_PREFIX + "plans/shopping-lists/")


def looks_canonical(value: object) -> bool:
    return isinstance(value, dict) and set(value) >= _SIGNATURE


class CanonicalAdapter(Adapter):
    capabilities = Capabilities(
        id="canonical",
        name="Recipe Library (canonical JSON / ZIP)",
        can_import=True,
        can_export=True,
        lossless=True,
        notes=(
            "Lossless. Imports a recipe .json file, a list of recipes, a single-recipe ZIP, or the recipes "
            "and photos from a full-library ZIP. To bring back a whole library including meal plans and "
            "shopping lists, use Restore on the Settings page instead."
        ),
        extensions=(".json", ".zip"),
    )

    def detect(self, file: ImportFile) -> bool:
        try:
            return bool(self._load(file)[0])
        except (ValueError, OSError, zipfile.BadZipFile):
            return False

    def _load(self, file: ImportFile) -> tuple[list[tuple[Record, dict[str, bytes]]], list[str]]:
        """Recipes in the file with the media files that travel with each, plus file-level warnings."""
        data = file.read_bytes()
        if not zipfile.is_zipfile(io.BytesIO(data)):
            if file.suffix != ".json":
                return [], []
            document = json.loads(data.decode("utf-8-sig"))
            candidates = document if isinstance(document, list) else [document]
            return [(raw, {}) for raw in candidates if looks_canonical(raw)], []

        found: list[tuple[Record, dict[str, bytes]]] = []
        warnings: list[str] = []
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = {info.filename for info in archive.infolist() if not info.is_dir()}
            is_library = LIBRARY_PREFIX + "library.json" in names
            prefix = LIBRARY_PREFIX if is_library else ""
            recipe_prefix = LIBRARY_PREFIX + "recipes/" if is_library else ""
            for name in sorted(n for n in names if n.startswith(recipe_prefix) and n.endswith(".json")):
                try:
                    raw = json.loads(read_zip_member(archive, name).decode("utf-8-sig"))
                except ValueError:
                    continue
                if not looks_canonical(raw):
                    continue
                media = {
                    path: read_zip_member(archive, prefix + path)
                    for _, path in recipe_media_paths(raw)
                    if prefix + path in names
                }
                found.append((raw, media))
            skipped = sum(1 for n in names if n.startswith(_PLAN_PREFIXES) and n.endswith(".json"))
            if is_library and skipped:
                warnings.append(
                    f"{skipped} meal plan and shopping list file(s) in this archive are not imported here. "
                    "Use Restore on the Settings page to bring back a whole library."
                )
        return found, warnings

    def read(self, file: ImportFile) -> tuple[list[Converted], list[str]]:
        loaded, warnings = self._load(file)
        records = []
        for raw, media in loaded:
            converted = self.to_canonical(raw)
            converted.media = media
            records.append(converted)
        return records, warnings

    def to_canonical(self, raw: Record) -> Converted:
        return Converted(
            label=str(raw.get("name") or "Untitled recipe"),
            recipe=json.loads(json.dumps(raw)),
            mapped_fields=sorted(raw),
            preserve_metadata=True,
        )

    def from_canonical(self, recipe: Record) -> Record:
        return recipe
