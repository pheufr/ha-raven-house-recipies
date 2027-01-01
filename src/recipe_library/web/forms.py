"""The recipe editor's form model.

The editor is plain HTML: every add, remove and reorder button posts the whole form back and the
server re-renders it. `EditorState` holds what the user typed, as text, so nothing is lost when a
value does not validate. `recipe_from_state` turns it into a canonical recipe, overlaying the stored
recipe so that fields the editor does not show (extensions, media, audit data) survive an edit.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from recipe_library.errors import Issue
from recipe_library.services.scaling import format_number, parse_number

Record = dict[str, Any]
EditorState = dict[str, Any]

MAX_ROWS = 300
IMPORT_ROW_FIELDS = ("import_original", "import_flags", "import_note")
ITEM_FIELDS = (
    *IMPORT_ROW_FIELDS,
    "quantity",
    "unit",
    "quantity_text",
    "name",
    "preparation",
    "size",
    "substitutions",
    "notes",
    "ingredient_id",
)
STEP_FIELDS = (
    *IMPORT_ROW_FIELDS,
    "text",
    "timer_minutes",
    "temperature_c",
    "equipment",
    "tip",
    "image",
    "ingredient_refs",
)
NOTE_FIELDS = ("text", "type", "author", "created_at")
TIMING_FIELDS = ("prep_minutes", "cook_minutes", "rest_minutes", "total_minutes")
SOURCE_FIELDS = ("type", "name", "url", "author", "attribution")


def _blank_item() -> Record:
    return {**dict.fromkeys(ITEM_FIELDS, ""), "optional": False}


def _blank_step() -> Record:
    return dict.fromkeys(STEP_FIELDS, "")


def _blank_note() -> Record:
    return dict.fromkeys(NOTE_FIELDS, "")


def _number_text(value: object) -> str:
    return format_number(value) if isinstance(value, int | float) and not isinstance(value, bool) else ""


def _exact(value: object) -> str:
    """A stored number as editable text, without display rounding."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return ""
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _join(values: object) -> str:
    return ", ".join(str(v) for v in values) if isinstance(values, list) else ""


def _split(text: str) -> list[str]:
    """A comma-separated box as a list, without blanks or repeats that differ only in letter case."""
    values: dict[str, str] = {}
    for part in text.split(","):
        cleaned = " ".join(part.split())
        if cleaned:
            values.setdefault(cleaned.casefold(), cleaned)
    return list(values.values())


def blank_state(choices: Mapping[str, list[str]]) -> EditorState:
    return {
        "id": "",
        "expected_revision": "",
        "import_job": "",
        "import_index": "",
        "name": "",
        "description": "",
        "status": "active",
        "categories": "",
        "tags": "",
        "cuisine": "",
        "course": "",
        "yield_quantity": "4",
        "yield_unit": "servings",
        "yield_unit_label": "",
        **dict.fromkeys(TIMING_FIELDS, ""),
        "groups": [{"name": "", "items": [_blank_item()]}],
        "sections": [{"name": "", "steps": [_blank_step()]}],
        "notes": [],
        "nutrition": {"basis": "", "source": "", **dict.fromkeys(choices["nutrition_fields"], "")},
        "dietary": dict.fromkeys(choices["dietary_flags"], False),
        "allergens": "",
        "source": dict.fromkeys(SOURCE_FIELDS, ""),
        "primary_image": "",
        "remove_photo": False,
    }


def state_from_recipe(recipe: Record, choices: Mapping[str, list[str]]) -> EditorState:
    state = blank_state(choices)
    classification = recipe.get("classification") or {}
    timing = recipe.get("timing") or {}
    recipe_yield = recipe.get("yield") or {}
    state.update(
        # A draft from an import has no id or audit fields yet.
        id=recipe.get("id", ""),
        expected_revision=str((recipe.get("metadata") or {}).get("revision", "")),
        name=recipe.get("name", ""),
        description=recipe.get("description", ""),
        status=recipe.get("status", "active"),
        categories=_join(classification.get("categories")),
        tags=_join(classification.get("tags")),
        cuisine=classification.get("cuisine", ""),
        course=classification.get("course", ""),
        yield_quantity=_exact(recipe_yield.get("quantity")),
        yield_unit=recipe_yield.get("unit", "servings"),
        yield_unit_label=recipe_yield.get("unit_label", ""),
        primary_image=(recipe.get("media") or {}).get("primary_image", ""),
    )
    for key in TIMING_FIELDS:
        state[key] = _exact(timing.get(key))

    state["groups"] = [
        {
            "name": group.get("name", ""),
            "items": [
                {
                    **_blank_item(),
                    "quantity": _exact(item.get("quantity")),
                    "unit": item.get("unit") or "",
                    "quantity_text": item.get("quantity_text", ""),
                    "name": item.get("name", ""),
                    "preparation": item.get("preparation", ""),
                    "size": item.get("size", ""),
                    "optional": bool(item.get("optional")),
                    "substitutions": _join(item.get("substitutions")),
                    "notes": item.get("notes", ""),
                    "ingredient_id": item.get("ingredient_id", ""),
                }
                for item in group.get("items", [])
            ],
        }
        for group in recipe.get("ingredients", [])
    ]
    state["sections"] = [
        {
            "name": section.get("name", ""),
            "steps": [
                {
                    **_blank_step(),
                    "text": step.get("text", ""),
                    "timer_minutes": _number_text(step["timer_seconds"] / 60)
                    if "timer_seconds" in step
                    else "",
                    "temperature_c": _exact(step.get("temperature_c")),
                    "equipment": _join(step.get("equipment")),
                    "tip": step.get("tip", ""),
                    "image": step.get("image", ""),
                    "ingredient_refs": _join(step.get("ingredient_refs")),
                }
                for step in section.get("steps", [])
            ],
        }
        for section in recipe.get("instructions", [])
    ]
    state["notes"] = [{key: note.get(key, "") for key in NOTE_FIELDS} for note in recipe.get("notes", [])]

    nutrition = recipe.get("nutrition") or {}
    state["nutrition"]["basis"] = nutrition.get("basis", "")
    state["nutrition"]["source"] = nutrition.get("source", "")
    for key in choices["nutrition_fields"]:
        state["nutrition"][key] = _exact(nutrition.get(key))
    dietary = recipe.get("dietary") or {}
    for flag in choices["dietary_flags"]:
        state["dietary"][flag] = dietary.get(flag) is True
    state["allergens"] = _join(dietary.get("allergens"))
    source = recipe.get("source") or {}
    for key in SOURCE_FIELDS:
        state["source"][key] = source.get(key, "")
    return state


def state_from_form(form: Mapping[str, Any], choices: Mapping[str, list[str]]) -> EditorState:
    def text(key: str) -> str:
        value = form.get(key)
        return value.strip() if isinstance(value, str) else ""

    def count(key: str) -> int:
        raw = text(key)
        return min(int(raw), MAX_ROWS) if raw.isdigit() else 0

    state = blank_state(choices)
    for key in ("id", "expected_revision", "import_job", "import_index", "name", "description", "status",
                "categories", "tags", "cuisine",
                "course", "yield_quantity", "yield_unit", "yield_unit_label", "allergens", "primary_image",
                *TIMING_FIELDS):  # fmt: skip
        state[key] = text(key)
    state["remove_photo"] = text("remove_photo") == "on"

    state["groups"] = []
    for g in range(count("group_count")):
        items = []
        for i in range(count(f"g{g}_count")):
            item: Record = {key: text(f"g{g}_i{i}_{key}") for key in ITEM_FIELDS}
            item["optional"] = text(f"g{g}_i{i}_optional") == "on"
            items.append(item)
        state["groups"].append({"name": text(f"g{g}_name"), "items": items})
    state["sections"] = []
    for s in range(count("section_count")):
        steps = [{key: text(f"s{s}_t{t}_{key}") for key in STEP_FIELDS} for t in range(count(f"s{s}_count"))]
        state["sections"].append({"name": text(f"s{s}_name"), "steps": steps})
    state["notes"] = [{key: text(f"n{n}_{key}") for key in NOTE_FIELDS} for n in range(count("note_count"))]

    state["nutrition"] = {
        key: text(f"nutrition_{key}") for key in ("basis", "source", *choices["nutrition_fields"])
    }
    state["dietary"] = {flag: text(f"dietary_{flag}") == "on" for flag in choices["dietary_flags"]}
    state["source"] = {key: text(f"source_{key}") for key in SOURCE_FIELDS}
    return state


def _move(rows: list[Any], index: int, offset: int) -> None:
    target = index + offset
    if 0 <= index < len(rows) and 0 <= target < len(rows):
        rows[index], rows[target] = rows[target], rows[index]


def apply_operation(state: EditorState, operation: str) -> None:
    """Apply an editor button such as `add_item:0`, `up_step:1:2` or `del_group:3` to the form state."""
    name, *raw = operation.split(":")
    if not all(part.isdigit() for part in raw):
        return
    args = [int(part) for part in raw]
    verb, _, target = name.partition("_")
    parents = {"group": ("groups", "items", _blank_item), "section": ("sections", "steps", _blank_step)}
    children = {"item": "group", "step": "section"}

    if target in parents and verb == "add" and not args:
        key, child_key, blank = parents[target]
        state[key].append({"name": "", child_key: [blank()]})
    elif target in parents and len(args) == 1:
        rows = state[parents[target][0]]
        if verb == "del" and 0 <= args[0] < len(rows):
            del rows[args[0]]
        elif verb in {"up", "down"}:
            _move(rows, args[0], -1 if verb == "up" else 1)
    elif target in children and args and args[0] < len(state[parents[children[target]][0]]):
        key, child_key, blank = parents[children[target]]
        rows = state[key][args[0]][child_key]
        if verb == "add" and len(args) == 1:
            rows.append(blank())
        elif verb == "del" and len(args) == 2 and 0 <= args[1] < len(rows):
            del rows[args[1]]
        elif verb in {"up", "down"} and len(args) == 2:
            _move(rows, args[1], -1 if verb == "up" else 1)
    elif target == "note":
        if verb == "add" and not args:
            state["notes"].append(_blank_note())
        elif verb == "del" and len(args) == 1 and 0 <= args[0] < len(state["notes"]):
            del state["notes"][args[0]]


def _set(target: Record, key: str, value: object) -> None:
    """Store a value, or drop the key when the field was left empty."""
    if value in ("", None, []):
        target.pop(key, None)
    else:
        target[key] = value


def recipe_from_state(
    state: EditorState, base: Record | None, choices: Mapping[str, list[str]]
) -> tuple[Record, list[Issue]]:
    """Build the recipe to save. Returns it with any problems found in what was typed."""
    issues: list[Issue] = []
    recipe: Record = copy.deepcopy(base) if base else {}

    def number(text: str, where: str, label: str) -> float | None:
        if not text:
            return None
        value = parse_number(text)
        if value is None:
            issues.append(Issue(where, f"{label} “{text}” is not a number"))
        return value

    def signed(text: str, where: str, label: str) -> float | None:
        cleaned = text.replace("−", "-")
        value = number(cleaned.lstrip("-").strip(), where, label)
        return -value if value is not None and cleaned.startswith("-") else value

    def whole(text: str, where: str, label: str) -> int | None:
        value = number(text, where, label)
        if value is None:
            return None
        if value != int(value):
            issues.append(Issue(where, f"{label} must be a whole number"))
            return None
        return int(value)

    recipe["name"] = state["name"]
    _set(recipe, "description", state["description"])
    recipe["status"] = state["status"] or "active"

    classification = dict(recipe.get("classification") or {})
    _set(classification, "categories", _split(state["categories"]))
    _set(classification, "tags", _split(state["tags"]))
    _set(classification, "cuisine", state["cuisine"])
    _set(classification, "course", state["course"])
    recipe["classification"] = classification

    recipe_yield = dict(recipe.get("yield") or {})
    quantity = number(state["yield_quantity"], "Yield", "amount")
    if not state["yield_quantity"]:
        issues.append(Issue("Yield", "say how much the recipe makes"))
    elif quantity is not None:
        recipe_yield["quantity"] = quantity
    recipe_yield["unit"] = state["yield_unit"] or "servings"
    _set(recipe_yield, "unit_label", state["yield_unit_label"])
    recipe["yield"] = recipe_yield

    timing = dict(recipe.get("timing") or {})
    for key in TIMING_FIELDS:
        _set(timing, key, whole(state[key], "Timing", key.replace("_", " ")))
    recipe["timing"] = timing

    groups = []
    for group in state["groups"]:
        items = []
        for row in group["items"]:
            if not any(
                row[key] for key in ("name", "quantity", "quantity_text", "preparation", "size", "notes")
            ):
                continue
            where = f"Ingredient “{row['name']}”" if row["name"] else "Ingredients"
            if not row["name"]:
                issues.append(Issue(where, "an ingredient needs a name"))
                continue
            item: Record = {"name": row["name"]}
            _set(item, "ingredient_id", row["ingredient_id"])
            _set(item, "quantity", number(row["quantity"], where, "quantity"))
            _set(item, "unit", row["unit"])
            for key in ("quantity_text", "preparation", "size", "notes"):
                _set(item, key, row[key])
            if row["optional"]:
                item["optional"] = True
            _set(item, "substitutions", _split(row["substitutions"]))
            items.append(item)
        if items:
            groups.append({"name": group["name"], "items": items})
    if not groups:
        issues.append(Issue("Ingredients", "add at least one ingredient"))
    recipe["ingredients"] = groups

    sections = []
    for section in state["sections"]:
        steps = []
        for row in section["steps"]:
            if not any(row[key] for key in ("text", "timer_minutes", "temperature_c", "equipment", "tip")):
                continue
            if not row["text"]:
                issues.append(Issue("Instructions", "a step needs some text"))
                continue
            step: Record = {"text": row["text"]}
            minutes = number(row["timer_minutes"], "Instructions", "timer")
            if minutes is not None:
                if round(minutes * 60) < 1:
                    issues.append(Issue("Instructions", "a timer must be at least one second"))
                else:
                    step["timer_seconds"] = round(minutes * 60)
            _set(step, "temperature_c", signed(row["temperature_c"], "Instructions", "temperature"))
            _set(step, "equipment", _split(row["equipment"]))
            _set(step, "tip", row["tip"])
            _set(step, "image", row["image"])
            _set(step, "ingredient_refs", _split(row["ingredient_refs"]))
            steps.append(step)
        if steps:
            sections.append({"name": section["name"], "steps": steps})
    if not sections:
        issues.append(Issue("Instructions", "add at least one step"))
    recipe["instructions"] = sections

    notes = []
    for row in state["notes"]:
        if row["text"]:
            note: Record = {"text": row["text"]}
            for key in ("type", "author", "created_at"):
                _set(note, key, row[key])
            notes.append(note)
    _set(recipe, "notes", notes)

    typed = state["nutrition"]
    values = {
        key: number(typed[key], "Nutrition", key.replace("_", " ")) for key in choices["nutrition_fields"]
    }
    values = {key: value for key, value in values.items() if value is not None}
    if typed["basis"]:
        # A blank field means "not known", which is different from zero, so it is simply left out.
        nutrition = {
            k: v for k, v in (recipe.get("nutrition") or {}).items() if k not in choices["nutrition_fields"]
        }
        nutrition.update(basis=typed["basis"], **values)
        _set(nutrition, "source", typed["source"])
        recipe["nutrition"] = nutrition
    elif values or typed["source"]:
        issues.append(
            Issue("Nutrition", "choose what the figures are measured per (serving, 100 g or whole recipe)")
        )
    else:
        recipe.pop("nutrition", None)

    dietary = dict(recipe.get("dietary") or {})
    for flag in choices["dietary_flags"]:
        if state["dietary"][flag]:
            dietary[flag] = True
        elif dietary.get(flag) is True:
            # Unticking means "no longer claimed". An explicit false from an import is left as it was.
            del dietary[flag]
    _set(dietary, "allergens", _split(state["allergens"]))
    _set(recipe, "dietary", dietary or None)

    source = dict(recipe.get("source") or {})
    for key in SOURCE_FIELDS:
        _set(source, key, state["source"][key])
    _set(recipe, "source", source or None)

    if state["remove_photo"] and isinstance(recipe.get("media"), dict):
        recipe["media"].pop("primary_image", None)
    return recipe, issues
