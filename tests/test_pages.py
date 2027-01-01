from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from recipe_library.config import Settings

PNG = b"\x89PNG\r\n\x1a\n" + b"\x03" * 40
INGRESS = {"X-Ingress-Path": "/api/hassio_ingress/abc123"}

EDITOR_FORM = {
    "name": "Pancakes",
    "description": "Sunday breakfast",
    "status": "active",
    "course": "breakfast",
    "categories": "Breakfast, Baking, breakfast",
    "tags": "quick",
    "yield_quantity": "4",
    "yield_unit": "servings",
    "prep_minutes": "10",
    "group_count": "1",
    "g0_name": "",
    "g0_count": "3",
    "g0_i0_quantity": "1,5",
    "g0_i0_unit": "kg",
    "g0_i0_name": "flour",
    "g0_i1_quantity": "1/2",
    "g0_i1_unit": "l",
    "g0_i1_name": "milk",
    "g0_i1_optional": "on",
    "g0_i2_quantity_text": "a knob",
    "g0_i2_name": "butter",
    "section_count": "1",
    "s0_name": "",
    "s0_count": "2",
    "s0_t0_text": "Whisk everything.",
    "s0_t1_text": "Fry in batches.",
    "s0_t1_timer_minutes": "2.5",
    "s0_t1_temperature_c": "180",
    "s0_t1_equipment": "frying pan, spatula",
    "note_count": "1",
    "n0_text": "Rest the batter if you have time.",
    "n0_type": "tip",
    "nutrition_basis": "per_serving",
    "nutrition_energy_kcal": "250",
    "dietary_vegetarian": "on",
    "source_type": "person",
    "source_name": "Gran",
}


def create_via_form(client: TestClient, **overrides: str) -> str:
    response = client.post("/recipes", data={**EDITOR_FORM, **overrides}, follow_redirects=False)
    assert response.status_code == 303, response.text
    return urlsplit(response.headers["location"]).path.rsplit("/", 1)[-1]


@pytest.mark.parametrize(
    "path",
    ["/", "/recipes", "/recipes/new", "/import-recipe", "/planner", "/shopping", "/import", "/settings"],
)
def test_every_page_uses_only_relative_urls(client: TestClient, make_recipe, path: str) -> None:
    client.post("/api/recipes", json=make_recipe())
    page = client.get(path, headers=INGRESS)
    assert page.status_code == 200
    assert '<base href="/api/hassio_ingress/abc123/">' in page.text
    urls = re.findall(r'(?:href|src|action|hx-get|hx-post|formaction)="([^"]*)"', page.text)
    assert urls
    absolute = [
        url for url in urls if url.startswith(("/", "http:", "https:")) and "hassio_ingress" not in url
    ]
    assert absolute == [], "an absolute URL would escape the Ingress path"


def test_editor_creates_a_structured_recipe_from_what_was_typed(client: TestClient) -> None:
    recipe = client.get(f"/api/recipes/{create_via_form(client)}").json()

    assert recipe["classification"] == {
        "categories": ["Breakfast", "Baking"],
        "tags": ["quick"],
        "course": "breakfast",
    }
    assert recipe["ingredients"][0]["items"] == [
        {"name": "flour", "quantity": 1.5, "unit": "kg"},
        {"name": "milk", "quantity": 0.5, "unit": "l", "optional": True},
        {"name": "butter", "quantity_text": "a knob"},
    ]
    assert recipe["instructions"][0]["steps"][1] == {
        "text": "Fry in batches.",
        "timer_seconds": 150,
        "temperature_c": 180,
        "equipment": ["frying pan", "spatula"],
    }
    assert recipe["nutrition"] == {"basis": "per_serving", "energy_kcal": 250}, (
        "blank figures are absent, not zero"
    )
    assert recipe["dietary"] == {"vegetarian": True}
    assert recipe["source"] == {"type": "person", "name": "Gran"}
    [note] = recipe["notes"]
    assert (note["text"], note["type"], note["author"]) == (
        "Rest the batter if you have time.",
        "tip",
        recipe["metadata"]["created_by"],
    )


def test_editor_shows_what_was_typed_when_it_cannot_be_saved(client: TestClient) -> None:
    response = client.post(
        "/recipes",
        data={**EDITOR_FORM, "g0_i0_quantity": "lots", "yield_quantity": "", "s0_t1_timer_minutes": "soon"},
    )
    assert response.status_code == 422
    assert "quantity “lots” is not a number" in response.text
    assert "say how much the recipe makes" in response.text
    assert 'name="g0_i0_quantity" value="lots"' in response.text, "the user's input must not be lost"
    assert client.get("/api/recipes").json()["count"] == 0


def test_editor_row_buttons_add_move_and_remove_without_saving(client: TestClient) -> None:
    def fields(page: str, pattern: str) -> list[str]:
        return re.findall(pattern, page)

    added = client.post("/recipes/editor", data={**EDITOR_FORM, "op": "add_item:0"}).text
    assert 'name="g0_count" value="4"' in added

    moved = client.post("/recipes/editor", data={**EDITOR_FORM, "op": "up_item:0:1"}).text
    assert fields(moved, r'name="g0_i\d_name" value="([^"]*)"') == ["milk", "flour", "butter"]

    removed = client.post("/recipes/editor", data={**EDITOR_FORM, "op": "del_step:0:0"}).text
    assert fields(removed, r'name="s0_t\d_text" rows="3">([^<]*)<') == ["Fry in batches."]

    grouped = client.post("/recipes/editor", data={**EDITOR_FORM, "op": "add_group"}).text
    assert 'name="group_count" value="2"' in grouped
    assert client.get("/api/recipes").json()["count"] == 0


def test_editing_keeps_fields_the_form_does_not_show(client: TestClient, make_recipe) -> None:
    ingredient_id = "11111111-1111-4111-8111-111111111111"
    recipe = make_recipe(extensions={"mealie": {"rating": 5}}, dietary={"vegetarian": True, "vegan": False})
    recipe["ingredients"][0]["items"][0]["ingredient_id"] = ingredient_id
    recipe["instructions"][0]["steps"][0]["ingredient_refs"] = [ingredient_id]
    created = client.post("/api/recipes", json=recipe).json()

    page = client.get(f"/recipes/{created['id']}/edit").text
    form = dict(re.findall(r'<input type="(?:hidden|text|url)" name="([^"]+)" value="([^"]*)"', page))
    form.update(dict(re.findall(r'<textarea name="([^"]+)"[^>]*>([^<]*)</textarea>', page)))
    form.update(
        {
            "status": "active",
            "yield_unit": "servings",
            "g0_i0_unit": "g",
            "g0_i1_unit": "tbsp",
            "g0_i3_unit": "to_taste",
        }
    )
    form["name"] = "Tomato soup, edited"
    form["dietary_vegetarian"] = "on"
    saved = client.post(f"/recipes/{created['id']}", data=form, follow_redirects=False)
    assert saved.status_code == 303, saved.text

    edited = client.get(f"/api/recipes/{created['id']}").json()
    assert (edited["name"], edited["metadata"]["revision"]) == ("Tomato soup, edited", 2)
    assert edited["extensions"] == {"mealie": {"rating": 5}}
    assert edited["dietary"] == {"vegetarian": True, "vegan": False}
    assert edited["ingredients"] == created["ingredients"]
    assert edited["instructions"] == created["instructions"]


def test_editor_conflict_keeps_the_users_work_and_explains_what_happened(client: TestClient) -> None:
    recipe_id = create_via_form(client)
    stale_form = {**EDITOR_FORM, "name": "My version", "expected_revision": "1"}
    other = client.get(f"/api/recipes/{recipe_id}").json()
    client.put(f"/api/recipes/{recipe_id}", json={**other, "name": "Their version"})

    response = client.post(f"/recipes/{recipe_id}", data=stale_form)

    assert response.status_code == 409
    assert "changed while you were editing" in response.text
    assert 'name="name" value="My version"' in response.text
    assert 'name="expected_revision" value="2"' in response.text, (
        "saving again is then a deliberate overwrite"
    )
    assert re.search(r"history/recipes/[0-9a-f-]+/conflicts/", response.text)
    assert client.get(f"/api/recipes/{recipe_id}").json()["name"] == "Their version"


def test_editor_photo_upload_and_removal(client: TestClient, settings: Settings) -> None:
    created = client.post(
        "/recipes", data=EDITOR_FORM, files={"photo": ("p.png", PNG, "image/png")}, follow_redirects=False
    )
    recipe_id = urlsplit(created.headers["location"]).path.rsplit("/", 1)[-1]
    photo = client.get(f"/api/recipes/{recipe_id}").json()["media"]["primary_image"]
    assert f'src="{photo}"' in client.get(f"/recipes/{recipe_id}").text

    not_an_image = client.post(
        "/recipes", data=EDITOR_FORM, files={"photo": ("x.png", b"<html>", "image/png")}
    )
    assert not_an_image.status_code == 400 and "must be a JPEG, PNG, GIF or WebP" in not_an_image.text

    client.post(f"/recipes/{recipe_id}", data={**EDITOR_FORM, "expected_revision": "1", "remove_photo": "on"})
    assert "primary_image" not in client.get(f"/api/recipes/{recipe_id}").json()["media"]


def test_recipe_page_scales_and_escapes(client: TestClient, make_recipe) -> None:
    hostile = make_recipe(
        name="<script>alert(1)</script>", source={"url": "javascript:alert(1)", "name": "Blog"}
    )
    recipe_id = client.post("/api/recipes", json=hostile).json()["id"]

    page = client.get(f"/recipes/{recipe_id}", params={"servings": "8"}).text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page
    assert 'href="javascript:' not in page, "only http(s) source addresses become links"
    assert "1.6 kg" in page and "4 tbsp" in page
    assert f'href="recipes/{recipe_id}/cook?servings=8"' in page, "cooking mode keeps the scaled amount"
    assert "not scaled" in page, "the handful of basil is flagged rather than multiplied"

    assert "shown as written" in client.get(f"/recipes/{recipe_id}", params={"servings": "0"}).text
    assert client.get("/recipes/not-a-uuid").status_code == 404


def test_cooking_mode_lists_steps_with_timers_and_temperatures(client: TestClient, make_recipe) -> None:
    recipe_id = client.post("/api/recipes", json=make_recipe()).json()["id"]
    page = client.get(f"/recipes/{recipe_id}/cook").text
    assert page.count("data-cook-step") == 2
    assert 'data-timer="600"' in page and ">10:00<" in page
    assert "180 °C" in page


def test_recipe_index_filters_from_the_query_string(client: TestClient, make_recipe) -> None:
    client.post("/api/recipes", json=make_recipe())
    client.post("/api/recipes", json=make_recipe(name="Apple crumble", classification={"course": "dessert"}))
    page = client.get("/recipes", params={"course": "dessert"}).text
    assert "Apple crumble" in page and "Tomato soup" not in page
    assert "1 recipe<" in page
    assert "Nothing matches" in client.get("/recipes", params={"q": "zzz"}).text


def test_planner_week_view_add_and_remove(client: TestClient, make_recipe) -> None:
    recipe_id = client.post("/api/recipes", json=make_recipe()).json()["id"]
    location = client.post("/planner/plans", data={"name": "Home"}, follow_redirects=False).headers[
        "location"
    ]
    plan_id = parse_qs(urlsplit(location).query)["plan"][0]

    entry = {"date": "2026-01-07", "meal": "dinner", "recipe_id": recipe_id, "servings": "6", "view": "week"}
    assert client.post(f"/planner/{plan_id}/entries", data=entry, follow_redirects=False).status_code == 303
    client.post(
        f"/planner/{plan_id}/entries",
        data={"date": "2026-01-05", "meal": "lunch", "title_override": "Leftovers"},
    )
    nothing = client.post(f"/planner/{plan_id}/entries", data={"date": "2026-01-05", "meal": "lunch"})
    assert nothing.status_code == 422

    week = client.get("/planner", params={"plan": plan_id, "date": "2026-01-08"}).text
    assert "Monday 5 January to Sunday 11 January" in week
    planned = f'href="recipes/{recipe_id}?servings=6"'
    assert "Leftovers" in week and planned in week
    assert planned not in client.get("/planner", params={"plan": plan_id, "date": "2026-01-15"}).text
    assert (
        planned in client.get("/planner", params={"plan": plan_id, "date": "2026-03-01", "view": "list"}).text
    )

    # Position 0 is Monday's lunch. A request that names a different entry there must not delete it.
    wrong = {"date": "2026-01-07", "meal": "dinner"}
    client.post(f"/planner/{plan_id}/entries/0/delete", data=wrong)
    assert len(client.get(f"/api/plans/{plan_id}").json()["entries"]) == 2
    client.post(f"/planner/{plan_id}/entries/0/delete", data={"date": "2026-01-05", "meal": "lunch"})
    assert [e["meal"] for e in client.get(f"/api/plans/{plan_id}").json()["entries"]] == ["dinner"]


def test_shopping_list_page_tick_add_edit_and_remove(client: TestClient) -> None:
    created = client.post("/shopping", data={"name": "Corner shop"}, follow_redirects=False)
    list_id = urlsplit(created.headers["location"]).path.rsplit("/", 1)[-1]

    client.post(f"/shopping/{list_id}/items", data={"name": "milk", "quantity": "2", "unit": "l"})
    client.post(f"/shopping/{list_id}/items", data={"name": "bread"})
    assert (
        client.post(f"/shopping/{list_id}/items", data={"name": "eggs", "quantity": "a few"}).status_code
        == 422
    )

    client.post(f"/shopping/{list_id}/items/0/toggle", data={"expected_name": "milk"})
    stale = client.post(
        f"/shopping/{list_id}/items/1/toggle", data={"expected_name": "milk"}, headers={"HX-Request": "true"}
    )
    assert "Someone else changed that" in stale.text
    client.post(
        f"/shopping/{list_id}/items/1",
        data={"expected_name": "bread", "name": "sourdough", "aisle": "bakery"},
    )

    items = client.get(f"/api/shopping-lists/{list_id}").json()["items"]
    assert items == [
        {"name": "milk", "checked": True, "quantity": 2, "unit": "l"},
        {"name": "sourdough", "checked": False, "aisle": "bakery"},
    ]
    page = client.get(f"/shopping/{list_id}").text
    assert "1 of 2 still to get" in page and 'aria-checked="true"' in page and "2 l" in page

    client.post(f"/shopping/{list_id}/items/0/delete", data={"expected_name": "milk"})
    assert [item["name"] for item in client.get(f"/api/shopping-lists/{list_id}").json()["items"]] == [
        "sourdough"
    ]
    client.post(f"/shopping/{list_id}/delete")
    assert client.get(f"/shopping/{list_id}").status_code == 404


def test_import_pages_preview_then_confirm(client: TestClient, make_recipe) -> None:
    source = {**make_recipe(), "schema_version": "1.0.0", "id": "77777777-7777-4777-8777-777777777777"}
    source["metadata"] = {
        "created_at": "2025-05-01T10:00:00Z",
        "updated_at": "2025-05-01T10:00:00Z",
        "revision": 1,
    }

    preview = client.post("/import/preview", files={"file": ("soup.json", json.dumps(source).encode())})
    assert preview.status_code == 200
    assert "Nothing has been imported yet" in preview.text and "Tomato soup" in preview.text
    assert client.get("/api/recipes").json()["count"] == 0

    import_id = re.search(r'name="import_id" value="([0-9a-f]{32})"', preview.text).group(1)
    result = client.post("/import/commit", data={"import_id": import_id, "decision_0": "import"})
    assert "Import finished" in result.text
    assert client.get(f"/api/recipes/{source['id']}").status_code == 200

    refused = client.post("/import/preview", files={"file": ("x.paprikarecipes", b"PK")})
    assert refused.status_code == 400 and "Not supported yet" in refused.text
    assert client.post("/import/preview").status_code == 400


def test_settings_page_backup_and_restore_flow(client: TestClient, make_recipe) -> None:
    client.post("/api/recipes", json=make_recipe())
    assert "All good" in client.get("/settings").text
    client.post("/settings/backups")
    [backup] = client.get("/api/backups").json()["backups"]
    client.post("/api/recipes", json=make_recipe(name="Added later"))

    preview = client.post("/settings/restore/preview", data={"backup": backup["name"]})
    assert "Restoring replaces the whole library" in preview.text
    unconfirmed = client.post("/settings/restore/commit", data={"backup": backup["name"]})
    assert unconfirmed.status_code == 400
    assert client.get("/api/recipes").json()["count"] == 2

    done = client.post("/settings/restore/commit", data={"backup": backup["name"], "confirm": "on"})
    assert "Library restored" in done.text
    assert [r["name"] for r in client.get("/api/recipes").json()["recipes"]] == ["Tomato soup"]

    bad = client.post("/settings/restore/preview", files={"file": ("bad.zip", b"nope")})
    assert "This file cannot be restored" in bad.text and 'name="confirm"' not in bad.text
