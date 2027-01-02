"""Home Assistant Ingress boundary: peer allow-listing, user identity and the public URL prefix."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from recipe_library.config import Settings

HEALTH_PATH = "/health"
_LOOPBACK = frozenset({"127.0.0.1", "::1"})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_PREFIX = re.compile(r"^(/[A-Za-z0-9._~-]+)+$")
_USER_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_GROUP = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (
        b"content-security-policy",
        b"default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
        b"object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'",
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
)


@dataclass(frozen=True)
class Identity:
    """The Home Assistant user behind a request, as asserted by the Ingress proxy."""

    user_id: str
    username: str | None = None
    display_name: str | None = None
    # Home Assistant group ids, such as "system-admin". Empty when Supervisor did not say.
    groups: frozenset[str] = frozenset()

    @property
    def label(self) -> str:
        return self.display_name or self.username or self.user_id


def normalise_user_id(raw: str | None) -> str | None:
    """Home Assistant ids are 32 hex digits; store them in dashed UUID form so they fit the schemas."""
    value = (raw or "").strip()
    if _HEX32.match(value):
        return str(uuid.UUID(value))
    return value if _USER_ID.match(value) else None


def _clean_text(raw: str | None) -> str | None:
    value = _CONTROL.sub("", raw or "").strip()[:200]
    return value or None


def parse_identity(headers: Mapping[str, str]) -> Identity | None:
    user_id = normalise_user_id(headers.get("x-remote-user-id"))
    if user_id is None:
        return None
    return Identity(
        user_id=user_id,
        username=_clean_text(headers.get("x-remote-user-name")),
        display_name=_clean_text(headers.get("x-remote-user-display-name")),
        groups=frozenset(
            group
            for group in (part.strip() for part in headers.get("x-remote-user-groups", "").split(","))
            if _GROUP.match(group)
        ),
    )


def parse_base_path(headers: Mapping[str, str]) -> str:
    """Public path prefix of the app. X-Forwarded-Prefix wins; X-Ingress-Path is only the fallback."""
    for name in ("x-forwarded-prefix", "x-ingress-path"):
        if name in headers:
            value = headers[name].strip().rstrip("/")
            return value if _PREFIX.match(value) else ""
    return ""


def _decode_headers(scope: Scope) -> dict[str, str]:
    decoded: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", []):
        try:
            value = raw_value.decode("utf-8")
        except UnicodeDecodeError:
            value = raw_value.decode("latin-1")
        decoded[raw_name.decode("latin-1").lower()] = value
    return decoded


class IngressMiddleware:
    """Serve only the Supervisor Ingress proxy, and take identity and URL prefix only from it."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        peer = client[0] if client else None
        trusted = peer in self.settings.trusted_proxies
        if not trusted and not self._untrusted_allowed(scope, peer):
            await self._reject(scope, send, b"Forbidden: this app is only reachable through Home Assistant.")
            return

        all_headers = _decode_headers(scope)
        # Identity and prefix headers mean something only when the Ingress proxy itself sent them.
        headers = all_headers if trusted else {}
        if (
            scope["type"] == "http"
            and scope["method"] not in _SAFE_METHODS
            and all_headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}
        ):
            await self._reject(scope, send, b"Forbidden: cross-site request.")
            return

        state: dict[str, Any] = scope.setdefault("state", {})
        state["identity"] = parse_identity(headers)
        state["base_path"] = parse_base_path(headers)

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                extra = [header for header in SECURITY_HEADERS if header[0] not in present]
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        await self.app(scope, receive, send_with_security_headers)

    def _untrusted_allowed(self, scope: Scope, peer: str | None) -> bool:
        if self.settings.allow_untrusted_peers:
            return True
        # Lets the container's own health check reach /health without widening anything else.
        return scope["type"] == "http" and scope["path"] == HEALTH_PATH and peer in _LOOPBACK

    @staticmethod
    async def _reject(scope: Scope, send: Send, body: bytes) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    (b"x-content-type-options", b"nosniff"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
