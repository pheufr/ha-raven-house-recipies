from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recipe_library.config import Settings
from recipe_library.main import create_app
from recipe_library.services.import_export.base import ImportFile
from recipe_library.services.import_export.mealie import MealieAdapter
from recipe_library.services.import_export.schema_org import SchemaOrgAdapter
from tests.conftest import ALEX_HEADERS, ALEX_ID, FIXTURES

PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 40


def preview(client: TestClient, name: str, content: bytes, adapter: str | None = None) -> dict:
    data = {"adapter": adapter} if adapter else {}
    response = client.post("/api/import/preview", files={"file": (name, content)}, data=data)
    assert response.status_code == 200, response.text
    return response.json()


def commit(client: TestClient, report: dict, decisions: dict[int, str] | None = None) -> dict:
    body = {"import_id": report["import_id"], "decisions": decisions or {}}
    response = client.post("/api/import/commit", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def other_library(tmp_path: Path) -> TestClient:
    settings = Settings(data_dir=tmp_path / "second-household")
    return TestClient(create_app(settings), client=("172.30.32.2", 40000), headers=ALEX_HEADERS)


@pytest.fixture
def recipe_with_photo(client: TestClient, make_recipe) -> dict:
    created = client.post(
        "/api/recipes", json=make_recipe(extensions={"household": {"favourite_of": "Sam"}})
    ).json()
    client.put(f"/api/recipes/{created['id']}", json={**created, "name": "Tomato soup (revised)"})
    return client.post(f"/api/recipes/{created['id']}/image", files={"file": ("p.png", PNG)}).json()


# ---------------------------------------------------------------------- canonical formats


def test_canonical_json_round_trip_is_lossless(
    client: TestClient, tmp_path: Path, recipe_with_photo: dict
) -> None:
    exported = client.get(f"/api/export/recipe/{recipe_with_photo['id']}")
    assert exported.headers["content-disposition"] == 'attachment; filename="tomato-soup-revised.json"'
    assert exported.json() == recipe_with_photo

    with other_library(tmp_path) as second:
        report = preview(second, "soup.json", exported.content)
        assert report["adapter"]["id"] == "canonical"
        assert (report["record_count"], report["summary"]["importable"]) == (1, 1)
        assert report["missing_media"], "the photo is not in a bare JSON export and must be reported"
        result = commit(second, report)
        assert [entry["id"] for entry in result["imported"]] == [recipe_with_photo["id"]]
        assert second.get(f"/api/recipes/{recipe_with_photo['id']}").json() == recipe_with_photo


def test_recipe_zip_and_library_zip_carry_photos(
    client: TestClient, tmp_path: Path, recipe_with_photo: dict
) -> None:
    photo_path = recipe_with_photo["media"]["primary_image"]
    recipe_zip = client.get(f"/api/export/recipe/{recipe_with_photo['id']}", params={"format": "zip"}).content
    with zipfile.ZipFile(io.BytesIO(recipe_zip)) as archive:
        assert set(archive.namelist()) == {"recipe.json", photo_path}

    client.post("/api/plans", json={"name": "Week", "entries": []})
    library_zip = client.get("/api/export/library.zip").content

    for name, content in (("recipe.zip", recipe_zip), ("library.zip", library_zip)):
        with other_library(tmp_path / name) as second:
            report = preview(second, name, content)
            assert report["missing_media"] == []
            if name == "library.zip":
                assert any("Restore" in warning for warning in report["warnings"]), (
                    "plans need a restore, not an import"
                )
            commit(second, report)
            assert second.get(f"/api/recipes/{recipe_with_photo['id']}").json() == recipe_with_photo
            assert second.get(f"/{photo_path}").content == PNG


def test_preview_writes_nothing_and_commit_preserves_the_original(
    client: TestClient, settings: Settings, make_recipe
) -> None:
    source = {**make_recipe(), "schema_version": "1.0.0", "id": "11111111-1111-4111-8111-111111111111"}
    source["metadata"] = {
        "created_at": "2025-05-01T10:00:00Z",
        "updated_at": "2025-05-02T10:00:00Z",
        "revision": 7,
    }
    content = json.dumps(source).encode()

    report = preview(client, "My Soup.JSON", content)
    assert client.get("/api/recipes").json()["count"] == 0
    assert list((settings.library_dir / "imports" / "originals").iterdir()) == []

    result = commit(client, report)
    original = settings.library_dir / result["original"]
    assert original.parent == settings.library_dir / "imports" / "originals"
    assert original.read_bytes() == content
    assert client.get(f"/api/recipes/{source['id']}").json()["metadata"]["revision"] == 7
    assert client.post("/api/import/commit", json={"import_id": report["import_id"]}).status_code == 404


def test_possible_duplicates_are_skipped_unless_the_user_decides_otherwise(
    client: TestClient, make_recipe
) -> None:
    existing = client.post("/api/recipes", json=make_recipe()).json()
    same_id = json.dumps({**existing, "name": "Tomato soup, improved"}).encode()

    report = preview(client, "again.json", same_id)
    [record] = report["records"]
    assert record["duplicates"] == [{"id": existing["id"], "name": "Tomato soup", "reason": "same id"}]
    assert (record["default_action"], record["actions"]) == ("skip", ["skip", "import", "replace"])
    assert commit(client, report)["skipped"] == [{"index": 0, "name": "Tomato soup, improved"}]
    assert client.get(f"/api/recipes/{existing['id']}").json() == existing

    replaced = commit(client, preview(client, "again.json", same_id), {0: "replace"})
    assert [entry["id"] for entry in replaced["replaced"]] == [existing["id"]]
    current = client.get(f"/api/recipes/{existing['id']}").json()
    assert (current["name"], current["metadata"]["revision"]) == ("Tomato soup, improved", 2)

    as_copy = commit(client, preview(client, "again.json", same_id), {0: "import"})
    assert as_copy["imported"][0]["id"] != existing["id"], (
        "importing beside a duplicate must not reuse its id"
    )
    assert client.get("/api/recipes").json()["count"] == 2


def test_same_name_counts_as_a_possible_duplicate(client: TestClient, make_recipe) -> None:
    client.post("/api/recipes", json=make_recipe())
    other = {
        **make_recipe(name="  tomato SOUP "),
        "schema_version": "1.0.0",
        "id": "22222222-2222-4222-8222-222222222222",
    }
    other["metadata"] = {
        "created_at": "2025-05-01T10:00:00Z",
        "updated_at": "2025-05-01T10:00:00Z",
        "revision": 1,
    }
    [record] = preview(client, "other.json", json.dumps(other).encode())["records"]
    assert record["duplicates"][0]["reason"] == "same name"
    assert record["default_action"] == "skip"


def test_invalid_records_are_reported_and_cannot_be_imported(client: TestClient, make_recipe) -> None:
    good = {**make_recipe(), "schema_version": "1.0.0", "id": "33333333-3333-4333-8333-333333333333"}
    good["metadata"] = {
        "created_at": "2025-05-01T10:00:00Z",
        "updated_at": "2025-05-01T10:00:00Z",
        "revision": 1,
    }
    bad = {**good, "id": "44444444-4444-4444-8444-444444444444", "name": "Broken", "status": "published"}

    report = preview(client, "two.json", json.dumps([good, bad]).encode())
    assert report["summary"] == {"importable": 1, "duplicates": 0, "invalid": 1, "needs_review": 0}
    assert any("Broken" in error and "/status" in error for error in report["validation_errors"])
    assert report["records"][1]["actions"] == []

    forced = client.post(
        "/api/import/commit", json={"import_id": report["import_id"], "decisions": {"1": "import"}}
    )
    assert forced.status_code == 400
    result = commit(client, report)
    assert len(result["imported"]) == 1 and len(result["skipped"]) == 1


# ---------------------------------------------------------------------- Schema.org


def test_schema_org_import_maps_what_is_safe_and_flags_the_rest(client: TestClient) -> None:
    report = preview(client, "lemon.jsonld", (FIXTURES / "schema_org_recipe.jsonld").read_bytes())
    assert report["adapter"]["id"] == "schema-org"
    [record] = report["records"]
    recipe = record["recipe"]
    assert record["valid"], record["errors"]

    assert recipe["name"] == "Lemon drizzle loaf"
    assert recipe["yield"] == {"quantity": 1, "unit": "loaves"}
    assert recipe["timing"] == {"prep_minutes": 20, "cook_minutes": 45, "total_minutes": 65}
    assert recipe["classification"] == {
        "categories": ["Dessert"],
        "course": "dessert",
        "tags": ["cake", "lemon", "teatime"],
        "cuisine": "British",
    }
    items = {item["name"]: item for item in recipe["ingredients"][0]["items"]}
    assert items["unsalted butter"] == {
        "name": "unsalted butter",
        "quantity": 225,
        "unit": "g",
        "preparation": "softened",
    }
    assert items["eggs"] == {"name": "eggs", "quantity": 4, "unit": "each"}
    assert items["self-raising flour"] == {"name": "self-raising flour", "quantity_text": "1 1/2 cups"}
    assert items["lemon juice"] == {"name": "lemon juice", "quantity_text": "2-3", "unit": "tbsp"}
    assert items["icing sugar"] == {"name": "icing sugar", "unit": "to_taste"}
    assert [(s["name"], len(s["steps"])) for s in recipe["instructions"]] == [("Cake", 2), ("Drizzle", 1)]
    assert recipe["nutrition"] == {
        "basis": "per_serving",
        "energy_kcal": 320,
        "fat_g": 16,
        "sugars_g": 24.5,
        "source": "Schema.org import",
    }
    assert "salt_g" not in recipe["nutrition"], "sodium is not salt and a missing value is not zero"
    assert recipe["dietary"] == {"vegetarian": True}
    assert recipe["source"]["url"] == "https://example.org/recipes/lemon-drizzle-loaf"
    assert recipe["source"]["author"] == "Robin Baker"

    assert {"aggregateRating", "datePublished", "image", "nutrition.sodiumContent"} <= set(
        report["unmapped_fields"]
    )
    assert recipe["extensions"]["schema_org"]["aggregateRating"]["ratingValue"] == 4.8
    assert sum("kept as text" in flag for flag in report["review_flags"]) == 2
    assert report["missing_media"] and "not downloaded" in report["missing_media"][0]

    result = commit(client, report)
    stored = client.get(f"/api/recipes/{result['imported'][0]['id']}").json()
    assert stored["metadata"]["created_by"] == ALEX_ID, (
        "an imported third-party recipe is attributed to the importer"
    )
    assert stored["extensions"]["import"]["original"] == result["original"]

    again = preview(client, "lemon.jsonld", (FIXTURES / "schema_org_recipe.jsonld").read_bytes())
    assert again["records"][0]["duplicates"][0]["reason"] == "same id", (
        "re-importing the same page is recognised"
    )


def test_schema_org_is_found_inside_a_saved_web_page(tmp_path: Path) -> None:
    recipe = json.loads((FIXTURES / "schema_org_recipe.jsonld").read_text())
    page = tmp_path / "page.html"
    page.write_text(
        f'<html><head><script type="application/ld+json">{json.dumps(recipe)}</script></head></html>'
    )
    adapter = SchemaOrgAdapter()
    file = ImportFile("page.html", page)
    assert adapter.detect(file)
    assert [converted.label for converted in adapter.read(file)[0]] == ["Lemon drizzle loaf"]


def test_schema_org_export_is_a_projection_that_reimports_as_the_same_recipe(
    client: TestClient, make_recipe
) -> None:
    created = client.post("/api/recipes", json=make_recipe(source={"url": "https://example.org/soup"})).json()
    exported = client.get(f"/api/export/recipe/{created['id']}", params={"format": "schema-org"})
    document = exported.json()

    assert exported.headers["content-type"].startswith("application/ld+json")
    assert (document["@type"], document["recipeYield"]) == ("Recipe", "4 servings")
    assert (document["prepTime"], document["cookTime"]) == ("PT10M", "PT25M")
    assert document["recipeIngredient"] == [
        "800 g tomatoes, chopped",
        "2 tbsp olive oil",
        "a handful basil",
        "salt, to taste",
    ]
    assert document["suitableForDiet"] == ["https://schema.org/VegetarianDiet"]
    assert "metadata" not in document and "revision" not in json.dumps(document)

    [record] = preview(client, "soup.jsonld", exported.content)["records"]
    assert record["id"] == created["id"]
    assert record["recipe"]["ingredients"][0]["items"][0] == {
        "name": "tomatoes",
        "quantity": 800,
        "unit": "g",
        "preparation": "chopped",
    }


def test_unknown_export_format_is_refused(client: TestClient, make_recipe) -> None:
    created = client.post("/api/recipes", json=make_recipe()).json()
    assert client.get(f"/api/export/recipe/{created['id']}", params={"format": "paprika"}).status_code == 400


# ---------------------------------------------------------------------- Mealie


def test_mealie_api_json_import(client: TestClient) -> None:
    report = preview(client, "chickpea-curry.json", (FIXTURES / "mealie_recipe_api.json").read_bytes())
    assert report["adapter"]["id"] == "mealie"
    assert any("not been verified against a real export" in warning for warning in report["warnings"])
    [record] = report["records"]
    recipe = record["recipe"]
    assert record["valid"], record["errors"]

    assert recipe["id"] == "3f2b0c1e-5a7d-4e8f-9b1a-2c3d4e5f6a7b", (
        "Mealie's own id is kept so re-imports are recognised"
    )
    assert recipe["yield"] == {"quantity": 4, "unit": "servings"}
    assert recipe["timing"] == {"prep_minutes": 10, "cook_minutes": 30, "total_minutes": 40}
    assert recipe["classification"] == {"categories": ["Dinner"], "tags": ["vegan"]}
    assert [group["name"] for group in recipe["ingredients"]] == ["", "Sauce"]
    chickpeas, curry_powder = recipe["ingredients"][0]["items"]
    assert chickpeas == {
        "name": "chickpeas",
        "quantity": 2,
        "unit": "can",
        "notes": "drained",
        "ingredient_id": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
    }
    assert (curry_powder["quantity"], curry_powder["unit"]) == (1, "tbsp")
    assert curry_powder["substitutions"] == ["garam masala"]
    coconut_milk, salt = recipe["ingredients"][1]["items"]
    assert "quantity" not in coconut_milk and coconut_milk["quantity_text"] == "1.5 cup"
    assert salt == {"name": "salt", "unit": "to_taste"}

    first, second = recipe["instructions"]
    assert first["steps"][0]["ingredient_refs"] == [curry_powder["ingredient_id"], chickpeas["ingredient_id"]]
    assert (second["name"], second["steps"][0]["timer_seconds"]) == ("Simmer", 1200)
    assert recipe["nutrition"] == {
        "basis": "per_serving",
        "energy_kcal": 410,
        "protein_g": 14,
        "carbohydrate_g": 38,
        "fat_g": 22,
        "fibre_g": 11,
        "source": "Mealie import",
    }
    assert recipe["notes"] == [{"text": "Freezing: Freezes well for a month.", "type": "other"}]
    assert recipe["source"] == {
        "type": "app_import",
        "imported_from": "mealie",
        "external_id": recipe["id"],
        "url": "https://example.org/chickpea-curry",
    }

    kept = recipe["extensions"]["mealie"]
    assert kept["extras"] == {"batchCook": "yes"}, "user data inside extras keeps its own key names"
    assert kept["nutrition"] == {"sodium_content": "540"}
    assert kept["instruction_summaries"] == ["", "Reduce"]
    assert {"rating", "settings", "slug", "nutrition.sodium_content"} <= set(report["unmapped_fields"])
    assert any("cup" in flag and "kept as text" in flag for flag in report["review_flags"])
    assert report["missing_media"], "the Mealie image is not part of an API JSON file"


def test_mealie_bulk_export_zip_uses_snake_case_and_carries_the_image(tmp_path: Path) -> None:
    camel = json.loads((FIXTURES / "mealie_recipe_api.json").read_text())
    adapter = MealieAdapter()
    expected = adapter.to_canonical(camel).recipe

    def snake(value):
        from recipe_library.services.import_export.mealie import normalise_keys

        return normalise_keys(value)

    archive_path = tmp_path / "export.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("recipes/chickpea-curry/chickpea-curry.json", json.dumps(snake(camel)))
        archive.writestr("recipes/chickpea-curry/images/original.png", PNG)
        archive.writestr("recipes/chickpea-curry/images/tiny-original.png", b"thumbnail")
        archive.writestr("unrelated.json", json.dumps({"hello": "world"}))

    file = ImportFile("export.zip", archive_path)
    assert adapter.detect(file)
    [converted] = adapter.read(file)[0]
    assert converted.recipe is not None and expected is not None
    [(media_path, content)] = converted.media.items()
    assert content == PNG and converted.recipe["media"]["primary_image"] == media_path
    assert {k: v for k, v in converted.recipe.items() if k != "media"} == expected


# ---------------------------------------------------------------------- unsupported formats


def test_formats_report_honestly_what_they_support(client: TestClient) -> None:
    formats = {f["id"]: f for f in client.get("/api/import/formats").json()["formats"]}
    assert (
        formats["canonical"]["import"],
        formats["canonical"]["export"],
        formats["canonical"]["lossless"],
    ) == (True, True, True)
    assert (
        formats["schema-org"]["import"],
        formats["schema-org"]["export"],
        formats["schema-org"]["lossless"],
    ) == (True, True, False)
    assert (formats["mealie"]["import"], formats["mealie"]["export"]) == (True, False)
    assert formats["mealie"]["format_version"] == "3.33.0"
    for unsupported in ("paprika", "recipe-keeper"):
        assert (formats[unsupported]["import"], formats[unsupported]["export"]) == (False, False)


def test_paprika_and_unknown_files_are_refused_not_guessed(client: TestClient, settings: Settings) -> None:
    paprika = client.post(
        "/api/import/preview", files={"file": ("My Recipes.paprikarecipes", b"PK\x03\x04junk")}
    )
    assert paprika.status_code == 415
    assert "Paprika" in paprika.json()["detail"]

    unknown = client.post("/api/import/preview", files={"file": ("notes.txt", b"just some text")})
    assert unknown.status_code == 415
    empty = client.post("/api/import/preview", files={"file": ("empty.json", b"[]")})
    assert empty.status_code == 415
    assert not any((settings.cache_dir / "imports").iterdir()), "refused uploads are not left behind"
