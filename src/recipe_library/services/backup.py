"""Full-library ZIP export, backups and validated restore.

An archive holds the canonical files under `library/`, the schemas they were written against under
`schemas/`, and `backup.json` with the export timestamp. Cache and temporary files are left out.
A restore inspects the whole archive first and only replaces the library once the new one is in place.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import shutil
import stat
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from recipe_library import __version__
from recipe_library.config import Settings
from recipe_library.errors import BadRequestError, Issue, NotFoundError, UnsafePathError, ValidationFailed
from recipe_library.repositories.files import (
    TEMP_SUFFIX,
    check_relative_path,
    dump_json,
    is_temp_file,
    read_zip_member,
)
from recipe_library.repositories.library import MANIFEST_NAME
from recipe_library.services.library import LibraryService, utc_now
from recipe_library.services.validation import (
    SCHEMA_FILES,
    SCHEMA_VERSION,
    SchemaRegistry,
    recipe_issues,
    recipe_media_paths,
)

Record = dict[str, Any]
log = logging.getLogger(__name__)

BACKUP_FORMAT = "recipe-library-backup"
BACKUP_FORMAT_VERSION = 1
INFO_NAME = "backup.json"
LIBRARY_PREFIX = "library/"
SCHEMAS_PREFIX = "schemas/"
MAX_ARCHIVE_ENTRIES = 200_000
_BACKUP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.zip$")
_STORED_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".zip", ".gz"}


def _stamp() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M%S")


def _iter_library_files(root: Path) -> Iterator[Path]:
    for directory, _, filenames in os.walk(root, followlinks=False):
        for filename in sorted(filenames):
            path = Path(directory) / filename
            if path.is_symlink() or not path.is_file() or is_temp_file(path):
                continue
            yield path


def write_archive(library: LibraryService, target: Path) -> Record:
    """Write a full-library ZIP to `target` and return its `backup.json` contents."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}{TEMP_SUFFIX}")
    with library.lock:
        library.sync()
        files = list(_iter_library_files(library.paths.root))
        info: Record = {
            "format": BACKUP_FORMAT,
            "format_version": BACKUP_FORMAT_VERSION,
            "exported_at": utc_now(),
            "app_version": __version__,
            "schema_version": SCHEMA_VERSION,
            "library_id": library.manifest["library_id"],
            "library_name": library.manifest["name"],
            "counts": {
                "recipes": len(library.manifest["recipes"]),
                "meal_plans": len(library.list_plans()),
                "shopping_lists": len(library.list_shopping_lists()),
                "files": len(files),
            },
        }
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(INFO_NAME, dump_json(info))
                for filename in SCHEMA_FILES.values():
                    archive.write(library.registry.schema_dir / filename, SCHEMAS_PREFIX + filename)
                for path in files:
                    compression = zipfile.ZIP_STORED if path.suffix.lower() in _STORED_SUFFIXES else None
                    archive.write(
                        path, LIBRARY_PREFIX + library.paths.relative(path), compress_type=compression
                    )
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
    return info


def create_backup(library: LibraryService, prefix: str = "recipe-library") -> Record:
    name = f"{prefix}-{_stamp()}.zip"
    target = library.settings.backups_dir / name
    counter = 1
    while target.exists():
        counter += 1
        target = library.settings.backups_dir / f"{prefix}-{_stamp()}-{counter}.zip"
    info = write_archive(library, target)
    return {"name": target.name, "size": target.stat().st_size, "exported_at": info["exported_at"]}


def list_backups(settings: Settings) -> list[Record]:
    """Backups on the device, newest first."""
    if not settings.backups_dir.is_dir():
        return []
    backups = []
    for path in settings.backups_dir.glob("*.zip"):
        if path.is_file() and _BACKUP_NAME.match(path.name):
            stat_result = path.stat()
            modified = dt.datetime.fromtimestamp(stat_result.st_mtime, dt.UTC)
            backups.append(
                {
                    "name": path.name,
                    "size": stat_result.st_size,
                    "modified_at": modified.isoformat(timespec="seconds").replace("+00:00", "Z"),
                }
            )
    return sorted(backups, key=lambda b: (b["modified_at"], b["name"]), reverse=True)


def backup_path(settings: Settings, name: str) -> Path:
    if not _BACKUP_NAME.match(name):
        raise NotFoundError("backup", name)
    path = settings.backups_dir / name
    if not path.is_file() or path.is_symlink():
        raise NotFoundError("backup", name)
    return path


def delete_backup(settings: Settings, name: str) -> None:
    backup_path(settings, name).unlink()


@dataclass
class ArchiveReport:
    """What a restore would bring in, and everything that is wrong with the archive."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    info: Record = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> Record:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "counts": self.counts,
            "info": self.info,
        }


def _load_member(archive: zipfile.ZipFile, name: str, report: ArchiveReport) -> Any | None:
    try:
        return json.loads(read_zip_member(archive, name).decode("utf-8-sig"))
    except (ValueError, KeyError, zipfile.BadZipFile, OSError) as error:
        report.errors.append(f"{name}: unreadable ({error})")
        return None


def _safe_members(archive: zipfile.ZipFile, report: ArchiveReport, max_bytes: int) -> set[str]:
    names: set[str] = set()
    total = 0
    infos = archive.infolist()
    if len(infos) > MAX_ARCHIVE_ENTRIES:
        report.errors.append(f"the archive has more than {MAX_ARCHIVE_ENTRIES} entries")
        return names
    for info in infos:
        if info.is_dir():
            continue
        if stat.S_ISLNK(info.external_attr >> 16):
            report.errors.append(f"{info.filename}: symbolic links are not allowed")
            continue
        try:
            check_relative_path(info.filename)
        except UnsafePathError:
            report.errors.append(f"{info.filename!r}: unsafe path")
            continue
        total += info.file_size
        names.add(info.filename)
    if total > max_bytes:
        report.errors.append(
            f"the archive unpacks to {total} bytes, which is over the {max_bytes} byte limit"
        )
    return names


def inspect_archive(path: Path, registry: SchemaRegistry, *, max_bytes: int) -> ArchiveReport:
    """Validate every record in a library archive without touching the current library."""
    report = ArchiveReport()
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        report.errors.append("the file is not a ZIP archive")
        return report
    with archive:
        names = _safe_members(archive, report, max_bytes)
        if LIBRARY_PREFIX + MANIFEST_NAME not in names:
            report.errors.append("this is not a recipe library export: library/library.json is missing")
            return report
        if report.errors:
            return report

        if INFO_NAME in names:
            info = _load_member(archive, INFO_NAME, report)
            if isinstance(info, dict):
                report.info = info
                if info.get("format") != BACKUP_FORMAT:
                    report.errors.append("backup.json does not describe a recipe library backup")
                elif info.get("format_version", 0) > BACKUP_FORMAT_VERSION:
                    report.errors.append("the backup was made by a newer version of Recipe Library")
        else:
            report.warnings.append("backup.json is missing, so the export date and app version are unknown")

        manifest = _load_member(archive, LIBRARY_PREFIX + MANIFEST_NAME, report)
        if manifest is not None:
            report.errors += [f"library.json {issue}" for issue in registry.issues("library", manifest)]

        def members(folder: str) -> list[str]:
            prefix = LIBRARY_PREFIX + folder
            return sorted(
                n
                for n in names
                if n.startswith(prefix) and n.endswith(".json") and not n.endswith(TEMP_SUFFIX)
            )

        recipe_ids: dict[str, str] = {}
        for name in members("recipes/"):
            recipe = _load_member(archive, name, report)
            if recipe is None:
                continue
            issues = recipe_issues(registry, recipe, None)
            if issues:
                report.errors += [f"{name} {issue}" for issue in issues[:5]]
                continue
            if recipe["id"] in recipe_ids:
                report.errors.append(
                    f"{name}: duplicate recipe id {recipe['id']} (also in {recipe_ids[recipe['id']]})"
                )
                continue
            recipe_ids[recipe["id"]] = name
            for _, media_path in recipe_media_paths(recipe):
                if LIBRARY_PREFIX + media_path not in names:
                    report.warnings.append(f"{recipe['name']}: media file {media_path} is not in the archive")

        plan_count = list_count = 0
        for name in members("plans/meal-plans/"):
            plan = _load_member(archive, name, report)
            if plan is None:
                continue
            issues = registry.issues("meal_plan", plan)
            if issues:
                report.errors += [f"{name} {issue}" for issue in issues[:5]]
                continue
            plan_count += 1
            missing = {
                e["recipe_id"]
                for e in plan["entries"]
                if e.get("recipe_id") and e["recipe_id"] not in recipe_ids
            }
            if missing:
                report.warnings.append(
                    f"meal plan {plan['name']!r} refers to {len(missing)} recipe(s) not in the archive"
                )
        for name in members("plans/shopping-lists/"):
            shopping_list = _load_member(archive, name, report)
            if shopping_list is None:
                continue
            issues = registry.issues("shopping_list", shopping_list)
            if issues:
                report.errors += [f"{name} {issue}" for issue in issues[:5]]
                continue
            list_count += 1

        try:
            corrupt = archive.testzip()
        except (zipfile.BadZipFile, OSError) as error:
            corrupt = str(error)
        if corrupt:
            report.errors.append(f"the archive is damaged: {corrupt}")

        report.counts = {
            "recipes": len(recipe_ids),
            "meal_plans": plan_count,
            "shopping_lists": list_count,
            "media_files": sum(1 for n in names if n.startswith(LIBRARY_PREFIX + "media/")),
        }
    return report


def _extract_library(archive_path: Path, staging: Path) -> None:
    resolved_staging = staging.resolve()
    with zipfile.ZipFile(archive_path) as archive:
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith(LIBRARY_PREFIX):
                continue
            relative = check_relative_path(info.filename[len(LIBRARY_PREFIX) :])
            target = (resolved_staging / relative).resolve()
            if not target.is_relative_to(resolved_staging):
                raise UnsafePathError(f"path escapes the library: {info.filename!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle)
                handle.flush()
                os.fsync(handle.fileno())


def restore_archive(path: Path, library: LibraryService) -> Record:
    """Replace the library with the archive's contents.

    The archive is validated in full and unpacked beside the library first. The current library is
    backed up, then moved aside, and only removed after the restored one has opened successfully.
    """
    settings = library.settings
    report = inspect_archive(path, library.registry, max_bytes=settings.max_restore_bytes)
    if not report.ok:
        raise ValidationFailed([Issue("", error) for error in report.errors])

    stamp = _stamp()
    staging = settings.data_dir / f"library.restore-{stamp}"
    previous = settings.data_dir / f"library.previous-{stamp}"
    try:
        staging.mkdir(parents=True)
        with zipfile.ZipFile(path) as archive:
            needed = sum(info.file_size for info in archive.infolist())
        if shutil.disk_usage(settings.data_dir).free < needed * 2:
            raise BadRequestError(
                "not enough free space to restore safely (the current library is backed up first)"
            )
        _extract_library(path, staging)
        safety = create_backup(library, prefix="pre-restore")

        with library.lock:
            library.close()
            library.paths.root.rename(previous)
            try:
                staging.rename(library.paths.root)
                library.open()
                library.sync(force=True)
            except Exception:
                log.exception("restore failed after the swap; putting the previous library back")
                library.close()
                if library.paths.root.exists():
                    # Still in the archive, so nothing is lost by discarding the unpacked copy.
                    failed = settings.data_dir / f"library.failed-restore-{stamp}"
                    library.paths.root.rename(failed)
                    shutil.rmtree(failed, ignore_errors=True)
                previous.rename(library.paths.root)
                library.open()
                library.sync(force=True)
                raise
        shutil.rmtree(previous, ignore_errors=True)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return {"report": report.as_dict(), "safety_backup": safety["name"]}
