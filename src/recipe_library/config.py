"""Runtime configuration, read once from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

SUPERVISOR_INGRESS_PROXY = "172.30.32.2"
DEFAULT_PORT = 8099
MIB = 1024 * 1024


def default_schema_dir() -> Path:
    """Schemas ship inside the wheel; a source checkout keeps them in the repository's `schema/`."""
    packaged = Path(__file__).resolve().parent / "schemas"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2] / "schema"


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("/data")
    schema_dir: Path = field(default_factory=default_schema_dir)
    host: str = "0.0.0.0"  # noqa: S104 - the container port is only reachable through Supervisor
    port: int = DEFAULT_PORT
    trusted_proxies: frozenset[str] = frozenset({SUPERVISOR_INGRESS_PROXY})
    # Development only: serve peers other than the Ingress proxy. Their identity headers are never trusted.
    allow_untrusted_peers: bool = False
    max_image_bytes: int = 10 * MIB
    max_import_bytes: int = 200 * MIB
    max_restore_bytes: int = 2048 * MIB

    @property
    def library_dir(self) -> Path:
        return self.data_dir / "library"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        proxies = env.get("RECIPE_LIBRARY_TRUSTED_PROXIES", SUPERVISOR_INGRESS_PROXY)
        schema_dir = env.get("RECIPE_LIBRARY_SCHEMA_DIR")
        return cls(
            data_dir=Path(env.get("RECIPE_LIBRARY_DATA_DIR", "/data")),
            schema_dir=Path(schema_dir) if schema_dir else default_schema_dir(),
            host=env.get("RECIPE_LIBRARY_HOST", "0.0.0.0"),  # noqa: S104
            port=int(env.get("RECIPE_LIBRARY_PORT", str(DEFAULT_PORT))),
            trusted_proxies=frozenset(p.strip() for p in proxies.split(",") if p.strip()),
            allow_untrusted_peers=_env_flag("RECIPE_LIBRARY_ALLOW_UNTRUSTED_PEERS"),
        )
