from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recipe_library.config import Settings
from recipe_library.repositories.files import read_zip_member
from recipe_library.services import backup
from recipe_library.services.library import LibraryService
from recipe_library.services.validation import SCHEMA_FILES
from tests.conftest import ALEX

PNG = b"\x89PNG\r\n\x1a\n" + b"\x02" * 40


@pytest.fixture
def populated(client: TestClient, make_recipe) -> dict:
    recipe = client.post("/api/recipes", json=make_recipe()).json()
    recipe = client.post(f"/api/recipes/{recipe['id']}/image", files={"file": ("p.png", PNG)}).json()
    plan_entries = [{"date": "2026-01-05", "meal": "dinner", "recipe_id": recipe["id"]}]
    plan = client.post("/api/plans", json={"name": "Week", "entries": plan_entries}).json()
    shopping = client.post("/api/shopping-lists/from-plan", json={"plan_id": plan["id"]}).json()[
        "shopping_list"
    ]
    return {"recipe": recipe, "plan": plan, "shopping_list": shopping}


def library_zip(client: TestClient) -> bytes:
    response = client.get("/api/export/library.zip")
    assert response.status_code == 200
    return response.content


def test_library_zip_holds_canonical_files_media_schemas_manifest_and_timestamp(
    client: TestClient, settings: Settings, populated: dict
) -> None:
    (settings.library_dir / "recipes" / "other" / ".half-written.json.tmp").write_text("{")
    (settings.cache_dir / "scratch").write_text("cache")

    with zipfile.ZipFile(io.BytesIO(library_zip(client))) as archive:
        names = set(archive.namelist())
        info = json.loads(archive.read("backup.json"))
        manifest = json.loads(archive.read("library/library.json"))
        recipe_path = manifest["recipes"][0]["path"]
        assert json.loads(archive.read(f"library/{recipe_path}")) == populated["recipe"]

    assert {f"schemas/{name}" for name in SCHEMA_FILES.values()} <= names
    assert f"library/{populated['recipe']['media']['primary_image']}" in names
    assert f"library/plans/meal-plans/{populated['plan']['id']}.json" in names
    assert f"library/plans/shopping-lists/{populated['shopping_list']['id']}.json" in names
    assert f"library/history/recipes/{populated['recipe']['id']}/1.json" in names
    assert not [name for name in names if name.endswith(".tmp") or "cache" in name or "sqlite" in name]
    assert info["format"] == "recipe-library-backup" and info["exported_at"].endswith("Z")
    assert info["counts"]["recipes"] == 1
    assert list((settings.cache_dir / "exports").iterdir()) == [], (
        "the temporary archive is removed after download"
    )


def test_restore_replaces_the_library_after_preview_and_keeps_a_safety_backup(
    client: TestClient, settings: Settings, populated: dict, make_recipe
) -> None:
    archive = library_zip(client)
    later = client.post("/api/recipes", json=make_recipe(name="Added after the backup")).json()
    client.delete(f"/api/plans/{populated['plan']['id']}")

    preview = client.post("/api/restore/preview", files={"file": ("library.zip", archive)}).json()
    assert preview["report"]["ok"] is True
    assert preview["report"]["counts"] == {
        "recipes": 1,
        "meal_plans": 1,
        "shopping_lists": 1,
        "media_files": 1,
    }
    assert client.get(f"/api/recipes/{later['id']}").status_code == 200, "a preview changes nothing"

    unconfirmed = client.post("/api/restore/commit", json={"token": preview["token"]})
    assert unconfirmed.status_code == 400

    result = client.post("/api/restore/commit", json={"token": preview["token"], "confirm": True})
    assert result.status_code == 200, result.text

    assert client.get(f"/api/recipes/{populated['recipe']['id']}").json() == populated["recipe"]
    assert client.get(f"/api/recipes/{later['id']}").status_code == 404
    assert client.get(f"/api/plans/{populated['plan']['id']}").json() == populated["plan"]
    assert [r["name"] for r in client.get("/api/recipes").json()["recipes"]] == ["Tomato soup"]
    assert client.get(f"/{populated['recipe']['media']['primary_image']}").content == PNG

    safety = settings.backups_dir / result.json()["safety_backup"]
    with zipfile.ZipFile(safety) as saved:
        assert any("added-after-the-backup" in name for name in saved.namelist())
    leftovers = [p.name for p in settings.data_dir.iterdir() if p.name.startswith("library.")]
    assert leftovers == [], "staging and the replaced library are cleaned up"


def make_archive(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_restore_refuses_a_bad_archive_and_leaves_the_library_alone(
    client: TestClient, settings: Settings, populated: dict
) -> None:
    with zipfile.ZipFile(io.BytesIO(library_zip(client))) as good:
        members = {name: good.read(name) for name in good.namelist()}
    recipe_name = next(name for name in members if name.startswith("library/recipes/"))
    broken = json.loads(members[recipe_name])
    broken["status"] = "published"
    duplicate = json.loads(members[recipe_name])

    cases = {
        "not a zip": b"plain text",
        "not a library": make_archive({"hello.txt": b"hi"}),
        "invalid recipe": make_archive({**members, recipe_name: json.dumps(broken).encode()}),
        "duplicate id": make_archive(
            {**members, "library/recipes/other/copy.json": json.dumps(duplicate).encode()}
        ),
        "path escape": make_archive({**members, "library/../../escaped.json": b"{}"}),
    }
    before = client.get("/api/settings/health").json()["counts"]
    for label, content in cases.items():
        preview = client.post("/api/restore/preview", files={"file": ("bad.zip", content)}).json()
        assert preview["report"]["ok"] is False, label
        commit = client.post("/api/restore/commit", json={"token": preview["token"], "confirm": True})
        assert commit.status_code == 422, label

    assert client.get("/api/settings/health").json()["counts"] == before
    assert client.get(f"/api/recipes/{populated['recipe']['id']}").json() == populated["recipe"]
    assert not (settings.data_dir.parent / "escaped.json").exists()
    assert [p.name for p in settings.data_dir.iterdir() if p.name.startswith("library.")] == []


def test_failed_swap_puts_the_previous_library_back(
    library: LibraryService, make_recipe, monkeypatch
) -> None:
    recipe = library.create_recipe(make_recipe(), ALEX)
    archive = library.settings.backups_dir / "source.zip"
    backup.write_archive(library, archive)
    library.create_recipe(make_recipe(name="Newer"), ALEX)

    real_open = LibraryService.open
    calls = {"count": 0}

    def failing_open(self: LibraryService) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("disk trouble while opening the restored library")
        real_open(self)

    monkeypatch.setattr(LibraryService, "open", failing_open)
    with pytest.raises(OSError, match="disk trouble"):
        backup.restore_archive(archive, library)

    assert sorted(r["name"] for r in library.list_recipes()) == ["Newer", "Tomato soup"]
    data_dir = library.settings.data_dir
    assert [p.name for p in data_dir.iterdir() if p.name.startswith("library.")] == []
    assert library.get_recipe(recipe["id"])["name"] == "Tomato soup"


def test_device_backups_can_be_created_listed_downloaded_restored_and_deleted(
    client: TestClient, populated: dict
) -> None:
    created = client.post("/api/backups").json()
    assert [b["name"] for b in client.get("/api/backups").json()["backups"]] == [created["name"]]
    downloaded = client.get(f"/api/backups/{created['name']}")
    assert zipfile.is_zipfile(io.BytesIO(downloaded.content))

    preview = client.post("/api/restore/preview", data={"backup": created["name"]}).json()
    assert (preview["backup"], preview["token"], preview["report"]["ok"]) == (created["name"], None, True)

    assert client.get("/api/backups/..%2F..%2Flibrary%2Flibrary.json").status_code == 404
    assert client.delete(f"/api/backups/{created['name']}").status_code == 204
    assert client.get("/api/backups").json()["backups"] == []


def test_inspect_flags_missing_media_as_a_warning_not_an_error(registry, tmp_path: Path, make_recipe) -> None:
    recipe = {
        **make_recipe(media={"primary_image": "media/missing.jpg"}),
        "schema_version": "1.0.0",
        "id": "55555555-5555-4555-8555-555555555555",
        "metadata": {
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "revision": 1,
        },
    }
    manifest = {
        "schema_version": "1.0.0",
        "library_id": "66666666-6666-4666-8666-666666666666",
        "name": "Test",
        "measurement_system": "metric",
        "recipes": [],
    }
    path = tmp_path / "archive.zip"
    path.write_bytes(
        make_archive(
            {
                "library/library.json": json.dumps(manifest).encode(),
                "library/recipes/mains/soup.json": json.dumps(recipe).encode(),
            }
        )
    )
    report = backup.inspect_archive(path, registry, max_bytes=10_000_000)
    assert report.ok
    assert any("media/missing.jpg" in warning for warning in report.warnings)
    assert any("backup.json is missing" in warning for warning in report.warnings)


def test_oversized_archive_members_are_refused_before_being_unpacked(tmp_path: Path) -> None:
    path = tmp_path / "bomb.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("big.json", b"0" * 200_000)  # compresses to a few hundred bytes
        archive.writestr("small.json", b"{}")
    with zipfile.ZipFile(path) as archive:
        assert read_zip_member(archive, "small.json", limit=1000) == b"{}"
        with pytest.raises(ValueError, match="over the 1000 byte limit"):
            read_zip_member(archive, "big.json", limit=1000)
