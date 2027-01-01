from __future__ import annotations

import pytest

from recipe_library.services.import_export.text import (
    format_iso_duration,
    parse_duration_minutes,
    parse_ingredient_line,
    parse_yield,
)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("200 g flour, sifted", {"name": "flour", "quantity": 200, "unit": "g", "preparation": "sifted"}),
        ("200g flour", {"name": "flour", "quantity": 200, "unit": "g"}),
        ("1,5 kg potatoes", {"name": "potatoes", "quantity": 1.5, "unit": "kg"}),
        ("1 1/2 tablespoons olive oil", {"name": "olive oil", "quantity": 1.5, "unit": "tbsp"}),
        ("½ tsp salt", {"name": "salt", "quantity": 0.5, "unit": "tsp"}),
        ("2 large eggs", {"name": "large eggs", "quantity": 2, "unit": "each"}),
        ("1 tin chopped tomatoes", {"name": "chopped tomatoes", "quantity": 1, "unit": "can"}),
        ("a pinch of salt", {"name": "salt", "quantity": 1, "unit": "pinch"}),
        ("salt, to taste", {"name": "salt", "unit": "to_taste"}),
        ("3 cloves garlic (optional)", {"name": "garlic", "quantity": 3, "unit": "clove", "optional": True}),
        ("Salt and pepper", {"name": "Salt and pepper"}),
    ],
)
def test_unambiguous_ingredient_lines_become_structured(line: str, expected: dict) -> None:
    parsed = parse_ingredient_line(line)
    assert parsed.item == expected
    assert parsed.review is None


@pytest.mark.parametrize(
    ("line", "name", "quantity_text", "unit"),
    [
        ("2 cups milk", "milk", "2 cups", None),
        ("12 oz. pasta", "pasta", "12 oz", None),
        ("2-3 tbsp sugar", "sugar", "2-3", "tbsp"),
        ("2 to 3 cups stock", "stock", "2 to 3 cups", None),
        ("a handful of basil", "basil", "a handful", None),
    ],
)
def test_ambiguous_amounts_are_kept_as_text_and_flagged(
    line: str, name: str, quantity_text: str, unit: str | None
) -> None:
    parsed = parse_ingredient_line(line)
    assert parsed.item["name"] == name
    assert parsed.item["quantity_text"] == quantity_text
    assert parsed.item.get("unit") == unit
    assert "quantity" not in parsed.item, "cups, ounces and ranges must never be turned into numbers"
    assert parsed.review


@pytest.mark.parametrize(
    ("value", "minutes"),
    [
        ("PT1H30M", 90),
        ("PT45M", 45),
        ("P1DT2H", 1560),
        ("1 hour 30 minutes", 90),
        ("45 min", 45),
        ("90", 90),
        (20, 20),
        ("soon", None),
        ("", None),
    ],
)
def test_durations(value: object, minutes: int | None) -> None:
    assert parse_duration_minutes(value) == minutes


def test_iso_duration_formatting() -> None:
    assert [format_iso_duration(m) for m in (45, 90, 120)] == ["PT45M", "PT1H30M", "PT2H"]


@pytest.mark.parametrize(
    ("value", "expected", "flagged"),
    [
        ("4", {"quantity": 4, "unit": "servings"}, False),
        ("Serves 6", {"quantity": 6, "unit": "servings"}, False),
        ("1 loaf", {"quantity": 1, "unit": "loaves"}, False),
        ("Makes 12 cookies", {"quantity": 12, "unit": "other", "unit_label": "cookies"}, False),
        (["8", "8 portions"], {"quantity": 8, "unit": "servings"}, False),
        ("a lot", {"quantity": 1, "unit": "other", "unit_label": "a lot"}, True),
        (None, {"quantity": 1, "unit": "servings"}, True),
    ],
)
def test_yields(value: object, expected: dict, flagged: bool) -> None:
    recipe_yield, note = parse_yield(value)
    assert recipe_yield == expected
    assert bool(note) is flagged
