"""Deterministic normalisation of what the AI transcribed. No AI arithmetic is trusted here.

Quantities: the source amount is parsed and, where the unit is unambiguous, expressed in the
preferred metric unit (grams and millilitres) using only these factors:

    1 kg = 1000 g      1 litre = 1000 ml      1 tbsp = 15 ml      1 tsp = 5 ml

Mass is never turned into volume or the reverse. Cups, ounces, pints, sticks, handfuls, ranges and
anything else without one exact metric meaning stay exactly as written. The original wording is
always kept beside a converted value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from recipe_library.services.import_export.text import (
    UNCONVERTED_UNITS,
    UNIT_ALIASES,
    parse_duration_minutes,
    parse_yield,
)
from recipe_library.services.scaling import format_number, parse_number, tidy

# canonical unit -> (preferred metric unit, factor)
TO_PREFERRED_UNIT = {"kg": ("g", 1000.0), "l": ("ml", 1000.0), "tbsp": ("ml", 15.0), "tsp": ("ml", 5.0)}
_COUNT_UNITS = {"pinch", "clove", "slice", "sprig", "can", "jar", "pack"}
_ONE_WORDS = {"a", "an", "one"}
_RANGE = re.compile(r"\d\s*(?:-|–|—|to|or)\s*\d", re.IGNORECASE)
_TO_TASTE = re.compile(r"\bto taste\b", re.IGNORECASE)

EXTRACTED = "extracted"
NORMALISED = "normalised"
UNCERTAIN = "uncertain"
MISSING = "missing"


@dataclass(frozen=True)
class Quantity:
    """An ingredient amount in canonical form, with what happened to it."""

    quantity: float | None = None
    unit: str | None = None
    quantity_text: str | None = None
    status: str = EXTRACTED
    note: str = ""


def _clean(text: str | None) -> str:
    return " ".join((text or "").replace("\u00a0", " ").split()).strip(" .")


def normalise_quantity(quantity_text: str | None, unit_text: str | None) -> Quantity:
    """Turn a transcribed amount such as ("1 1/2", "tbsp") into a canonical quantity and unit."""
    amount = _clean(quantity_text)
    unit_word = _clean(unit_text)
    written = f"{amount} {unit_word}".strip()
    if not written:
        return Quantity()
    if _TO_TASTE.search(written):
        rest = _TO_TASTE.sub("", written).strip(" ,")
        return Quantity(unit="to_taste", quantity_text=rest or None)

    unit = UNIT_ALIASES.get(unit_word.lower())
    number = None if _RANGE.search(amount) else parse_number(amount) if amount else None
    if number is None and amount.lower() in _ONE_WORDS and unit in _COUNT_UNITS:
        number = 1

    if number is None:
        # Ranges and amounts in words are kept as written. A recognised unit is still recorded.
        if amount and unit:
            return Quantity(
                unit=unit, quantity_text=amount, note=f"“{written}” is not a single amount; kept as written"
            )
        return Quantity(quantity_text=written, note=f"“{written}” kept as written")

    if not unit_word:
        return Quantity(quantity=number, unit="each")
    if unit is None:
        known = unit_word.lower() in UNCONVERTED_UNITS
        reason = "has no single exact metric equivalent" if known else "is not a unit this library knows"
        return Quantity(quantity_text=written, note=f"“{written}” {reason}; kept as written")
    if unit in TO_PREFERRED_UNIT:
        preferred, factor = TO_PREFERRED_UNIT[unit]
        converted = tidy(number * factor)
        return Quantity(
            quantity=converted,
            unit=preferred,
            quantity_text=written,
            status=NORMALISED,
            note=f"{written} converted to {format_number(converted)} {preferred}",
        )
    # Grams, millilitres and countable units are already canonical. Keep the source word when it
    # differs from the canonical one ("1 tin" is stored as 1 can).
    renamed = unit in _COUNT_UNITS and not unit_word.lower().startswith(unit)
    return Quantity(quantity=number, unit=unit, quantity_text=written if renamed else None)


@dataclass(frozen=True)
class Temperature:
    celsius: float | None = None
    status: str = MISSING
    note: str = ""


_DEGREES = r"(?:\s*(?:°|º|˚|degrees?|deg\.?))?\s*"
_CELSIUS = re.compile(rf"(\d{{2,3}}(?:\.\d+)?){_DEGREES}(?:c|celsius|centigrade)\b", re.IGNORECASE)
_FAHRENHEIT = re.compile(rf"(\d{{2,3}}(?:\.\d+)?){_DEGREES}(?:f|fahrenheit)\b", re.IGNORECASE)


def fahrenheit_to_celsius(fahrenheit: float) -> float:
    return tidy(round((fahrenheit - 32) * 5 / 9))


def normalise_temperature(text: str | None) -> Temperature:
    """Degrees Celsius from a transcribed temperature. Converts only when the scale is stated."""
    written = _clean(text)
    if not written:
        return Temperature()
    celsius = _CELSIUS.search(written)
    if celsius:
        return Temperature(tidy(float(celsius.group(1))), EXTRACTED)
    fahrenheit = _FAHRENHEIT.search(written)
    if fahrenheit:
        value = fahrenheit_to_celsius(float(fahrenheit.group(1)))
        return Temperature(value, NORMALISED, f"{written} converted to {format_number(value)} °C")
    return Temperature(
        None, UNCERTAIN, f"“{written}” does not say Celsius or Fahrenheit, so it was not converted"
    )


def normalise_minutes(text: str | None) -> tuple[int | None, str, str]:
    """(minutes, status, note) from a transcribed duration such as "1 hr 20 mins"."""
    written = _clean(text)
    if not written:
        return None, MISSING, ""
    if _RANGE.search(written):
        return None, UNCERTAIN, f"“{written}” is a range, so no single time was set"
    minutes = parse_duration_minutes(written)
    if minutes is None:
        return None, UNCERTAIN, f"“{written}” could not be read as a time"
    return minutes, EXTRACTED, ""


def normalise_yield(text: str | None) -> tuple[dict[str, object] | None, str, str]:
    """(yield, status, note). A yield is never assumed: without a stated amount there is none."""
    written = _clean(text)
    if not written:
        return None, MISSING, "the source does not say how much this makes"
    if _RANGE.search(written):
        return None, UNCERTAIN, f"“{written}” is a range; enter the amount you want to use"
    recipe_yield, assumption = parse_yield(written)
    if assumption:
        return None, UNCERTAIN, f"“{written}” gives no clear amount"
    return recipe_yield, EXTRACTED, ""
