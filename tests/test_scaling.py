from __future__ import annotations

import pytest

from recipe_library.errors import BadRequestError
from recipe_library.services.scaling import (
    convert,
    format_amount,
    ingredient_amount,
    parse_number,
    scale_factor,
    scale_recipe,
)


@pytest.mark.parametrize(
    ("quantity", "from_unit", "to_unit", "expected"),
    [
        (1.5, "kg", "g", 1500),
        (250, "ml", "l", 0.25),
        (2, "tbsp", "ml", 30),
        (3, "tsp", "ml", 15),
        (1, "tbsp", "tsp", 3),
    ],
)
def test_permitted_conversions(quantity: float, from_unit: str, to_unit: str, expected: float) -> None:
    assert convert(quantity, from_unit, to_unit) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("from_unit", "to_unit"), [("g", "ml"), ("l", "kg"), ("each", "g"), ("clove", "tsp")]
)
def test_mass_volume_and_count_are_never_converted_into_each_other(from_unit: str, to_unit: str) -> None:
    with pytest.raises(ValueError, match="cannot convert"):
        convert(1, from_unit, to_unit)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2", 2),
        ("1.5", 1.5),
        ("1,5", 1.5),
        ("1/2", 0.5),
        ("1 1/2", 1.5),
        ("1½", 1.5),
        ("¾", 0.75),
        ("two", None),
        ("1/0", None),
    ],
)
def test_parse_number_reads_quantities_as_people_type_them(text: str, expected: float | None) -> None:
    assert parse_number(text) == expected


@pytest.mark.parametrize(
    ("quantity", "unit", "expected"),
    [
        (1500, "g", "1500 g"),
        (0.25, "kg", "0.25 kg"),
        (1.5, "each", "1½"),
        (3, "clove", "3 cloves"),
        (1, "clove", "1 clove"),
        (0.5, "tsp", "½ tsp"),
        (133.333, "g", "133 g"),
    ],
)
def test_amount_formatting(quantity: float, unit: str, expected: str) -> None:
    assert format_amount(quantity, unit) == expected


def test_written_amounts_are_shown_exactly_as_written() -> None:
    assert ingredient_amount(None, None, "2 cups") == "2 cups"
    assert ingredient_amount(None, "tbsp", "2-3") == "2-3 tbsp"
    assert ingredient_amount(None, "to_taste", None) == "to taste"


def test_scaling_multiplies_numbers_and_leaves_written_amounts_alone(make_recipe) -> None:
    recipe = make_recipe()
    scaled = scale_recipe(recipe, scale_factor(recipe, servings=6))
    by_name = {item["name"]: item for item in scaled["ingredients"][0]["items"]}

    assert scaled["factor"] == 1.5
    assert scaled["yield"] == {"quantity": 6, "unit": "servings"}
    assert by_name["tomatoes"]["amount"] == "1.2 kg"  # 800 g x 1.5, shown in the natural unit
    assert by_name["olive oil"]["amount"] == "3 tbsp"
    assert by_name["basil"]["amount"] == "a handful"
    assert by_name["basil"]["needs_manual_scaling"] is True
    assert by_name["salt"]["needs_manual_scaling"] is False
    assert len(scaled["warnings"]) == 1 and "basil" in scaled["warnings"][0]
    assert recipe["ingredients"][0]["items"][0]["quantity"] == 800, "the stored recipe must not change"


def test_unscaled_recipe_keeps_the_authors_units(make_recipe) -> None:
    recipe = make_recipe()
    recipe["ingredients"][0]["items"][0].update(quantity=0.8, unit="kg")
    assert scale_recipe(recipe, 1.0)["ingredients"][0]["items"][0]["amount"] == "0.8 kg"


@pytest.mark.parametrize(
    "kwargs", [{"servings": 0}, {"factor": -1}, {"factor": 5000}, {"servings": 2, "factor": 2}]
)
def test_nonsensical_scaling_requests_are_refused(make_recipe, kwargs: dict[str, float]) -> None:
    with pytest.raises(BadRequestError):
        scale_factor(make_recipe(), **kwargs)
