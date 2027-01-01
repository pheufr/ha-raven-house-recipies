from __future__ import annotations

from typing import Any

from recipe_library.services.shopping import generate_items

Record = dict[str, Any]


def recipe(recipe_id: str, name: str, servings: float, items: list[Record]) -> Record:
    return {
        "id": recipe_id,
        "name": name,
        "yield": {"quantity": servings, "unit": "servings"},
        "ingredients": [{"name": "", "items": items}],
    }


def plan(*entries: tuple[str, str, float | None]) -> Record:
    built = []
    for date, recipe_id, servings in entries:
        entry: Record = {"date": date, "meal": "dinner", "recipe_id": recipe_id}
        if servings is not None:
            entry["servings"] = servings
        built.append(entry)
    return {"entries": built}


def by_name(items: list[Record]) -> dict[str, list[Record]]:
    grouped: dict[str, list[Record]] = {}
    for item in items:
        grouped.setdefault(item["name"], []).append(item)
    return grouped


def test_quantities_are_scaled_to_planned_servings_and_compatible_units_are_summed() -> None:
    recipes = {
        "a": recipe(
            "a",
            "Soup",
            4,
            [
                {"name": "Flour", "quantity": 200, "unit": "g"},
                {"name": "milk", "quantity": 500, "unit": "ml"},
            ],
        ),
        "b": recipe(
            "b",
            "Bread",
            2,
            [{"name": "flour", "quantity": 1, "unit": "kg"}, {"name": "milk", "quantity": 2, "unit": "tbsp"}],
        ),
    }
    items, warnings = generate_items(plan(("2026-01-05", "a", 8), ("2026-01-06", "b", None)), recipes)
    grouped = by_name(items)

    assert warnings == []
    # 200 g x 2 + 1 kg = 1.4 kg; 500 ml x 2 + 2 tbsp (30 ml) = 1.03 l
    assert grouped["Flour"] == [
        {"name": "Flour", "checked": False, "quantity": 1.4, "unit": "kg", "recipe_ids": ["a", "b"]}
    ]
    assert (grouped["milk"][0]["quantity"], grouped["milk"][0]["unit"]) == (1.03, "l")


def test_unlike_units_and_written_amounts_are_listed_separately_never_merged() -> None:
    recipes = {
        "a": recipe(
            "a",
            "One",
            1,
            [
                {"name": "butter", "quantity": 100, "unit": "g"},
                {"name": "garlic", "quantity": 2, "unit": "clove"},
            ],
        ),
        "b": recipe(
            "b",
            "Two",
            1,
            [
                {"name": "butter", "quantity": 2, "unit": "tbsp"},
                {"name": "garlic", "quantity": 1, "unit": "each"},
            ],
        ),
        "c": recipe(
            "c",
            "Three",
            1,
            [{"name": "butter", "quantity_text": "a knob"}, {"name": "butter", "unit": "to_taste"}],
        ),
    }
    items, _ = generate_items(
        plan(("2026-01-05", "a", None), ("2026-01-05", "b", None), ("2026-01-05", "c", 3)), recipes
    )
    grouped = by_name(items)

    butter = {(item.get("quantity"), item.get("unit"), item.get("notes")) for item in grouped["butter"]}
    assert butter == {(100, "g", None), (2, "tbsp", None), (None, None, "a knob × 3 (Three); to taste")}
    assert {(item["quantity"], item["unit"]) for item in grouped["garlic"]} == {(2, "clove"), (1, "each")}


def test_identity_comes_from_the_canonical_ingredient_id_when_present() -> None:
    tomato = "11111111-1111-4111-8111-111111111111"
    recipes = {
        "a": recipe(
            "a", "One", 1, [{"name": "tomatoes", "ingredient_id": tomato, "quantity": 2, "unit": "each"}]
        ),
        "b": recipe(
            "b", "Two", 1, [{"name": "ripe tomato", "ingredient_id": tomato, "quantity": 3, "unit": "each"}]
        ),
        "c": recipe("c", "Three", 1, [{"name": "tomatoes", "quantity": 1, "unit": "each"}]),
    }
    items, _ = generate_items(
        plan(("2026-01-05", "a", None), ("2026-01-05", "b", None), ("2026-01-05", "c", None)), recipes
    )

    with_id = [item for item in items if item.get("ingredient_id") == tomato]
    assert [(item["name"], item["quantity"]) for item in with_id] == [("tomatoes", 5)]
    assert [item["quantity"] for item in items if "ingredient_id" not in item] == [1]


def test_optional_ingredients_sizes_date_range_and_missing_recipes() -> None:
    recipes = {
        "a": recipe(
            "a",
            "Cake",
            1,
            [
                {"name": "eggs", "size": "large", "quantity": 2, "unit": "each"},
                {"name": "eggs", "quantity": 1, "unit": "each"},
                {"name": "nuts", "quantity": 50, "unit": "g", "optional": True},
                {"name": "nuts", "quantity": 20, "unit": "g"},
            ],
        )
    }
    the_plan = plan(("2026-01-05", "a", None), ("2026-01-20", "a", None), ("2026-01-06", "gone", None))
    items, warnings = generate_items(the_plan, recipes, start_date="2026-01-01", end_date="2026-01-07")
    summary = {(item["name"], item["quantity"], item.get("optional", False)) for item in items}

    assert summary == {
        ("eggs (large)", 2, False),
        ("eggs", 1, False),
        ("nuts", 50, True),
        ("nuts", 20, False),
    }
    assert warnings == ["2026-01-06 dinner: recipe gone is missing and was skipped"]
