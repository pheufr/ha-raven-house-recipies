from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from recipe_library.services.validation import SCHEMA_FILES, SchemaRegistry, recipe_issues, used_formats


@pytest.mark.parametrize("kind", sorted(SCHEMA_FILES))
def test_committed_schema_is_a_valid_draft_2020_12_schema(registry: SchemaRegistry, kind: str) -> None:
    schema = registry.schemas[kind]
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_every_format_the_schemas_use_is_actually_checked(registry: SchemaRegistry) -> None:
    # jsonschema silently ignores formats it has no checker for, which would make them decorative.
    used = set().union(*(used_formats(schema) for schema in registry.schemas.values()))
    assert used and used <= set(registry.format_checker.checkers)


@pytest.mark.parametrize(
    ("pointer", "value"),
    [
        ("id", "not-a-uuid"),
        ("id", "0f8fad5bd9cb469fa16570867728950e"),
        ("created_at", "2026-13-01T00:00:00Z"),
        ("created_at", "yesterday"),
        ("url", "no scheme here"),
    ],
)
def test_malformed_formats_are_rejected(
    registry: SchemaRegistry, make_recipe, pointer: str, value: str
) -> None:
    recipe = make_recipe(
        schema_version="1.0.0",
        id="0f8fad5b-d9cb-469f-a165-70867728950e",
        metadata={"created_at": "2026-01-01T10:00:00Z", "updated_at": "2026-01-01T10:00:00Z", "revision": 1},
        source={"url": "https://example.org/soup"},
    )
    assert registry.issues("recipe", recipe) == []
    if pointer == "id":
        recipe["id"] = value
    elif pointer == "created_at":
        recipe["metadata"]["created_at"] = value
    else:
        recipe["source"]["url"] = value
    assert registry.issues("recipe", recipe)


def test_unknown_unit_is_explained_in_plain_words(registry: SchemaRegistry, make_recipe) -> None:
    recipe = make_recipe()
    recipe["ingredients"][0]["items"][0]["unit"] = "cup"
    messages = [issue.message for issue in registry.issues("recipe", recipe)]
    assert any("'cup' is not a supported unit" in message and "tbsp" in message for message in messages)


def test_media_paths_must_stay_inside_the_library(registry: SchemaRegistry, make_recipe, tmp_path) -> None:
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"x")
    root = tmp_path / "library"
    (root / "media").mkdir(parents=True)
    (root / "media" / "link.jpg").symlink_to(outside)

    def media_issues(path: str) -> list[str]:
        recipe = make_recipe(media={"primary_image": path})
        return [
            issue.path for issue in recipe_issues(registry, recipe, root) if issue.path.startswith("/media")
        ]

    assert media_issues("media/soup.jpg") == []
    assert media_issues("../outside.jpg") == ["/media/primary_image"]
    assert media_issues("/etc/passwd") == ["/media/primary_image"]
    assert media_issues("media/link.jpg") == ["/media/primary_image"]
