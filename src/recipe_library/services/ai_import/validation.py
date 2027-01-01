"""Checks on untrusted AI output and on the canonical draft built from it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from recipe_library.services.ai_import import provider
from recipe_library.services.ai_import.prompts import EXTRACTION_SCHEMA
from recipe_library.services.ai_import.provider import ProviderError
from recipe_library.services.validation import SchemaRegistry, recipe_issues

Record = dict[str, Any]

_INTERMEDIATE = Draft202012Validator(EXTRACTION_SCHEMA)
_PLACEHOLDER_ID = "00000000-0000-4000-8000-000000000000"
_PLACEHOLDER_TIME = "2000-01-01T00:00:00Z"


def validate_intermediate(data: object) -> Record:
    """The AI's reply is untrusted input: refuse anything that is not exactly the agreed shape."""
    errors = sorted(_INTERMEDIATE.iter_errors(data), key=lambda e: list(map(str, e.absolute_path)))
    if errors or not isinstance(data, dict):
        where = "/" + "/".join(str(part) for part in errors[0].absolute_path) if errors else "/"
        raise ProviderError(
            provider.MALFORMED_RESPONSE,
            f"The AI service returned data in an unexpected shape (at {where}), so nothing was imported.",
        )
    return data


def draft_issues(registry: SchemaRegistry, recipe: Record, library_root: Path) -> list[str]:
    """What still stops a draft from being a valid canonical recipe, for the reviewer to fix."""
    candidate = {
        **recipe,
        "id": _PLACEHOLDER_ID,
        "metadata": {"created_at": _PLACEHOLDER_TIME, "updated_at": _PLACEHOLDER_TIME, "revision": 1},
    }
    return [str(issue) for issue in recipe_issues(registry, candidate, library_root)]
