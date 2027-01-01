"""Administration of the AI integration. Every route here requires an application administrator,
and every change requires that administrator's CSRF token. The API key is accepted but never returned."""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Request, Response
from pydantic import BaseModel, ConfigDict

from recipe_library.errors import Issue, LibraryError, ValidationFailed
from recipe_library.ingress import Identity
from recipe_library.services.ai_import.provider import ProviderError
from recipe_library.services.ai_import.settings import AiSettings
from recipe_library.web.authz import check_csrf, csrf_token, require_admin
from recipe_library.web.context import AppContext, get_context, redirect, render

Record = dict[str, Any]
Context = Annotated[AppContext, Depends(get_context)]
Admin = Annotated[Identity, Depends(require_admin)]

router = APIRouter()


class AiSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    enabled: bool | None = None
    model: str | None = None
    max_upload_mb: int | None = None
    max_pdf_pages: int | None = None
    timeout_seconds: int | None = None


class ApiKeyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: str


def test_connection(context: AppContext) -> Record:
    """Try the stored key and configured model. The result never contains the key or raw provider output."""
    model = context.ai_settings.load().model
    try:
        context.ai_import.provider().test_connection()
    except ProviderError as error:
        return {"ok": False, "category": error.category, "message": error.message}
    return {
        "ok": True,
        "category": "ok",
        "message": f"Connected. The API key works and the model “{model}” is available.",
    }


def _status(context: AppContext) -> Record:
    return {**context.ai_settings.status(), "usage": context.ai_settings.usage()}


# ---------------------------------------------------------------------- JSON API


@router.get("/api/admin/ai")
def read_ai_settings(request: Request, context: Context, admin: Admin) -> Record:
    """Non-secret AI configuration. The key is reported only as configured or not, with a masked form."""
    return {**_status(context), "csrf_token": csrf_token(context.settings, admin)}


@router.put("/api/admin/ai")
def update_ai_settings(request: Request, context: Context, admin: Admin, body: AiSettingsUpdate) -> Record:
    check_csrf(request, admin, None)
    changes = {name: value for name, value in body.model_dump().items() if value is not None}
    context.ai_settings.save(replace(context.ai_settings.load(), **changes))
    return _status(context)


@router.put("/api/admin/ai/key")
def save_api_key(request: Request, context: Context, admin: Admin, body: ApiKeyUpdate) -> Record:
    check_csrf(request, admin, None)
    context.ai_settings.write_key(body.api_key)
    return _status(context)


@router.delete("/api/admin/ai/key")
def remove_api_key(request: Request, context: Context, admin: Admin) -> Record:
    check_csrf(request, admin, None)
    context.ai_settings.delete_key()
    return _status(context)


@router.post("/api/admin/ai/test")
def test_ai_connection(request: Request, context: Context, admin: Admin) -> Record:
    check_csrf(request, admin, None)
    return test_connection(context)


# ---------------------------------------------------------------------- pages


def _page(
    request: Request,
    admin: Identity,
    *,
    test: Record | None = None,
    issues: list[Issue] | None = None,
    status_code: int = 200,
) -> Response:
    context = get_context(request)
    return render(
        request,
        "admin/ai_settings.html",
        status_code=status_code,
        active="admin",
        ai=_status(context),
        csrf=csrf_token(context.settings, admin),
        test=test,
        issues=issues or [],
    )


@router.get("/admin/ai", include_in_schema=False)
def ai_settings_page(request: Request, admin: Admin) -> Response:
    return _page(request, admin)


@router.post("/admin/ai/settings", include_in_schema=False)
def save_settings_form(
    request: Request,
    context: Context,
    admin: Admin,
    csrf_token: Annotated[str, Form()] = "",
    enabled: Annotated[str, Form()] = "",
    model: Annotated[str, Form()] = "",
    max_upload_mb: Annotated[str, Form()] = "",
    max_pdf_pages: Annotated[str, Form()] = "",
    timeout_seconds: Annotated[str, Form()] = "",
) -> Response:
    check_csrf(request, admin, csrf_token)
    numbers = {
        "max_upload_mb": max_upload_mb,
        "max_pdf_pages": max_pdf_pages,
        "timeout_seconds": timeout_seconds,
    }
    issues = [
        Issue(f"/{name}", "must be a whole number")
        for name, value in numbers.items()
        if not value.strip().isdigit()
    ]
    if not issues:
        try:
            context.ai_settings.save(
                AiSettings(
                    enabled=enabled == "on",
                    model=model.strip(),
                    **{name: int(value) for name, value in numbers.items()},
                )
            )
        except ValidationFailed as error:
            issues = error.issues
    if issues:
        return _page(request, admin, issues=issues, status_code=422)
    return redirect(request, "admin/ai", "ai-settings-saved")


@router.post("/admin/ai/key", include_in_schema=False)
def save_key_form(
    request: Request,
    context: Context,
    admin: Admin,
    csrf_token: Annotated[str, Form()] = "",
    api_key: Annotated[str, Form()] = "",
) -> Response:
    check_csrf(request, admin, csrf_token)
    try:
        context.ai_settings.write_key(api_key)
    except ValidationFailed as error:
        return _page(request, admin, issues=error.issues, status_code=422)
    except (OSError, LibraryError):
        return _page(
            request,
            admin,
            issues=[Issue("/api_key", "the key could not be stored on this device")],
            status_code=500,
        )
    return redirect(request, "admin/ai", "ai-key-saved")


@router.post("/admin/ai/key/delete", include_in_schema=False)
def remove_key_form(
    request: Request, context: Context, admin: Admin, csrf_token: Annotated[str, Form()] = ""
) -> Response:
    check_csrf(request, admin, csrf_token)
    context.ai_settings.delete_key()
    return redirect(request, "admin/ai", "ai-key-removed")


@router.post("/admin/ai/test", include_in_schema=False)
def test_connection_form(
    request: Request, context: Context, admin: Admin, csrf_token: Annotated[str, Form()] = ""
) -> Response:
    check_csrf(request, admin, csrf_token)
    return _page(request, admin, test=test_connection(context))
