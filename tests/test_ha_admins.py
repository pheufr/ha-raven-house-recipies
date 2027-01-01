"""Home Assistant administrators are application administrators, and nobody can claim to be one."""

from __future__ import annotations

import http.server
import json
import logging
import socketserver
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recipe_library.config import SUPERVISOR_INGRESS_PROXY, Settings
from recipe_library.ingress import parse_identity
from recipe_library.main import create_app
from recipe_library.supervisor import GroupsHeaderTrust, fetch_supervisor_version, reports_groups
from tests.conftest import SAM_HEADERS

ADMIN = {**SAM_HEADERS, "X-Remote-User-Groups": "system-admin,system-users"}
MEMBER = {**SAM_HEADERS, "X-Remote-User-Groups": "system-users"}
CURRENT = "2026.12.5"


def app_under(settings: Settings, supervisor: str | None, **changes: object) -> Iterator[TestClient]:
    settings = Settings(data_dir=settings.data_dir, **changes)  # type: ignore[arg-type]
    with TestClient(
        create_app(settings, supervisor_version=lambda: supervisor), client=(SUPERVISOR_INGRESS_PROXY, 40000)
    ) as client:
        yield client


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """The app under a current Supervisor, with nobody named as an administrator in its configuration."""
    yield from app_under(settings, CURRENT)


def test_a_home_assistant_administrator_administers_the_app_without_being_named(client: TestClient) -> None:
    assert client.get("/api/admin/ai", headers=ADMIN).status_code == 200
    assert client.get("/admin/ai", headers=ADMIN).status_code == 200
    assert 'href="admin/ai"' in client.get("/", headers=ADMIN).text, "the menu offers Administration"

    token = client.get("/api/admin/ai", headers=ADMIN).json()["csrf_token"]
    changed = client.put("/api/admin/ai", json={"model": "x"}, headers={**ADMIN, "X-CSRF-Token": token})
    assert changed.status_code == 200


@pytest.mark.parametrize("headers", [MEMBER, SAM_HEADERS, {**SAM_HEADERS, "X-Remote-User-Groups": ""}])
def test_other_household_users_are_not_administrators(client: TestClient, headers: dict[str, str]) -> None:
    assert client.get("/api/admin/ai", headers=headers).status_code == 403
    assert client.get("/admin/ai", headers=headers).status_code == 403
    assert 'href="admin/ai"' not in client.get("/", headers=headers).text


@pytest.mark.parametrize("supervisor", ["2026.10.3", "2025.12.9", None, "dev", ""])
def test_the_group_is_ignored_under_a_supervisor_that_would_pass_on_a_forged_one(
    settings: Settings, supervisor: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="recipe_library.supervisor"):
        for client in app_under(settings, supervisor):
            assert client.get("/api/admin/ai", headers=ADMIN).status_code == 403
            assert 'href="admin/ai"' not in client.get("/", headers=ADMIN).text
    assert "Version 2026.10.4 or later is needed" in caplog.text


def test_the_group_counts_only_when_the_ingress_proxy_sent_it(settings: Settings) -> None:
    for client in app_under(settings, CURRENT, allow_untrusted_peers=True):
        elsewhere = TestClient(client.app, client=("192.168.1.50", 40000))
        assert elsewhere.get("/api/admin/ai", headers=ADMIN).status_code == 401


def test_users_named_in_the_configuration_stay_administrators_whatever_the_supervisor(
    settings: Settings,
) -> None:
    for client in app_under(settings, None, admin_users=frozenset({"sam"})):
        assert client.get("/api/admin/ai", headers=MEMBER).status_code == 200


def test_group_names_are_read_strictly() -> None:
    def groups(value: str) -> set[str]:
        identity = parse_identity(
            {"x-remote-user-id": "0f8fad5bd9cb469fa16570867728950e", "x-remote-user-groups": value}
        )
        assert identity is not None
        return set(identity.groups)

    assert groups("system-admin, system-users") == {"system-admin", "system-users"}
    assert groups("not-system-admin,system-admin2,system admin,,<b>") == {"not-system-admin", "system-admin2"}
    assert parse_identity({"x-remote-user-groups": "system-admin"}) is None, (
        "groups without a user are nobody"
    )


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("2026.10.4", True),
        ("2026.12.5", True),
        ("2027.1.0", True),
        ("2026.11.0.dev20261101", True),
        ("2026.10.3", False),
        ("2026.9.12", False),
        ("latest", False),
        (None, False),
    ],
)
def test_which_supervisor_versions_report_groups(version: str | None, expected: bool) -> None:
    assert reports_groups(version) is expected


def test_supervisor_is_asked_once_when_it_answers_and_again_later_when_it_does_not() -> None:
    now = [0.0]
    answers: list[str | None] = [None, "2026.10.3", CURRENT]
    asked: list[float] = []

    def version() -> str | None:
        asked.append(now[0])
        return answers.pop(0)

    trusted = GroupsHeaderTrust(version, retry_seconds=300, clock=lambda: now[0])
    assert not trusted() and not trusted(), "one failed question is not repeated on every request"
    now[0] = 301
    assert not trusted(), "still too old"
    now[0] = 400
    assert not trusted()
    now[0] = 700
    assert trusted() and trusted(), "updated since: believed from now on"
    assert asked == [0.0, 301, 700]


class _Supervisor(http.server.BaseHTTPRequestHandler):
    seen: list[tuple[str, str | None]] = []  # noqa: RUF012
    body = b""

    def do_GET(self) -> None:
        self.seen.append((self.path, self.headers.get("Authorization")))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def supervisor() -> Iterator[str]:
    _Supervisor.seen.clear()
    _Supervisor.body = json.dumps({"result": "ok", "data": {"supervisor": CURRENT}}).encode()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Supervisor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/info"
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def outside_home_assistant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.delenv("SUPERVISOR_SOCKET", raising=False)


def test_the_version_is_read_from_supervisor_with_the_apps_own_token(
    supervisor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert fetch_supervisor_version(supervisor) is None, "outside Home Assistant nothing is asked"
    assert _Supervisor.seen == []

    monkeypatch.setenv("SUPERVISOR_TOKEN", "app-token")
    assert fetch_supervisor_version(supervisor) == CURRENT
    assert _Supervisor.seen == [("/info", "Bearer app-token")]

    for body in (b"not json", b"[]", b'{"data": {"supervisor": 2026}}', b'{"data": null}'):
        _Supervisor.body = body
        assert fetch_supervisor_version(supervisor) is None
    assert fetch_supervisor_version("http://127.0.0.1:1/info", timeout=1) is None, "unreachable"


class _SocketServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self) -> tuple[object, tuple[str, int]]:
        request, _ = super().get_request()
        return request, ("supervisor.sock", 0)


def test_the_apps_own_supervisor_socket_is_preferred_and_needs_no_token(
    supervisor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Socket paths have a short length limit, which pytest's own temporary directories can exceed.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory) / "supervisor.sock"
        server = _SocketServer(str(path), _Supervisor)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            monkeypatch.setenv("SUPERVISOR_SOCKET", str(path))
            assert fetch_supervisor_version(supervisor) == CURRENT
            assert _Supervisor.seen == [("/info", None)]

            # Where the socket is missing or unusable, the network and the token are used instead.
            monkeypatch.setenv("SUPERVISOR_SOCKET", str(path.with_name("absent.sock")))
            assert fetch_supervisor_version(supervisor) is None
            monkeypatch.setenv("SUPERVISOR_TOKEN", "app-token")
            assert fetch_supervisor_version(supervisor) == CURRENT
            assert _Supervisor.seen[-1] == ("/info", "Bearer app-token")
        finally:
            server.shutdown()
            server.server_close()
