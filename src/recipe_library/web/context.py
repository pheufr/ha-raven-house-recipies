"""Per-application context and the helpers every route uses."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from recipe_library import __version__
from recipe_library.config import Settings
from recipe_library.ingress import Identity
from recipe_library.services.ai_import.extraction import AiImportService
from recipe_library.services.ai_import.settings import AiSettingsStore
from recipe_library.services.import_export.service import ImportExportService
from recipe_library.services.library import LibraryService
from recipe_library.services.scaling import format_amount, unit_label
from recipe_library.services.validation import SchemaRegistry
from recipe_library.web.authz import is_admin

NOTICES = {
    "saved": "Recipe saved.",
    "created": "Recipe created.",
    "archived": "Recipe archived. It is hidden from lists but not deleted.",
    "restored": "Recipe restored.",
    "plan-created": "Meal plan created.",
    "plan-renamed": "Meal plan renamed.",
    "plan-deleted": "Meal plan deleted.",
    "list-created": "Shopping list created.",
    "list-deleted": "Shopping list deleted.",
    "list-regenerated": "Shopping list regenerated from the meal plan.",
    "changed-elsewhere": "Someone else changed that just now. What you see below is up to date; try again.",
    "backup-created": "Backup created.",
    "backup-deleted": "Backup deleted.",
    "reindexed": "Search index rebuilt from the recipe files.",
    "restored-library": "Library restored. A safety backup of the previous library was kept.",
    "imported": "Recipe imported.",
    "imported-more": "Recipe imported. Choose another recipe from this source, or finish.",
    "import-cancelled": "Import cancelled. Nothing was saved.",
    "ai-settings-saved": "AI settings saved.",
    "ai-key-saved": "API key saved. It takes effect straight away.",
    "ai-key-removed": "API key removed. AI import is now switched off.",
}


@dataclass
class AppContext:
    settings: Settings
    registry: SchemaRegistry
    library: LibraryService
    transfers: ImportExportService
    templates: Jinja2Templates
    ai_settings: AiSettingsStore
    ai_import: AiImportService
    # Whether the user groups reported by Ingress can be believed; see recipe_library.supervisor.
    ha_groups_trusted: Callable[[], bool]


def get_context(request: Request) -> AppContext:
    context: AppContext = request.app.state.context
    return context


def get_identity(request: Request) -> Identity | None:
    identity: Identity | None = getattr(request.state, "identity", None)
    return identity


def url_root(request: Request) -> str:
    """Prefix that makes app-relative URLs work behind Ingress.

    With a prefix header from the proxy this is that absolute path. Without one it is a relative
    path back to the app root, so the app never needs to know where it is mounted.
    """
    base_path: str = getattr(request.state, "base_path", "")
    if base_path:
        return f"{base_path}/"
    depth = request.url.path.count("/") - 1
    return "../" * depth or "./"


def redirect(request: Request, path: str, notice: str | None = None) -> RedirectResponse:
    """See-other redirect to an app-relative path, e.g. `recipes/<id>`."""
    url = url_root(request) + path
    if notice:
        url += ("&" if "?" in url else "?") + f"notice={notice}"
    return RedirectResponse(url, status_code=303)


def render(request: Request, template: str, status_code: int = 200, **context: Any) -> HTMLResponse:
    app = get_context(request)
    identity = get_identity(request)
    values = {
        "root": url_root(request),
        "identity": identity,
        "app_version": __version__,
        "library_name": app.library.manifest.get("name", "Recipe Library"),
        "notice": NOTICES.get(request.query_params.get("notice", "")),
        "is_htmx": request.headers.get("hx-request") == "true",
        "choices": app.registry.choices,
        "member_label": app.library.member_label,
        "is_admin": is_admin(app.settings, identity, app.ha_groups_trusted),
        **context,
    }
    return app.templates.TemplateResponse(request, template, values, status_code=status_code)


def _minutes(value: int | None) -> str:
    if value is None:
        return ""
    hours, minutes = divmod(int(value), 60)
    if hours and minutes:
        return f"{hours} h {minutes} min"
    return f"{hours} h" if hours else f"{minutes} min"


def _label(value: str | None) -> str:
    return (value or "").replace("_", " ").replace("-", " ").capitalize()


def _datetime(value: str | None) -> str:
    if not value:
        return ""
    try:
        parsed = dt.datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    except ValueError:
        return value
    return parsed.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M UTC")


def _filesize(value: int | None) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _weekday(value: str) -> str:
    day = dt.date.fromisoformat(value)
    return f"{day:%A} {day.day} {day:%B}"


def _media_url(path: str | None) -> str | None:
    """App-relative URL for a library media path, or None when the file is not under media/."""
    if path and path.startswith("media/"):
        return path
    return None


def _yield_text(recipe_yield: dict[str, Any]) -> str:
    label = recipe_yield.get("unit_label") or recipe_yield["unit"]
    if recipe_yield["unit"] == "other" and not recipe_yield.get("unit_label"):
        label = ""
    return f"{format_amount(recipe_yield['quantity'], None)} {label}".strip()


def _item_amount(item: dict[str, Any]) -> str:
    """Amount of a shopping list item, e.g. "1.5 kg" or "3 cloves"."""
    if item.get("quantity") is None:
        return ""
    unit = item.get("unit")
    if unit in {
        "g",
        "kg",
        "ml",
        "l",
        "tsp",
        "tbsp",
        "each",
        "pinch",
        "clove",
        "slice",
        "sprig",
        "can",
        "jar",
        "pack",
    }:
        return format_amount(item["quantity"], unit)
    return f"{format_amount(item['quantity'], None)} {unit or ''}".strip()


def build_templates(directory: str) -> Jinja2Templates:
    templates = Jinja2Templates(directory=directory)
    env = templates.env
    env.filters.update(
        minutes=_minutes,
        label=_label,
        datetime=_datetime,
        filesize=_filesize,
        weekday=_weekday,
        media_url=_media_url,
        yield_text=_yield_text,
        item_amount=_item_amount,
        unit_label=unit_label,
    )
    return templates
