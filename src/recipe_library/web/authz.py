"""Who may administer the app, and proof that an administrative request was meant.

Home Assistant administrators are application administrators. Ingress reports the groups of the
signed-in user, and the administrator group counts once the app has confirmed that the running
Supervisor sets that header itself (see `recipe_library.supervisor`).

Other users can be made application administrators by naming them in the app's Home Assistant
configuration (`admin_users`), which only Home Assistant administrators can edit. Entries are
matched against the user id or user name that the Ingress proxy asserts.

Nothing the browser sends is ever used to decide either.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import secrets
from collections.abc import Callable

from fastapi import Request

from recipe_library.config import Settings
from recipe_library.errors import ForbiddenError, UnauthenticatedError
from recipe_library.ingress import Identity
from recipe_library.repositories.files import read_json
from recipe_library.supervisor import HA_ADMIN_GROUP


def _fold(value: str) -> str:
    return value.strip().lower().replace("-", "")


def configured_admins(settings: Settings) -> set[str]:
    admins = {_fold(entry) for entry in settings.admin_users}
    try:
        options = read_json(settings.options_path)
    except (OSError, ValueError):
        options = {}
    listed = options.get("admin_users") if isinstance(options, dict) else None
    admins |= {_fold(entry) for entry in listed or [] if isinstance(entry, str)}
    admins.discard("")
    return admins


def is_admin(settings: Settings, identity: Identity | None, groups_trusted: Callable[[], bool]) -> bool:
    if identity is None:
        return False
    admins = configured_admins(settings)
    # The display name is deliberately not considered: users can change their own.
    if _fold(identity.user_id) in admins or (identity.username and _fold(identity.username) in admins):
        return True
    return HA_ADMIN_GROUP in identity.groups and groups_trusted()


def _csrf_secret(settings: Settings) -> bytes:
    path = settings.secrets_dir / "csrf_secret"
    with contextlib.suppress(OSError):
        existing = path.read_bytes()
        if len(existing) >= 32:
            return existing
    settings.secrets_dir.mkdir(parents=True, exist_ok=True)
    settings.secrets_dir.chmod(0o700)
    secret = secrets.token_bytes(32)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    path.write_bytes(secret)
    return secret


def csrf_token(settings: Settings, identity: Identity) -> str:
    """A token only this administrator's own pages can contain; another user cannot compute it."""
    return hmac.new(_csrf_secret(settings), f"admin:{identity.user_id}".encode(), hashlib.sha256).hexdigest()


def require_admin(request: Request) -> Identity:
    """Dependency for administrative routes. Identity comes only from the trusted Ingress headers."""
    context = request.app.state.context
    identity: Identity | None = getattr(request.state, "identity", None)
    if identity is None:
        raise UnauthenticatedError("Administration needs a signed-in Home Assistant user.")
    if not is_admin(context.settings, identity, context.ha_groups_trusted):
        raise ForbiddenError("Only Home Assistant administrators can see or change these settings.")
    return identity


def check_csrf(request: Request, identity: Identity, token: str | None) -> None:
    """Refuse a state-changing administrative request that does not carry this administrator's token."""
    settings: Settings = request.app.state.context.settings
    supplied = token or request.headers.get("x-csrf-token") or ""
    if not hmac.compare_digest(supplied, csrf_token(settings, identity)):
        raise ForbiddenError("This request could not be verified. Reload the page and try again.")
