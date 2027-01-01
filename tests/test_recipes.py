from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recipe_library.config import Settings
from recipe_library.errors import RevisionConflict
from recipe_library.repositories.files import is_temp_file
from recipe_library.services.health import library_health
from recipe_library.services.library import LibraryService
from tests.conftest import ALEX, ALEX_ID, SAM


def create(client: TestClient, make_recipe, **overrides) -> dict:
    response = client.post("/api/recipes", json=make_recipe(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


def test_created_recipe_is_a_valid_attributed_file_listed_in_the_manifest(
    client: TestClient, settings: Settings, make_recipe
) -> None:
    created = create(client, make_recipe)

    assert created["metadata"]["revision"] == 1
    assert created["metadata"]["created_by"] == ALEX_ID
    assert created["metadata"]["contributors"] == [ALEX_ID]
    manifest = json.loads((settings.library_dir / "library.json").read_text())
    [entry] = manifest["recipes"]
    assert entry["id"] == created["id"]
    assert entry["path"].startswith("recipes/mains/tomato-soup-")
    assert json.loads((settings.library_dir / entry["path"]).read_text()) == created
    assert manifest["members"] == [{"id": ALEX_ID, "display_name": "Alex", "active": True}]
    assert not [p for p in settings.library_dir.rglob("*") if is_temp_file(p)]
    assert client.get(f"/api/recipes/{created['id']}").json() == created


def test_client_supplied_audit_fields_are_ignored_on_create(client: TestClient, make_recipe) -> None:
    forged = {
        "created_at": "2001-01-01T00:00:00Z",
        "updated_at": "2001-01-01T00:00:00Z",
        "revision": 99,
        "created_by": "mallory",
    }
    created = create(client, make_recipe, metadata=forged)
    assert created["metadata"]["revision"] == 1
    assert created["metadata"]["created_by"] == ALEX_ID
    assert not created["metadata"]["created_at"].startswith("2001")


def test_invalid_recipe_is_rejected_with_located_issues_and_nothing_is_written(
    client: TestClient, settings: Settings, make_recipe
) -> None:
    recipe = make_recipe(name="", ingredients=[])
    recipe["yield"]["quantity"] = 0
    response = client.post("/api/recipes", json=recipe)

    assert response.status_code == 422
    assert {issue["path"] for issue in response.json()["issues"]} == {
        "/name",
        "/ingredients",
        "/yield/quantity",
    }
    assert list((settings.library_dir / "recipes").rglob("*.json")) == []


def test_update_advances_the_revision_and_snapshots_the_previous_one(
    client: TestClient, settings: Settings, make_recipe
) -> None:
    created = create(client, make_recipe)
    edited = {**created, "name": "Roast tomato soup"}
    updated = client.put(f"/api/recipes/{created['id']}", json=edited).json()

    assert updated["metadata"]["revision"] == 2
    assert updated["metadata"]["created_at"] == created["metadata"]["created_at"]
    snapshot = settings.library_dir / "history" / "recipes" / created["id"] / "1.json"
    assert json.loads(snapshot.read_text()) == created


def test_stale_update_returns_409_keeps_a_conflict_copy_and_changes_nothing(
    client: TestClient, settings: Settings, make_recipe
) -> None:
    created = create(client, make_recipe)
    current = client.put(f"/api/recipes/{created['id']}", json={**created, "name": "Version B"}).json()

    stale = client.put(f"/api/recipes/{created['id']}", json={**created, "name": "Version C"})

    assert stale.status_code == 409
    body = stale.json()
    assert (body["expected_revision"], body["current_revision"]) == (1, 2)
    assert body["current"]["name"] == "Version B"
    conflict_copy = settings.library_dir / body["conflict_copy"]
    assert conflict_copy.parent == settings.library_dir / "history" / "recipes" / created["id"] / "conflicts"
    assert json.loads(conflict_copy.read_text())["name"] == "Version C"
    assert client.get(f"/api/recipes/{created['id']}").json() == current


def test_update_without_the_edited_revision_is_refused(client: TestClient, make_recipe) -> None:
    created = create(client, make_recipe)
    body = {key: value for key, value in created.items() if key != "metadata"}
    response = client.put(f"/api/recipes/{created['id']}", json=body)
    assert response.status_code == 422
    assert response.json()["issues"][0]["path"] == "/metadata/revision"


def test_each_editor_is_recorded_and_an_unidentified_edit_is_credited_to_nobody(
    library: LibraryService, make_recipe
) -> None:
    recipe = library.create_recipe(make_recipe(), ALEX)
    by_sam = library.update_recipe(recipe["id"], {**recipe, "name": "B"}, 1, SAM)
    assert by_sam["metadata"]["updated_by"] == SAM.user_id
    assert by_sam["metadata"]["contributors"] == [ALEX.user_id, SAM.user_id]
    assert library.member_label(SAM.user_id) == "Sam"

    unknown = library.update_recipe(recipe["id"], {**by_sam, "name": "C"}, 2, None)
    assert "updated_by" not in unknown["metadata"], (
        "the previous editor must not be credited with this change"
    )
    assert unknown["metadata"]["created_by"] == ALEX.user_id
    assert unknown["metadata"]["contributors"] == [ALEX.user_id, SAM.user_id]


def test_anonymous_create_has_no_author(anonymous: TestClient, make_recipe) -> None:
    metadata = create(anonymous, make_recipe)["metadata"]
    assert "created_by" not in metadata and "contributors" not in metadata


def test_archive_hides_from_listings_and_restore_brings_back(client: TestClient, make_recipe) -> None:
    created = create(client, make_recipe)
    archived = client.post(f"/api/recipes/{created['id']}/archive").json()
    assert (archived["status"], archived["metadata"]["revision"]) == ("archived", 2)
    assert client.get("/api/recipes").json()["count"] == 0
    assert client.get("/api/recipes", params={"status": "archived"}).json()["count"] == 1

    restored = client.post(f"/api/recipes/{created['id']}/restore").json()
    assert restored["status"] == "active"
    assert client.get("/api/recipes").json()["count"] == 1


def test_search_filter_and_sort(client: TestClient, make_recipe) -> None:
    create(client, make_recipe)  # Tomato soup: Soups, quick, main, vegetarian, prep 10, total 35
    create(
        client,
        make_recipe,
        name="Apple crumble",
        description="Autumn pudding",
        classification={"categories": ["Baking"], "tags": ["Sunday"], "course": "dessert"},
        timing={"prep_minutes": 20, "total_minutes": 60},
        dietary={"vegetarian": True, "nut_free": True},
        ingredients=[{"name": "", "items": [{"name": "apples", "quantity": 6, "unit": "each"}]}],
    )
    create(
        client,
        make_recipe,
        name="Beef stew",
        description="",
        classification={"course": "main"},
        timing={"prep_minutes": 5},
        dietary={},
        ingredients=[{"name": "", "items": [{"name": "beef", "quantity": 1, "unit": "kg"}]}],
    )

    def names(**params) -> list[str]:
        return [r["name"] for r in client.get("/api/recipes", params=params).json()["recipes"]]

    assert names() == ["Apple crumble", "Beef stew", "Tomato soup"]
    assert names(q="BASIL") == ["Tomato soup"], "search covers ingredient names, case-insensitively"
    assert names(q="autumn") == ["Apple crumble"], "search covers the description"
    assert names(q="soup tomato") == ["Tomato soup"]
    assert names(category="baking") == ["Apple crumble"]
    assert names(tag="quick") == ["Tomato soup"]
    assert names(course="main") == ["Beef stew", "Tomato soup"]
    assert names(dietary=["vegetarian", "nut_free"]) == ["Apple crumble"]
    assert names(sort="prep") == ["Beef stew", "Tomato soup", "Apple crumble"]
    assert names(sort="total") == ["Beef stew", "Tomato soup", "Apple crumble"]
    assert names(sort="updated")[0] == "Beef stew"
    assert client.get("/api/recipes", params={"sort": "colour"}).status_code == 400


def test_scale_preview_endpoint(client: TestClient, make_recipe) -> None:
    created = create(client, make_recipe)
    preview = client.post(f"/api/recipes/{created['id']}/scale-preview", json={"servings": 2}).json()
    assert preview["factor"] == 0.5
    assert preview["ingredients"][0]["items"][0]["amount"] == "400 g"
    assert client.post(f"/api/recipes/{created['id']}/scale-preview", json={"servings": 0}).status_code == 422
    assert (
        client.post("/api/recipes/00000000-0000-4000-8000-000000000000/scale-preview", json={}).status_code
        == 404
    )


def test_files_changed_outside_the_app_are_picked_up(library: LibraryService, make_recipe) -> None:
    recipe = library.create_recipe(make_recipe(), ALEX)
    path = library.paths.root / library.manifest["recipes"][0]["path"]

    edited = json.loads(path.read_text())
    edited["name"] = "Edited in a text editor"
    path.write_text(json.dumps(edited))
    assert [r["name"] for r in library.list_recipes()] == ["Edited in a text editor"]

    path.unlink()
    assert library.list_recipes() == []
    assert library.manifest["recipes"] == []
    assert not library.recipe_exists(recipe["id"])


def test_search_index_is_disposable(settings: Settings, registry, make_recipe) -> None:
    first = LibraryService(settings, registry)
    first.open()
    first.create_recipe(make_recipe(), ALEX)
    first.close()

    index_file = settings.cache_dir / "search-index.sqlite"
    index_file.write_bytes(b"this is not a database")
    second = LibraryService(settings, registry)
    second.open()
    try:
        assert [r["name"] for r in second.list_recipes()] == ["Tomato soup"]
    finally:
        second.close()


def test_health_reports_duplicates_invalid_files_and_missing_media(
    library: LibraryService, make_recipe
) -> None:
    recipe = library.create_recipe(make_recipe(media={"primary_image": "media/gone.jpg"}), ALEX)
    original = library.paths.root / library.manifest["recipes"][0]["path"]
    (library.paths.recipes / "other" / "zz-copy.json").write_text(original.read_text())
    (library.paths.recipes / "other" / "broken.json").write_text("{not json")

    health = library_health(library)

    assert health["status"] == "attention"
    assert health["counts"]["recipes"] == 1
    [duplicate] = health["duplicate_uuids"]
    assert duplicate["id"] == recipe["id"] and len(duplicate["paths"]) == 2
    assert [f["path"] for f in health["invalid_files"]] == ["recipes/other/broken.json"]
    assert [m["path"] for m in health["missing_media"]] == ["media/gone.jpg"]


def test_photo_upload_is_sniffed_stored_and_served(
    client: TestClient, settings: Settings, make_recipe
) -> None:
    created = create(client, make_recipe)
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    rejected = client.post(
        f"/api/recipes/{created['id']}/image", files={"file": ("x.png", b"<svg onload=alert(1)>")}
    )
    assert rejected.status_code == 400

    updated = client.post(f"/api/recipes/{created['id']}/image", files={"file": ("photo.png", png)}).json()
    path = updated["media"]["primary_image"]
    assert path.startswith(f"media/{created['id']}/") and path.endswith(".png")
    assert (settings.library_dir / path).read_bytes() == png
    served = client.get(f"/{path}")
    assert served.content == png and served.headers["content-type"] == "image/png"
    assert client.get("/media/../library.json").status_code == 404
    assert client.get("/media/%2e%2e/library.json").status_code == 404


def test_recipe_referencing_media_outside_the_library_is_rejected(client: TestClient, make_recipe) -> None:
    response = client.post("/api/recipes", json=make_recipe(media={"primary_image": "../../options.json"}))
    assert response.status_code == 422
    assert response.json()["issues"][0]["path"] == "/media/primary_image"


def test_conflict_error_carries_what_the_ui_needs(library: LibraryService, make_recipe) -> None:
    recipe = library.create_recipe(make_recipe(), ALEX)
    library.update_recipe(recipe["id"], {**recipe, "name": "B"}, 1, SAM)
    with pytest.raises(RevisionConflict) as raised:
        library.update_recipe(recipe["id"], {**recipe, "name": "C"}, 1, ALEX)
    assert raised.value.current["metadata"]["updated_by"] == SAM.user_id
    assert Path(library.paths.root / raised.value.conflict_copy).is_file()
