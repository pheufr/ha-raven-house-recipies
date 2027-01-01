"""Whether the user groups that Ingress reports can be believed.

Supervisor tells the app which Home Assistant groups the current user belongs to in the
`X-Remote-User-Groups` header, and discards any value the browser sent under that name. Supervisor
versions before 2026.10.4 did neither: they passed a browser's own header straight through. So the
header means something only once the app has confirmed which Supervisor it is running under.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

HA_ADMIN_GROUP = "system-admin"
GROUPS_HEADER_SINCE = (2026, 10, 4)
SUPERVISOR_INFO_URL = "http://supervisor/info"
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("supervisor", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def _version_in(body: bytes) -> str | None:
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    version = data.get("supervisor") if isinstance(data, dict) else None
    return version if isinstance(version, str) else None


def _ask_socket(path: str, timeout: float) -> str | None:
    """Supervisor gives each app a socket of its own, on which the app needs no token."""
    connection = _UnixConnection(path, timeout)
    try:
        connection.request("GET", "/info")
        response = connection.getresponse()
        return _version_in(response.read(65536)) if response.status == 200 else None
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def _ask_network(url: str, token: str, timeout: float) -> str | None:
    # The token goes to Supervisor and nowhere else: no proxy from the environment, no redirects.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})  # noqa: S310
    try:
        with opener.open(request, timeout=timeout) as response:
            return _version_in(response.read(65536))
    except (OSError, http.client.HTTPException):
        return None


def fetch_supervisor_version(url: str = SUPERVISOR_INFO_URL, timeout: float = 3.0) -> str | None:
    """The running Supervisor's version, or None outside Home Assistant or when it cannot be asked.

    Supervisor is reached the way it offers itself to the app: its per-app socket
    (`SUPERVISOR_SOCKET`) where there is one, otherwise over the network with `SUPERVISOR_TOKEN`.
    """
    socket_path = os.environ.get("SUPERVISOR_SOCKET")
    if socket_path and (version := _ask_socket(socket_path, timeout)):
        return version
    token = os.environ.get("SUPERVISOR_TOKEN")
    return _ask_network(url, token, timeout) if token else None


def reports_groups(version: str | None) -> bool:
    match = _VERSION.match(version or "")
    return match is not None and tuple(int(part) for part in match.groups()) >= GROUPS_HEADER_SINCE


class GroupsHeaderTrust:
    """Answers, cheaply and repeatedly, whether `X-Remote-User-Groups` comes from Supervisor."""

    def __init__(
        self,
        version: Callable[[], str | None] = fetch_supervisor_version,
        retry_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._version = version
        self._retry_seconds = retry_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._trusted = False
        self._asked_at: float | None = None

    def __call__(self) -> bool:
        with self._lock:
            if self._trusted:
                return True
            now = self._clock()
            if self._asked_at is not None and now - self._asked_at < self._retry_seconds:
                return False
            self._asked_at = now
            version = self._version()
            self._trusted = reports_groups(version)
            if not self._trusted:
                logger.warning(
                    "Home Assistant administrators are not recognised automatically: Supervisor %s. "
                    "Version %s or later is needed. Until then only the users named in the app's "
                    "configuration are administrators.",
                    f"is version {version}" if version else "could not be asked for its version",
                    ".".join(str(part) for part in GROUPS_HEADER_SINCE),
                )
            return self._trusted
