"""Stage 2 of an import: the AI's transcription becomes a canonical recipe draft.

Everything here is deterministic. Nothing is guessed: a value the source did not give stays absent
and is reported as missing, and anything that could not be mapped is kept as a note, not dropped.
"""

from __future__ import annotations

import re
from typing import Any

from recipe_library.models.extraction_result import RecipeDraft, RowNote
from recipe_library.services.ai_import.normalisation import (
    EXTRACTED,
    MISSING,
    NORMALISED,
    UNCERTAIN,
    normalise_minutes,
    normalise_quantity,
    normalise_temperature,
    normalise_yield,
)
from recipe_library.services.ai_import.provenance import ProvenanceLog, summarise_rows
from recipe_library.services.import_export.text import parse_amount, parse_ingredient_line
from recipe_library.services.scaling import format_number
from recipe_library.services.validation import SCHEMA_VERSION

Record = dict[str, Any]

_COURSES = {
    "breakfast": "breakfast", "brunch": "brunch", "starter": "starter", "appetizer": "starter",
    "appetiser": "starter", "main": "main", "main course": "main", "main dish": "main", "dinner": "main",
    "side": "side", "side dish": "side", "dessert": "dessert", "pudding": "dessert", "snack": "snack",
    "drink": "drink", "beverage": "drink",
}  # fmt: skip
# Only an explicit statement in the source sets a dietary flag; these are the wordings recognised.
_DIETARY = {
    "vegetarian": "vegetarian", "suitable for vegetarians": "vegetarian", "vegan": "vegan",
    "suitable for vegans": "vegan", "gluten free": "gluten_free", "dairy free": "dairy_free",
    "nut free": "nut_free",
}  # fmt: skip
# label keywords -> (canonical field, accepted unit)
_NUTRITION = (
    (("saturate",), "saturates_g", "g"),
    (("sugar",), "sugars_g", "g"),
    (("energy", "calorie", "kcal"), "energy_kcal", "kcal"),
    (("protein",), "protein_g", "g"),
    (("carbohydrate", "carbs"), "carbohydrate_g", "g"),
    (("fibre", "fiber"), "fibre_g", "g"),
    (("fat",), "fat_g", "g"),
    (("salt",), "salt_g", "g"),
)
_NUTRITION_BASIS = (
    ("100", "per_100g"),
    ("serving", "per_serving"),
    ("portion", "per_serving"),
    ("whole", "whole_recipe"),
    ("recipe", "whole_recipe"),
)
_UNIT_IN_VALUE = re.compile(r"\d\s*(kcal|cal|kj|mg|g)\b", re.IGNORECASE)


def _text(value: object) -> str:
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def _lines(value: object) -> str:
    """Step text keeps its own line breaks; only stray whitespace is trimmed."""
    return (
        "\n".join(line.strip() for line in str(value).splitlines()).strip() if isinstance(value, str) else ""
    )


def _unique(values: object) -> list[str]:
    seen: dict[str, str] = {}
    for value in values if isinstance(values, list) else []:
        cleaned = _text(value)
        if cleaned:
            seen.setdefault(cleaned.casefold(), cleaned)
    return list(seen.values())


def _ingredient(raw: Record) -> tuple[Record | None, RowNote]:
    original = _text(raw.get("original_text"))
    name = _text(raw.get("name"))
    amount = normalise_quantity(raw.get("quantity_text"), raw.get("unit_text"))
    item: Record
    if name:
        item = {"name": name}
        if amount.quantity is not None:
            item["quantity"] = amount.quantity
        if amount.unit:
            item["unit"] = amount.unit
        if amount.quantity_text:
            item["quantity_text"] = amount.quantity_text
    elif original:
        # The AI could not split the line; fall back to the same parser the file importers use.
        parsed = parse_ingredient_line(original)
        item = parsed.item
        amount = normalise_quantity(None, None)
    else:
        return None, RowNote()
    if _text(raw.get("preparation")):
        item["preparation"] = _text(raw["preparation"])
    if raw.get("optional") is True:
        item["optional"] = True
    substitutions = _unique(raw.get("substitutions"))
    if substitutions:
        item["substitutions"] = substitutions
    if _text(raw.get("note")):
        item["notes"] = _text(raw["note"])

    flags, notes = [], []
    if amount.status == NORMALISED:
        flags.append("converted")
        notes.append(amount.note)
    elif amount.note:
        flags.append("as-written")
        notes.append(amount.note)
    if raw.get("legibility") in {"uncertain", "illegible"}:
        flags.append("uncertain")
        notes.append(_text(raw.get("uncertainty_note")) or "hard to read in the source; check it")
    return item, RowNote(original=original, flags=flags, note="; ".join(notes))


def _step(raw: Record) -> tuple[Record | None, RowNote]:
    text = _lines(raw.get("text"))
    if not text:
        return None, RowNote()
    step: Record = {"text": text}
    flags, notes = [], []
    minutes, status, note = normalise_minutes(raw.get("duration_text"))
    if minutes:
        step["timer_seconds"] = minutes * 60
    elif status == UNCERTAIN:
        flags.append("as-written")
        notes.append(note)
    temperature = normalise_temperature(raw.get("temperature_text"))
    if temperature.celsius is not None:
        step["temperature_c"] = temperature.celsius
        if temperature.status == NORMALISED:
            flags.append("converted")
            notes.append(temperature.note)
    elif temperature.status == UNCERTAIN:
        flags.append("as-written")
        notes.append(temperature.note)
    if raw.get("legibility") in {"uncertain", "illegible"}:
        flags.append("uncertain")
        notes.append(_text(raw.get("uncertainty_note")) or "hard to read in the source; check it")
    return step, RowNote(original=text, flags=flags, note="; ".join(notes))


def _nutrition(raw: Record, log: ProvenanceLog, extra_notes: list[str]) -> Record | None:
    facts = [f for f in raw.get("nutrition_facts") or [] if isinstance(f, dict) and _text(f.get("label"))]
    if not facts:
        log.record("nutrition", "Nutrition", MISSING)
        return None
    basis_text = _text(raw.get("nutrition_basis_text"))
    basis = next((value for needle, value in _NUTRITION_BASIS if needle in basis_text.lower()), None)
    written = "; ".join(f"{_text(f['label'])}: {_text(f.get('value_text'))}" for f in facts)
    if basis is None:
        # Figures without a stated basis cannot be stored as nutrition; keep them visible as a note.
        extra_notes.append(f"Nutrition as given in the source (basis not stated): {written}")
        log.record(
            "nutrition",
            "Nutrition",
            UNCERTAIN,
            original=written,
            note="the source does not say what the figures are per; kept as a note",
        )
        return None
    nutrition: Record = {"basis": basis, "source": "As stated in the imported source"}
    unmapped = []
    for fact in facts:
        label, value = _text(fact["label"]).lower(), _text(fact.get("value_text"))
        target = next(
            ((field, unit) for needles, field, unit in _NUTRITION if any(n in label for n in needles)), None
        )
        unit_match = _UNIT_IN_VALUE.search(value)
        unit = unit_match.group(1).lower() if unit_match else ""
        amount = parse_amount(value)
        accepted = (
            target is not None
            and amount is not None
            and (unit == target[1] or (target[1] == "kcal" and unit == "cal"))
        )
        if accepted and target is not None and target[0] not in nutrition:
            nutrition[target[0]] = amount
        else:
            unmapped.append(f"{_text(fact['label'])}: {value}")
    if unmapped:
        extra_notes.append("Nutrition figures from the source that were not mapped: " + "; ".join(unmapped))
    stored = len(nutrition) - 2
    if stored == 0:
        log.record(
            "nutrition",
            "Nutrition",
            UNCERTAIN,
            original=written,
            note="figures could not be mapped; kept as a note",
        )
        return None
    log.record(
        "nutrition",
        "Nutrition",
        EXTRACTED,
        original=written,
        detail=f"{stored} figure(s) extracted, {basis.replace('_', ' ')}",
    )
    return nutrition


def to_canonical_draft(raw: Record, source: Record) -> RecipeDraft:
    """Map one transcribed recipe to a canonical draft with provenance and a quality report."""
    log = ProvenanceLog()
    recipe: Record = {
        "schema_version": SCHEMA_VERSION,
        "status": "active",
        "classification": {},
        "timing": {},
    }
    extra_notes: list[str] = []

    title = _text(raw.get("title"))
    recipe["name"] = title
    log.record("name", "Recipe title", EXTRACTED if title else MISSING, original=title)
    if _text(raw.get("description")):
        recipe["description"] = _text(raw["description"])

    recipe_yield, status, note = normalise_yield(raw.get("yield_text"))
    recipe["yield"] = recipe_yield if recipe_yield else {"unit": "servings"}
    log.record("yield", "Serving quantity", status, original=_text(raw.get("yield_text")), note=note)

    for key, field, label in (
        ("prep_time_text", "prep_minutes", "Preparation time"),
        ("cook_time_text", "cook_minutes", "Cooking time"),
        ("rest_time_text", "rest_minutes", "Resting time"),
        ("total_time_text", "total_minutes", "Total time"),
    ):
        minutes, status, note = normalise_minutes(raw.get(key))
        if minutes is not None:
            recipe["timing"][field] = minutes
        if status != MISSING or field in {"prep_minutes", "cook_minutes"}:
            log.record(field, label, status, original=_text(raw.get(key)), note=note)
        if status == UNCERTAIN:
            extra_notes.append(f"{label} as written in the source: {_text(raw.get(key))}")

    classification = recipe["classification"]
    categories = _unique(raw.get("categories"))
    if categories:
        classification["categories"] = categories
    if _unique(raw.get("keywords")):
        classification["tags"] = _unique(raw["keywords"])
    if _text(raw.get("cuisine")):
        classification["cuisine"] = _text(raw["cuisine"])
    course = _COURSES.get(_text(raw.get("course")).lower()) or next(
        (_COURSES[c.lower()] for c in categories if c.lower() in _COURSES), None
    )
    if course:
        classification["course"] = course

    groups: list[Record] = []
    ingredient_notes: list[list[RowNote]] = []
    for group in raw.get("ingredient_groups") or []:
        converted = [_ingredient(line) for line in group.get("ingredients") or [] if isinstance(line, dict)]
        kept = [(item, row) for item, row in converted if item is not None]
        if kept:
            groups.append({"name": _text(group.get("heading")), "items": [item for item, _ in kept]})
            ingredient_notes.append([row for _, row in kept])
    recipe["ingredients"] = groups

    sections: list[Record] = []
    step_notes: list[list[RowNote]] = []
    for section in raw.get("instruction_sections") or []:
        converted = [_step(step) for step in section.get("steps") or [] if isinstance(step, dict)]
        kept = [(step, row) for step, row in converted if step is not None]
        if kept:
            sections.append({"name": _text(section.get("heading")), "steps": [step for step, _ in kept]})
            step_notes.append([row for _, row in kept])
    recipe["instructions"] = sections
    log.report.append(summarise_rows("Ingredients", ingredient_notes, "ingredients"))
    log.report.append(summarise_rows("Instructions", step_notes, "steps"))

    # A temperature given for the recipe as a whole belongs to no particular step, so it is kept
    # as a note instead of being attached to a step by guesswork.
    step_temperatures = [
        s["temperature_c"] for section in sections for s in section["steps"] if "temperature_c" in s
    ]
    oven_text = _text(raw.get("oven_temperature_text"))
    oven = normalise_temperature(oven_text)
    if oven.celsius is not None and oven.celsius not in step_temperatures:
        converted_note = f" (source: {oven_text})" if oven.status == NORMALISED else ""
        extra_notes.append(f"Oven temperature: {format_number(oven.celsius)} °C{converted_note}")
    if oven_text and oven.celsius is None:
        extra_notes.append(f"Oven temperature as written in the source: {oven_text}")
    if oven_text:
        log.record("temperature", "Cooking temperature", oven.status, original=oven_text, note=oven.note)
    elif step_temperatures:
        any_converted = any("converted" in row.flags for rows in step_notes for row in rows)
        log.record(
            "temperature",
            "Cooking temperature",
            NORMALISED if any_converted else EXTRACTED,
            detail="given in the steps",
        )
    else:
        log.record("temperature", "Cooking temperature", MISSING)

    nutrition = _nutrition(raw, log, extra_notes)
    if nutrition:
        recipe["nutrition"] = nutrition

    dietary: Record = {}
    unrecognised = []
    for statement in _unique(raw.get("dietary_statements")):
        flag = _DIETARY.get(re.sub(r"[^a-z]+", " ", statement.lower()).strip())
        if flag:
            dietary[flag] = True
        else:
            unrecognised.append(statement)
    if _unique(raw.get("allergens")):
        dietary["allergens"] = _unique(raw["allergens"])
    if dietary:
        recipe["dietary"] = dietary
    if unrecognised:
        extra_notes.append("Dietary information as stated in the source: " + "; ".join(unrecognised))
    log.record("dietary", "Dietary information", EXTRACTED if dietary or unrecognised else MISSING)

    notes = [{"text": text, "type": "other"} for text in _unique(raw.get("notes"))]
    for entry in raw.get("other_information") or []:
        if isinstance(entry, dict) and _text(entry.get("text")):
            label = _text(entry.get("label"))
            notes.append(
                {
                    "text": f"{label}: {_text(entry['text'])}" if label else _text(entry["text"]),
                    "type": "other",
                }
            )
    notes += [{"text": text, "type": "other"} for text in extra_notes]
    if notes:
        recipe["notes"] = notes

    attribution: Record = {"type": source.get("type", "other"), "imported_from": "ai-import"}
    for key in ("url", "name"):
        if source.get(key):
            attribution[key] = source[key]
    if _text(raw.get("author")):
        attribution["author"] = _text(raw["author"])
    recipe["source"] = attribution

    for doubt in raw.get("uncertainties") or []:
        if isinstance(doubt, dict) and _text(doubt.get("note")):
            log.add_line(_text(doubt.get("field")) or "Source", UNCERTAIN, _text(doubt["note"]))

    return RecipeDraft(
        title=title or "Untitled recipe",
        recipe=recipe,
        ingredient_notes=ingredient_notes,
        step_notes=step_notes,
        provenance=log.fields,
        report=log.report,
        source_reference=_text(raw.get("source_reference")),
    )
