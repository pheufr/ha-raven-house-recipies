from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from recipe_library.config import SUPERVISOR_INGRESS_PROXY, Settings
from recipe_library.main import create_app
from tests.conftest import ALEX_HEADERS, ALEX_ID

PROXY = (SUPERVISOR_INGRESS_PROXY, 40000)


@pytest.mark.parametrize("peer", ["192.168.1.50", "172.30.32.1", "172.30.33.2", "127.0.0.1"])
def test_only_the_supervisor_proxy_is_served(settings: Settings, peer: str) -> None:
    with TestClient(create_app(settings), client=(peer, 40000), headers=ALEX_HEADERS) as client:
        for path in ("/", "/api/me", "/api/recipes", "/static/app.css"):
            assert client.get(path).status_code == 403, path
        assert client.post("/api/recipes", json={}).status_code == 403


def test_health_is_reachable_from_loopback_for_the_container_health_check(settings: Settings) -> None:
    with TestClient(create_app(settings), client=("127.0.0.1", 40000)) as client:
        assert client.get("/health").json()["status"] == "ok"
    with TestClient(create_app(settings), client=("192.168.1.50", 40000)) as client:
        assert client.get("/health").status_code == 403


def test_identity_comes_from_the_proxy_headers(client: TestClient) -> None:
    assert client.get("/api/me").json() == {
        "authenticated": True,
        "user": {"id": ALEX_ID, "name": "alex", "display_name": "Alex"},
    }


def test_non_ascii_display_names_survive(settings: Settings) -> None:
    headers = {
        "X-Remote-User-Id": "0f8fad5bd9cb469fa16570867728950e",
        "X-Remote-User-Display-Name": "Zoë".encode(),
    }
    with TestClient(create_app(settings), client=PROXY, headers=headers) as client:
        assert client.get("/api/me").json()["user"]["display_name"] == "Zoë"


def test_without_identity_headers_no_user_is_invented(anonymous: TestClient) -> None:
    assert anonymous.get("/api/me").json() == {"authenticated": False, "user": None}


def test_development_mode_serves_other_peers_but_never_trusts_their_headers(settings: Settings) -> None:
    dev = Settings(data_dir=settings.data_dir, allow_untrusted_peers=True)
    headers = {**ALEX_HEADERS, "X-Ingress-Path": "/api/hassio_ingress/forged"}
    with TestClient(create_app(dev), client=("192.168.1.50", 40000), headers=headers) as client:
        assert client.get("/api/me").json() == {"authenticated": False, "user": None}
        assert '<base href="./">' in client.get("/").text


@pytest.mark.parametrize(
    ("headers", "expected_base"),
    [
        ({"X-Ingress-Path": "/api/hassio_ingress/abc123"}, "/api/hassio_ingress/abc123/"),
        ({"X-Forwarded-Prefix": "/proxy/recipes/"}, "/proxy/recipes/"),
        # X-Forwarded-Prefix wins and the two are never combined.
        ({"X-Forwarded-Prefix": "/new", "X-Ingress-Path": "/old"}, "/new/"),
        # A header that is not a plain path is ignored rather than echoed into the page.
        ({"X-Ingress-Path": "//evil.example/x"}, "../"),
        ({"X-Ingress-Path": '/x"><script>'}, "../"),
        ({}, "../"),
    ],
)
def test_base_url_follows_the_prefix_header(
    client: TestClient, headers: dict[str, str], expected_base: str
) -> None:
    page = client.get("/recipes/new", headers=headers).text
    assert f'<base href="{expected_base}">' in page


def test_redirects_stay_inside_the_ingress_prefix(client: TestClient) -> None:
    prefixed = client.post(
        "/planner/plans",
        data={"name": "Week"},
        headers={"X-Ingress-Path": "/api/hassio_ingress/abc123"},
        follow_redirects=False,
    )
    assert prefixed.status_code == 303
    assert prefixed.headers["location"].startswith("/api/hassio_ingress/abc123/planner?plan=")

    relative = client.post("/planner/plans", data={"name": "Week"}, follow_redirects=False)
    assert relative.headers["location"].startswith("../planner?plan=")


def test_cross_site_writes_are_refused(client: TestClient) -> None:
    response = client.post("/planner/plans", data={"name": "Week"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403
    assert client.get("/api/plans").json()["count"] == 0
    assert client.get("/", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


def test_pages_carry_a_content_security_policy(client: TestClient) -> None:
    response = client.get("/")
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
