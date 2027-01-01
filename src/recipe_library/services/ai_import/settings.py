"""AI integration settings, the stored API key, and usage records.

The key is kept on the app's private data volume under secrets/, readable only by the app user.
It is read from disk for each provider call, so a new key takes effect without a restart, and it
is never placed in settings, logs, API responses or exports. Only a masked form is ever shown.
"""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
import threading
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from recipe_library.config import Settings
from recipe_library.errors import Issue, ValidationFailed
from recipe_library.repositories.files import atomic_write_json, read_json

Record = dict[str, Any]

DEFAULT_MODEL = "gpt-4o"
KEY_FILENAME = "openai_api_key"
HISTORY_LIMIT = 100
_KEY_FORMAT = re.compile(r"^sk-[A-Za-z0-9_-]{16,250}$")
_MODEL_FORMAT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
LIMITS = {"max_upload_mb": (1, 50), "max_pdf_pages": (1, 100), "timeout_seconds": (10, 600)}


@dataclass(frozen=True)
class AiSettings:
    enabled: bool = False
    model: str = DEFAULT_MODEL
    max_upload_mb: int = 20
    max_pdf_pages: int = 30
    timeout_seconds: int = 120

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def issues(self) -> list[Issue]:
        found = []
        if not _MODEL_FORMAT.match(self.model):
            found.append(Issue("/model", "enter a model name such as gpt-4o"))
        for name, (low, high) in LIMITS.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                found.append(Issue(f"/{name}", f"must be a whole number from {low} to {high}"))
        return found


def mask_key(key: str) -> str:
    return f"sk-••••••••••••{key[-4:]}"


class AiSettingsStore:
    def __init__(self, settings: Settings) -> None:
        self._settings_path = settings.settings_dir / "ai.json"
        self._usage_path = settings.settings_dir / "ai-usage.json"
        self._secrets_dir = settings.secrets_dir
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ non-secret settings

    def load(self) -> AiSettings:
        with self._lock:
            try:
                stored = read_json(self._settings_path)
            except (OSError, ValueError):
                return AiSettings()
            known = (
                {k: v for k, v in stored.items() if k in AiSettings.__dataclass_fields__}
                if isinstance(stored, dict)
                else {}
            )
            candidate = AiSettings(**known)
            return (
                AiSettings() if candidate.issues() or not isinstance(candidate.enabled, bool) else candidate
            )

    def save(self, new: AiSettings) -> AiSettings:
        issues = new.issues()
        if issues:
            raise ValidationFailed(issues)
        if new.enabled and not self.has_key():
            raise ValidationFailed([Issue("/enabled", "add an OpenAI API key before turning AI import on")])
        with self._lock:
            atomic_write_json(self._settings_path, asdict(new))
        return new

    # ------------------------------------------------------------------ the API key

    @property
    def key_path(self) -> Path:
        return self._secrets_dir / KEY_FILENAME

    def has_key(self) -> bool:
        return self.read_key() is not None

    def read_key(self) -> str | None:
        try:
            key = self.key_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return key or None

    def masked_key(self) -> str | None:
        key = self.read_key()
        return mask_key(key) if key else None

    def write_key(self, key: str) -> None:
        """Validate and store a new key, replacing any previous one atomically."""
        key = key.strip()
        if not _KEY_FORMAT.match(key):
            # The message must not echo what was typed: it may be a real key with a stray character.
            raise ValidationFailed(
                [Issue("/api_key", "that does not look like an OpenAI API key (it should start with “sk-”)")]
            )
        with self._lock:
            self._secrets_dir.mkdir(parents=True, exist_ok=True)
            self._secrets_dir.chmod(0o700)
            # mkstemp creates the file readable by the owner only, so the key is never briefly exposed.
            handle, temporary = tempfile.mkstemp(prefix=".key.", dir=self._secrets_dir)
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as file:
                    file.write(key)
                    file.flush()
                    os.fsync(file.fileno())
                Path(temporary).chmod(0o600)
                Path(temporary).replace(self.key_path)
            except BaseException:
                with contextlib.suppress(OSError):
                    Path(temporary).unlink()
                raise
            if self.read_key() != key:
                raise OSError("the API key could not be read back after saving")

    def delete_key(self) -> None:
        """Remove the key. AI import cannot work without one, so it is switched off as well."""
        with self._lock:
            self.key_path.unlink(missing_ok=True)
            current = self.load()
            if current.enabled:
                atomic_write_json(self._settings_path, asdict(replace(current, enabled=False)))

    # ------------------------------------------------------------------ status and usage

    def status(self) -> Record:
        """Everything about the integration that is safe to show. Never includes the key itself."""
        current = self.load()
        masked = self.masked_key()
        if masked is None:
            reason = "An administrator needs to add an OpenAI API key before AI import can be used."
        elif not current.enabled:
            reason = "AI import is switched off. An administrator can turn it on in Administration."
        else:
            reason = ""
        return {
            **asdict(current),
            "key_configured": masked is not None,
            "key_masked": masked,
            "available": masked is not None and current.enabled,
            "unavailable_reason": reason,
            "limits": {name: {"min": low, "max": high} for name, (low, high) in LIMITS.items()},
        }

    def record_event(self, event: Record) -> None:
        """Append to the bounded import history and add to the running totals."""
        with self._lock:
            usage = self.usage()
            totals = usage["totals"]
            totals["imports"] += 1
            totals["failed"] += 1 if event.get("status") == "failed" else 0
            for name in ("input_tokens", "output_tokens", "requests"):
                totals[name] += int(event.get(name) or 0)
            usage["history"] = [event, *usage["history"]][:HISTORY_LIMIT]
            atomic_write_json(self._usage_path, usage)

    def usage(self) -> Record:
        empty: Record = {
            "totals": {"imports": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "requests": 0},
            "history": [],
        }
        try:
            stored = read_json(self._usage_path)
        except (OSError, ValueError):
            return empty
        if not isinstance(stored, dict) or not isinstance(stored.get("history"), list):
            return empty
        return {"totals": {**empty["totals"], **(stored.get("totals") or {})}, "history": stored["history"]}
