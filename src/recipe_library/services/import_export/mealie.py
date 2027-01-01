"""Mealie recipe JSON, import only.

Written against the recipe model published in the Mealie v3.33.0 source (`RecipeOut`): the JSON
returned by `GET /api/recipes/{slug}` (camelCase keys) and the per-recipe JSON inside a bulk
export ZIP (`recipes/<slug>/<slug>.json`, snake_case keys). It has been exercised only with
fixtures hand-built from that model, not with files produced by a running Mealie instance.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import PurePosixPath
from typing import Any

from recipe_library.repositories.files import read_zip_member
from recipe_library.services.import_export.base import Adapter, Capabilities, Converted, ImportFile, stable_id
from recipe_library.services.import_export.text import (
    UNCONVERTED_UNITS,
    UNIT_ALIASES,
    parse_amount,
    parse_duration_minutes,
    parse_ingredient_line,
)
from recipe_library.services.library import image_extension
from recipe_library.services.scaling import format_number, tidy
from recipe_library.services.validation import SCHEMA_VERSION, is_uri, is_uuid

Record = dict[str, Any]

MEALIE_VERSION = "3.33.0"
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NUTRITION_FIELDS = {
    "calories": "energy_kcal",
    "protein_content": "protein_g",
    "carbohydrate_content": "carbohydrate_g",
    "sugar_content": "sugars_g",
    "fat_content": "fat_g",
    "saturated_fat_content": "saturates_g",
    "fiber_content": "fibre_g",
}
# Fields that identify a Mealie recipe and the ones this adapter knows what to do with.
_SIGNATURE = {"recipe_ingredient", "recipe_instructions"}
_HANDLED = {
    "id", "name", "description", "recipe_servings", "recipe_yield_quantity", "recipe_yield",
    "total_time", "prep_time", "perform_time", "total_time_seconds", "prep_time_seconds",
    "perform_time_seconds", "cook_time", "recipe_category", "tags", "org_url", "recipe_ingredient",
    "recipe_instructions", "nutrition", "notes",
}  # fmt: skip


def _snake(key: str) -> str:
    return "org_url" if key == "orgURL" else _CAMEL_BOUNDARY.sub("_", key).lower()


def normalise_keys(value: Any, *, keep: bool = False) -> Any:
    """Accept both the API's camelCase and the export's snake_case. `extras` is user data: left alone."""
    if isinstance(value, dict):
        if keep:
            return value
        return {_snake(k): normalise_keys(v, keep=_snake(k) == "extras") for k, v in value.items()}
    if isinstance(value, list):
        return [normalise_keys(entry, keep=keep) for entry in value]
    return value


def looks_like_mealie(value: object) -> bool:
    return isinstance(value, dict) and set(normalise_keys(value)) >= _SIGNATURE and "slug" in value


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _positive(value: object) -> float | None:
    """A number above zero, or None. Mealie writes 0 where it means "no quantity"."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return float(value)


def _names(values: object) -> list[str]:
    names: list[str] = []
    for value in _list(values):
        name = value.get("name") if isinstance(value, dict) else value
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


class MealieAdapter(Adapter):
    capabilities = Capabilities(
        id="mealie",
        name="Mealie",
        can_import=True,
        can_export=False,
        lossless=False,
        format_version=MEALIE_VERSION,
        notes=(
            "Import of Mealie recipe JSON (API format or bulk-export ZIP) as published for Mealie "
            f"{MEALIE_VERSION}. "
            "Not yet verified against files from a real Mealie instance, so review the preview carefully. "
            "Fields with no canonical equivalent are kept under extensions.mealie. There is no Mealie-format "
            "export; Mealie's own “create from HTML or JSON” import reads Schema.org recipe data, so use the "
            "Schema.org export for that direction."
        ),
        extensions=(".json", ".zip"),
    )

    def detect(self, file: ImportFile) -> bool:
        try:
            return bool(self._load(file))
        except (ValueError, OSError, zipfile.BadZipFile):
            return False

    def _load(self, file: ImportFile) -> list[tuple[Record, dict[str, bytes]]]:
        """Recipes in the file, each with the image files found beside it."""
        data = file.read_bytes()
        if zipfile.is_zipfile(io.BytesIO(data)):
            found = []
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = [info.filename for info in archive.infolist() if not info.is_dir()]
                for name in sorted(n for n in names if n.endswith(".json")):
                    try:
                        raw = json.loads(read_zip_member(archive, name).decode("utf-8-sig"))
                    except ValueError:
                        continue
                    if not looks_like_mealie(raw):
                        continue
                    folder = str(PurePosixPath(name).parent)
                    images = {
                        n: read_zip_member(archive, n)
                        for n in names
                        if n.startswith(f"{folder}/images/") and PurePosixPath(n).stem == "original"
                    }
                    found.append((raw, images))
            return found
        if file.suffix != ".json":
            return []
        document = json.loads(data.decode("utf-8-sig"))
        candidates = document if isinstance(document, list) else [document]
        return [(raw, {}) for raw in candidates if looks_like_mealie(raw)]

    def read(self, file: ImportFile) -> tuple[list[Converted], list[str]]:
        records = []
        for raw, images in self._load(file):
            converted = self.to_canonical(raw)
            self._attach_image(converted, images)
            records.append(converted)
        warning = (
            f"The Mealie adapter follows the published Mealie {MEALIE_VERSION} recipe format but has not "
            "been verified against a real export. Check each recipe below before importing."
        )
        return records, [warning]

    @staticmethod
    def _attach_image(converted: Converted, images: dict[str, bytes]) -> None:
        if converted.recipe is None:
            return
        for content in images.values():
            extension = image_extension(content)
            if extension is None:
                continue
            path = f"media/{converted.recipe['id']}/{hashlib.sha256(content).hexdigest()[:16]}.{extension}"
            converted.media[path] = content
            converted.recipe["media"] = {"primary_image": path, "images": [{"path": path, "role": "primary"}]}
            return
        if converted.recipe.get("extensions", {}).get("mealie", {}).get("image"):
            converted.missing_media.append("the recipe has an image in Mealie, but it is not in this file")

    def to_canonical(self, raw: Record) -> Converted:
        data: Record = normalise_keys(raw)
        name = str(data.get("name") or "").strip() or "Untitled recipe"
        result = Converted(label=name)
        used = {"name"}

        recipe: Record = {
            "schema_version": SCHEMA_VERSION,
            "id": data["id"]
            if is_uuid(data.get("id"))
            else stable_id("mealie", str(data.get("slug") or name)),
            "name": name,
            "status": "active",
            "classification": {},
            "timing": {},
        }
        used.add("id")
        if str(data.get("description") or "").strip():
            recipe["description"] = str(data["description"]).strip()
            used.add("description")

        recipe["yield"] = self._yield(data, result)
        used.update({"recipe_servings", "recipe_yield_quantity", "recipe_yield"})

        for target, seconds_key, text_keys in (
            ("prep_minutes", "prep_time_seconds", ("prep_time",)),
            ("cook_minutes", "perform_time_seconds", ("perform_time", "cook_time")),
            ("total_minutes", "total_time_seconds", ("total_time",)),
        ):
            seconds = data.get(seconds_key)
            if isinstance(seconds, int | float) and not isinstance(seconds, bool) and seconds >= 0:
                recipe["timing"][target] = round(seconds / 60)
                used.update({seconds_key, *text_keys})
                continue
            for key in text_keys:
                if data.get(key) in (None, ""):
                    continue
                minutes = parse_duration_minutes(data[key])
                if minutes is None:
                    result.review.append(f"{key} “{data[key]}” was not understood and was left out")
                else:
                    recipe["timing"][target] = minutes
                    used.add(key)
                break

        categories = _names(data.get("recipe_category"))
        if categories:
            recipe["classification"]["categories"] = categories
            used.add("recipe_category")
        tags = _names(data.get("tags"))
        if tags:
            recipe["classification"]["tags"] = tags
            used.add("tags")

        reference_to_ingredient: dict[str, str] = {}
        recipe["ingredients"] = self._ingredient_groups(
            data.get("recipe_ingredient"), result, reference_to_ingredient
        )
        recipe["instructions"] = self._sections(data.get("recipe_instructions"), reference_to_ingredient)
        used.update({"recipe_ingredient", "recipe_instructions"})

        extras: Record = {}
        steps = _list(data.get("recipe_instructions"))
        summaries = [str(s.get("summary") or "").strip() if isinstance(s, dict) else "" for s in steps]
        if any(summaries):
            # A Mealie step summary is a short heading, which canonical steps do not have.
            extras["instruction_summaries"] = summaries
            result.unmapped_fields.append("recipe_instructions.summary")
        nutrition = data.get("nutrition")
        if isinstance(nutrition, dict):
            values = {
                target: amount
                for key, target in _NUTRITION_FIELDS.items()
                if (amount := parse_amount(nutrition.get(key))) is not None
            }
            if values:
                recipe["nutrition"] = {"basis": "per_serving", **values, "source": "Mealie import"}
                result.review.append("nutrition was taken as per serving; check it against the source")
            leftover = {
                k: v for k, v in nutrition.items() if k not in _NUTRITION_FIELDS and v not in (None, "")
            }
            if leftover:
                # Sodium is not salt, and the rest have no canonical field: keep them, do not guess.
                extras["nutrition"] = leftover
                result.unmapped_fields += [f"nutrition.{key}" for key in sorted(leftover)]
            used.add("nutrition")

        notes = []
        for note in _list(data.get("notes")):
            if isinstance(note, dict) and str(note.get("text") or "").strip():
                title = str(note.get("title") or "").strip()
                notes.append(
                    {
                        "text": f"{title}: {note['text'].strip()}" if title else note["text"].strip(),
                        "type": "other",
                    }
                )
        if notes:
            recipe["notes"] = notes
        used.add("notes")

        source: Record = {"type": "app_import", "imported_from": "mealie"}
        if isinstance(data.get("id"), str):
            source["external_id"] = data["id"]
        if isinstance(data.get("org_url"), str) and is_uri(data["org_url"]):
            source["url"] = data["org_url"]
            used.add("org_url")
        recipe["source"] = source

        for key, value in data.items():
            if key not in _HANDLED and value not in (None, "", [], {}):
                extras[key] = value
                result.unmapped_fields.append(key)
        if extras:
            recipe["extensions"] = {"mealie": extras}
        result.mapped_fields = sorted(key for key in used if data.get(key) not in (None, "", [], {}, 0))
        result.unmapped_fields.sort()
        result.recipe = recipe
        return result

    @staticmethod
    def _yield(data: Record, result: Converted) -> Record:
        servings = _positive(data.get("recipe_servings"))
        quantity = _positive(data.get("recipe_yield_quantity"))
        label = str(data.get("recipe_yield") or "").strip()
        if servings is not None:
            if quantity is not None and label:
                result.review.append(
                    f"Mealie also records a yield of {format_number(quantity)} {label}; servings were used"
                )
            return {"quantity": tidy(servings), "unit": "servings"}
        if quantity is not None:
            recipe_yield: Record = {"quantity": tidy(quantity), "unit": "other"}
            if label:
                recipe_yield["unit_label"] = label
            return recipe_yield
        result.review.append("no servings or yield given; assumed 1 serving")
        return {"quantity": 1, "unit": "servings"}

    @staticmethod
    def _ingredient_groups(value: object, result: Converted, references: dict[str, str]) -> list[Record]:
        groups: list[Record] = []
        for raw_line in _list(value):
            line: Record | None = {"note": raw_line} if isinstance(raw_line, str) else raw_line
            if not isinstance(line, dict):
                continue
            title = str(line.get("title") or "").strip()
            if title or not groups:
                groups.append({"name": title, "items": []})
            item = MealieAdapter._ingredient(line, result)
            if item is None:
                continue
            food = line.get("food")
            food_id = food.get("id") if isinstance(food, dict) else None
            if isinstance(food_id, str) and is_uuid(food_id):
                # Mealie's food id is the closest thing to a canonical ingredient identity.
                item["ingredient_id"] = food_id
                if isinstance(line.get("reference_id"), str):
                    references[line["reference_id"]] = food_id
            groups[-1]["items"].append(item)
        return [group for group in groups if group["items"]]

    @staticmethod
    def _ingredient(line: Record, result: Converted) -> Record | None:
        food = line.get("food")
        food_name = str(food.get("name") or "").strip() if isinstance(food, dict) else ""
        note = str(line.get("note") or "").strip()
        if not food_name:
            # Mealie keeps an unparsed ingredient as free text in `note`.
            text = note or str(line.get("original_text") or line.get("display") or "").strip()
            if not text:
                return None
            parsed = parse_ingredient_line(text)
            if parsed.review:
                result.review.append(f"ingredient “{text}”: {parsed.review}")
            return parsed.item

        item: Record = {"name": food_name}
        quantity = _positive(line.get("quantity"))
        unit = line.get("unit")
        unit_name = (
            str(unit.get("name") or unit.get("abbreviation") or "").strip() if isinstance(unit, dict) else ""
        )
        candidates = [unit_name.lower()]
        if isinstance(unit, dict):
            candidates.append(str(unit.get("abbreviation") or "").strip().lower())
        canonical_unit = next((UNIT_ALIASES[c] for c in candidates if c in UNIT_ALIASES), None)

        if quantity is not None and (canonical_unit or not unit_name):
            item["quantity"] = tidy(quantity)
            item["unit"] = canonical_unit or "each"
        elif quantity is not None:
            item["quantity_text"] = f"{format_number(quantity)} {unit_name}"
            known = unit_name.lower() in UNCONVERTED_UNITS
            reason = "is not a metric measure" if known else "is not a unit this library knows"
            result.review.append(
                f"ingredient “{food_name}”: “{item['quantity_text']}” {reason} and was kept as text"
            )
        elif canonical_unit:
            item["unit"] = canonical_unit
        elif unit_name:
            item["quantity_text"] = unit_name
        if note:
            item["notes"] = note
        substitutions = []
        for substitution in _list(line.get("substitutions")):
            if not isinstance(substitution, dict):
                continue
            substitute = substitution.get("substitute_food")
            parts = [
                substitute.get("name") if isinstance(substitute, dict) else None,
                substitution.get("note"),
            ]
            text = " - ".join(str(part).strip() for part in parts if part)
            if text:
                substitutions.append(text)
        if substitutions:
            item["substitutions"] = substitutions
        return item

    @staticmethod
    def _sections(value: object, references: dict[str, str]) -> list[Record]:
        sections: list[Record] = []
        for raw_step in _list(value):
            if not isinstance(raw_step, dict):
                continue
            title = str(raw_step.get("title") or "").strip()
            if title or not sections:
                sections.append({"name": title, "steps": []})
            text = str(raw_step.get("text") or "").strip()
            if not text:
                continue
            step: Record = {"text": text}
            duration = raw_step.get("duration_seconds")
            if isinstance(duration, int) and not isinstance(duration, bool) and duration >= 1:
                step["timer_seconds"] = duration
            refs = []
            linked = raw_step.get("ingredient_references")
            for reference in _list(linked):
                target = (
                    references.get(reference.get("reference_id", "")) if isinstance(reference, dict) else None
                )
                if target and target not in refs:
                    refs.append(target)
            if refs:
                step["ingredient_refs"] = refs
            sections[-1]["steps"].append(step)
        return [section for section in sections if section["steps"]]
