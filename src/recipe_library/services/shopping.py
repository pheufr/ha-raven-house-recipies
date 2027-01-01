"""Build shopping list items from a meal plan.

Ingredients are scaled to the planned servings and summed only when they are the same ingredient
and their units are compatible: grams with kilograms, millilitres with litres and spoon measures,
and otherwise only identical units. Written amounts ("a handful") are listed, never added up.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from recipe_library.services.scaling import (
    BASE_UNIT,
    TO_TASTE,
    convert,
    format_number,
    ingredient_amount,
    prefer_metric_scale,
    tidy,
    unit_family,
)

Record = dict[str, Any]


def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


def ingredient_identity(item: Record) -> tuple[str, ...]:
    """Canonical ingredient id when the recipe has one; otherwise the exact name and size as written."""
    if item.get("ingredient_id"):
        return ("id", item["ingredient_id"])
    return ("name", _fold(item["name"]), _fold(item.get("size") or ""))


@dataclass
class _Bucket:
    name: str
    optional: bool
    ingredient_id: str | None
    amounts: list[tuple[float, str | None]] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    recipe_ids: list[str] = field(default_factory=list)

    def add_recipe(self, recipe_id: str) -> None:
        if recipe_id not in self.recipe_ids:
            self.recipe_ids.append(recipe_id)

    def to_item(self) -> Record:
        item: Record = {"name": self.name, "checked": False}
        if self.ingredient_id:
            item["ingredient_id"] = self.ingredient_id
        if self.amounts:
            quantity, unit = self._total()
            item["quantity"] = quantity
            if unit:
                item["unit"] = unit
        if self.optional:
            item["optional"] = True
        if self.recipe_ids:
            item["recipe_ids"] = self.recipe_ids
        if self.texts:
            item["notes"] = "; ".join(self.texts)
        return item

    def _total(self) -> tuple[float, str | None]:
        units = {unit for _, unit in self.amounts}
        if len(units) == 1:
            unit = next(iter(units))
            return prefer_metric_scale(sum(quantity for quantity, _ in self.amounts), unit)
        # Mixed units only ever share a bucket when they belong to one family.
        base = BASE_UNIT[unit_family(next(iter(units))) or ""]
        total = sum(convert(quantity, unit or base, base) for quantity, unit in self.amounts)
        return prefer_metric_scale(total, base)


def _in_range(date: str, start: str | None, end: str | None) -> bool:
    return (start is None or date >= start) and (end is None or date <= end)


def generate_items(
    plan: Record,
    recipes: dict[str, Record],
    *,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[list[Record], list[str]]:
    """Return (items, warnings) for the plan entries dated within the inclusive range."""
    buckets: dict[tuple[Any, ...], _Bucket] = {}
    warnings: list[str] = []

    for entry in plan["entries"]:
        if not _in_range(entry["date"], start_date, end_date):
            continue
        recipe_id = entry.get("recipe_id")
        if not recipe_id:
            continue
        recipe = recipes.get(recipe_id)
        if recipe is None:
            warnings.append(f"{entry['date']} {entry['meal']}: recipe {recipe_id} is missing and was skipped")
            continue
        servings = entry.get("servings")
        factor = servings / recipe["yield"]["quantity"] if servings else 1.0
        scaled = abs(factor - 1.0) > 1e-9

        for group in recipe["ingredients"]:
            for item in group["items"]:
                identity = ingredient_identity(item)
                optional = bool(item.get("optional"))
                quantity = item.get("quantity")
                unit = item.get("unit")
                if quantity is not None:
                    kind: tuple[Any, ...] = (
                        ("family", unit_family(unit)) if unit_family(unit) else ("unit", unit)
                    )
                else:
                    kind = ("text",)
                key = (identity, optional, kind)
                bucket = buckets.get(key)
                if bucket is None:
                    name = f"{item['name']} ({item['size']})" if item.get("size") else item["name"]
                    bucket = buckets[key] = _Bucket(name, optional, item.get("ingredient_id"))
                bucket.add_recipe(recipe_id)
                if quantity is not None:
                    bucket.amounts.append((quantity * factor, unit))
                    continue
                text = ingredient_amount(None, unit, item.get("quantity_text"))
                if text and scaled and unit != TO_TASTE and item.get("quantity_text"):
                    text = f"{text} × {format_number(tidy(factor))} ({recipe['name']})"
                if text and text not in bucket.texts:
                    bucket.texts.append(text)

    items = [bucket.to_item() for bucket in buckets.values()]
    items.sort(key=lambda item: (_fold(item["name"]), item.get("unit", ""), "quantity" not in item))
    return items, warnings
