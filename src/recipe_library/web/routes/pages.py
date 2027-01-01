"""Server-rendered pages. Forms post, the server redirects, and HTMX swaps in the part that changed."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUploadFile

from recipe_library.errors import (
    BadRequestError,
    Issue,
    LibraryError,
    NotFoundError,
    RevisionConflict,
    ValidationFailed,
)
from recipe_library.ingress import Identity
from recipe_library.models.queries import SORT_OPTIONS, STATUS_FILTERS, RecipeQuery
from recipe_library.services import backup
from recipe_library.services.health import library_health
from recipe_library.services.library import IMAGE_MEDIA_TYPES, utc_now
from recipe_library.services.scaling import parse_number, scale_factor, scale_recipe
from recipe_library.services.validation import is_date
from recipe_library.web import forms
from recipe_library.web.context import AppContext, get_context, get_identity, redirect, render
from recipe_library.web.routes import ai_import
from recipe_library.web.routes.api import restore_source, stage_restore_upload

Record = dict[str, Any]
Context = Annotated[AppContext, Depends(get_context)]
User = Annotated[Identity | None, Depends(get_identity)]

router = APIRouter(include_in_schema=False)


# ---------------------------------------------------------------------- home and recipe index


@router.get("/")
def home(request: Request, context: Context) -> Response:
    library = context.library
    recent = library.list_recipes(RecipeQuery(sort="updated", limit=8))
    return render(request, "home.html", active="home", recent=recent, total=len(library.list_recipes()))


@router.get("/recipes")
def recipe_index(
    request: Request,
    context: Context,
    q: str = "",
    category: str = "",
    tag: str = "",
    course: str = "",
    dietary: Annotated[list[str] | None, Query()] = None,
    status: str = "current",
    sort: str = "name",
) -> Response:
    query = RecipeQuery(
        text=q,
        category=category,
        tag=tag,
        course=course,
        dietary=tuple(dietary or ()),
        status=status if status in STATUS_FILTERS else "current",
        sort=sort if sort in SORT_OPTIONS else "name",
    )
    return render(
        request,
        "recipes.html",
        active="recipes",
        query=query,
        recipes=context.library.list_recipes(query),
        facets=context.library.facets(),
        sort_options=SORT_OPTIONS,
        status_filters=STATUS_FILTERS,
    )


# ---------------------------------------------------------------------- recipe editor


def _editor(
    request: Request,
    state: forms.EditorState,
    *,
    issues: list[Issue] | None = None,
    conflict: RevisionConflict | None = None,
    status_code: int = 200,
) -> Response:
    context = get_context(request)
    conflict_info = None
    if conflict is not None:
        metadata = conflict.current["metadata"]
        conflict_info = {
            "revision": metadata["revision"],
            "updated_by": context.library.member_label(metadata.get("updated_by")),
            "updated_at": metadata["updated_at"],
            "copy_path": conflict.conflict_copy,
        }
    return render(
        request,
        "recipe_form.html",
        status_code=status_code,
        active="recipes",
        state=state,
        issues=issues or [],
        conflict=conflict_info,
    )


@router.get("/recipes/new")
def new_recipe(request: Request, context: Context) -> Response:
    return _editor(request, forms.blank_state(context.registry.choices))


@router.post("/recipes/editor")
async def editor_operation(request: Request, context: Context) -> Response:
    """Add, remove or move a row in the editor and send the form back. Nothing is saved."""
    form = await request.form()
    state = forms.state_from_form(form, context.registry.choices)
    operation = form.get("op")
    if isinstance(operation, str):
        forms.apply_operation(state, operation)
    if state["import_job"]:
        # The same editor is used to review an import; keep the reviewer on that page.
        return ai_import.render_preview(request, state)
    return _editor(request, state)


def uploaded_photo(form: FormData, limit: int) -> bytes | None:
    upload = form.get("photo")
    if not isinstance(upload, StarletteUploadFile) or not upload.filename:
        return None
    content = upload.file.read(limit + 1)
    return content or None


def attach_photo(context: AppContext, recipe: Record, content: bytes) -> None:
    path = context.library.store_image(recipe["id"], content)
    media = dict(recipe.get("media") or {})
    media["primary_image"] = path
    images = list(media.get("images") or [])
    if not any(image.get("path") == path for image in images):
        images.append({"path": path, "role": "primary"})
    media["images"] = images
    recipe["media"] = media


def _save_recipe(request: Request, form: FormData, recipe_id: str | None) -> Response:
    context = get_context(request)
    identity = get_identity(request)
    library = context.library
    choices = context.registry.choices
    state = forms.state_from_form(form, choices)
    base = library.get_recipe(recipe_id) if recipe_id else None
    recipe, issues = forms.recipe_from_state(state, base, choices)
    if issues:
        return _editor(request, state, issues=issues, status_code=422)

    for note in recipe.get("notes", []):
        if "created_at" not in note:
            note["created_at"] = utc_now()
            if identity is not None:
                note.setdefault("author", identity.user_id)
    try:
        recipe.setdefault("id", str(uuid.uuid4()))
        photo = uploaded_photo(form, context.settings.max_image_bytes)
        if photo is not None:
            attach_photo(context, recipe, photo)
        if recipe_id is None:
            saved = library.create_recipe(recipe, identity)
            return redirect(request, f"recipes/{saved['id']}", "created")
        expected = int(state["expected_revision"]) if state["expected_revision"].isdigit() else None
        library.update_recipe(recipe_id, recipe, expected, identity)
        return redirect(request, f"recipes/{recipe_id}", "saved")
    except ValidationFailed as error:
        return _editor(request, state, issues=error.issues, status_code=422)
    except BadRequestError as error:
        return _editor(request, state, issues=[Issue("Photo", str(error))], status_code=400)
    except RevisionConflict as error:
        # Saving again is now a deliberate choice to replace the newer revision.
        state["expected_revision"] = str(error.current["metadata"]["revision"])
        return _editor(request, state, conflict=error, status_code=409)


@router.post("/recipes")
async def create_recipe(request: Request) -> Response:
    form = await request.form()
    return await run_in_threadpool(_save_recipe, request, form, None)


@router.get("/recipes/{recipe_id}/edit")
def edit_recipe(request: Request, context: Context, recipe_id: str) -> Response:
    recipe = context.library.get_recipe(recipe_id)
    return _editor(request, forms.state_from_recipe(recipe, context.registry.choices))


@router.post("/recipes/{recipe_id}")
async def update_recipe(request: Request, recipe_id: str) -> Response:
    form = await request.form()
    return await run_in_threadpool(_save_recipe, request, form, recipe_id)


@router.post("/recipes/{recipe_id}/archive")
def archive_recipe(request: Request, context: Context, identity: User, recipe_id: str) -> Response:
    context.library.set_recipe_status(recipe_id, "archived", identity)
    return redirect(request, f"recipes/{recipe_id}", "archived")


@router.post("/recipes/{recipe_id}/restore")
def restore_recipe(request: Request, context: Context, identity: User, recipe_id: str) -> Response:
    context.library.set_recipe_status(recipe_id, "active", identity)
    return redirect(request, f"recipes/{recipe_id}", "restored")


# ---------------------------------------------------------------------- recipe detail and cooking mode


def _scaled(recipe: Record, servings: str) -> tuple[Record, str | None]:
    """Scale to the requested yield; fall back to the written recipe when the request makes no sense."""
    target = parse_number(servings) if servings.strip() else None
    try:
        return scale_recipe(recipe, scale_factor(recipe, servings=target)), None
    except (BadRequestError, ZeroDivisionError):
        return scale_recipe(
            recipe, 1.0
        ), "That amount cannot be used for scaling, so the recipe is shown as written."


@router.get("/recipes/{recipe_id}")
def recipe_detail(request: Request, context: Context, recipe_id: str, servings: str = "") -> Response:
    recipe = context.library.get_recipe(recipe_id)
    scaled, scale_error = _scaled(recipe, servings)
    return render(
        request, "recipe.html", active="recipes", recipe=recipe, scaled=scaled, scale_error=scale_error
    )


@router.get("/recipes/{recipe_id}/cook")
def cooking_mode(request: Request, context: Context, recipe_id: str, servings: str = "") -> Response:
    recipe = context.library.get_recipe(recipe_id)
    scaled, _ = _scaled(recipe, servings)
    by_ingredient_id = {
        item["ingredient_id"]: item
        for group in scaled["ingredients"]
        for item in group["items"]
        if item.get("ingredient_id")
    }
    steps = []
    for section in recipe["instructions"]:
        for step in section["steps"]:
            used = [
                by_ingredient_id[ref] for ref in step.get("ingredient_refs", []) if ref in by_ingredient_id
            ]
            steps.append({**step, "section": section["name"], "ingredients": used})
    return render(request, "cook.html", active="recipes", recipe=recipe, scaled=scaled, steps=steps)


@router.get("/media/{path:path}")
def media(context: Context, path: str) -> FileResponse:
    file = context.library.media_file(path)
    media_type = IMAGE_MEDIA_TYPES[file.suffix.lower().lstrip(".")]
    return FileResponse(file, media_type=media_type, headers={"cache-control": "private, max-age=3600"})


# ---------------------------------------------------------------------- meal planner


def _week(anchor: dt.date) -> list[str]:
    monday = anchor - dt.timedelta(days=anchor.weekday())
    return [(monday + dt.timedelta(days=offset)).isoformat() for offset in range(7)]


def _planner_url(plan_id: str, date: str, view: str) -> str:
    return f"planner?plan={plan_id}&date={date}&view={view}"


@router.get("/planner")
def planner(
    request: Request, context: Context, plan: str = "", date: str = "", view: str = "week"
) -> Response:
    library = context.library
    plans = sorted(library.list_plans(), key=lambda p: p["name"].casefold())
    selected = next((p for p in plans if p["id"] == plan), plans[0] if plans else None)
    today = dt.date.today()
    anchor = dt.date.fromisoformat(date) if is_date(date) else today
    days = _week(anchor)
    view = view if view in {"week", "list"} else "week"

    names = {summary["id"]: summary["name"] for summary in library.list_recipes(RecipeQuery(status="all"))}
    entries = []
    for index, entry in enumerate(selected["entries"] if selected else []):
        title = entry.get("title_override") or names.get(entry.get("recipe_id", ""))
        missing = bool(entry.get("recipe_id")) and entry["recipe_id"] not in names
        entries.append({**entry, "index": index, "title": title or "Untitled", "missing": missing})
    if view == "week":
        shown_days = [{"date": day, "entries": [e for e in entries if e["date"] == day]} for day in days]
    else:
        dates = sorted({entry["date"] for entry in entries})
        shown_days = [{"date": day, "entries": [e for e in entries if e["date"] == day]} for day in dates]

    return render(
        request,
        "planner.html",
        active="planner",
        plans=plans,
        plan=selected,
        view=view,
        anchor=anchor.isoformat(),
        today=today.isoformat(),
        week_start=days[0],
        week_end=days[-1],
        previous_week=(anchor - dt.timedelta(days=7)).isoformat(),
        next_week=(anchor + dt.timedelta(days=7)).isoformat(),
        days=shown_days,
        recipes=library.list_recipes(),
    )


@router.post("/planner/plans")
def create_plan(
    request: Request, context: Context, identity: User, name: Annotated[str, Form()] = ""
) -> Response:
    plan = context.library.create_plan({"name": name.strip() or "Meal plan"}, identity)
    return redirect(request, f"planner?plan={plan['id']}", "plan-created")


@router.post("/planner/{plan_id}/rename")
def rename_plan(
    request: Request, context: Context, identity: User, plan_id: str, name: Annotated[str, Form()] = ""
) -> Response:
    if name.strip():
        context.library.change_plan(plan_id, lambda plan: {**plan, "name": name.strip()}, identity)
    return redirect(request, f"planner?plan={plan_id}", "plan-renamed")


@router.post("/planner/{plan_id}/delete")
def delete_plan(request: Request, context: Context, plan_id: str) -> Response:
    context.library.delete_plan(plan_id)
    return redirect(request, "planner", "plan-deleted")


@router.post("/planner/{plan_id}/entries")
def add_plan_entry(
    request: Request,
    context: Context,
    identity: User,
    plan_id: str,
    date: Annotated[str, Form()],
    meal: Annotated[str, Form()],
    recipe_id: Annotated[str, Form()] = "",
    servings: Annotated[str, Form()] = "",
    title_override: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    view: Annotated[str, Form()] = "week",
) -> Response:
    entry: Record = {"date": date, "meal": meal}
    if recipe_id:
        entry["recipe_id"] = recipe_id
    if servings.strip():
        planned = parse_number(servings)
        if planned is None or planned <= 0:
            raise ValidationFailed([Issue("/servings", f"“{servings}” is not a number of servings")])
        entry["servings"] = planned
    if title_override.strip():
        entry["title_override"] = title_override.strip()
    if notes.strip():
        entry["notes"] = notes.strip()
    if "recipe_id" not in entry and "title_override" not in entry:
        raise ValidationFailed([Issue("", "choose a recipe or type what you are having")])

    def change(plan: Record) -> Record:
        plan["entries"].append(entry)
        return plan

    context.library.change_plan(plan_id, change, identity)
    return redirect(request, _planner_url(plan_id, date if is_date(date) else "", view))


@router.post("/planner/{plan_id}/entries/{index}/delete")
def delete_plan_entry(
    request: Request,
    context: Context,
    identity: User,
    plan_id: str,
    index: int,
    date: Annotated[str, Form()],
    meal: Annotated[str, Form()],
    view: Annotated[str, Form()] = "week",
) -> Response:
    notice = None

    def change(plan: Record) -> Record:
        nonlocal notice
        entries = plan["entries"]
        # Entries are addressed by position, so make sure it is still the one the user saw.
        if 0 <= index < len(entries) and entries[index]["date"] == date and entries[index]["meal"] == meal:
            del entries[index]
        else:
            notice = "changed-elsewhere"
        return plan

    context.library.change_plan(plan_id, change, identity)
    return redirect(request, _planner_url(plan_id, date if is_date(date) else "", view), notice)


# ---------------------------------------------------------------------- shopping lists


@router.get("/shopping")
def shopping_lists(request: Request, context: Context) -> Response:
    days = _week(dt.date.today())
    return render(
        request,
        "shopping.html",
        active="shopping",
        lists=context.library.list_shopping_lists(),
        plans=sorted(context.library.list_plans(), key=lambda p: p["name"].casefold()),
        week_start=days[0],
        week_end=days[-1],
    )


def _shopping_page(request: Request, shopping_list: Record, warnings: list[str] | None = None) -> Response:
    library = get_context(request).library
    names = {summary["id"]: summary["name"] for summary in library.list_recipes(RecipeQuery(status="all"))}
    items = [
        {**item, "index": index, "recipes": [names[r] for r in item.get("recipe_ids", []) if r in names]}
        for index, item in enumerate(shopping_list["items"])
    ]
    plan_name = None
    if shopping_list.get("source_meal_plan_id"):
        try:
            plan_name = library.get_plan(shopping_list["source_meal_plan_id"])["name"]
        except NotFoundError:
            plan_name = None
    return render(
        request,
        "shopping_list.html",
        active="shopping",
        shopping_list=shopping_list,
        items=items,
        remaining=sum(1 for item in items if not item["checked"]),
        stale=library.shopping_list_staleness(shopping_list),
        plan_name=plan_name,
        warnings=warnings or [],
    )


@router.post("/shopping")
def create_shopping_list(
    request: Request,
    context: Context,
    identity: User,
    plan_id: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    start_date: Annotated[str, Form()] = "",
    end_date: Annotated[str, Form()] = "",
) -> Response:
    if not plan_id:
        created = context.library.create_shopping_list({"name": name.strip() or "Shopping list"}, identity)
        return redirect(request, f"shopping/{created['id']}", "list-created")
    created, warnings = context.library.create_shopping_list_from_plan(
        plan_id, identity, name=name.strip() or None, start_date=start_date or None, end_date=end_date or None
    )
    if warnings:
        return _shopping_page(request, created, warnings)
    return redirect(request, f"shopping/{created['id']}", "list-created")


@router.get("/shopping/{list_id}")
def shopping_list_detail(request: Request, context: Context, list_id: str) -> Response:
    return _shopping_page(request, context.library.get_shopping_list(list_id))


def _item_fields(name: str, quantity: str, unit: str, aisle: str, notes: str) -> Record:
    if not name.strip():
        raise ValidationFailed([Issue("/name", "an item needs a name")])
    fields: Record = {"name": name.strip()}
    if quantity.strip():
        amount = parse_number(quantity)
        if amount is None:
            raise ValidationFailed([Issue("/quantity", f"“{quantity}” is not a number")])
        fields["quantity"] = amount
    for key, value in (("unit", unit), ("aisle", aisle), ("notes", notes)):
        if value.strip():
            fields[key] = value.strip()
    return fields


@router.post("/shopping/{list_id}/items")
def add_shopping_item(
    request: Request,
    context: Context,
    identity: User,
    list_id: str,
    name: Annotated[str, Form()] = "",
    quantity: Annotated[str, Form()] = "",
    unit: Annotated[str, Form()] = "",
    aisle: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
) -> Response:
    item = {**_item_fields(name, quantity, unit, aisle, notes), "checked": False}

    def change(shopping_list: Record) -> Record:
        shopping_list["items"].append(item)
        return shopping_list

    context.library.change_shopping_list(list_id, change, identity)
    return redirect(request, f"shopping/{list_id}")


def _change_item(request: Request, list_id: str, index: int, expected_name: str, update: Any) -> Response:
    """Change one item by position, but only if it is still the item the user was looking at."""
    context = get_context(request)
    notice = None

    def change(shopping_list: Record) -> Record:
        nonlocal notice
        items = shopping_list["items"]
        if 0 <= index < len(items) and items[index]["name"] == expected_name:
            update(items, index)
        else:
            notice = "changed-elsewhere"
        return shopping_list

    context.library.change_shopping_list(list_id, change, get_identity(request))
    return redirect(request, f"shopping/{list_id}", notice)


@router.post("/shopping/{list_id}/items/{index}/toggle")
def toggle_shopping_item(
    request: Request, list_id: str, index: int, expected_name: Annotated[str, Form()] = ""
) -> Response:
    def update(items: list[Record], position: int) -> None:
        items[position]["checked"] = not items[position]["checked"]

    return _change_item(request, list_id, index, expected_name, update)


@router.post("/shopping/{list_id}/items/{index}/delete")
def delete_shopping_item(
    request: Request, list_id: str, index: int, expected_name: Annotated[str, Form()] = ""
) -> Response:
    def update(items: list[Record], position: int) -> None:
        del items[position]

    return _change_item(request, list_id, index, expected_name, update)


@router.post("/shopping/{list_id}/items/{index}")
def edit_shopping_item(
    request: Request,
    list_id: str,
    index: int,
    expected_name: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    quantity: Annotated[str, Form()] = "",
    unit: Annotated[str, Form()] = "",
    aisle: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
) -> Response:
    fields = _item_fields(name, quantity, unit, aisle, notes)

    def update(items: list[Record], position: int) -> None:
        kept = {
            k: v
            for k, v in items[position].items()
            if k not in {"name", "quantity", "unit", "aisle", "notes"}
        }
        items[position] = {**kept, **fields}

    return _change_item(request, list_id, index, expected_name, update)


@router.post("/shopping/{list_id}/rename")
def rename_shopping_list(
    request: Request, context: Context, identity: User, list_id: str, name: Annotated[str, Form()] = ""
) -> Response:
    if name.strip():
        context.library.change_shopping_list(
            list_id, lambda record: {**record, "name": name.strip()}, identity
        )
    return redirect(request, f"shopping/{list_id}")


@router.post("/shopping/{list_id}/regenerate")
def regenerate_shopping_list(request: Request, context: Context, identity: User, list_id: str) -> Response:
    regenerated, warnings = context.library.regenerate_shopping_list(list_id, identity)
    if warnings:
        return _shopping_page(request, regenerated, warnings)
    return redirect(request, f"shopping/{list_id}", "list-regenerated")


@router.post("/shopping/{list_id}/delete")
def delete_shopping_list(request: Request, context: Context, list_id: str) -> Response:
    context.library.delete_shopping_list(list_id)
    return redirect(request, "shopping", "list-deleted")


# ---------------------------------------------------------------------- import / export


def _import_page(request: Request, error: str | None = None, status_code: int = 200) -> Response:
    context = get_context(request)
    return render(
        request,
        "import.html",
        status_code=status_code,
        active="import",
        formats=context.transfers.capabilities(),
        error=error,
    )


@router.get("/import")
def import_page(request: Request) -> Response:
    return _import_page(request)


@router.post("/import/preview")
def import_preview(
    request: Request,
    context: Context,
    file: Annotated[UploadFile | None, File()] = None,
    adapter: Annotated[str, Form()] = "",
) -> Response:
    if file is None or not file.filename:
        return _import_page(request, "Choose a file to import.", 400)
    try:
        preview = context.transfers.start_preview(file.filename, file.file, adapter or None)
    except LibraryError as error:
        return _import_page(request, str(error), 400)
    return render(request, "import_preview.html", active="import", preview=preview)


@router.post("/import/commit")
async def import_commit(request: Request, context: Context, identity: User) -> Response:
    form = await request.form()
    import_id = form.get("import_id")
    decisions = {
        int(key.removeprefix("decision_")): value
        for key, value in form.items()
        if key.startswith("decision_") and key.removeprefix("decision_").isdigit() and isinstance(value, str)
    }
    if not isinstance(import_id, str):
        raise BadRequestError("the import to confirm is missing")
    result = await run_in_threadpool(context.transfers.commit, import_id, decisions, identity)
    return render(request, "import_result.html", active="import", result=result)


# ---------------------------------------------------------------------- settings, backup, restore


@router.get("/settings")
def settings_page(request: Request, context: Context) -> Response:
    return render(
        request,
        "settings.html",
        active="settings",
        health=library_health(context.library),
        backups=backup.list_backups(context.settings),
    )


@router.post("/settings/reindex")
def reindex(request: Request, context: Context) -> Response:
    context.library.sync(force=True)
    return redirect(request, "settings", "reindexed")


@router.post("/settings/backups")
def create_backup(request: Request, context: Context) -> Response:
    backup.create_backup(context.library)
    return redirect(request, "settings", "backup-created")


@router.post("/settings/backups/{name}/delete")
def delete_backup(request: Request, context: Context, name: str) -> Response:
    backup.delete_backup(context.settings, name)
    return redirect(request, "settings", "backup-deleted")


@router.post("/settings/restore/preview")
def restore_preview(
    request: Request,
    context: Context,
    file: Annotated[UploadFile | None, File()] = None,
    backup_name: Annotated[str, Form(alias="backup")] = "",
) -> Response:
    uploaded = file is not None and bool(file.filename)
    token = stage_restore_upload(context, file) if uploaded and file is not None else None
    path = restore_source(context, token, backup_name or None)
    report = backup.inspect_archive(path, context.registry, max_bytes=context.settings.max_restore_bytes)
    return render(
        request,
        "restore_preview.html",
        active="settings",
        report=report.as_dict(),
        token=token or "",
        backup_name="" if token else backup_name,
        source_label=(file.filename if uploaded and file is not None else backup_name),
        current=library_health(context.library)["counts"],
    )


@router.post("/settings/restore/commit")
def restore_commit(
    request: Request,
    context: Context,
    token: Annotated[str, Form()] = "",
    backup_name: Annotated[str, Form(alias="backup")] = "",
    confirm: Annotated[str, Form()] = "",
) -> Response:
    if confirm != "on":
        raise BadRequestError("tick the box to confirm that the current library should be replaced")
    path = restore_source(context, token or None, backup_name or None)
    backup.restore_archive(path, context.library)
    if token:
        path.unlink(missing_ok=True)
    return redirect(request, "settings", "restored-library")
