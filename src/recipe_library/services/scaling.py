"""Units, the permitted metric conversions, quantity formatting and recipe scaling.

Only like-for-like conversions are allowed: kg/g, l/ml, and spoon measures to millilitres
(tbsp = 15 ml, tsp = 5 ml). Mass is never converted to volume or back.
"""

from __future__ import annotations

import math
import re
from typing import Any

from recipe_library.errors import BadRequestError

Record = dict[str, Any]

MASS_TO_G = {"g": 1.0, "kg": 1000.0}
VOLUME_TO_ML = {"ml": 1.0, "l": 1000.0, "tsp": 5.0, "tbsp": 15.0}
_FAMILIES = {"mass": MASS_TO_G, "volume": VOLUME_TO_ML}
BASE_UNIT = {"mass": "g", "volume": "ml"}

# singular, plural
COUNT_LABELS = {
    "each": ("", ""),
    "pinch": ("pinch", "pinches"),
    "clove": ("clove", "cloves"),
    "slice": ("slice", "slices"),
    "sprig": ("sprig", "sprigs"),
    "can": ("can", "cans"),
    "jar": ("jar", "jars"),
    "pack": ("pack", "packs"),
}
TO_TASTE = "to_taste"
MAX_FACTOR = 1000.0

_FRACTIONS = ((0.25, "¼"), (1 / 3, "⅓"), (0.5, "½"), (2 / 3, "⅔"), (0.75, "¾"))
_FRACTION_TOLERANCE = 0.02


_UNICODE_FRACTIONS = {
    "¼": 0.25,
    "½": 0.5,
    "¾": 0.75,
    "⅓": 1 / 3,
    "⅔": 2 / 3,
    "⅛": 0.125,
    "⅜": 0.375,
    "⅝": 0.625,
    "⅞": 0.875,
}
_NUMBER = re.compile(
    r"^(?:(?P<whole>\d+)\s+)?(?P<num>\d+)\s*/\s*(?P<den>\d+)$"  # 1/2, 1 1/2
    r"|^(?P<int>\d+)?\s*(?P<glyph>[¼½¾⅓⅔⅛⅜⅝⅞])$"  # ½, 1½
    r"|^(?P<dec>\d+(?:[.,]\d+)?)$"  # 2, 1.5, 1,5
)


def parse_number(text: str) -> float | None:
    """Read a quantity as people type it: 2, 1.5, 1,5, 1/2, 1 1/2 or 1½. None when it is not a number."""
    match = _NUMBER.match(text.strip())
    if match is None:
        return None
    if match["dec"] is not None:
        return tidy(float(match["dec"].replace(",", ".")))
    if match["glyph"] is not None:
        return tidy(int(match["int"] or 0) + _UNICODE_FRACTIONS[match["glyph"]])
    if int(match["den"]) == 0:
        return None
    return tidy(int(match["whole"] or 0) + int(match["num"]) / int(match["den"]))


def unit_family(unit: str | None) -> str | None:
    for family, table in _FAMILIES.items():
        if unit in table:
            return family
    return None


def convert(quantity: float, from_unit: str, to_unit: str) -> float:
    """Convert within one family. Raises ValueError for anything else, including mass to volume."""
    family = unit_family(from_unit)
    if family is None or family != unit_family(to_unit):
        raise ValueError(f"cannot convert {from_unit} to {to_unit}")
    table = _FAMILIES[family]
    return quantity * table[from_unit] / table[to_unit]


def tidy(value: float) -> float:
    """Round away floating point noise; whole numbers become ints so files stay readable."""
    rounded = round(value, 3)
    return int(rounded) if float(rounded).is_integer() else rounded


def prefer_metric_scale(quantity: float, unit: str | None) -> tuple[float, str | None]:
    """Express grams/kilograms and millilitres/litres in whichever reads naturally."""
    if unit == "g" and quantity >= 1000:
        return tidy(quantity / 1000), "kg"
    if unit == "kg" and quantity < 1:
        return tidy(quantity * 1000), "g"
    if unit == "ml" and quantity >= 1000:
        return tidy(quantity / 1000), "l"
    if unit == "l" and quantity < 1:
        return tidy(quantity * 1000), "ml"
    return tidy(quantity), unit


def format_number(value: float, *, fractions: bool = False) -> str:
    if fractions:
        whole = math.floor(value + 1e-9)
        rest = value - whole
        if abs(rest) < _FRACTION_TOLERANCE:
            return str(whole)
        for fraction, glyph in _FRACTIONS:
            if abs(rest - fraction) < _FRACTION_TOLERANCE:
                return f"{whole}{glyph}" if whole else glyph
    decimals = 2 if abs(value) < 10 else 1 if abs(value) < 100 else 0
    text = f"{value:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text == "0" and value > 0:
        text = f"{value:.2g}"
    return text


def unit_label(unit: str | None, quantity: float | None = None) -> str:
    if unit is None:
        return ""
    if unit == TO_TASTE:
        return "to taste"
    if unit in COUNT_LABELS:
        singular, plural = COUNT_LABELS[unit]
        return plural if quantity is not None and quantity > 1 else singular
    return unit


def format_amount(quantity: float, unit: str | None) -> str:
    metric = unit in MASS_TO_G or unit in {"ml", "l"}
    number = format_number(quantity, fractions=not metric)
    return f"{number} {unit_label(unit, quantity)}".strip()


def ingredient_amount(quantity: float | None, unit: str | None, quantity_text: str | None) -> str:
    """The amount as a cook reads it. Textual quantities are shown as written, never reinterpreted."""
    if quantity is not None:
        return format_amount(quantity, unit)
    if quantity_text:
        if unit and unit != TO_TASTE:
            return f"{quantity_text} {unit_label(unit, 2)}".strip()
        return quantity_text
    return unit_label(unit)


def scale_factor(recipe: Record, *, servings: float | None = None, factor: float | None = None) -> float:
    """Resolve a requested yield or multiplier into a factor. With neither, the recipe is unscaled."""
    if servings is not None and factor is not None:
        raise BadRequestError("give either servings or factor, not both")
    if servings is not None:
        factor = servings / recipe["yield"]["quantity"]
    if factor is None:
        return 1.0
    if not math.isfinite(factor) or factor <= 0 or factor > MAX_FACTOR:
        raise BadRequestError(f"scaling factor must be greater than 0 and at most {MAX_FACTOR:g}")
    return factor


def scale_item(item: Record, factor: float) -> Record:
    """One ingredient scaled for display. The stored fields are kept; `amount` is the readable form."""
    scaled = dict(item)
    quantity = item.get("quantity")
    unit = item.get("unit")
    text = item.get("quantity_text")
    is_scaled = abs(factor - 1.0) > 1e-9
    if quantity is not None:
        if is_scaled:
            quantity, unit = prefer_metric_scale(quantity * factor, unit)
        scaled["quantity"] = quantity
        scaled["unit"] = unit
        scaled["amount"] = format_amount(quantity, unit)
        scaled["amount_note"] = (f"recipe says {text}" if is_scaled else text) if text else ""
        scaled["needs_manual_scaling"] = False
    else:
        scaled["amount"] = ingredient_amount(None, unit, text)
        scaled["amount_note"] = ""
        # A written amount such as "a handful" or "2 cups" cannot be multiplied safely.
        scaled["needs_manual_scaling"] = is_scaled and bool(text)
    return scaled


def scale_recipe(recipe: Record, factor: float) -> Record:
    """Preview of a recipe's ingredients at `factor` times the written yield. Does not modify the recipe."""
    groups = []
    warnings = []
    for group in recipe["ingredients"]:
        items = [scale_item(item, factor) for item in group["items"]]
        for item in items:
            if item["needs_manual_scaling"]:
                warnings.append(
                    f"{item['name']}: “{item['amount']}” is a written amount and was not scaled "
                    f"(multiply by {format_number(factor)} yourself)"
                )
        groups.append({"name": group["name"], "items": items})
    original = recipe["yield"]
    return {
        "factor": tidy(factor),
        "original_yield": dict(original),
        "yield": {**original, "quantity": tidy(original["quantity"] * factor)},
        "ingredients": groups,
        "warnings": warnings,
    }
