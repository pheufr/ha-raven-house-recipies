"""AI-assisted recipe import: submit a source, follow progress, review the draft, then save.

Nothing reaches the library until a person saves the reviewed draft.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, File, Form, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from recipe_library.errors import AlreadyExistsError, BadRequestError, Issue, NotFoundError, ValidationFailed
from recipe_library.ingress import Identity
from recipe_library.models.import_job import READY, ImportJob
from recipe_library.services.ai_import.extraction import ImportRefused
from recipe_library.services.ai_import.validation import draft_issues
from recipe_library.web import forms
from recipe_library.web.context import AppContext, get_context, get_identity, redirect, render

Record = dict[str, Any]
Context = Annotated[AppContext, Depends(get_context)]
User = Annotated[Identity | None, Depends(get_identity)]

router = APIRouter()


def _read_uploads(files: list[UploadFile] | None, limit: int) -> list[tuple[str, bytes]]:
    uploads = []
    remaining = limit + 1
    for upload in files or []:
        if not upload.filename:
            continue
        content = upload.file.read(remaining)
        remaining = max(0, remaining - len(content))
        uploads.append((upload.filename, content))
    return uploads


def _submit(
    context: AppContext,
    identity: Identity | None,
    url: str,
    text: str,
    files: list[UploadFile] | None,
    multiple: bool,
) -> ImportJob:
    service = context.ai_import
    limit = context.ai_settings.load().max_upload_bytes
    uploads = _read_uploads(files, limit)
    given = [bool(url.strip()), bool(text.strip()), bool(uploads)]
    if sum(given) != 1:
        raise ImportRefused("Give exactly one source: a web address, a file or pasted text.")
    if url.strip():
        return service.submit_url(url, multiple, identity)
    if text.strip():
        return service.submit_text(text, multiple, identity)
    return service.submit_files(uploads, multiple, identity)


# ---------------------------------------------------------------------- JSON API


@router.get("/api/ai-import/status")
def ai_import_status(context: Context) -> Record:
    """Whether AI import can be used and its limits. Contains nothing secret."""
    status = context.ai_settings.status()
    keys = ("available", "unavailable_reason", "max_upload_mb", "max_pdf_pages")
    return {key: status[key] for key in keys}


@router.post("/api/ai-import/jobs", status_code=202)
def create_import_job(
    context: Context,
    identity: User,
    url: Annotated[str, Form()] = "",
    text: Annotated[str, Form()] = "",
    multiple: Annotated[bool, Form()] = False,
    files: Annotated[list[UploadFile] | None, File()] = None,
) -> Record:
    """Start extracting recipes from one source. Poll the returned job until it is ready or failed."""
    return _submit(context, identity, url, text, files, multiple).as_dict()


@router.get("/api/ai-import/jobs/{job_id}")
def get_import_job(context: Context, job_id: str) -> Record:
    return context.ai_import.get(job_id).as_dict()


@router.post("/api/ai-import/jobs/{job_id}/recipes/{index}/save", status_code=201)
def save_import_draft(
    context: Context,
    identity: User,
    job_id: str,
    index: int,
    recipe: Annotated[Record, Body(embed=True)],
    keep_original: Annotated[bool, Body(embed=True)] = False,
) -> Record:
    """Save a reviewed draft as a new recipe. The body carries the recipe as the reviewer wants it."""
    return context.ai_import.save(job_id, index, recipe, {}, identity, keep_original=keep_original)


@router.delete("/api/ai-import/jobs/{job_id}", status_code=204)
def cancel_import_job(context: Context, job_id: str) -> Response:
    context.ai_import.cancel(job_id)
    return Response(status_code=204)


# ---------------------------------------------------------------------- pages


def _import_page(request: Request, error: str | None = None, status_code: int = 200) -> Response:
    context = get_context(request)
    return render(
        request,
        "import_recipe.html",
        status_code=status_code,
        active="import-recipe",
        ai=context.ai_settings.status(),
        error=error,
    )


@router.get("/import-recipe", include_in_schema=False)
def import_recipe_page(request: Request) -> Response:
    return _import_page(request)


@router.post("/import-recipe", include_in_schema=False)
def start_import(
    request: Request,
    context: Context,
    identity: User,
    url: Annotated[str, Form()] = "",
    text: Annotated[str, Form()] = "",
    multiple: Annotated[str, Form()] = "",
    files: Annotated[list[UploadFile] | None, File()] = None,
) -> Response:
    try:
        job = _submit(context, identity, url, text, files, multiple == "on")
    except BadRequestError as error:
        return _import_page(request, str(error), 400)
    return redirect(request, f"import-recipe/jobs/{job.id}")


def _job_view(job: ImportJob) -> Record:
    drafts = [
        {
            "index": index,
            "title": draft.title,
            "reference": draft.source_reference,
            "ingredients": sum(len(group["items"]) for group in draft.recipe.get("ingredients", [])),
            "steps": sum(len(section["steps"]) for section in draft.recipe.get("instructions", [])),
            "duplicates": len(draft.duplicates),
            "saved_recipe_id": draft.saved_recipe_id,
        }
        for index, draft in enumerate(job.drafts)
    ]
    return {"job": job, "drafts": drafts, "remaining": [d for d in drafts if not d["saved_recipe_id"]]}


@router.get("/import-recipe/jobs/{job_id}", include_in_schema=False)
def import_job_page(request: Request, context: Context, job_id: str) -> Response:
    job = context.ai_import.get(job_id)
    view = _job_view(job)
    if job.status == READY and len(job.drafts) == 1 and view["remaining"]:
        return redirect(request, f"import-recipe/jobs/{job.id}/recipes/0")
    return render(request, "import_job.html", active="import-recipe", **view)


@router.get("/import-recipe/jobs/{job_id}/status", include_in_schema=False)
def import_job_status(request: Request, context: Context, job_id: str) -> Response:
    """Progress fragment polled by the job page. Once the job has finished, tell the page to reload."""
    job = context.ai_import.get(job_id)
    response = render(request, "partials/import_status.html", job=job)
    if job.finished:
        # Relative to the page's <base>, so it is right with or without an Ingress prefix.
        response.headers["HX-Redirect"] = f"import-recipe/jobs/{job.id}"
    return response


def _draft(context: AppContext, job_id: str, index: int) -> tuple[ImportJob, Any]:
    job = context.ai_import.get(job_id)
    if job.status != READY or not 0 <= index < len(job.drafts):
        raise NotFoundError("import", job_id)
    return job, job.drafts[index]


def _draft_state(context: AppContext, job: ImportJob, index: int) -> forms.EditorState:
    """The editor state for a draft, with the review notes attached to the rows they belong to."""
    draft = job.drafts[index]
    state = forms.state_from_recipe(draft.recipe, context.registry.choices)
    state["import_job"], state["import_index"] = job.id, str(index)
    for groups, notes, key in (
        (state["groups"], draft.ingredient_notes, "items"),
        (state["sections"], draft.step_notes, "steps"),
    ):
        for group, group_notes in zip(groups, notes, strict=False):
            for row, note in zip(group[key], group_notes, strict=False):
                row.update(
                    import_original=note.original, import_flags=",".join(note.flags), import_note=note.note
                )
    return state


def render_preview(
    request: Request,
    state: forms.EditorState,
    *,
    issues: list[Issue] | None = None,
    status_code: int = 200,
) -> Response:
    """The review page: the recipe editor filled with the draft, beside the extraction report."""
    context = get_context(request)
    index = int(state["import_index"]) if str(state["import_index"]).isdigit() else -1
    job, draft = _draft(context, state["import_job"], index)
    problems = (
        draft_issues(context.registry, draft.recipe, context.library.paths.root) if issues is None else []
    )
    return render(
        request,
        "ai_import_preview.html",
        status_code=status_code,
        active="import-recipe",
        job=job,
        draft=draft,
        index=index,
        state=state,
        issues=issues or [],
        needs_attention=problems,
        field_notes={
            name: info
            for name, info in draft.provenance.items()
            if info["status"] in {"uncertain", "missing"}
        },
        saved=bool(draft.saved_recipe_id),
        others=len(job.drafts) > 1,
    )


@router.get("/import-recipe/jobs/{job_id}/recipes/{index}", include_in_schema=False)
def import_preview(request: Request, context: Context, job_id: str, index: int) -> Response:
    job, _ = _draft(context, job_id, index)
    return render_preview(request, _draft_state(context, job, index))


def _row_provenance(state: forms.EditorState) -> Record:
    """Review notes as they stand after editing, keyed to the rows that were finally saved."""

    def collect(groups: list[Record], key: str, label: str) -> list[Record]:
        rows = []
        for group in groups:
            for row in group[key]:
                if row.get(label) and (row["import_original"] or row["import_flags"] or row["import_note"]):
                    flags = [flag for flag in row["import_flags"].split(",") if flag]
                    entry = {
                        label: row[label][:200],
                        "original": row["import_original"],
                        "flags": flags,
                        "note": row["import_note"],
                    }
                    rows.append(entry)
        return rows

    return {
        "ingredients": collect(state["groups"], "items", "name"),
        "steps": collect(state["sections"], "steps", "text"),
    }


def _save_draft(request: Request, form: FormData, job_id: str, index: int) -> Response:
    # Imported here because pages.py imports this module for the shared editor.
    from recipe_library.web.routes.pages import attach_photo, uploaded_photo

    context = get_context(request)
    identity = get_identity(request)
    job, draft = _draft(context, job_id, index)
    choices = context.registry.choices
    state = forms.state_from_form(form, choices)
    state["import_job"], state["import_index"] = job.id, str(index)
    recipe, issues = forms.recipe_from_state(state, draft.recipe, choices)
    if issues:
        return render_preview(request, state, issues=issues, status_code=422)
    try:
        recipe["id"] = str(uuid.uuid4())
        photo = uploaded_photo(form, context.settings.max_image_bytes)
        if photo is not None:
            attach_photo(context, recipe, photo)
        saved = context.ai_import.save(
            job_id,
            index,
            recipe,
            _row_provenance(state),
            identity,
            keep_original=form.get("keep_original") == "on",
        )
    except ValidationFailed as error:
        return render_preview(request, state, issues=error.issues, status_code=422)
    except AlreadyExistsError as error:
        return render_preview(request, state, issues=[Issue("", str(error))], status_code=409)
    except BadRequestError as error:
        return render_preview(request, state, issues=[Issue("Photo", str(error))], status_code=400)
    if any(not other.saved_recipe_id for position, other in enumerate(job.drafts) if position != index):
        return redirect(request, f"import-recipe/jobs/{job_id}", "imported-more")
    return redirect(request, f"recipes/{saved['id']}", "imported")


@router.post("/import-recipe/jobs/{job_id}/recipes/{index}", include_in_schema=False)
async def save_import(request: Request, job_id: str, index: int) -> Response:
    form = await request.form()
    return await run_in_threadpool(_save_draft, request, form, job_id, index)


@router.post("/import-recipe/jobs/{job_id}/cancel", include_in_schema=False)
def cancel_import(request: Request, context: Context, job_id: str) -> Response:
    context.ai_import.cancel(job_id)
    return redirect(request, "import-recipe", "import-cancelled")
