"""Updating the app replaces its container, not its data. Starting up must never change what is stored."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from recipe_library.config import SUPERVISOR_INGRESS_PROXY, Settings
from recipe_library.main import create_app
from tests.ai_helpers import API_KEY
from tests.conftest import ALEX_HEADERS, ALEX_ID

PNG = b"\x89PNG\r\n\x1a\n" + b"\x05" * 40


def stored_files(settings: Settings) -> dict[str, str]:
    """Every file under /data except the disposable cache, with a digest of its content."""
    return {
        path.relative_to(settings.data_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(settings.data_dir.rglob("*"))
        if path.is_file() and not path.is_relative_to(settings.cache_dir)
    }


def test_restarting_the_app_changes_nothing_that_is_stored(tmp_path: Path, make_recipe) -> None:
    settings = Settings(data_dir=tmp_path / "data", admin_users=frozenset({ALEX_ID}))

    def session() -> TestClient:
        return TestClient(
            create_app(settings), client=(SUPERVISOR_INGRESS_PROXY, 40000), headers=ALEX_HEADERS
        )

    with session() as client:
        recipe = client.post("/api/recipes", json=make_recipe()).json()
        client.put(f"/api/recipes/{recipe['id']}", json={**recipe, "name": "Tomato soup, improved"})
        client.post(f"/api/recipes/{recipe['id']}/image", files={"file": ("p.png", PNG)})
        entries = [{"date": "2026-01-05", "meal": "dinner", "recipe_id": recipe["id"]}]
        plan = client.post("/api/plans", json={"name": "Week", "entries": entries}).json()
        client.post("/api/shopping-lists/from-plan", json={"plan_id": plan["id"]})
        client.post("/api/backups")
        token = client.get("/api/admin/ai").json()["csrf_token"]
        client.put("/api/admin/ai/key", json={"api_key": API_KEY}, headers={"X-CSRF-Token": token})
        client.put(
            "/api/admin/ai", json={"enabled": True, "model": "gpt-custom"}, headers={"X-CSRF-Token": token}
        )

    before = stored_files(settings)
    kinds = {name.split("/")[0] for name in before} | {"/".join(name.split("/")[:2]) for name in before}
    assert {
        "library/recipes",
        "library/plans",
        "library/media",
        "library/history",
        "backups",
        "secrets",
        "settings",
    } <= kinds

    # A new container with the same /data: what an update or a restart amounts to.
    (settings.cache_dir / "search-index.sqlite").unlink()
    with session() as client:
        assert stored_files(settings) == before, "start-up must not rewrite, move or delete stored files"
        assert client.get(f"/api/recipes/{recipe['id']}").json()["name"] == "Tomato soup, improved"
        assert [r["name"] for r in client.get("/api/recipes").json()["recipes"]] == ["Tomato soup, improved"]
        status = client.get("/api/admin/ai").json()
        assert (status["key_masked"], status["enabled"], status["model"]) == (
            "sk-••••••••••••o345",
            True,
            "gpt-custom",
        )
    assert stored_files(settings) == before
