from __future__ import annotations

import pytest

from recipe_library.services.ai_import.duplicates import find_duplicates
from recipe_library.services.ai_import.mapping import to_canonical_draft
from recipe_library.services.ai_import.normalisation import (
    normalise_minutes,
    normalise_quantity,
    normalise_temperature,
    normalise_yield,
)
from recipe_library.services.ai_import.provider import ProviderError
from recipe_library.services.ai_import.validation import draft_issues, validate_intermediate
from tests.ai_helpers import ingredient, reply, step, transcription


@pytest.mark.parametrize(
    ("quantity", "unit", "expected"),
    [
        ("1", "kg", (1000, "g", "1 kg")),
        ("1", "litre", (1000, "ml", "1 litre")),
        ("1", "tbsp", (15, "ml", "1 tbsp")),
        ("1", "tsp", (5, "ml", "1 tsp")),
        ("1 1/2", "tablespoons", (22.5, "ml", "1 1/2 tablespoons")),
        ("½", "l", (500, "ml", "½ l")),
    ],
)
def test_metric_conversions_use_the_fixed_factors_and_keep_the_original(quantity, unit, expected) -> None:
    result = normalise_quantity(quantity, unit)
    assert (result.quantity, result.unit, result.quantity_text) == expected
    assert result.status == "normalised"


@pytest.mark.parametrize(
    ("quantity", "unit", "expected"),
    [
        ("200", "grams", (200, "g", None)),
        ("150", "ml", (150, "ml", None)),
        ("2", None, (2, "each", None)),
        ("3", "cloves", (3, "clove", None)),
        ("1", "tin", (1, "can", "1 tin")),
        ("1", "jar", (1, "jar", None)),
        ("a", "pinch", (1, "pinch", None)),
    ],
)
def test_amounts_already_in_canonical_units_are_not_changed(quantity, unit, expected) -> None:
    result = normalise_quantity(quantity, unit)
    assert (result.quantity, result.unit, result.quantity_text) == expected
    assert result.status == "extracted"


@pytest.mark.parametrize(
    ("quantity", "unit", "text", "kept_unit"),
    [
        ("2", "cups", "2 cups", None),
        ("8", "oz", "8 oz", None),
        ("1", "stick", "1 stick", None),
        ("2–3", "tbsp", "2–3", "tbsp"),
        ("2 to 3", "cups", "2 to 3 cups", None),
        ("a handful", None, "a handful", None),
        ("as required", None, "as required", None),
        ("1", "blorp", "1 blorp", None),
    ],
)
def test_ambiguous_amounts_and_ranges_stay_as_written(quantity, unit, text, kept_unit) -> None:
    result = normalise_quantity(quantity, unit)
    assert result.quantity is None, "no number may be invented for an ambiguous amount"
    assert (result.quantity_text, result.unit) == (text, kept_unit)
    assert "kept as written" in result.note


def test_to_taste_and_ingredients_without_any_amount() -> None:
    assert normalise_quantity(None, "to taste").unit == "to_taste"
    nothing = normalise_quantity(None, None)
    assert (nothing.quantity, nothing.unit, nothing.quantity_text, nothing.note) == (None, None, None, "")


@pytest.mark.parametrize(
    ("quantity", "unit"), [("200", "g"), ("1", "kg"), ("250", "ml"), ("2", "tbsp"), ("1", "cup")]
)
def test_mass_is_never_turned_into_volume_or_volume_into_mass(quantity: str, unit: str) -> None:
    result = normalise_quantity(quantity, unit)
    mass_in = unit in {"g", "kg"}
    if result.unit is not None:
        assert (result.unit == "g") == mass_in, f"{quantity} {unit} became {result.quantity} {result.unit}"


@pytest.mark.parametrize(
    ("text", "celsius", "status"),
    [
        ("180°C", 180, "extracted"),
        ("180C/160C fan/gas 4", 180, "extracted"),
        ("350°F", 177, "normalised"),
        ("425 degrees Fahrenheit", 218, "normalised"),
        ("200°", None, "uncertain"),
        ("Gas mark 4", None, "uncertain"),
        ("a hot oven", None, "uncertain"),
        (None, None, "missing"),
    ],
)
def test_temperatures_convert_only_when_the_scale_is_stated(text, celsius, status) -> None:
    result = normalise_temperature(text)
    assert (result.celsius, result.status) == (celsius, status)


def test_times_and_yields_are_never_assumed() -> None:
    assert normalise_minutes("1 hr 20 mins")[:2] == (80, "extracted")
    assert normalise_minutes("10-15 minutes")[:2] == (None, "uncertain")
    assert normalise_minutes(None)[:2] == (None, "missing")
    assert normalise_yield("Serves 4")[:2] == ({"quantity": 4, "unit": "servings"}, "extracted")
    assert normalise_yield("4-6")[:2] == (None, "uncertain")
    assert normalise_yield(None)[:2] == (None, "missing"), "a serving quantity must not be made up"


# ---------------------------------------------------------------------- mapping to the canonical schema


def test_a_complete_transcription_becomes_a_valid_canonical_recipe(registry, tmp_path) -> None:
    draft = to_canonical_draft(
        transcription(), {"type": "website", "url": "https://example.org/cake", "name": "Example"}
    )
    assert draft_issues(registry, draft.recipe, tmp_path) == []

    butter, milk, flour = draft.recipe["ingredients"][0]["items"]
    assert butter == {"name": "butter", "quantity": 225, "unit": "g", "preparation": "softened"}
    assert milk == {"name": "milk", "quantity": 30, "unit": "ml", "quantity_text": "2 tbsp"}
    assert flour == {"name": "flour", "quantity_text": "1 cup"}
    assert draft.recipe["instructions"][0]["steps"][1] == {
        "text": "Bake until golden.",
        "timer_seconds": 2700,
        "temperature_c": 177,
    }
    assert draft.recipe["timing"] == {"prep_minutes": 20, "cook_minutes": 45}
    assert draft.recipe["source"] == {
        "type": "website",
        "imported_from": "ai-import",
        "url": "https://example.org/cake",
        "name": "Example",
    }

    notes = draft.ingredient_notes[0]
    assert [note.flags for note in notes] == [[], ["converted"], ["as-written"]]
    assert [note.original for note in notes] == ["225g butter, softened", "2 tbsp milk", "1 cup flour"]
    assert draft.step_notes[0][1].flags == ["converted"]


def test_missing_and_illegible_information_is_reported_not_invented(registry, tmp_path) -> None:
    raw = transcription(
        title=None,
        yield_text=None,
        prep_time_text=None,
        cook_time_text="until done",
        ingredient_groups=[
            {
                "heading": None,
                "ingredients": [
                    ingredient(
                        "2?? g sugar",
                        "2??",
                        "g",
                        "sugar",
                        legibility="uncertain",
                        uncertainty_note="digits smudged",
                    ),
                    ingredient("salt", None, None, "salt"),
                    ingredient(
                        "1 egg (optional), or 1 tbsp flax",
                        "1",
                        None,
                        "egg",
                        optional=True,
                        substitutions=["1 tbsp flax"],
                    ),
                ],
            }
        ],
        instruction_sections=[
            {
                "heading": None,
                "steps": [step("Mix.", legibility="illegible", uncertainty_note="cut off at the page edge")],
            }
        ],
        uncertainties=[{"field": "page 2", "note": "the bottom of the page is missing"}],
    )
    draft = to_canonical_draft(raw, {"type": "other"})
    sugar, salt, egg = draft.recipe["ingredients"][0]["items"]

    assert draft.recipe["name"] == "" and "quantity" not in draft.recipe["yield"]
    assert draft.recipe["timing"] == {}
    assert sugar == {"name": "sugar", "unit": "g", "quantity_text": "2??"}, "an unreadable number stays text"
    assert salt == {"name": "salt"}
    assert egg == {
        "name": "egg",
        "quantity": 1,
        "unit": "each",
        "optional": True,
        "substitutions": ["1 tbsp flax"],
    }
    assert (
        "uncertain" in draft.ingredient_notes[0][0].flags
        and "digits smudged" in draft.ingredient_notes[0][0].note
    )
    assert "uncertain" in draft.step_notes[0][0].flags
    assert "nutrition" not in draft.recipe, "missing nutrition is absent, never zero"

    statuses = {line["label"]: line["status"] for line in draft.report}
    assert statuses["Recipe title"] == "missing"
    assert statuses["Serving quantity"] == "missing"
    assert statuses["Cooking time"] == "uncertain"
    assert statuses["Nutrition"] == "missing"
    assert statuses["page 2"] == "uncertain"
    assert draft.provenance["yield"]["status"] == "missing"
    # The draft is deliberately incomplete; the reviewer has to supply what the source did not.
    problems = " ".join(draft_issues(registry, draft.recipe, tmp_path))
    assert "/name" in problems and "/yield" in problems


def test_information_with_no_canonical_home_is_kept_as_notes() -> None:
    raw = transcription(
        notes=["Keeps for 3 days."],
        other_information=[{"label": "Equipment", "text": "2lb loaf tin"}],
        oven_temperature_text="Gas mark 4",
        dietary_statements=["Vegetarian", "Low fat"],
        allergens=["milk", "eggs"],
        nutrition_basis_text="per serving",
        nutrition_facts=[
            {"label": "Energy", "value_text": "320 kcal"},
            {"label": "Fat", "value_text": "16g"},
            {"label": "of which saturates", "value_text": "9 g"},
            {"label": "Sodium", "value_text": "120mg"},
            {"label": "Energy", "value_text": "1340 kJ"},
        ],
    )
    draft = to_canonical_draft(raw, {"type": "other"})
    notes = [note["text"] for note in draft.recipe["notes"]]

    assert draft.recipe["nutrition"] == {
        "basis": "per_serving",
        "source": "As stated in the imported source",
        "energy_kcal": 320,
        "fat_g": 16,
        "saturates_g": 9,
    }
    assert draft.recipe["dietary"] == {"vegetarian": True, "allergens": ["milk", "eggs"]}
    assert "Keeps for 3 days." in notes and "Equipment: 2lb loaf tin" in notes
    assert any("Gas mark 4" in note for note in notes), "an unconverted temperature is kept in words"
    assert any("Low fat" in note for note in notes)
    assert any("Sodium: 120mg" in note and "1340 kJ" in note for note in notes), (
        "sodium is not salt; kJ is not converted"
    )


def test_nutrition_without_a_stated_basis_is_not_stored_as_nutrition() -> None:
    raw = transcription(nutrition_facts=[{"label": "Calories", "value_text": "250 kcal"}])
    draft = to_canonical_draft(raw, {"type": "other"})
    assert "nutrition" not in draft.recipe
    assert any("250 kcal" in note["text"] for note in draft.recipe["notes"])


# ---------------------------------------------------------------------- untrusted AI output


@pytest.mark.parametrize(
    "bad",
    [
        "just text",
        {"recipes": "none"},
        {"recipes": [], "no_recipe_reason": None, "run": "rm -rf /"},
        reply({**transcription(), "extra_field": "surprise"}),
        reply({k: v for k, v in transcription().items() if k != "ingredient_groups"}),
        reply(transcription(ingredient_groups=[{"heading": None, "ingredients": [{"original_text": "x"}]}])),
        reply(
            transcription(
                instruction_sections=[{"heading": None, "steps": [step("ok", legibility="perfect")]}]
            )
        ),
    ],
)
def test_malformed_or_unexpected_ai_output_is_refused(bad) -> None:
    with pytest.raises(ProviderError) as raised:
        validate_intermediate(bad)
    assert raised.value.category == "malformed_response"


def test_well_formed_ai_output_is_accepted() -> None:
    assert validate_intermediate(reply(transcription()))["recipes"][0]["title"] == "Lemon drizzle cake"


def test_invalid_quantities_and_units_from_the_ai_cannot_reach_the_schema(registry, tmp_path) -> None:
    raw = transcription(
        ingredient_groups=[
            {
                "heading": None,
                "ingredients": [
                    ingredient("-5 g salt", "-5", "g", "salt"),
                    ingredient("two-ish pounds beef", "two-ish", "pounds", "beef"),
                    ingredient("3 furlongs spaghetti", "3", "furlongs", "spaghetti"),
                ],
            }
        ]
    )
    draft = to_canonical_draft(raw, {"type": "other"})
    assert draft_issues(registry, draft.recipe, tmp_path) == []
    assert all("quantity" not in item for item in draft.recipe["ingredients"][0]["items"])
    assert [item["quantity_text"] for item in draft.recipe["ingredients"][0]["items"]] == [
        "-5",
        "two-ish pounds",
        "3 furlongs",
    ]


# ---------------------------------------------------------------------- duplicates


def test_duplicate_detection_weighs_name_ingredients_quantities_and_method(make_recipe) -> None:
    existing = {**make_recipe(), "id": "11111111-1111-4111-8111-111111111111"}
    unrelated = {**make_recipe(name="Chocolate mousse"), "id": "22222222-2222-4222-8222-222222222222"}
    unrelated["ingredients"] = [{"name": "", "items": [{"name": "chocolate", "quantity": 200, "unit": "g"}]}]
    unrelated["instructions"] = [{"name": "", "steps": [{"text": "Melt, fold and chill overnight."}]}]

    same = find_duplicates(make_recipe(name="Tomato Soup!"), [existing, unrelated])
    assert [match["id"] for match in same] == [existing["id"]]
    assert same[0]["score"] > 0.9
    assert {"same name", "same quantities", "similar method"} <= set(same[0]["reasons"])

    renamed = make_recipe(name="Grandma's red soup")
    assert [match["id"] for match in find_duplicates(renamed, [existing, unrelated])] == [existing["id"]], (
        "the same ingredients and method under another name is still a likely duplicate"
    )

    different = make_recipe()
    different["ingredients"] = [{"name": "", "items": [{"name": "lentils", "quantity": 300, "unit": "g"}]}]
    different["instructions"] = [{"name": "", "steps": [{"text": "Simmer the lentils gently."}]}]
    different["name"] = "Lentil stew"
    assert find_duplicates(different, [existing, unrelated]) == []
