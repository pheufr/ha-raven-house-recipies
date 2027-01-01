"""Parsing of free-text ingredient lines, durations and yields found in third-party formats.

Only the conversions the product allows are applied (kg/g, l/ml, spoon measures). Anything
ambiguous - cups, ounces, handfuls, ranges - is preserved as written and flagged for review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from recipe_library.services.scaling import parse_number, tidy

Record = dict[str, Any]

UNIT_ALIASES = {
    "g": "g", "gr": "g", "gram": "g", "grams": "g", "gramme": "g", "grammes": "g",
    "kg": "kg", "kilo": "kg", "kilos": "kg", "kilogram": "kg", "kilograms": "kg",
    "kilogramme": "kg", "kilogrammes": "kg",
    "ml": "ml", "millilitre": "ml", "millilitres": "ml", "milliliter": "ml", "milliliters": "ml",
    "l": "l", "litre": "l", "litres": "l", "liter": "l", "liters": "l",
    "tsp": "tsp", "tsps": "tsp", "teaspoon": "tsp", "teaspoons": "tsp",
    "tbsp": "tbsp", "tbsps": "tbsp", "tbs": "tbsp", "tablespoon": "tbsp", "tablespoons": "tbsp",
    "pinch": "pinch", "pinches": "pinch",
    "clove": "clove", "cloves": "clove",
    "slice": "slice", "slices": "slice",
    "sprig": "sprig", "sprigs": "sprig",
    "can": "can", "cans": "can", "tin": "can", "tins": "can",
    "jar": "jar", "jars": "jar",
    "pack": "pack", "packs": "pack", "packet": "pack", "packets": "pack",
    "package": "pack", "packages": "pack",
}  # fmt: skip

# Measures with no safe metric equivalent here. They are kept as text, never converted.
UNCONVERTED_UNITS = frozenset({
    "cup", "cups", "oz", "ounce", "ounces", "lb", "lbs", "pound", "pounds", "pint", "pints",
    "quart", "quarts", "gallon", "gallons", "stick", "sticks", "handful", "handfuls",
    "dash", "dashes", "bunch", "bunches", "dl", "cl", "inch", "inches", "drop", "drops",
})  # fmt: skip

_QUANTITY = r"\d+\s+\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d+\s*[¼½¾⅓⅔⅛⅜⅝⅞]|[¼½¾⅓⅔⅛⅜⅝⅞]|\d+(?:[.,]\d{1,2})?(?!\d)"
_LEADING = re.compile(
    rf"^(?P<first>{_QUANTITY})(?:\s*(?:-|–|—|to)\s*(?P<second>{_QUANTITY}))?\s*(?P<rest>.*)$", re.IGNORECASE
)
_UNIT_WORD = re.compile(r"^(?P<unit>[A-Za-z]+)\.?(?=\s|$)\s*(?P<rest>.*)$")
_TO_TASTE = re.compile(r"[,(]?\s*\bto taste\b\)?", re.IGNORECASE)
_OPTIONAL = re.compile(r"[,(]?\s*\boptional\b\)?", re.IGNORECASE)
_A_MEASURE = re.compile(r"^(?:a|one)\s+(?P<unit>[A-Za-z]+)\s+(?:of\s+)?(?P<rest>.+)$", re.IGNORECASE)


@dataclass
class ParsedIngredient:
    item: Record
    review: str | None = None


def _split_name(rest: str) -> tuple[str, str | None]:
    rest = re.sub(r"^of\s+", "", rest.strip(), flags=re.IGNORECASE)
    name, _, preparation = rest.partition(",")
    return name.strip(), preparation.strip() or None


def parse_ingredient_line(line: str) -> ParsedIngredient:
    """Turn "200 g flour, sifted" into structured fields; keep anything uncertain exactly as written."""
    text = " ".join(line.replace("\u00a0", " ").split()).lstrip("-•* ").strip()
    item: Record = {"name": text}
    if not text:
        return ParsedIngredient(item, "empty ingredient line")

    if _OPTIONAL.search(text):
        text = _OPTIONAL.sub("", text).strip(" ,")
        item["optional"] = True
    if _TO_TASTE.search(text):
        name, preparation = _split_name(_TO_TASTE.sub("", text).strip(" ,"))
        item.update({"name": name or text, "unit": "to_taste"})
        if preparation:
            item["preparation"] = preparation
        return ParsedIngredient(item)

    measure = _A_MEASURE.match(text)
    if measure and measure["unit"].lower() in UNIT_ALIASES | dict.fromkeys(UNCONVERTED_UNITS, ""):
        unit_word = measure["unit"].lower()
        name, preparation = _split_name(measure["rest"])
        item["name"] = name
        if preparation:
            item["preparation"] = preparation
        if unit_word in UNIT_ALIASES:
            item.update({"quantity": 1, "unit": UNIT_ALIASES[unit_word]})
            return ParsedIngredient(item)
        item["quantity_text"] = text[: measure.start("rest")].removesuffix("of ").strip()
        return ParsedIngredient(item, f"“{item['quantity_text']}” kept as text")

    leading = _LEADING.match(text)
    if leading is None:
        name, preparation = _split_name(text)
        item["name"] = name or text
        if preparation:
            item["preparation"] = preparation
        return ParsedIngredient(item)

    rest = leading["rest"]
    unit_match = _UNIT_WORD.match(rest)
    unit_text = unit_match["unit"] if unit_match else ""
    unit = UNIT_ALIASES.get(unit_text.lower())
    unconverted = unit_text.lower() in UNCONVERTED_UNITS
    if unit_match and (unit or unconverted):
        rest = unit_match["rest"]
    name, preparation = _split_name(rest)
    if not name:
        return ParsedIngredient({**item, "name": text}, "could not separate the amount from the ingredient")
    item["name"] = name
    if preparation:
        item["preparation"] = preparation

    written = text[: leading.start("rest")].strip()
    if leading["second"] is not None:
        item["quantity_text"] = f"{written} {unit_text}" if unconverted else written
        if unit:
            item["unit"] = unit
        return ParsedIngredient(item, f"range “{item['quantity_text']}” kept as text")
    if unconverted:
        item["quantity_text"] = f"{written} {unit_text}"
        return ParsedIngredient(
            item, f"“{item['quantity_text']}” is not a metric measure and was kept as text"
        )
    quantity = parse_number(leading["first"])
    if quantity is None:
        item["quantity_text"] = written
        return ParsedIngredient(item, f"amount “{written}” kept as text")
    item["quantity"] = quantity
    item["unit"] = unit or "each"
    return ParsedIngredient(item)


_ISO_DURATION = re.compile(
    r"^P(?:(?P<days>\d+(?:\.\d+)?)D)?(?:T(?:(?P<hours>\d+(?:\.\d+)?)H)?(?:(?P<minutes>\d+(?:\.\d+)?)M)?"
    r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$",
    re.IGNORECASE,
)
_TEXT_DURATION = re.compile(r"(\d+(?:[.,]\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|days?|d)\b", re.IGNORECASE)


def parse_duration_minutes(value: object) -> int | None:
    """Minutes from an ISO 8601 duration (PT1H30M), a phrase ("1 hour 30 minutes") or a bare number."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return round(value) if value >= 0 else None
    text = str(value).strip()
    if not text:
        return None
    iso = _ISO_DURATION.match(text)
    if iso and any(iso.groupdict().values()):
        parts = {key: float(number) if number else 0.0 for key, number in iso.groupdict().items()}
        return round(parts["days"] * 1440 + parts["hours"] * 60 + parts["minutes"] + parts["seconds"] / 60)
    if text.isdigit():
        return int(text)
    total = 0.0
    found = False
    for number, unit in _TEXT_DURATION.findall(text):
        found = True
        amount = float(number.replace(",", "."))
        unit = unit.lower()
        total += amount * (1440 if unit.startswith("d") else 60 if unit.startswith("h") else 1)
    return round(total) if found else None


def format_iso_duration(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return "PT" + (f"{hours}H" if hours else "") + (f"{rest}M" if rest or not hours else "")


_YIELD_UNITS = (
    ("serv", "servings"),
    ("portion", "portions"),
    ("piece", "pieces"),
    ("loaf", "loaves"),
    ("loaves", "loaves"),
    ("cake", "cakes"),
    ("batch", "batches"),
)
_YIELD_NUMBER = re.compile(r"(\d+(?:[.,]\d+)?)")


def parse_yield(value: object) -> tuple[Record, str | None]:
    """A canonical yield from "4", "4 servings" or "1 loaf". Returns (yield, review note)."""
    if isinstance(value, list):
        value = next((v for v in value if v not in (None, "")), None)
    if isinstance(value, bool) or value in (None, ""):
        return {"quantity": 1, "unit": "servings"}, "no yield given; assumed 1 serving"
    if isinstance(value, int | float):
        if value > 0:
            return {"quantity": tidy(float(value)), "unit": "servings"}, None
        return {"quantity": 1, "unit": "servings"}, "no yield given; assumed 1 serving"
    text = " ".join(str(value).split())
    number = _YIELD_NUMBER.search(text)
    quantity = float(number.group(1).replace(",", ".")) if number else 0.0
    if quantity <= 0:
        return {
            "quantity": 1,
            "unit": "other",
            "unit_label": text,
        }, f"yield “{text}” has no amount; assumed 1"
    label = " ".join((text[: number.start()] + " " + text[number.end() :]).split()) if number else ""
    label = re.sub(r"^(makes|yields?|serves)\b[\s:]*", "", label, flags=re.IGNORECASE).strip(" :-")
    if not label or text.lower().startswith("serves"):
        return {"quantity": tidy(quantity), "unit": "servings"}, None
    for needle, unit in _YIELD_UNITS:
        if needle in label.lower():
            return {"quantity": tidy(quantity), "unit": unit}, None
    return {"quantity": tidy(quantity), "unit": "other", "unit_label": label}, None


_AMOUNT = re.compile(r"(\d+(?:[.,]\d+)?)")


def parse_amount(value: object) -> float | None:
    """The leading number of a nutrition value such as "250 kcal" or "12 g"."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return tidy(float(value)) if value >= 0 else None
    match = _AMOUNT.search(str(value))
    return tidy(float(match.group(1).replace(",", "."))) if match else None
