"""JSON API. Canonical records go in and out exactly as they are stored on disk."""

from __future__ import annotations

import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, File, Form, Query, Response, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from recipe_library import __version__
from recipe_library.errors import BadRequestError, Issue, NotFoundError, ValidationFailed
from recipe_library.ingress import Identity
from recipe_library.models.api import (
    ImportCommitRequest,
    RestoreCommitRequest,
    ScalePreviewRequest,
    ShoppingListFromPlanRequest,
)
from recipe_library.models.queries import SORT_OPTIONS, STATUS_FILTERS, RecipeQuery
from recipe_library.services import backup
from recipe_library.services.health import library_health
from recipe_library.services.import_export.service import copy_limited
from recipe_library.services.scaling import scale_factor, scale_recipe
from recipe_library.web.context import AppContext, get_context, get_identity

Record = dict[str, Any]
Context = Annotated[AppContext, Depends(get_context)]
User = Annotated[Identity | None, Depends(get_identity)]

router = APIRouter()
_RESTORE_TOKEN = re.compile(r"^[0-9a-f]{32}$")


@router.get("/health")
def health() -> Record:
    return {"status": "ok", "version": __version__}


@router.get("/api/me")
def me(identity: User) -> Record:
    """Who Home Assistant says is making this request. `user` is null when no identity was supplied."""
    if identity is None:
        return {"authenticated": False, "user": None}
    return {
        "authenticated": True,
        "user": {"id": identity.user_id, "name": identity.username, "display_name": identity.display_name},
    }


# ---------------------------------------------------------------------- recipes


def _expected_revision(body: Record) -> int:
    metadata = body.get("metadata")
    revision = metadata.get("revision") if isinstance(metadata, dict) else None
    if isinstance(revision, bool) or not isinstance(revision, int):
        raise ValidationFailed(
            [
                Issue(
                    "/metadata/revision",
                    "send the revision you are editing; it is how conflicting edits are detected",
                )
            ]
        )
    return revision


@router.get("/api/recipes")
def list_recipes(
    context: Context,
    q: str = "",
    category: str = "",
    tag: str = "",
    course: str = "",
    dietary: Annotated[list[str] | None, Query()] = None,
    status: str = "current",
    sort: str = "name",
    limit: Annotated[int | None, Query(ge=1, le=1000)] = None,
) -> Record:
    if sort not in SORT_OPTIONS:
        raise BadRequestError(f"sort must be one of: {', '.join(SORT_OPTIONS)}")
    if status not in STATUS_FILTERS:
        raise BadRequestError(f"status must be one of: {', '.join(STATUS_FILTERS)}")
    query = RecipeQuery(
        text=q,
        category=category,
        tag=tag,
        course=course,
        dietary=tuple(dietary or ()),
        status=status,
        sort=sort,
        limit=limit,
    )
    recipes = context.library.list_recipes(query)
    return {"count": len(recipes), "recipes": recipes}


@router.post("/api/recipes", status_code=201)
def create_recipe(context: Context, identity: User, body: Annotated[Record, Body()]) -> Record:
    return context.library.create_recipe(body, identity)


@router.get("/api/recipes/{recipe_id}")
def get_recipe(context: Context, recipe_id: str) -> Record:
    return context.library.get_recipe(recipe_id)


@router.put("/api/recipes/{recipe_id}")
def update_recipe(
    context: Context, identity: User, recipe_id: str, body: Annotated[Record, Body()]
) -> Record:
    """Replace a recipe. `metadata.revision` must be the revision the edit was based on, else 409."""
    return context.library.update_recipe(recipe_id, body, _expected_revision(body), identity)


@router.post("/api/recipes/{recipe_id}/archive")
def archive_recipe(context: Context, identity: User, recipe_id: str) -> Record:
    return context.library.set_recipe_status(recipe_id, "archived", identity)


@router.post("/api/recipes/{recipe_id}/restore")
def restore_recipe(context: Context, identity: User, recipe_id: str) -> Record:
    return context.library.set_recipe_status(recipe_id, "active", identity)


@router.post("/api/recipes/{recipe_id}/scale-preview")
def scale_preview(context: Context, recipe_id: str, body: ScalePreviewRequest) -> Record:
    recipe = context.library.get_recipe(recipe_id)
    return scale_recipe(recipe, scale_factor(recipe, servings=body.servings, factor=body.factor))


@router.post("/api/recipes/{recipe_id}/image")
def upload_recipe_image(
    context: Context, identity: User, recipe_id: str, file: Annotated[UploadFile, File()]
) -> Record:
    """Attach a photo and make it the recipe's primary image."""
    library = context.library
    with library.lock:
        recipe = library.get_recipe(recipe_id)
        path = library.store_image(recipe_id, file.file.read(context.settings.max_image_bytes + 1))
        media = dict(recipe.get("media") or {})
        media["primary_image"] = path
        images = list(media.get("images") or [])
        if not any(image.get("path") == path for image in images):
            images.append({"path": path, "role": "primary"})
        media["images"] = images
        return library.update_recipe(
            recipe_id, {**recipe, "media": media}, recipe["metadata"]["revision"], identity
        )


# ---------------------------------------------------------------------- meal plans


def _expected_updated_at(body: Record) -> str | None:
    metadata = body.get("metadata")
    value = metadata.get("updated_at") if isinstance(metadata, dict) else None
    return value if isinstance(value, str) else None


@router.get("/api/plans")
def list_plans(context: Context) -> Record:
    plans = context.library.list_plans()
    return {"count": len(plans), "plans": plans}


@router.post("/api/plans", status_code=201)
def create_plan(context: Context, identity: User, body: Annotated[Record, Body()]) -> Record:
    return context.library.create_plan(body, identity)


@router.get("/api/plans/{plan_id}")
def get_plan(context: Context, plan_id: str) -> Record:
    return context.library.get_plan(plan_id)


@router.put("/api/plans/{plan_id}")
def update_plan(context: Context, identity: User, plan_id: str, body: Annotated[Record, Body()]) -> Record:
    """Replace a plan. When `metadata.updated_at` is sent it must match the stored value, else 409."""
    return context.library.update_plan(plan_id, body, identity, _expected_updated_at(body))


@router.delete("/api/plans/{plan_id}", status_code=204)
def delete_plan(context: Context, plan_id: str) -> Response:
    context.library.delete_plan(plan_id)
    return Response(status_code=204)


# ---------------------------------------------------------------------- shopping lists


@router.get("/api/shopping-lists")
def list_shopping_lists(context: Context) -> Record:
    lists = context.library.list_shopping_lists()
    return {"count": len(lists), "shopping_lists": lists}


@router.post("/api/shopping-lists", status_code=201)
def create_shopping_list(context: Context, identity: User, body: Annotated[Record, Body()]) -> Record:
    return context.library.create_shopping_list(body, identity)


@router.post("/api/shopping-lists/from-plan", status_code=201)
def create_shopping_list_from_plan(
    context: Context, identity: User, body: ShoppingListFromPlanRequest
) -> Record:
    """Snapshot the plan's ingredients, scaled to the planned servings, into a new list."""
    shopping_list, warnings = context.library.create_shopping_list_from_plan(
        body.plan_id, identity, name=body.name, start_date=body.start_date, end_date=body.end_date
    )
    return {"shopping_list": shopping_list, "warnings": warnings}


@router.get("/api/shopping-lists/{list_id}")
def get_shopping_list(context: Context, list_id: str) -> Record:
    return context.library.get_shopping_list(list_id)


@router.put("/api/shopping-lists/{list_id}")
def update_shopping_list(
    context: Context, identity: User, list_id: str, body: Annotated[Record, Body()]
) -> Record:
    return context.library.update_shopping_list(list_id, body, identity, _expected_updated_at(body))


@router.post("/api/shopping-lists/{list_id}/regenerate")
def regenerate_shopping_list(context: Context, identity: User, list_id: str) -> Record:
    shopping_list, warnings = context.library.regenerate_shopping_list(list_id, identity)
    return {"shopping_list": shopping_list, "warnings": warnings}


@router.delete("/api/shopping-lists/{list_id}", status_code=204)
def delete_shopping_list(context: Context, list_id: str) -> Response:
    context.library.delete_shopping_list(list_id)
    return Response(status_code=204)


# ---------------------------------------------------------------------- import / export


@router.get("/api/import/formats")
def import_formats(context: Context) -> Record:
    return {"formats": context.transfers.capabilities()}


@router.post("/api/import/preview")
def import_preview(
    context: Context, file: Annotated[UploadFile, File()], adapter: Annotated[str | None, Form()] = None
) -> Record:
    """Report what importing the file would do. Nothing is written until /api/import/commit."""
    return context.transfers.start_preview(file.filename or "upload", file.file, adapter or None)


@router.post("/api/import/commit")
def import_commit(context: Context, identity: User, body: ImportCommitRequest) -> Record:
    return context.transfers.commit(body.import_id, body.decisions, identity)


@router.get("/api/export/recipe/{recipe_id}")
def export_recipe(context: Context, recipe_id: str, format: str = "canonical") -> Response:
    exported = context.transfers.export_recipe(recipe_id, format)
    headers = {"content-disposition": f'attachment; filename="{exported.filename}"'}
    return Response(exported.content, media_type=exported.media_type, headers=headers)


def _temporary_archive(context: AppContext) -> Path:
    folder = context.settings.cache_dir / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="library-", suffix=".zip", dir=folder)
    os.close(handle)
    return Path(name)


@router.get("/api/export/library.zip")
def export_library(context: Context) -> FileResponse:
    """Download the whole library: canonical files, media, schemas, manifest and export timestamp."""
    target = _temporary_archive(context)
    try:
        info = backup.write_archive(context.library, target)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    stamp = re.sub(r"[^0-9]", "", info["exported_at"])[:14]
    return FileResponse(
        target,
        media_type="application/zip",
        filename=f"recipe-library-{stamp}.zip",
        background=BackgroundTask(target.unlink, missing_ok=True),
    )


# ---------------------------------------------------------------------- settings, backup, restore


@router.get("/api/settings/health")
def settings_health(context: Context) -> Record:
    return library_health(context.library)


@router.post("/api/settings/reindex")
def reindex(context: Context) -> Record:
    """Rebuild the search index and manifest from the recipe files."""
    context.library.sync(force=True)
    return library_health(context.library)


@router.get("/api/backups")
def list_backups(context: Context) -> Record:
    return {"backups": backup.list_backups(context.settings)}


@router.post("/api/backups", status_code=201)
def create_backup(context: Context) -> Record:
    return backup.create_backup(context.library)


@router.get("/api/backups/{name}")
def download_backup(context: Context, name: str) -> FileResponse:
    return FileResponse(
        backup.backup_path(context.settings, name), media_type="application/zip", filename=name
    )


@router.delete("/api/backups/{name}", status_code=204)
def delete_backup(context: Context, name: str) -> Response:
    backup.delete_backup(context.settings, name)
    return Response(status_code=204)


def restore_upload_path(context: AppContext, token: str) -> Path:
    path = context.settings.cache_dir / "restore" / f"{token}.zip"
    if not _RESTORE_TOKEN.match(token) or not path.is_file():
        raise NotFoundError("restore upload", token)
    return path


def stage_restore_upload(context: AppContext, upload: UploadFile) -> str:
    folder = context.settings.cache_dir / "restore"
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob("*.zip"):
        stale.unlink(missing_ok=True)
    token = uuid.uuid4().hex
    copy_limited(upload.file, folder / f"{token}.zip", context.settings.max_restore_bytes)
    return token


def restore_source(context: AppContext, token: str | None, backup_name: str | None) -> Path:
    if bool(token) == bool(backup_name):
        raise BadRequestError("name exactly one restore source: an uploaded archive or an existing backup")
    if token:
        return restore_upload_path(context, token)
    return backup.backup_path(context.settings, backup_name or "")


@router.post("/api/restore/preview")
def restore_preview(
    context: Context,
    file: Annotated[UploadFile | None, File()] = None,
    backup_name: Annotated[str | None, Form(alias="backup")] = None,
) -> Record:
    """Validate an archive in full and report what a restore would bring in. Changes nothing."""
    token = stage_restore_upload(context, file) if file is not None else None
    path = restore_source(context, token, backup_name)
    report = backup.inspect_archive(path, context.registry, max_bytes=context.settings.max_restore_bytes)
    return {"token": token, "backup": backup_name if token is None else None, "report": report.as_dict()}


@router.post("/api/restore/commit")
def restore_commit(context: Context, body: RestoreCommitRequest) -> Record:
    """Replace the library with a previously previewed archive. Requires `confirm: true`."""
    if not body.confirm:
        raise BadRequestError("restoring replaces the whole library; send confirm: true to proceed")
    path = restore_source(context, body.token, body.backup)
    result = backup.restore_archive(path, context.library)
    if body.token:
        path.unlink(missing_ok=True)
    return result
