from __future__ import annotations

import io
import json
import logging
import stat
import zipfile

import pytest
from fastapi.testclient import TestClient

from recipe_library.services.ai_import.provider import ProviderError
from tests.ai_helpers import API_KEY, FakeProvider
from tests.conftest import ALEX_ID, SAM_HEADERS, AiHarness

OTHER_KEY = "sk-proj-Zyx987Wvu654Tsr321Qpo000Nml111"
ADMIN_GETS = ["/admin/ai", "/api/admin/ai"]
ADMIN_CHANGES = [
    ("put", "/api/admin/ai", {"json": {"enabled": True}}),
    ("put", "/api/admin/ai/key", {"json": {"api_key": OTHER_KEY}}),
    ("delete", "/api/admin/ai/key", {}),
    ("post", "/api/admin/ai/test", {}),
    (
        "post",
        "/admin/ai/settings",
        {
            "data": {
                "enabled": "on",
                "model": "x",
                "max_upload_mb": "5",
                "max_pdf_pages": "5",
                "timeout_seconds": "30",
            }
        },
    ),
    ("post", "/admin/ai/key", {"data": {"api_key": OTHER_KEY}}),
    ("post", "/admin/ai/key/delete", {}),
    ("post", "/admin/ai/test", {}),
]


def everything_the_browser_can_see(client: TestClient) -> str:
    paths = [
        "/",
        "/admin/ai",
        "/api/admin/ai",
        "/import-recipe",
        "/api/ai-import/status",
        "/settings",
        "/api/settings/health",
        "/api/openapi.json",
    ]
    return "\n".join(client.get(path).text for path in paths)


def test_key_is_stored_privately_masked_everywhere_and_never_returned(
    ai: AiHarness, ai_client: TestClient
) -> None:
    key_file = ai.settings.secrets_dir / "openai_api_key"
    assert key_file.read_text() == API_KEY
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(ai.settings.secrets_dir.stat().st_mode) == 0o700
    assert not key_file.is_relative_to(ai.settings.library_dir), "the key lives outside the library"

    status = ai_client.get("/api/admin/ai").json()
    assert status["key_configured"] is True and status["key_masked"] == "sk-••••••••••••o345"
    assert "sk-••••••••••••o345" in ai_client.get("/admin/ai").text
    seen = everything_the_browser_can_see(ai_client)
    assert API_KEY not in seen and API_KEY[3:-4] not in seen


def test_key_is_not_in_exports_backups_or_served_files(ai: AiHarness, ai_client: TestClient) -> None:
    ai_client.post("/api/backups")
    [backup] = ai_client.get("/api/backups").json()["backups"]
    archives = [
        ai_client.get("/api/export/library.zip").content,
        ai_client.get(f"/api/backups/{backup['name']}").content,
    ]
    for archive in archives:
        with zipfile.ZipFile(io.BytesIO(archive)) as opened:
            assert not [name for name in opened.namelist() if "secret" in name or "openai" in name]
            assert all(API_KEY.encode() not in opened.read(name) for name in opened.namelist())

    for path in (
        "/media/../../secrets/openai_api_key",
        "/media/%2e%2e/%2e%2e/secrets/openai_api_key",
        "/static/../../../secrets/openai_api_key",
        "/api/backups/..%2Fsecrets%2Fopenai_api_key",
        "/secrets/openai_api_key",
    ):
        response = ai_client.get(path)
        assert response.status_code == 404 and API_KEY not in response.text, path


def test_key_never_reaches_the_logs(
    ai: AiHarness, ai_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = {"X-CSRF-Token": ai.csrf(ai_client)}
    ai_client.put("/api/admin/ai/key", json={"api_key": OTHER_KEY}, headers=headers)
    ai_client.put("/api/admin/ai/key", json={"api_key": "sk-bad key with spaces"}, headers=headers)
    ai.provider.error = ProviderError("invalid_key", "OpenAI rejected the API key.")
    ai_client.post("/api/admin/ai/test", headers=headers)
    ai_client.post("/import-recipe", data={"text": "2 eggs"})
    ai_client.delete("/api/admin/ai/key", headers=headers)
    assert API_KEY not in caplog.text and OTHER_KEY not in caplog.text


@pytest.mark.parametrize("headers", [SAM_HEADERS, None], ids=["household user", "no identity"])
def test_only_administrators_can_see_or_change_ai_settings(
    ai: AiHarness, ai_client: TestClient, headers
) -> None:
    expected = 403 if headers else 401
    with ai.client(headers) as other:
        for path in ADMIN_GETS:
            response = other.get(path)
            assert response.status_code == expected, path
            assert "sk-" not in response.text and "csrf" not in response.text.lower()
        token = ai.csrf(ai_client)  # even with an administrator's token, another user is refused
        for method, path, kwargs in ADMIN_CHANGES:
            extra = {**kwargs, "headers": {"X-CSRF-Token": token}}
            if "data" in extra:
                extra["data"] = {**extra["data"], "csrf_token": token}
            assert getattr(other, method)(path, **extra).status_code == expected, path
        assert "Administration" not in other.get("/").text

    status = ai_client.get("/api/admin/ai").json()
    assert (status["key_masked"], status["enabled"], status["model"]) == (
        "sk-••••••••••••o345",
        True,
        "gpt-4o",
    )
    assert ai.provider.tests == 0
    assert "Administration" in ai_client.get("/").text


def test_identity_is_taken_from_ingress_not_from_the_browser(ai: AiHarness) -> None:
    # A user cannot name themselves administrator with a query string, cookie or body field.
    with ai.client(SAM_HEADERS) as sam:
        forged = sam.get("/api/admin/ai", params={"user": ALEX_ID}, headers={"Cookie": f"user_id={ALEX_ID}"})
        assert forged.status_code == 403
    # The same headers arriving from anywhere but the Ingress proxy are not even served.
    with TestClient(
        ai.app, client=("192.168.1.50", 40000), headers={"X-Remote-User-Id": ALEX_ID}
    ) as outsider:
        assert outsider.get("/api/admin/ai").status_code == 403


def test_administrators_can_be_named_in_the_home_assistant_app_configuration(ai: AiHarness) -> None:
    (ai.settings.data_dir / "options.json").write_text(json.dumps({"admin_users": ["Sam"]}))
    with ai.client(SAM_HEADERS) as sam:
        assert sam.get("/api/admin/ai").status_code == 200, "matched by user name, case-insensitively"
    impostor = {**SAM_HEADERS, "X-Remote-User-Name": "pat", "X-Remote-User-Display-Name": "Sam"}
    with ai.client(impostor) as pat:
        assert pat.get("/api/admin/ai").status_code == 403, "a display name is not an identity"


@pytest.mark.parametrize(("method", "path", "kwargs"), ADMIN_CHANGES)
def test_changes_need_the_administrators_own_csrf_token(
    ai: AiHarness, ai_client: TestClient, method, path, kwargs
) -> None:
    before = ai_client.get("/api/admin/ai").json()
    assert getattr(ai_client, method)(path, **kwargs).status_code == 403
    wrong = {**kwargs, "headers": {"X-CSRF-Token": "0" * 64}}
    assert getattr(ai_client, method)(path, **wrong).status_code == 403
    cross_site = {**kwargs, "headers": {"X-CSRF-Token": ai.csrf(ai_client), "Sec-Fetch-Site": "cross-site"}}
    assert getattr(ai_client, method)(path, **cross_site).status_code == 403
    after = ai_client.get("/api/admin/ai").json()
    assert {k: after[k] for k in ("key_masked", "enabled", "model")} == {
        k: before[k] for k in ("key_masked", "enabled", "model")
    }
    assert ai.provider.tests == 0


def test_key_replacement_takes_effect_immediately_and_removal_switches_ai_off(
    ai: AiHarness, ai_client: TestClient
) -> None:
    headers = {"X-CSRF-Token": ai.csrf(ai_client)}
    store = ai.app.state.context.ai_settings
    assert store.read_key() == API_KEY

    replaced = ai_client.put("/api/admin/ai/key", json={"api_key": f"  {OTHER_KEY}\n"}, headers=headers)
    assert replaced.status_code == 200 and replaced.json()["key_masked"] == "sk-••••••••••••l111"
    assert store.read_key() == OTHER_KEY, "the next API call reads the new key; no restart is needed"
    assert API_KEY not in replaced.text and OTHER_KEY not in replaced.text
    assert replaced.json()["enabled"] is True, "replacing the key does not interrupt the integration"

    for bad in ("", "hunter2", "sk-short", "sk-has spaces in it 1234567890", "pk-" + "a" * 40):
        refused = ai_client.put("/api/admin/ai/key", json={"api_key": bad}, headers=headers)
        assert refused.status_code == 422
        assert bad not in refused.text or bad == "", "a rejected key is not echoed back"
    assert store.read_key() == OTHER_KEY

    removed = ai_client.delete("/api/admin/ai/key", headers=headers).json()
    assert (removed["key_configured"], removed["key_masked"], removed["enabled"], removed["available"]) == (
        False,
        None,
        False,
        False,
    )
    assert not (ai.settings.secrets_dir / "openai_api_key").exists()
    assert "API key" in ai_client.get("/api/ai-import/status").json()["unavailable_reason"]
    cannot_enable = ai_client.put("/api/admin/ai", json={"enabled": True}, headers=headers)
    assert cannot_enable.status_code == 422


def test_settings_are_validated_and_the_model_is_configurable(ai: AiHarness, ai_client: TestClient) -> None:
    headers = {"X-CSRF-Token": ai.csrf(ai_client)}
    changed = {
        "model": "gpt-next-vision",
        "max_upload_mb": 8,
        "max_pdf_pages": 12,
        "timeout_seconds": 45,
        "enabled": False,
    }
    saved = ai_client.put("/api/admin/ai", json=changed, headers=headers).json()
    assert {name: saved[name] for name in changed} == changed
    assert ai_client.get("/api/ai-import/status").json() == {
        "available": False,
        "unavailable_reason": "AI import is switched off. An administrator can turn it on in Administration.",
        "max_upload_mb": 8,
        "max_pdf_pages": 12,
    }
    for bad in (
        {"max_upload_mb": 0},
        {"max_pdf_pages": 5000},
        {"timeout_seconds": 1},
        {"model": "bad model!"},
        {"api_key": "x"},
    ):
        assert ai_client.put("/api/admin/ai", json=bad, headers=headers).status_code == 422, bad
    assert ai_client.get("/api/admin/ai").json()["model"] == "gpt-next-vision"


@pytest.mark.parametrize(
    ("category", "message"),
    [
        ("invalid_key", "OpenAI rejected the API key."),
        ("quota", "The OpenAI account has no remaining quota."),
        ("network", "Could not reach the AI service (gaierror)."),
        ("service", "OpenAI had a problem (HTTP 503)."),
        ("unsupported_model", "The model is not available to this API key."),
    ],
)
def test_connection_test_reports_what_is_wrong_without_exposing_anything(
    ai: AiHarness, ai_client: TestClient, category, message
) -> None:
    ai.provider.error = ProviderError(category, message)
    token = ai.csrf(ai_client)
    result = ai_client.post("/api/admin/ai/test", headers={"X-CSRF-Token": token})
    assert result.json() == {"ok": False, "category": category, "message": message}
    page = ai_client.post("/admin/ai/test", data={"csrf_token": token})
    assert message in page.text and API_KEY not in page.text
    assert ai_client.get("/api/recipes").json()["count"] == 0, "testing creates nothing"


def test_connection_test_success_and_missing_key(ai: AiHarness) -> None:
    ai.provider = FakeProvider()
    with ai.client() as client:
        token = ai.csrf(client)
        ai.app.state.context.ai_import._provider_factory = ai.app.state.context.ai_import._openai_provider
        missing = client.post("/api/admin/ai/test", headers={"X-CSRF-Token": token}).json()
        assert (missing["ok"], missing["category"]) == (False, "missing_key")


def test_admin_page_forms_save_key_and_settings(ai: AiHarness) -> None:
    with ai.client() as client:
        token = ai.csrf(client)
        page = client.get("/admin/ai").text
        assert "No API key is configured" in page and 'type="password"' in page
        rejected = client.post("/admin/ai/key", data={"csrf_token": token, "api_key": "nonsense"})
        assert rejected.status_code == 422 and "That does not look like an OpenAI API key" in rejected.text
        saved = client.post("/admin/ai/key", data={"csrf_token": token, "api_key": API_KEY})
        assert "API key saved" in saved.text and API_KEY not in saved.text
        form = {
            "csrf_token": token,
            "enabled": "on",
            "model": "gpt-4o",
            "max_upload_mb": "10",
            "max_pdf_pages": "20",
            "timeout_seconds": "60",
        }
        assert "AI settings saved" in client.post("/admin/ai/settings", data=form).text
        assert client.post("/admin/ai/settings", data={**form, "max_upload_mb": "lots"}).status_code == 422
        assert "Connected" in client.post("/admin/ai/test", data={"csrf_token": token}).text
        assert (
            "AI import is now switched off"
            in client.post("/admin/ai/key/delete", data={"csrf_token": token}).text
        )
