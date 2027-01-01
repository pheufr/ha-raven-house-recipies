"""The household library: recipes, meal plans and shopping lists on top of the canonical files.

All writes go through here so that every change is validated, attributed, revision-checked,
written atomically and reflected in the manifest and the search index.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import logging
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from recipe_library.config import Settings
from recipe_library.errors import (
    AlreadyExistsError,
    BadRequestError,
    Issue,
    NotFoundError,
    RevisionConflict,
    StaleDocumentError,
    UnsafePathError,
    ValidationFailed,
)
from recipe_library.ingress import Identity
from recipe_library.models.queries import RecipeQuery
from recipe_library.repositories.documents import DocumentStore
from recipe_library.repositories.files import atomic_write_bytes, resolve_inside
from recipe_library.repositories.library import LibraryPaths, new_manifest, read_manifest, write_manifest
from recipe_library.repositories.recipes import RecipeFiles
from recipe_library.repositories.search_index import SearchIndex
from recipe_library.services import shopping
from recipe_library.services.validation import SCHEMA_VERSION, SchemaRegistry, is_date, is_uuid, recipe_issues

Record = dict[str, Any]
log = logging.getLogger(__name__)

MEAL_ORDER = {"breakfast": 0, "lunch": 1, "dinner": 2, "snack": 3, "other": 4}

_IMAGE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)
IMAGE_MEDIA_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
}


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_timestamp(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.upper().replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def image_extension(content: bytes) -> str | None:
    """Identify an image by its leading bytes. File names and declared content types are not trusted."""
    for signature, extension in _IMAGE_SIGNATURES:
        if content.startswith(signature):
            return extension
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "webp"
    return None


def _metadata_of(record: Record) -> Record:
    metadata = record.get("metadata")
    return dict(metadata) if isinstance(metadata, dict) else {}


def _entry_sort_key(entry: Record) -> tuple[str, int]:
    return entry["date"], MEAL_ORDER.get(entry["meal"], len(MEAL_ORDER))


class LibraryService:
    def __init__(self, settings: Settings, registry: SchemaRegistry) -> None:
        self.settings = settings
        self.registry = registry
        self.paths = LibraryPaths(settings.library_dir)
        self.lock = threading.RLock()
        self.recipe_files = RecipeFiles(self.paths)
        self.plans = DocumentStore(self.paths.meal_plans, "meal_plan", "meal plan", registry)
        self.lists = DocumentStore(self.paths.shopping_lists, "shopping_list", "shopping list", registry)
        self.manifest: Record = {}
        self.index: SearchIndex | None = None

    # ------------------------------------------------------------------ lifecycle

    def open(self) -> None:
        with self.lock:
            self.paths.ensure()
            self.settings.cache_dir.mkdir(parents=True, exist_ok=True)
            self.settings.backups_dir.mkdir(parents=True, exist_ok=True)
            self._load_manifest()
            if self.index is None:
                self.index = SearchIndex(self.settings.cache_dir / "search-index.sqlite")
            self.sync(force=self.index.rebuilt)

    def close(self) -> None:
        with self.lock:
            if self.index is not None:
                self.index.close()
                self.index = None

    def _index(self) -> SearchIndex:
        if self.index is None:
            raise RuntimeError("library is not open")
        return self.index

    def _load_manifest(self) -> None:
        manifest = read_manifest(self.paths)
        if manifest is not None and not self.registry.issues("library", manifest):
            self.manifest = manifest
            return
        if self.paths.manifest.exists():
            # Never discard a manifest we cannot read; set it aside and rebuild from the recipe files.
            stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
            aside = self.paths.manifest.with_name(f"library.invalid-{stamp}.json")
            self.paths.manifest.rename(aside)
            log.warning("library.json was invalid and has been kept as %s", aside.name)
        self.manifest = new_manifest(utc_now(), SCHEMA_VERSION)
        if manifest is not None:
            for key in ("library_id", "name", "default_language", "created_at", "members"):
                candidate = {**self.manifest, key: manifest.get(key)}
                if key in manifest and not self.registry.issues("library", candidate):
                    self.manifest = candidate
        write_manifest(self.paths, self.manifest)

    def sync(self, *, force: bool = False) -> None:
        """Bring the index and manifest in line with the recipe files, including edits made outside the app.

        Unchanged files are recognised by size and modification time, so this is cheap to call often.
        """
        with self.lock:
            index = self._index()
            if force:
                index.clear()
            on_disk: dict[str, tuple[int, int]] = {}
            for path in self.recipe_files.iter_paths():
                stat = path.stat()
                on_disk[self.paths.relative(path)] = (stat.st_mtime_ns, stat.st_size)
            known = index.file_states()
            index.remove(set(known) - set(on_disk))
            for relative, state in on_disk.items():
                if known.get(relative) != state:
                    self._index_file(relative, state)
            entries = index.manifest_entries()
            if self.manifest.get("recipes") != entries:
                self.manifest = {**self.manifest, "recipes": entries, "updated_at": utc_now()}
                write_manifest(self.paths, self.manifest)

    def _index_file(self, relative: str, state: tuple[int, int] | None = None) -> None:
        index = self._index()
        if state is None:
            stat = (self.paths.root / relative).stat()
            state = (stat.st_mtime_ns, stat.st_size)
        try:
            recipe = self.recipe_files.read(relative)
        except (OSError, ValueError) as error:
            index.upsert_invalid(relative, state, f"unreadable: {error}")
            return
        issues = recipe_issues(self.registry, recipe, self.paths.root)
        if issues:
            index.upsert_invalid(relative, state, "; ".join(str(issue) for issue in issues[:5]))
        else:
            index.upsert_valid(relative, state, recipe)

    # ------------------------------------------------------------------ members

    def member_label(self, user_id: str | None) -> str | None:
        """Display name for a stored user id, falling back to the id itself."""
        if not user_id:
            return None
        for member in self.manifest.get("members", []):
            if member["id"] == user_id:
                return str(member["display_name"])
        return user_id

    def _remember_member(self, identity: Identity | None) -> None:
        if identity is None or not is_uuid(identity.user_id):
            return
        members = [dict(member) for member in self.manifest.get("members", [])]
        wanted = {"id": identity.user_id, "display_name": identity.label, "active": True}
        for position, member in enumerate(members):
            if member["id"] == identity.user_id:
                if member == wanted:
                    return
                members[position] = wanted
                break
        else:
            members.append(wanted)
        self.manifest = {**self.manifest, "members": members, "updated_at": utc_now()}
        write_manifest(self.paths, self.manifest)

    # ------------------------------------------------------------------ recipes

    def list_recipes(self, query: RecipeQuery | None = None) -> list[Record]:
        with self.lock:
            self.sync()
            return self._index().search(query or RecipeQuery())

    def facets(self) -> dict[str, list[str]]:
        with self.lock:
            self.sync()
            return self._index().facet_values()

    def recipe_exists(self, recipe_id: str) -> bool:
        with self.lock:
            self.sync()
            return self._index().path_for(recipe_id) is not None

    def _locate(self, recipe_id: str) -> tuple[Record, str]:
        self.sync()
        relative = self._index().path_for(recipe_id) if is_uuid(recipe_id) else None
        if relative is None:
            raise NotFoundError("recipe", recipe_id)
        return self.recipe_files.read(relative), relative

    def get_recipe(self, recipe_id: str) -> Record:
        with self.lock:
            return self._locate(recipe_id)[0]

    def get_recipes(self, recipe_ids: list[str]) -> dict[str, Record]:
        """The recipes that exist among `recipe_ids`; missing ones are simply absent."""
        found: dict[str, Record] = {}
        with self.lock:
            self.sync()
            for recipe_id in dict.fromkeys(recipe_ids):
                relative = self._index().path_for(recipe_id) if is_uuid(recipe_id) else None
                if relative is not None:
                    found[recipe_id] = self.recipe_files.read(relative)
        return found

    def _check_recipe(self, recipe: Record) -> None:
        issues = recipe_issues(self.registry, recipe, self.paths.root)
        if issues:
            raise ValidationFailed(issues)

    def create_recipe(
        self, data: Record, identity: Identity | None, *, preserve_metadata: bool = False
    ) -> Record:
        """Store a new recipe. `preserve_metadata` keeps the record's own audit trail (lossless imports)."""
        with self.lock:
            self.sync()
            recipe = copy.deepcopy(data)
            recipe.setdefault("schema_version", SCHEMA_VERSION)
            recipe.setdefault("id", str(uuid.uuid4()))
            if not (preserve_metadata and isinstance(recipe.get("metadata"), dict)):
                now = utc_now()
                metadata: Record = {"created_at": now, "updated_at": now, "revision": 1}
                if identity is not None:
                    metadata["created_by"] = identity.user_id
                    metadata["contributors"] = [identity.user_id]
                recipe["metadata"] = metadata
            self._check_recipe(recipe)
            if self._index().path_for(recipe["id"]) is not None:
                raise AlreadyExistsError(f"a recipe with id {recipe['id']} already exists")
            relative = self.paths.relative(self.recipe_files.new_path(recipe))
            self.recipe_files.write(relative, recipe)
            self._index_file(relative)
            self._remember_member(identity)
            self.sync()
            return recipe

    def update_recipe(
        self, recipe_id: str, data: Record, expected_revision: int | None, identity: Identity | None
    ) -> Record:
        """Replace a recipe, provided the caller edited the current revision.

        A stale edit is rejected with RevisionConflict and kept as a conflict copy under history/.
        """
        with self.lock:
            current, relative = self._locate(recipe_id)
            recipe = copy.deepcopy(data)
            if recipe.setdefault("id", recipe_id) != recipe_id:
                raise BadRequestError("the id in the body does not match the recipe being updated")
            recipe.setdefault("schema_version", SCHEMA_VERSION)

            # Audit fields are owned by the server: carry them over and advance the revision.
            metadata = copy.deepcopy(current["metadata"])
            metadata["revision"] = current["metadata"]["revision"] + 1
            metadata["updated_at"] = utc_now()
            if identity is not None:
                metadata["updated_by"] = identity.user_id
                contributors = metadata.setdefault("contributors", [])
                if identity.user_id not in contributors:
                    contributors.append(identity.user_id)
            else:
                # Leaving the previous editor in place would credit them with this change.
                metadata.pop("updated_by", None)
            recipe["metadata"] = metadata
            self._check_recipe(recipe)

            if expected_revision != current["metadata"]["revision"]:
                based_on = (
                    expected_revision if isinstance(expected_revision, int) and expected_revision >= 1 else 1
                )
                rejected = {**recipe, "metadata": {**metadata, "revision": based_on}}
                copy_path = self.recipe_files.save_conflict_copy(
                    recipe_id, rejected, expected_revision, metadata["updated_at"]
                )
                raise RevisionConflict(expected_revision, current, copy_path)

            self.recipe_files.snapshot(current)
            self.recipe_files.write(relative, recipe)
            self._index_file(relative)
            self._remember_member(identity)
            self.sync()
            return recipe

    def set_recipe_status(self, recipe_id: str, status: str, identity: Identity | None) -> Record:
        with self.lock:
            current = self.get_recipe(recipe_id)
            if current["status"] == status:
                return current
            return self.update_recipe(
                recipe_id, {**current, "status": status}, current["metadata"]["revision"], identity
            )

    # ------------------------------------------------------------------ media

    def store_image(self, recipe_id: str, content: bytes) -> str:
        """Save an uploaded image under media/<recipe id>/ and return its library-relative path."""
        if len(content) > self.settings.max_image_bytes:
            limit = self.settings.max_image_bytes // (1024 * 1024)
            raise BadRequestError(f"the image is larger than {limit} MB")
        extension = image_extension(content)
        if extension is None:
            raise BadRequestError("the photo must be a JPEG, PNG, GIF or WebP image")
        if not is_uuid(recipe_id):
            raise BadRequestError("invalid recipe id")
        relative = f"media/{recipe_id}/{hashlib.sha256(content).hexdigest()[:16]}.{extension}"
        target = self.paths.root / relative
        if not target.exists():
            atomic_write_bytes(target, content)
        return relative

    def media_file(self, relative_to_media: str) -> Path:
        """Resolve a path below media/ for serving. Raises NotFoundError unless it is a real image file."""
        try:
            path = resolve_inside(self.paths.media, relative_to_media)
        except UnsafePathError as error:
            raise NotFoundError("media", relative_to_media) from error
        if not path.is_file() or path.suffix.lower().lstrip(".") not in IMAGE_MEDIA_TYPES:
            raise NotFoundError("media", relative_to_media)
        return path

    # ------------------------------------------------------------------ plans and shopping lists

    def _new_document_metadata(self, identity: Identity | None) -> Record:
        now = utc_now()
        metadata: Record = {"created_at": now, "updated_at": now}
        if identity is not None:
            metadata["created_by"] = identity.user_id
            metadata["updated_by"] = identity.user_id
        return metadata

    def _create_document(self, store: DocumentStore, data: Record, identity: Identity | None) -> Record:
        with self.lock:
            record = copy.deepcopy(data)
            record.setdefault("schema_version", SCHEMA_VERSION)
            record.setdefault("id", str(uuid.uuid4()))
            supplied = _metadata_of(record)
            # Server-owned audit fields win; anything else the caller put in metadata is kept.
            record["metadata"] = {**supplied, **self._new_document_metadata(identity)}
            if identity is None:
                record["metadata"].pop("created_by", None)
                record["metadata"].pop("updated_by", None)
            self._normalise_document(store, record)
            self.registry.validate(store.kind, record)
            if store.exists(record["id"]):
                raise AlreadyExistsError(f"a {store.label} with id {record['id']} already exists")
            store.write(record)
            self._remember_member(identity)
            return record

    def _update_document(
        self,
        store: DocumentStore,
        identifier: str,
        change: Callable[[Record], Record],
        identity: Identity | None,
        expected_updated_at: str | None = None,
    ) -> Record:
        """Apply `change` to the stored record under the lock, so concurrent edits cannot collide."""
        with self.lock:
            current = store.get(identifier)
            if expected_updated_at is not None and expected_updated_at != current["metadata"]["updated_at"]:
                raise StaleDocumentError(store.label, current)
            record = change(copy.deepcopy(current))
            if record.setdefault("id", identifier) != identifier:
                raise BadRequestError(f"the id in the body does not match the {store.label} being updated")
            record.setdefault("schema_version", SCHEMA_VERSION)
            supplied = _metadata_of(record)
            metadata = {**supplied, "created_at": current["metadata"]["created_at"], "updated_at": utc_now()}
            if "created_by" in current["metadata"]:
                metadata["created_by"] = current["metadata"]["created_by"]
            else:
                metadata.pop("created_by", None)
            if identity is not None:
                metadata["updated_by"] = identity.user_id
            else:
                metadata.pop("updated_by", None)
            record["metadata"] = metadata
            self._normalise_document(store, record)
            self.registry.validate(store.kind, record)
            store.write(record)
            self._remember_member(identity)
            return record

    @staticmethod
    def _normalise_document(store: DocumentStore, record: Record) -> None:
        entries = record.get("entries")
        if store.kind == "meal_plan" and isinstance(entries, list):
            valid = all(
                isinstance(e, dict) and isinstance(e.get("date"), str) and "meal" in e for e in entries
            )
            if valid:
                # A stable order keeps files tidy and lets the planner address entries by position.
                record["entries"] = sorted(entries, key=_entry_sort_key)

    def list_plans(self) -> list[Record]:
        return self.plans.scan()[0]

    def get_plan(self, plan_id: str) -> Record:
        return self.plans.get(plan_id)

    def create_plan(self, data: Record, identity: Identity | None) -> Record:
        return self._create_document(self.plans, {"entries": [], **data}, identity)

    def update_plan(
        self, plan_id: str, data: Record, identity: Identity | None, expected_updated_at: str | None = None
    ) -> Record:
        return self._update_document(self.plans, plan_id, lambda _: data, identity, expected_updated_at)

    def change_plan(
        self, plan_id: str, change: Callable[[Record], Record], identity: Identity | None
    ) -> Record:
        return self._update_document(self.plans, plan_id, change, identity)

    def delete_plan(self, plan_id: str) -> None:
        with self.lock:
            self.plans.delete(plan_id)

    def list_shopping_lists(self) -> list[Record]:
        return self.lists.scan()[0]

    def get_shopping_list(self, list_id: str) -> Record:
        return self.lists.get(list_id)

    def create_shopping_list(self, data: Record, identity: Identity | None) -> Record:
        return self._create_document(self.lists, {"items": [], **data}, identity)

    def update_shopping_list(
        self, list_id: str, data: Record, identity: Identity | None, expected_updated_at: str | None = None
    ) -> Record:
        return self._update_document(self.lists, list_id, lambda _: data, identity, expected_updated_at)

    def change_shopping_list(
        self, list_id: str, change: Callable[[Record], Record], identity: Identity | None
    ) -> Record:
        return self._update_document(self.lists, list_id, change, identity)

    def delete_shopping_list(self, list_id: str) -> None:
        with self.lock:
            self.lists.delete(list_id)

    def _generate(
        self, plan: Record, start_date: str | None, end_date: str | None
    ) -> tuple[list[Record], list[str]]:
        for label, value in (("start_date", start_date), ("end_date", end_date)):
            if value is not None and not is_date(value):
                raise ValidationFailed([Issue(f"/{label}", "must be a date such as 2026-01-31")])
        if start_date and end_date and start_date > end_date:
            raise ValidationFailed([Issue("/end_date", "must not be before start_date")])
        recipe_ids = [entry["recipe_id"] for entry in plan["entries"] if entry.get("recipe_id")]
        return shopping.generate_items(
            plan, self.get_recipes(recipe_ids), start_date=start_date, end_date=end_date
        )

    def create_shopping_list_from_plan(
        self,
        plan_id: str,
        identity: Identity | None,
        *,
        name: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> tuple[Record, list[str]]:
        """Snapshot a plan's ingredients into a new list. Returns the list and any generation warnings."""
        with self.lock:
            plan = self.get_plan(plan_id)
            items, warnings = self._generate(plan, start_date, end_date)
            if not name:
                span = f" ({start_date or '…'} to {end_date or '…'})" if start_date or end_date else ""
                name = f"Shopping for {plan['name']}{span}"
            metadata: Record = {"generated_at": utc_now()}
            if start_date:
                metadata["source_start_date"] = start_date
            if end_date:
                metadata["source_end_date"] = end_date
            data = {"name": name, "items": items, "source_meal_plan_id": plan_id, "metadata": metadata}
            return self.create_shopping_list(data, identity), warnings

    def regenerate_shopping_list(self, list_id: str, identity: Identity | None) -> tuple[Record, list[str]]:
        """Rebuild a generated list from its plan as it is now. Manual edits to the list are replaced."""
        with self.lock:
            current = self.get_shopping_list(list_id)
            plan_id = current.get("source_meal_plan_id")
            if not plan_id:
                raise BadRequestError("this list was not created from a meal plan")
            plan = self.get_plan(plan_id)
            metadata = current["metadata"]
            items, warnings = self._generate(
                plan, metadata.get("source_start_date"), metadata.get("source_end_date")
            )

            def change(record: Record) -> Record:
                record["items"] = items
                record["metadata"]["generated_at"] = utc_now()
                return record

            return self.change_shopping_list(list_id, change, identity), warnings

    def shopping_list_staleness(self, shopping_list: Record) -> list[str]:
        """Reasons a generated list may no longer match its plan or recipes. Empty when up to date."""
        plan_id = shopping_list.get("source_meal_plan_id")
        generated_at = shopping_list["metadata"].get("generated_at")
        if not plan_id or not generated_at:
            return []
        generated = parse_timestamp(generated_at)
        try:
            plan = self.get_plan(plan_id)
        except NotFoundError:
            return ["the meal plan it was created from no longer exists"]
        reasons = []
        if parse_timestamp(plan["metadata"]["updated_at"]) > generated:
            reasons.append("the meal plan has changed")
        recipe_ids = [rid for item in shopping_list["items"] for rid in item.get("recipe_ids", [])]
        changed = [
            recipe["name"]
            for recipe in self.get_recipes(recipe_ids).values()
            if parse_timestamp(recipe["metadata"]["updated_at"]) > generated
        ]
        if changed:
            reasons.append("recipes have changed: " + ", ".join(sorted(changed)))
        return reasons
