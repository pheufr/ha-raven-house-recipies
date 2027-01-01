from __future__ import annotations

import json

from fastapi.testclient import TestClient

from recipe_library.config import Settings
from tests.conftest import ALEX_ID


def new_recipe(client: TestClient, make_recipe, **overrides) -> str:
    return client.post("/api/recipes", json=make_recipe(**overrides)).json()["id"]


def new_plan(client: TestClient, entries: list[dict]) -> dict:
    response = client.post("/api/plans", json={"name": "This week", "entries": entries})
    assert response.status_code == 201, response.text
    return response.json()


def test_plan_is_its_own_record_that_only_references_recipes(
    client: TestClient, settings: Settings, make_recipe
) -> None:
    recipe_id = new_recipe(client, make_recipe)
    plan = new_plan(
        client,
        [
            {"date": "2026-01-07", "meal": "dinner", "recipe_id": recipe_id, "servings": 6},
            {"date": "2026-01-05", "meal": "lunch", "title_override": "Leftovers"},
            {"date": "2026-01-05", "meal": "breakfast", "title_override": "Porridge"},
        ],
    )

    stored = json.loads((settings.library_dir / "plans" / "meal-plans" / f"{plan['id']}.json").read_text())
    assert stored == plan
    assert [(e["date"], e["meal"]) for e in plan["entries"]] == [
        ("2026-01-05", "breakfast"),
        ("2026-01-05", "lunch"),
        ("2026-01-07", "dinner"),
    ]
    assert set(plan["entries"][2]) == {"date", "meal", "recipe_id", "servings"}, (
        "no recipe content is copied in"
    )
    assert plan["metadata"]["created_by"] == ALEX_ID


def test_plan_validation_and_stale_update(client: TestClient) -> None:
    assert (
        client.post(
            "/api/plans", json={"name": "Bad", "entries": [{"date": "2026-02-30", "meal": "dinner"}]}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/plans", json={"name": "Bad", "entries": [{"date": "2026-01-05", "meal": "supper"}]}
        ).status_code
        == 422
    )

    plan = new_plan(client, [])
    first = client.put(f"/api/plans/{plan['id']}", json={**plan, "name": "Renamed"})
    assert first.status_code == 200

    stale = client.put(f"/api/plans/{plan['id']}", json={**plan, "name": "Lost update"})
    assert stale.status_code == 409
    assert stale.json()["current"]["name"] == "Renamed"
    assert client.get(f"/api/plans/{plan['id']}").json()["name"] == "Renamed"

    assert client.delete(f"/api/plans/{plan['id']}").status_code == 204
    assert client.get(f"/api/plans/{plan['id']}").status_code == 404


def test_shopping_list_from_plan_is_a_scaled_snapshot(client: TestClient, make_recipe) -> None:
    recipe_id = new_recipe(client, make_recipe)  # serves 4: 800 g tomatoes, 2 tbsp oil
    plan = new_plan(
        client,
        [
            {"date": "2026-01-05", "meal": "dinner", "recipe_id": recipe_id, "servings": 8},
            {"date": "2026-01-06", "meal": "lunch", "recipe_id": recipe_id},
            {"date": "2026-02-01", "meal": "dinner", "recipe_id": recipe_id},
        ],
    )
    body = {"plan_id": plan["id"], "start_date": "2026-01-05", "end_date": "2026-01-11"}
    response = client.post("/api/shopping-lists/from-plan", json=body)
    assert response.status_code == 201, response.text
    shopping_list = response.json()["shopping_list"]
    items = {item["name"]: item for item in shopping_list["items"]}

    assert shopping_list["source_meal_plan_id"] == plan["id"]
    assert (items["tomatoes"]["quantity"], items["tomatoes"]["unit"]) == (2.4, "kg")  # 800 g x (2 + 1)
    assert (items["olive oil"]["quantity"], items["olive oil"]["unit"]) == (6, "tbsp")
    assert "quantity" not in items["basil"] and "a handful" in items["basil"]["notes"]
    assert all(item["checked"] is False and item["recipe_ids"] == [recipe_id] for item in items.values())

    # Changing the recipe afterwards does not touch the list until someone regenerates it.
    recipe = client.get(f"/api/recipes/{recipe_id}").json()
    recipe["ingredients"][0]["items"][0]["quantity"] = 1000
    assert client.put(f"/api/recipes/{recipe_id}", json=recipe).status_code == 200
    unchanged = client.get(f"/api/shopping-lists/{shopping_list['id']}").json()
    assert unchanged["items"] == shopping_list["items"]
    assert "out of date" in client.get(f"/shopping/{shopping_list['id']}").text

    regenerated = client.post(f"/api/shopping-lists/{shopping_list['id']}/regenerate").json()["shopping_list"]
    tomatoes = next(item for item in regenerated["items"] if item["name"] == "tomatoes")
    assert (tomatoes["quantity"], tomatoes["unit"]) == (3, "kg")
    assert "out of date" not in client.get(f"/shopping/{shopping_list['id']}").text


def test_from_plan_rejects_bad_input(client: TestClient) -> None:
    plan = new_plan(client, [])
    missing = client.post(
        "/api/shopping-lists/from-plan", json={"plan_id": "00000000-0000-4000-8000-000000000000"}
    )
    assert missing.status_code == 404
    bad_date = client.post(
        "/api/shopping-lists/from-plan", json={"plan_id": plan["id"], "start_date": "next week"}
    )
    assert bad_date.status_code == 422
    backwards = {"plan_id": plan["id"], "start_date": "2026-02-01", "end_date": "2026-01-01"}
    assert client.post("/api/shopping-lists/from-plan", json=backwards).status_code == 422


def test_shopping_list_crud_and_stale_update(client: TestClient) -> None:
    created = client.post(
        "/api/shopping-lists", json={"name": "Corner shop", "items": [{"name": "milk", "checked": False}]}
    ).json()
    edited = {
        **created,
        "items": [{"name": "milk", "checked": True}, {"name": "bread", "checked": False, "quantity": 1}],
    }
    saved = client.put(f"/api/shopping-lists/{created['id']}", json=edited)
    assert saved.status_code == 200
    assert client.put(f"/api/shopping-lists/{created['id']}", json=created).status_code == 409
    invalid = {**saved.json(), "items": [{"name": "an item without its checked flag"}]}
    assert client.put(f"/api/shopping-lists/{created['id']}", json=invalid).status_code == 422
    assert client.get("/api/shopping-lists").json()["count"] == 1
    assert client.post(f"/api/shopping-lists/{created['id']}/regenerate").status_code == 400
    assert client.delete(f"/api/shopping-lists/{created['id']}").status_code == 204
    assert client.get("/api/shopping-lists").json()["count"] == 0
