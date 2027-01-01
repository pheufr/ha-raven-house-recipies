"""Import preview/commit and recipe export.

A preview never touches the library: the upload waits in the disposable cache until the user
confirms. On commit the original file is preserved under imports/originals, and a possible
duplicate is skipped unless the user explicitly chose otherwise for that record.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import io
import json
import re
import shutil
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from recipe_library.errors import (
    BadRequestError,
    LibraryError,
    NotFoundError,
    UnsafePathError,
    UnsupportedError,
)
from recipe_library.ingress import Identity
from recipe_library.models.queries import RecipeQuery
from recipe_library.repositories.files import atomic_write_bytes, dump_json, read_json, resolve_inside
from recipe_library.repositories.recipes import slugify
from recipe_library.services.import_export.base import Adapter, Converted, ImportFile
from recipe_library.services.import_export.canonical import CanonicalAdapter
from recipe_library.services.import_export.mealie import MealieAdapter
from recipe_library.services.import_export.schema_org import SchemaOrgAdapter
from recipe_library.services.import_export.unsupported import PaprikaAdapter, RecipeKeeperAdapter
from recipe_library.services.library import LibraryService, image_extension, utc_now
from recipe_library.services.validation import recipe_issues, recipe_media_paths

Record = dict[str, Any]

ACTIONS = ("skip", "import", "replace")
EXPORT_FORMATS = ("canonical", "schema-org", "zip")
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_PENDING_MAX_AGE_SECONDS = 24 * 3600
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class ExportedFile:
    filename: str
    media_type: str
    content: bytes


def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


def copy_limited(source: BinaryIO, target: Path, limit: int) -> None:
    """Stream an upload to disk, refusing anything over `limit` bytes."""
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    try:
        with target.open("wb") as handle:
            while chunk := source.read(_CHUNK):
                written += len(chunk)
                if written > limit:
                    raise BadRequestError(f"the file is larger than the {limit // (1024 * 1024)} MB limit")
                handle.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def _decision(decisions: dict[int, str], record: Record) -> str:
    """The user's choice for a record, or the safe default when they made none."""
    return str(decisions.get(record["index"]) or record["default_action"])


def rewrite_media_paths(recipe: Record, renamed: dict[str, str]) -> None:
    media = recipe.get("media") or {}
    if media.get("primary_image") in renamed:
        media["primary_image"] = renamed[media["primary_image"]]
    for image in media.get("images") or []:
        if image.get("path") in renamed:
            image["path"] = renamed[image["path"]]
    for section in recipe.get("instructions") or []:
        for step in section.get("steps") or []:
            if step.get("image") in renamed:
                step["image"] = renamed[step["image"]]


class ImportExportService:
    def __init__(self, library: LibraryService) -> None:
        self.library = library
        # Order matters for detection: the app's own format first, then the most specific third party.
        self.adapters: list[Adapter] = [
            CanonicalAdapter(),
            MealieAdapter(),
            SchemaOrgAdapter(),
            PaprikaAdapter(),
            RecipeKeeperAdapter(),
        ]
        self._existing: list[Record] = []

    @property
    def pending_dir(self) -> Path:
        return self.library.settings.cache_dir / "imports"

    def capabilities(self) -> list[Record]:
        return [adapter.capabilities.as_dict() for adapter in self.adapters]

    def adapter(self, adapter_id: str) -> Adapter:
        for adapter in self.adapters:
            if adapter.capabilities.id == adapter_id:
                return adapter
        raise BadRequestError(f"unknown format {adapter_id!r}")

    def detect(self, file: ImportFile) -> Adapter | None:
        return next((adapter for adapter in self.adapters if adapter.detect(file)), None)

    # ------------------------------------------------------------------ preview

    def start_preview(self, filename: str, source: BinaryIO, adapter_id: str | None = None) -> Record:
        """Store an upload in the cache and report what importing it would do."""
        self._discard_stale()
        token = uuid.uuid4().hex
        folder = self.pending_dir / token
        upload = folder / "upload"
        copy_limited(source, upload, self.library.settings.max_import_bytes)
        file = ImportFile(Path(filename or "upload").name or "upload", upload)
        try:
            adapter = self.adapter(adapter_id) if adapter_id else self.detect(file)
            if adapter is None:
                raise UnsupportedError(
                    "The file was not recognised as any supported format. Supported imports: "
                    + ", ".join(a.capabilities.name for a in self.adapters if a.capabilities.can_import)
                )
            if not adapter.capabilities.can_import:
                raise UnsupportedError(f"{adapter.capabilities.name}: {adapter.capabilities.notes}")
            (folder / "meta.json").write_bytes(
                dump_json(
                    {"filename": file.filename, "adapter": adapter.capabilities.id, "created_at": utc_now()}
                )
            )
            return self._preview(token, file, adapter)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def preview(self, import_id: str) -> Record:
        file, adapter = self._pending(import_id)
        return self._preview(import_id, file, adapter)

    def _preview(self, token: str, file: ImportFile, adapter: Adapter) -> Record:
        with self.library.lock:
            try:
                self._existing = self._load_existing()
                report = adapter.preview(file, self)
            except (ValueError, OSError, zipfile.BadZipFile) as error:
                name = adapter.capabilities.name
                raise BadRequestError(f"the file could not be read as {name}: {error}") from error
            finally:
                self._existing = []
        if report["record_count"] == 0:
            raise BadRequestError(f"no recipes were found in the file ({adapter.capabilities.name})")
        return {"import_id": token, **report}

    def _load_existing(self) -> list[Record]:
        summaries = self.library.list_recipes(RecipeQuery(status="all"))
        return list(self.library.get_recipes([summary["id"] for summary in summaries]).values())

    def describe(self, index: int, converted: Converted) -> Record:
        """Validate one converted record against the library and look for possible duplicates."""
        recipe = converted.recipe
        errors = list(converted.errors)
        missing_media = list(converted.missing_media)
        duplicates: list[Record] = []
        if recipe is None:
            errors.append("the record could not be converted")
        else:
            candidate = recipe
            if not converted.preserve_metadata:
                # Third-party records get audit fields only when stored; validate as if they had them.
                now = utc_now()
                candidate = {**recipe, "metadata": {"created_at": now, "updated_at": now, "revision": 1}}
            issues = recipe_issues(self.library.registry, candidate, self.library.paths.root)
            errors += [str(issue) for issue in issues]
            if not errors:
                duplicates = self._duplicates(recipe)
                for _, path in recipe_media_paths(recipe):
                    if path not in converted.media and not self._media_present(path):
                        missing_media.append(f"{path} is referenced but is not in the import or the library")
        valid = not errors
        same_id = any(d["reason"] == "same id" for d in duplicates)
        if not valid:
            actions: list[str] = []
        elif same_id:
            actions = ["skip", "import", "replace"]
        else:
            actions = ["skip", "import"] if duplicates else ["import", "skip"]
        return {
            "index": index,
            "name": converted.label,
            "id": recipe.get("id") if recipe else None,
            "valid": valid,
            "errors": errors,
            "warnings": list(converted.warnings),
            "review": list(converted.review),
            "conversions": list(converted.conversions),
            "mapped_fields": list(converted.mapped_fields),
            "unmapped_fields": list(converted.unmapped_fields),
            "missing_media": missing_media,
            "duplicates": duplicates,
            "actions": actions,
            # A possible duplicate is never imported or overwritten unless the user asks for it.
            "default_action": actions[0] if actions else "skip",
            "recipe": recipe,
        }

    def _media_present(self, path: str) -> bool:
        try:
            return resolve_inside(self.library.paths.root, path).is_file()
        except UnsafePathError:
            return False

    def _duplicates(self, recipe: Record) -> list[Record]:
        source = recipe.get("source") or {}
        found: list[Record] = []
        for existing in self._existing:
            other = existing.get("source") or {}
            if existing["id"] == recipe["id"]:
                reason = "same id"
            elif (
                source.get("external_id")
                and source.get("external_id") == other.get("external_id")
                and source.get("imported_from") == other.get("imported_from")
            ):
                reason = "same source record"
            elif source.get("url") and source.get("url") == other.get("url"):
                reason = "same source URL"
            elif _fold(existing["name"]) == _fold(recipe["name"]):
                reason = "same name"
            else:
                continue
            found.append({"id": existing["id"], "name": existing["name"], "reason": reason})
        return found

    # ------------------------------------------------------------------ commit

    def commit(self, import_id: str, decisions: dict[int, str], identity: Identity | None) -> Record:
        """Apply the user's per-record decisions. Records without a decision take the safe default."""
        file, adapter = self._pending(import_id)
        try:
            records, _ = adapter.read(file)
        except (ValueError, OSError, zipfile.BadZipFile) as error:
            raise BadRequestError(f"the file could not be read: {error}") from error

        result: Record = {"imported": [], "replaced": [], "skipped": [], "failed": [], "original": None}
        with self.library.lock:
            self._existing = self._load_existing()
            try:
                described = [self.describe(index, converted) for index, converted in enumerate(records)]
            finally:
                self._existing = []
            for record in described:
                action = _decision(decisions, record)
                if action not in ACTIONS:
                    raise BadRequestError(f"unknown action {action!r} for record {record['index']}")
                if action != "skip" and action not in record["actions"]:
                    raise BadRequestError(f"record {record['index']} ({record['name']}) cannot be {action}ed")

            for record, converted in zip(described, records, strict=True):
                action = _decision(decisions, record)
                entry = {"index": record["index"], "name": record["name"]}
                if action == "skip" or converted.recipe is None:
                    result["skipped"].append(entry)
                    continue
                original: str = result["original"] or self._preserve_original(file)
                result["original"] = original
                try:
                    stored = self._store(converted, action, adapter, original, identity)
                except LibraryError as error:
                    result["failed"].append({**entry, "error": str(error)})
                    continue
                result["replaced" if action == "replace" else "imported"].append(
                    {**entry, "id": stored["id"]}
                )
        shutil.rmtree(self.pending_dir / import_id, ignore_errors=True)
        return result

    def _store(
        self,
        converted: Converted,
        action: str,
        adapter: Adapter,
        original: str,
        identity: Identity | None,
    ) -> Record:
        assert converted.recipe is not None
        recipe = copy.deepcopy(converted.recipe)
        library = self.library
        if action == "import" and library.recipe_exists(recipe["id"]):
            recipe["id"] = str(uuid.uuid4())
        if not converted.preserve_metadata:
            # Third-party records gain a pointer to the preserved original; canonical ones stay byte-faithful.
            extensions = recipe.setdefault("extensions", {})
            extensions["import"] = {
                "adapter": adapter.capabilities.id,
                "original": original,
                "imported_at": utc_now(),
            }
        renamed = self._store_media(converted.media)
        rewrite_media_paths(recipe, renamed)
        if action == "replace":
            current = library.get_recipe(recipe["id"])
            return library.update_recipe(recipe["id"], recipe, current["metadata"]["revision"], identity)
        return library.create_recipe(recipe, identity, preserve_metadata=converted.preserve_metadata)

    def _store_media(self, media: dict[str, bytes]) -> dict[str, str]:
        """Write imported images. An existing, different file is never overwritten; the new one is renamed."""
        renamed: dict[str, str] = {}
        for relative, content in media.items():
            if image_extension(content) is None:
                continue
            target = resolve_inside(self.library.paths.root, relative)
            if target.exists() and target.read_bytes() != content:
                digest = hashlib.sha256(content).hexdigest()[:12]
                alternative = target.with_name(f"{target.stem}-{digest}{target.suffix}")
                renamed[relative] = self.library.paths.relative(alternative)
                target = alternative
            if not target.exists():
                atomic_write_bytes(target, content)
        return renamed

    def _preserve_original(self, file: ImportFile) -> str:
        content = file.read_bytes()
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
        stem, suffix = Path(file.filename).stem, Path(file.filename).suffix.lower()
        suffix = suffix if re.fullmatch(r"\.[a-z0-9]{1,16}", suffix) else ""
        name = f"{stamp}-{hashlib.sha256(content).hexdigest()[:12]}-{slugify(stem, 'import')}{suffix}"
        target = self.library.paths.import_originals / name
        atomic_write_bytes(target, content)
        return self.library.paths.relative(target)

    def _pending(self, import_id: str) -> tuple[ImportFile, Adapter]:
        folder = self.pending_dir / import_id
        if not _TOKEN.match(import_id) or not (folder / "meta.json").is_file():
            raise NotFoundError("import", import_id)
        meta = read_json(folder / "meta.json")
        return ImportFile(meta["filename"], folder / "upload"), self.adapter(meta["adapter"])

    def _discard_stale(self) -> None:
        if not self.pending_dir.is_dir():
            return
        cutoff = time.time() - _PENDING_MAX_AGE_SECONDS
        for folder in self.pending_dir.iterdir():
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)

    # ------------------------------------------------------------------ export

    def export_recipe(self, recipe_id: str, export_format: str = "canonical") -> ExportedFile:
        recipe = self.library.get_recipe(recipe_id)
        slug = slugify(recipe["name"])
        if export_format == "canonical":
            return ExportedFile(f"{slug}.json", "application/json", dump_json(recipe))
        if export_format == "schema-org":
            document = self.adapter("schema-org").from_canonical(recipe)
            return ExportedFile(f"{slug}.jsonld", "application/ld+json", dump_json(document))
        if export_format == "zip":
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("recipe.json", json.dumps(recipe, indent=2, ensure_ascii=False))
                for path in dict.fromkeys(path for _, path in recipe_media_paths(recipe)):
                    try:
                        file = resolve_inside(self.library.paths.root, path)
                    except UnsafePathError:
                        continue
                    if file.is_file():
                        archive.write(file, path)
            return ExportedFile(f"{slug}.zip", "application/zip", buffer.getvalue())
        raise BadRequestError(
            f"unknown export format {export_format!r}; use one of: {', '.join(EXPORT_FORMATS)}"
        )
