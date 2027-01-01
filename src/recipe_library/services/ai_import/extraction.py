"""Orchestrates an import: take a source, extract recipes, build reviewable drafts.

Sources are handled here; the AI provider only ever sees the source being imported, never the
household's library. Jobs run in the background so the browser can show progress, and a job's
uploaded files live in the disposable cache until the import is finished, cancelled or a day old.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import hashlib
import html
import io
import json
import logging
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from recipe_library.errors import AlreadyExistsError, BadRequestError, LibraryError, NotFoundError
from recipe_library.ingress import Identity
from recipe_library.models.extraction_result import ExtractionResult, RecipeDraft, RowNote
from recipe_library.models.import_job import FAILED, READY, RUNNING, ImportJob, ImportSource
from recipe_library.models.queries import RecipeQuery
from recipe_library.repositories.files import atomic_write_bytes, atomic_write_json, read_json
from recipe_library.repositories.recipes import slugify
from recipe_library.services.ai_import import prompts
from recipe_library.services.ai_import.duplicates import find_duplicates
from recipe_library.services.ai_import.mapping import to_canonical_draft
from recipe_library.services.ai_import.normalisation import EXTRACTED, MISSING
from recipe_library.services.ai_import.openai_provider import OpenAIProvider
from recipe_library.services.ai_import.provider import ExtractionProvider, ProviderError, SourcePart
from recipe_library.services.ai_import.settings import AiSettings, AiSettingsStore
from recipe_library.services.ai_import.url_fetcher import UrlFetcher
from recipe_library.services.ai_import.validation import validate_intermediate
from recipe_library.services.import_export.schema_org import SchemaOrgAdapter, find_recipes
from recipe_library.services.library import LibraryService, image_extension, utc_now

Record = dict[str, Any]
log = logging.getLogger(__name__)

MAX_IMAGES = 10
MAX_TEXT_CHARS = 60_000
MAX_RECIPES = 40
JOB_MAX_AGE_SECONDS = 24 * 3600
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_MEDIA_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}
_BLOCK_TAGS = {
    "p",
    "br",
    "li",
    "div",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "section",
    "article",
    "ul",
    "ol",
    "table",
}
_SKIPPED_TAGS = {"script", "style", "noscript", "svg", "template", "iframe", "head"}

ProviderFactory = Callable[[AiSettings], ExtractionProvider]


class ImportRefused(BadRequestError):
    """The source cannot be imported as submitted. The message says what to change."""


class _PageReader(HTMLParser):
    """Pulls the title, the embedded JSON-LD and the visible text out of a page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.json_ld: list[str] = []
        self.text: list[str] = []
        self._skip = 0
        self._in_title = False
        self._in_json_ld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        elif tag == "script" and (dict(attrs).get("type") or "").lower() == "application/ld+json":
            self._in_json_ld = True
            self.json_ld.append("")
        if tag in _SKIPPED_TAGS and tag != "head":
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "script":
            self._in_json_ld = False
        if tag in _SKIPPED_TAGS and tag != "head":
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self.text.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self.json_ld[-1] += data
        elif self._in_title:
            self.title += data
        elif not self._skip:
            self.text.append(data)

    def visible_text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.text).splitlines())
        return "\n".join(line for line in lines if line)


def read_page(markup: str) -> tuple[str, list[Record], str]:
    """(title, Schema.org recipes found in JSON-LD, visible text) of a fetched page."""
    reader = _PageReader()
    reader.feed(markup)
    recipes: list[Record] = []
    for block in reader.json_ld:
        try:
            recipes += find_recipes(json.loads(block))
        except ValueError:
            continue
    return " ".join(html.unescape(reader.title).split()), recipes, reader.visible_text()


def _structured_is_complete(recipe: Record) -> bool:
    """Structured data is used on its own only when it has a name, ingredients and a method."""
    return bool(recipe.get("name")) and bool(recipe.get("ingredients")) and bool(recipe.get("instructions"))


def pdf_page_count(content: bytes) -> int:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise ImportRefused("That PDF is password-protected. Remove the password and try again.")
        return len(reader.pages)
    except (PyPdfError, ValueError, OSError, KeyError, RecursionError) as error:
        raise ImportRefused("That PDF could not be read. It may be damaged.") from error


class AiImportService:
    def __init__(
        self,
        library: LibraryService,
        store: AiSettingsStore,
        *,
        provider_factory: ProviderFactory | None = None,
        fetcher: UrlFetcher | None = None,
        run_inline: bool = False,
    ) -> None:
        self.library = library
        self.store = store
        self.fetcher = fetcher or UrlFetcher()
        self._provider_factory = provider_factory or self._openai_provider
        self._run_inline = run_inline
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="ai-import")
        self._lock = threading.RLock()

    @property
    def jobs_dir(self) -> Path:
        return self.library.settings.cache_dir / "ai-imports"

    def _openai_provider(self, settings: AiSettings) -> ExtractionProvider:
        return OpenAIProvider(
            read_api_key=self.store.read_key,
            model=settings.model,
            base_url=self.library.settings.openai_base_url,
            timeout=float(settings.timeout_seconds),
        )

    def provider(self) -> ExtractionProvider:
        return self._provider_factory(self.store.load())

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def recover(self) -> None:
        """After a restart, anything that was still running can no longer finish."""
        self._discard_stale()
        if not self.jobs_dir.is_dir():
            return
        for folder in self.jobs_dir.iterdir():
            try:
                job = self._load(folder.name)
            except LibraryError:
                continue
            if not job.finished:
                self._fail(
                    job,
                    "interrupted",
                    "The app restarted while this import was running. Please start it again.",
                )

    # ------------------------------------------------------------------ job storage

    def _folder(self, job_id: str) -> Path:
        if not _JOB_ID.match(job_id):
            raise NotFoundError("import", job_id)
        return self.jobs_dir / job_id

    def _load(self, job_id: str) -> ImportJob:
        try:
            return ImportJob.from_dict(read_json(self._folder(job_id) / "job.json"))
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise NotFoundError("import", job_id) from error

    def _save(self, job: ImportJob) -> None:
        with self._lock:
            if self._folder(job.id).is_dir():  # a cancelled job must not be resurrected by its worker
                atomic_write_json(self._folder(job.id) / "job.json", job.as_dict())

    def get(self, job_id: str) -> ImportJob:
        return self._load(job_id)

    def cancel(self, job_id: str) -> None:
        """Discard an import and everything uploaded for it."""
        with self._lock:
            shutil.rmtree(self._folder(job_id), ignore_errors=True)

    def _discard_stale(self) -> None:
        if not self.jobs_dir.is_dir():
            return
        cutoff = time.time() - JOB_MAX_AGE_SECONDS
        for folder in self.jobs_dir.iterdir():
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)

    def _create(
        self, source: ImportSource, multiple: bool, identity: Identity | None, files: dict[str, bytes]
    ) -> ImportJob:
        self._discard_stale()
        job = ImportJob(
            id=uuid.uuid4().hex,
            created_at=utc_now(),
            source=source,
            multiple=multiple,
            created_by=identity.user_id if identity else None,
        )
        folder = self._folder(job.id)
        folder.mkdir(parents=True)
        for name, content in files.items():
            (folder / name).write_bytes(content)
        atomic_write_json(folder / "job.json", job.as_dict())
        if self._run_inline:
            self._run(job.id)
        else:
            self._executor.submit(self._run, job.id)
        return self._load(job.id)

    # ------------------------------------------------------------------ submitting sources

    def _require_ai(self) -> AiSettings:
        status = self.store.status()
        if not status["available"]:
            raise ImportRefused(status["unavailable_reason"])
        return self.store.load()

    def submit_url(self, url: str, multiple: bool, identity: Identity | None) -> ImportJob:
        url = url.strip()
        if not url:
            raise ImportRefused("Enter the web address of a recipe.")
        if len(url) > 2000:
            raise ImportRefused("That web address is too long.")
        # Refuse local and private destinations now, so the person sees why straight away.
        self.fetcher.check(url)
        return self._create(ImportSource(kind="url", label=url, url=url), multiple, identity, {})

    def submit_text(self, text: str, multiple: bool, identity: Identity | None) -> ImportJob:
        text = text.strip()
        if not text:
            raise ImportRefused("Paste the recipe text first.")
        if len(text) > MAX_TEXT_CHARS:
            raise ImportRefused(
                f"That is more than {MAX_TEXT_CHARS:,} characters. Paste one recipe, or a few at a time."
            )
        self._require_ai()
        first_line = text.splitlines()[0][:60]
        source = ImportSource(kind="text", label=f"Pasted text: {first_line}", stored_files=["source.txt"])
        return self._create(source, multiple, identity, {"source.txt": text.encode("utf-8")})

    def submit_files(
        self, uploads: list[tuple[str, bytes]], multiple: bool, identity: Identity | None
    ) -> ImportJob:
        settings = self._require_ai()
        uploads = [(name, content) for name, content in uploads if content]
        if not uploads:
            raise ImportRefused("Choose a photo or a PDF to import.")
        if sum(len(content) for _, content in uploads) > settings.max_upload_bytes:
            raise ImportRefused(f"The upload is larger than the {settings.max_upload_mb} MB limit.")
        pdfs = [content for _, content in uploads if content.startswith(b"%PDF-")]
        stored: dict[str, bytes] = {}
        if pdfs:
            if len(uploads) > 1:
                raise ImportRefused("Upload one PDF at a time, on its own.")
            pages = pdf_page_count(pdfs[0])
            if pages > settings.max_pdf_pages:
                raise ImportRefused(
                    f"That PDF has {pages} pages; the limit is {settings.max_pdf_pages}. "
                    "Split it and import a part at a time."
                )
            kind, stored["source-1.pdf"] = "pdf", pdfs[0]
        else:
            if len(uploads) > MAX_IMAGES:
                raise ImportRefused(f"Upload at most {MAX_IMAGES} photos at a time.")
            for position, (name, content) in enumerate(uploads, start=1):
                extension = image_extension(content)
                if extension not in _MEDIA_TYPES:
                    raise ImportRefused(f"“{name}” is not a JPEG, PNG or WebP image or a PDF.")
                stored[f"source-{position}.{extension}"] = content
            kind = "image"
        names = [Path(name or "upload").name[:120] for name, _ in uploads]
        source = ImportSource(kind=kind, label=", ".join(names), filenames=names, stored_files=list(stored))
        return self._create(source, multiple, identity, stored)

    # ------------------------------------------------------------------ running a job

    def _stage(self, job: ImportJob, stage: str) -> None:
        job.status, job.stage = RUNNING, stage
        self._save(job)

    def _fail(self, job: ImportJob, category: str, message: str) -> None:
        job.status, job.stage, job.error = FAILED, "failed", {"category": category, "message": message}
        self._save(job)
        self._record(job, "failed", category)

    def _record(self, job: ImportJob, status: str, category: str = "") -> None:
        try:
            self.store.record_event(
                {
                    "at": utc_now(),
                    "user": job.created_by,
                    "source": job.source.kind,
                    "method": job.method,
                    "model": job.model,
                    "status": status,
                    "error": category,
                    "recipes": len(job.drafts),
                    **{key: job.usage.get(key, 0) for key in ("input_tokens", "output_tokens", "requests")},
                }
            )
        except OSError:
            log.warning("could not record AI import usage")

    def _run(self, job_id: str) -> None:
        try:
            job = self._load(job_id)
        except NotFoundError:
            return
        try:
            result = self._extract(job)
            self._stage(job, "duplicates")
            existing = self._existing_recipes()
            for draft in result.drafts:
                draft.duplicates = find_duplicates(draft.recipe, existing)
            job.drafts, job.method, job.model = result.drafts, result.method, result.model
            job.usage, job.notices = result.usage, result.notices
            job.status, job.stage = READY, "ready"
            self._save(job)
            self._record(job, "ready")
        except ProviderError as error:
            self._fail(job, error.category, error.message)
        except LibraryError as error:
            self._fail(job, "source", str(error))
        except Exception:
            # Details go to the log without the source content; the person gets a plain message.
            log.exception("AI import %s failed unexpectedly", job_id)
            self._fail(job, "internal", "Something went wrong while importing. Nothing was saved.")

    def _existing_recipes(self) -> list[Record]:
        summaries = self.library.list_recipes(RecipeQuery(status="all"))
        return list(self.library.get_recipes([summary["id"] for summary in summaries]).values())

    def _extract(self, job: ImportJob) -> ExtractionResult:
        folder = self._folder(job.id)
        source = job.source
        if source.kind == "url":
            return self._extract_url(job)
        if source.kind == "text":
            text = (folder / "source.txt").read_text(encoding="utf-8")
            parts = [SourcePart(kind="text", text=prompts.wrap_text_source(text))]
            return self._extract_with_ai(job, parts, {"type": "other"})
        parts = []
        for name in source.stored_files:
            content = (folder / name).read_bytes()
            if source.kind == "pdf":
                parts.append(
                    SourcePart(
                        kind="pdf", data=content, media_type="application/pdf", filename=source.filenames[0]
                    )
                )
            else:
                parts.append(
                    SourcePart(kind="image", data=content, media_type=_MEDIA_TYPES[name.rsplit(".", 1)[-1]])
                )
        return self._extract_with_ai(job, parts, {"type": "other", "name": source.label})

    def _extract_url(self, job: ImportJob) -> ExtractionResult:
        self._stage(job, "fetching")
        page = self.fetcher.fetch(job.source.url or "")
        title, structured, text = read_page(page.text)
        job.source.page_title = title or None
        attribution = {"type": "website", "url": page.final_url, "name": title}

        self._stage(job, "reading")
        adapter = SchemaOrgAdapter()
        complete = []
        for node in structured[:MAX_RECIPES]:
            converted = adapter.to_canonical(node)
            if converted.recipe is not None and _structured_is_complete(converted.recipe):
                complete.append(self._draft_from_structured(converted.recipe, converted.review, attribution))
        if complete:
            return ExtractionResult(drafts=complete, method="structured-data")

        if not text.strip():
            raise ImportRefused("That page has no readable text to import.")
        if not self.store.status()["available"]:
            raise ImportRefused(
                "That page does not carry recipe data the app can read directly, "
                "and AI import is not available. " + self.store.status()["unavailable_reason"]
            )
        header = f"Web page title: {title}\nWeb address: {page.final_url}\n\n"
        parts = [SourcePart(kind="text", text=prompts.wrap_text_source(header + text[:MAX_TEXT_CHARS]))]
        result = self._extract_with_ai(job, parts, attribution)
        if structured:
            result.notices.append(
                "The page's own recipe data was incomplete, so the AI read the page text instead."
            )
        return result

    @staticmethod
    def _draft_from_structured(recipe: Record, review: list[str], attribution: Record) -> RecipeDraft:
        """A draft from a page's Schema.org data. No AI is involved: fields are as the site published them."""
        recipe = {key: value for key, value in recipe.items() if key != "id"}
        recipe["source"] = {
            **(recipe.get("source") or {}),
            "type": "website",
            "url": attribution["url"],
            "imported_from": "ai-import",
        }
        if attribution.get("name") and not recipe["source"].get("name"):
            recipe["source"]["name"] = attribution["name"]
        ingredient_notes = []
        for group in recipe["ingredients"]:
            rows = []
            for item in group["items"]:
                kept = item.get("quantity") is None and bool(item.get("quantity_text"))
                rows.append(
                    RowNote(flags=["as-written"] if kept else [], note="kept as written" if kept else "")
                )
            ingredient_notes.append(rows)
        step_notes = [[RowNote() for _ in section["steps"]] for section in recipe["instructions"]]
        report = [
            {
                "field": "name",
                "label": "Recipe title",
                "status": EXTRACTED,
                "detail": "from the page's recipe data",
            },
            {
                "field": "ingredients",
                "label": "Ingredients",
                "status": EXTRACTED,
                "detail": f"{sum(map(len, ingredient_notes))} identified",
            },
            {
                "field": "instructions",
                "label": "Instructions",
                "status": EXTRACTED,
                "detail": f"{sum(map(len, step_notes))} identified",
            },
        ]
        if "nutrition" not in recipe:
            report.append(
                {
                    "field": "nutrition",
                    "label": "Nutrition",
                    "status": MISSING,
                    "detail": "not supplied by source",
                }
            )
        report += [
            {"field": "", "label": "To check", "status": "uncertain", "detail": note} for note in review
        ]
        return RecipeDraft(
            title=recipe["name"],
            recipe=recipe,
            ingredient_notes=ingredient_notes,
            step_notes=step_notes,
            report=report,
        )

    def _extract_with_ai(
        self, job: ImportJob, parts: list[SourcePart], attribution: Record
    ) -> ExtractionResult:
        settings = self._require_ai()
        self._stage(job, "extracting")
        hint = prompts.MULTIPLE_HINT if job.multiple else prompts.SINGLE_HINT
        result = self._provider_factory(settings).extract_json(
            [*parts, SourcePart(kind="text", text=hint)],
            instructions=prompts.INSTRUCTIONS,
            schema_name=prompts.SCHEMA_NAME,
            schema=prompts.EXTRACTION_SCHEMA,
        )
        job.usage, job.model = result.usage.as_dict(), result.model
        self._stage(job, "normalising")
        data = validate_intermediate(result.data)
        recipes = data["recipes"][:MAX_RECIPES]
        if not recipes:
            reason = data.get("no_recipe_reason") or "The AI did not find a recipe in this source."
            raise ImportRefused(f"No recipe was found. {reason[:300]}")
        drafts = [to_canonical_draft(raw, attribution) for raw in recipes]
        return ExtractionResult(drafts=drafts, method="ai", model=result.model, usage=result.usage.as_dict())

    # ------------------------------------------------------------------ saving a reviewed draft

    def save(
        self,
        job_id: str,
        index: int,
        recipe: Record,
        rows: Record,
        identity: Identity | None,
        *,
        keep_original: bool = False,
    ) -> Record:
        """Store a draft the user has reviewed and approved. The only way an import reaches the library."""
        with self._lock:
            job = self._load(job_id)
            if job.status != READY or not 0 <= index < len(job.drafts):
                raise NotFoundError("import", job_id)
            draft = job.drafts[index]
            if draft.saved_recipe_id and self.library.recipe_exists(draft.saved_recipe_id):
                raise AlreadyExistsError("this recipe has already been imported")

            recipe = {key: value for key, value in recipe.items() if key not in {"id", "metadata"}}
            source = job.source
            record: Record = {
                "imported_at": utc_now(),
                "method": job.method,
                "provider": "openai" if job.method == "ai" else None,
                "model": job.model,
                "source": {
                    "kind": source.kind,
                    "url": source.url,
                    "page_title": source.page_title,
                    "filenames": source.filenames,
                    "reference": draft.source_reference or None,
                },
                "fields": draft.provenance,
                "ingredients": rows.get("ingredients", []),
                "steps": rows.get("steps", []),
                # Top-level fields the reviewer changed, so provenance is not claimed for edited values.
                "edited_fields": sorted(key for key in recipe if recipe.get(key) != draft.recipe.get(key)),
            }
            if keep_original and source.stored_files:
                record["originals"] = self._keep_originals(job)
            recipe["extensions"] = {**(recipe.get("extensions") or {}), "ai_import": record}

            saved = self.library.create_recipe(recipe, identity)
            draft.saved_recipe_id = saved["id"]
            self._save(job)
            if all(d.saved_recipe_id for d in job.drafts):
                self.cancel(job.id)  # nothing left to review: the temporary source files go
            return saved

    def _keep_originals(self, job: ImportJob) -> list[str]:
        kept = []
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
        for stored, filename in zip(
            job.source.stored_files, job.source.filenames or job.source.stored_files, strict=False
        ):
            content = (self._folder(job.id) / stored).read_bytes()
            suffix = Path(stored).suffix
            digest = hashlib.sha256(content).hexdigest()[:12]
            name = f"{stamp}-{digest}-{slugify(Path(filename).stem, 'import')}{suffix}"
            target = self.library.paths.import_originals / name
            if not target.exists():
                atomic_write_bytes(target, content)
            kept.append(self.library.paths.relative(target))
        return kept
