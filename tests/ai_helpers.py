"""Stand-ins for the AI provider and sample data for the AI import tests. No real API is ever called."""

from __future__ import annotations

import copy
from typing import Any

from recipe_library.services.ai_import.provider import (
    ExtractionProvider,
    ProviderError,
    ProviderResult,
    SourcePart,
    Usage,
)

Record = dict[str, Any]
API_KEY = "sk-test-Abc123Def456Ghi789Jkl012Mno345"


def ingredient(
    original: str, quantity: str | None, unit: str | None, name: str | None, **extra: Any
) -> Record:
    return {
        "original_text": original,
        "quantity_text": quantity,
        "unit_text": unit,
        "name": name,
        "preparation": None,
        "optional": False,
        "substitutions": [],
        "note": None,
        "legibility": "clear",
        "uncertainty_note": None,
        **extra,
    }


def step(text: str, **extra: Any) -> Record:
    return {
        "text": text,
        "duration_text": None,
        "temperature_text": None,
        "legibility": "clear",
        "uncertainty_note": None,
        **extra,
    }


def transcription(**overrides: Any) -> Record:
    """One recipe exactly as the AI is asked to return it (Stage 1)."""
    recipe: Record = {
        "title": "Lemon drizzle cake",
        "description": "A sharp, sticky loaf.",
        "source_reference": None,
        "yield_text": "Serves 8",
        "prep_time_text": "20 mins",
        "cook_time_text": "45 minutes",
        "rest_time_text": None,
        "total_time_text": None,
        "oven_temperature_text": None,
        "ingredient_groups": [
            {
                "heading": "Cake",
                "ingredients": [
                    ingredient("225g butter, softened", "225", "g", "butter", preparation="softened"),
                    ingredient("2 tbsp milk", "2", "tbsp", "milk"),
                    ingredient("1 cup flour", "1", "cup", "flour"),
                ],
            }
        ],
        "instruction_sections": [
            {
                "heading": None,
                "steps": [
                    step("Beat the butter and sugar."),
                    step("Bake until golden.", duration_text="45 minutes", temperature_text="350°F"),
                ],
            }
        ],
        "notes": [],
        "cuisine": None,
        "course": "dessert",
        "categories": ["Baking"],
        "keywords": [],
        "dietary_statements": [],
        "allergens": [],
        "nutrition_basis_text": None,
        "nutrition_facts": [],
        "author": None,
        "other_information": [],
        "uncertainties": [],
    }
    recipe.update(copy.deepcopy(overrides))
    return recipe


def reply(*recipes: Record, reason: str | None = None) -> Record:
    return {"recipes": list(recipes), "no_recipe_reason": reason}


class FakeProvider(ExtractionProvider):
    """Returns a canned transcription and remembers exactly what it was sent."""

    name = "fake"

    def __init__(self, response: Any = None, error: ProviderError | None = None) -> None:
        self.response = reply(transcription()) if response is None else response
        self.error = error
        self.calls: list[list[SourcePart]] = []
        self.tests = 0

    def extract_json(
        self, parts: list[SourcePart], *, instructions: str, schema_name: str, schema: Record
    ) -> ProviderResult:
        self.calls.append(parts)
        self.instructions = instructions
        if self.error:
            raise self.error
        return ProviderResult(
            self.response,
            Usage(input_tokens=1200, output_tokens=300, total_tokens=1500, requests=1),
            "fake-model",
        )

    def test_connection(self) -> None:
        self.tests += 1
        if self.error:
            raise self.error
