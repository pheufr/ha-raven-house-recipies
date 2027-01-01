"""JSON Schema validation for canonical records, plus the checks a schema cannot express."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Iterator
from functools import cached_property
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

from recipe_library.errors import Issue, UnsafePathError, ValidationFailed
from recipe_library.repositories.files import check_relative_path, read_json, resolve_inside

Record = dict[str, Any]

SCHEMA_VERSION = "1.0.0"
SCHEMA_FILES = {
    "recipe": "recipe.schema.json",
    "meal_plan": "meal-plan.schema.json",
    "shopping_list": "shopping-list.schema.json",
    "library": "library.schema.json",
}

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$")
_URI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def is_uuid(value: object) -> bool:
    if not isinstance(value, str) or not _UUID.match(value):
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def is_date(value: object) -> bool:
    if not isinstance(value, str) or not _DATE.match(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def is_date_time(value: object) -> bool:
    if not isinstance(value, str) or not _DATE_TIME.match(value):
        return False
    try:
        dt.datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def is_uri(value: object) -> bool:
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return bool(_URI_SCHEME.match(parts.scheme)) and bool(parts.netloc or parts.path)


def build_format_checker() -> FormatChecker:
    """Check exactly the formats the schemas use, without optional third-party format packages."""
    checker = FormatChecker(formats=())
    for name, predicate in (
        ("uuid", is_uuid),
        ("date", is_date),
        ("date-time", is_date_time),
        ("uri", is_uri),
    ):
        checker.checks(name)(lambda value, _p=predicate: not isinstance(value, str) or _p(value))
    return checker


def used_formats(schema: Any) -> set[str]:
    """Every `format` keyword that appears anywhere in a schema."""
    found: set[str] = set()
    if isinstance(schema, dict):
        if isinstance(schema.get("format"), str):
            found.add(schema["format"])
        for value in schema.values():
            found |= used_formats(value)
    elif isinstance(schema, list):
        for value in schema:
            found |= used_formats(value)
    return found


def _message(error: ValidationError) -> str:
    is_unit = bool(error.absolute_path) and error.absolute_path[-1] == "unit"
    if error.validator == "anyOf" and is_unit and isinstance(error.schema, dict):
        allowed = ", ".join(error.schema["anyOf"][0]["enum"])
        return f"{error.instance!r} is not a supported unit (use one of: {allowed}, or leave it empty)"
    if error.validator == "format":
        return f"{error.instance!r} is not a valid {error.validator_value}"
    return error.message


class SchemaRegistry:
    """Loads the committed schemas once and validates records against them."""

    def __init__(self, schema_dir: Path) -> None:
        self.schema_dir = schema_dir
        self.format_checker = build_format_checker()
        self.schemas: dict[str, Record] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        for kind, filename in SCHEMA_FILES.items():
            schema = read_json(schema_dir / filename)
            Draft202012Validator.check_schema(schema)
            self.schemas[kind] = schema
            self._validators[kind] = Draft202012Validator(schema, format_checker=self.format_checker)

    def issues(self, kind: str, record: object) -> list[Issue]:
        errors = sorted(
            self._validators[kind].iter_errors(record), key=lambda e: list(map(str, e.absolute_path))
        )
        return [Issue("/" + "/".join(str(part) for part in e.absolute_path), _message(e)) for e in errors]

    def validate(self, kind: str, record: object) -> None:
        issues = self.issues(kind, record)
        if issues:
            raise ValidationFailed(issues)

    @cached_property
    def choices(self) -> dict[str, list[str]]:
        """Enumerations offered by the editor, read from the schemas so the two cannot drift."""
        recipe = self.schemas["recipe"]["properties"]
        ingredient = self.schemas["recipe"]["$defs"]["ingredient"]["properties"]
        entry = self.schemas["meal_plan"]["properties"]["entries"]["items"]["properties"]
        nutrition = recipe["nutrition"]["properties"]
        return {
            "statuses": recipe["status"]["enum"],
            "courses": recipe["classification"]["properties"]["course"]["enum"],
            "yield_units": recipe["yield"]["properties"]["unit"]["enum"],
            "units": ingredient["unit"]["anyOf"][0]["enum"],
            "note_types": recipe["notes"]["items"]["properties"]["type"]["enum"],
            "nutrition_bases": nutrition["basis"]["enum"],
            "nutrition_fields": [k for k, v in nutrition.items() if v.get("type") == "number"],
            "dietary_flags": [
                k for k, v in recipe["dietary"]["properties"].items() if v.get("type") == "boolean"
            ],
            "source_types": recipe["source"]["properties"]["type"]["enum"],
            "meals": entry["meal"]["enum"],
        }


def recipe_media_paths(recipe: Record) -> Iterator[tuple[str, str]]:
    """Yield (pointer, path) for every media reference a recipe carries."""
    media = recipe.get("media")
    if isinstance(media, dict):
        if isinstance(media.get("primary_image"), str):
            yield "/media/primary_image", media["primary_image"]
        images = media.get("images")
        for index, image in enumerate(images if isinstance(images, list) else []):
            if isinstance(image, dict) and isinstance(image.get("path"), str):
                yield f"/media/images/{index}/path", image["path"]
    sections = recipe.get("instructions")
    for s_index, section in enumerate(sections if isinstance(sections, list) else []):
        steps = section.get("steps") if isinstance(section, dict) else None
        for t_index, step in enumerate(steps if isinstance(steps, list) else []):
            if isinstance(step, dict) and isinstance(step.get("image"), str):
                yield f"/instructions/{s_index}/steps/{t_index}/image", step["image"]


def _blank_text_issues(recipe: Record) -> Iterator[Issue]:
    if isinstance(recipe.get("name"), str) and recipe["name"] and not recipe["name"].strip():
        yield Issue("/name", "name must not be blank")
    groups = recipe.get("ingredients")
    for g_index, group in enumerate(groups if isinstance(groups, list) else []):
        items = group.get("items") if isinstance(group, dict) else None
        for i_index, item in enumerate(items if isinstance(items, list) else []):
            name = item.get("name") if isinstance(item, dict) else None
            if isinstance(name, str) and name and not name.strip():
                yield Issue(
                    f"/ingredients/{g_index}/items/{i_index}/name", "ingredient name must not be blank"
                )
    sections = recipe.get("instructions")
    for s_index, section in enumerate(sections if isinstance(sections, list) else []):
        steps = section.get("steps") if isinstance(section, dict) else None
        for t_index, step in enumerate(steps if isinstance(steps, list) else []):
            text = step.get("text") if isinstance(step, dict) else None
            if isinstance(text, str) and text and not text.strip():
                yield Issue(f"/instructions/{s_index}/steps/{t_index}/text", "step text must not be blank")


def recipe_issues(registry: SchemaRegistry, recipe: object, library_root: Path | None) -> list[Issue]:
    """Schema issues plus blank-text and media-containment checks.

    With a `library_root`, media paths are resolved (following symlinks) and must stay inside it.
    Without one, as when inspecting an archive, they must at least be plain relative paths.
    """
    issues = registry.issues("recipe", recipe)
    if not isinstance(recipe, dict):
        return issues
    issues.extend(_blank_text_issues(recipe))
    for pointer, path in recipe_media_paths(recipe):
        try:
            if library_root is None:
                check_relative_path(path)
            else:
                resolve_inside(library_root, path)
        except UnsafePathError:
            issues.append(Issue(pointer, "media path must be relative and stay inside the library"))
    return issues
