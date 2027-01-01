"""Disposable SQLite index over the recipe files.

The index is a cache: it can be deleted at any time and is rebuilt from the canonical JSON files.
It records each file's size and modification time so that changes made outside the app are noticed.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any

from recipe_library.models.queries import SORT_OPTIONS, RecipeQuery

Record = dict[str, Any]
log = logging.getLogger(__name__)

INDEX_VERSION = 1

_DDL = """
CREATE TABLE files (
    path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    recipe_id TEXT,
    error TEXT,
    name TEXT,
    name_sort TEXT,
    status TEXT,
    course TEXT,
    prep_minutes INTEGER,
    total_minutes INTEGER,
    updated_at TEXT,
    search_text TEXT,
    summary TEXT
);
CREATE INDEX files_recipe_id ON files (recipe_id);
CREATE TABLE facets (
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    value_fold TEXT NOT NULL
);
CREATE INDEX facets_path ON facets (path);
CREATE INDEX facets_lookup ON facets (kind, value_fold);
-- When a UUID appears in several files, the first path alphabetically is the recipe; the rest are reported.
CREATE VIEW current_recipes AS
    SELECT * FROM files
    WHERE error IS NULL AND recipe_id IS NOT NULL
      AND path = (SELECT MIN(other.path) FROM files AS other
                  WHERE other.recipe_id = files.recipe_id AND other.error IS NULL);
"""

_ORDER_BY = {
    "name": "name_sort, path",
    "updated": "updated_at DESC, name_sort",
    "prep": "prep_minutes IS NULL, prep_minutes, name_sort",
    "total": "total_minutes IS NULL, total_minutes, name_sort",
}
assert set(_ORDER_BY) == set(SORT_OPTIONS)


def total_minutes(timing: Record) -> int | None:
    if "total_minutes" in timing:
        return int(timing["total_minutes"])
    parts = [timing[key] for key in ("prep_minutes", "cook_minutes", "rest_minutes") if key in timing]
    return int(sum(parts)) if parts else None


def summarise(recipe: Record) -> Record:
    """The fields list views need, so they never have to open the recipe file."""
    classification = recipe["classification"]
    timing = recipe["timing"]
    dietary = recipe.get("dietary") or {}
    return {
        "id": recipe["id"],
        "name": recipe["name"],
        "description": recipe.get("description", ""),
        "status": recipe["status"],
        "course": classification.get("course"),
        "cuisine": classification.get("cuisine"),
        "categories": classification.get("categories", []),
        "tags": classification.get("tags", []),
        "dietary": sorted(key for key, value in dietary.items() if value is True),
        "yield": recipe["yield"],
        "prep_minutes": timing.get("prep_minutes"),
        "cook_minutes": timing.get("cook_minutes"),
        "total_minutes": total_minutes(timing),
        "primary_image": (recipe.get("media") or {}).get("primary_image"),
        "revision": recipe["metadata"]["revision"],
        "updated_at": recipe["metadata"]["updated_at"],
        "updated_by": recipe["metadata"].get("updated_by"),
    }


def _search_text(recipe: Record) -> str:
    classification = recipe["classification"]
    words = [recipe["name"], recipe.get("description", ""), classification.get("cuisine", "")]
    words += classification.get("categories", []) + classification.get("tags", [])
    words += [item["name"] for group in recipe["ingredients"] for item in group["items"]]
    return " ".join(words).casefold()


class SearchIndex:
    def __init__(self, db_path: Path | None) -> None:
        self._lock = threading.RLock()
        self.db_path = db_path
        self.rebuilt = False
        self._db = self._open()

    def _open(self) -> sqlite3.Connection:
        if self.db_path is not None:
            for attempt in range(2):
                try:
                    self.db_path.parent.mkdir(parents=True, exist_ok=True)
                    db = sqlite3.connect(self.db_path, check_same_thread=False)
                    self._prepare(db)
                    return db
                except (sqlite3.Error, OSError) as error:
                    log.warning("search index at %s is unusable (%s); rebuilding", self.db_path, error)
                    with contextlib.suppress(OSError):
                        self.db_path.unlink(missing_ok=True)
                    if attempt:
                        break
        # The index is optional: without a usable cache directory, keep it in memory.
        db = sqlite3.connect(":memory:", check_same_thread=False)
        self._prepare(db)
        return db

    def _prepare(self, db: sqlite3.Connection) -> None:
        db.row_factory = sqlite3.Row
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != INDEX_VERSION:
            for row in db.execute(
                "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            ).fetchall():
                if row["type"] in {"table", "view"}:
                    db.execute(f"DROP {row['type']} IF EXISTS {row['name']}")
            db.executescript(_DDL)
            db.execute(f"PRAGMA user_version = {INDEX_VERSION}")
            db.commit()
            self.rebuilt = True
        db.execute("SELECT COUNT(*) FROM current_recipes").fetchone()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def clear(self) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM facets")
            self._db.execute("DELETE FROM files")

    def file_states(self) -> dict[str, tuple[int, int]]:
        with self._lock:
            rows = self._db.execute("SELECT path, mtime_ns, size FROM files").fetchall()
        return {row["path"]: (row["mtime_ns"], row["size"]) for row in rows}

    def remove(self, paths: set[str]) -> None:
        with self._lock, self._db:
            for path in paths:
                self._db.execute("DELETE FROM facets WHERE path = ?", (path,))
                self._db.execute("DELETE FROM files WHERE path = ?", (path,))

    def upsert_invalid(self, path: str, state: tuple[int, int], error: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM facets WHERE path = ?", (path,))
            self._db.execute(
                "INSERT OR REPLACE INTO files (path, mtime_ns, size, error) VALUES (?, ?, ?, ?)",
                (path, state[0], state[1], error),
            )

    def upsert_valid(self, path: str, state: tuple[int, int], recipe: Record) -> None:
        summary = summarise(recipe)
        facets = [("category", value) for value in summary["categories"]]
        facets += [("tag", value) for value in summary["tags"]]
        facets += [("dietary", value) for value in summary["dietary"]]
        with self._lock, self._db:
            self._db.execute("DELETE FROM facets WHERE path = ?", (path,))
            self._db.execute(
                "INSERT OR REPLACE INTO files (path, mtime_ns, size, recipe_id, error, name, name_sort,"
                " status, course, prep_minutes, total_minutes, updated_at, search_text, summary)"
                " VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    path,
                    state[0],
                    state[1],
                    recipe["id"],
                    recipe["name"],
                    recipe["name"].casefold(),
                    recipe["status"],
                    summary["course"],
                    summary["prep_minutes"],
                    summary["total_minutes"],
                    summary["updated_at"],
                    _search_text(recipe),
                    json.dumps(summary, ensure_ascii=False),
                ),
            )
            self._db.executemany(
                "INSERT INTO facets (path, kind, value, value_fold) VALUES (?, ?, ?, ?)",
                [(path, kind, value, value.casefold()) for kind, value in facets],
            )

    def path_for(self, recipe_id: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT path FROM current_recipes WHERE recipe_id = ?", (recipe_id,)
            ).fetchone()
        return row["path"] if row else None

    def manifest_entries(self) -> list[dict[str, str]]:
        with self._lock:
            rows = self._db.execute("SELECT recipe_id, path FROM current_recipes ORDER BY path").fetchall()
        return [{"id": row["recipe_id"], "path": row["path"]} for row in rows]

    def invalid_files(self) -> list[dict[str, str]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT path, error FROM files WHERE error IS NOT NULL ORDER BY path"
            ).fetchall()
        return [{"path": row["path"], "error": row["error"]} for row in rows]

    def duplicates(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT recipe_id, path FROM files WHERE error IS NULL AND recipe_id IN ("
                " SELECT recipe_id FROM files WHERE error IS NULL AND recipe_id IS NOT NULL"
                " GROUP BY recipe_id HAVING COUNT(*) > 1) ORDER BY recipe_id, path"
            ).fetchall()
        grouped: dict[str, list[str]] = {}
        for row in rows:
            grouped.setdefault(row["recipe_id"], []).append(row["path"])
        return [{"id": recipe_id, "paths": paths} for recipe_id, paths in grouped.items()]

    def status_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT status, COUNT(*) AS n FROM current_recipes GROUP BY status"
            ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    def facet_values(self) -> dict[str, list[str]]:
        """Distinct categories, tags and courses in use by recipes that are not archived."""
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT kind, value FROM facets WHERE path IN"
                " (SELECT path FROM current_recipes WHERE status != 'archived') ORDER BY value_fold"
            ).fetchall()
            courses = self._db.execute(
                "SELECT DISTINCT course FROM current_recipes"
                " WHERE course IS NOT NULL AND status != 'archived'"
            ).fetchall()
        values: dict[str, list[str]] = {"category": [], "tag": [], "dietary": []}
        for row in rows:
            values[row["kind"]].append(row["value"])
        values["course"] = sorted(row["course"] for row in courses)
        return values

    def search(self, query: RecipeQuery) -> list[Record]:
        clauses: list[str] = []
        params: list[Any] = []
        if query.status == "current":
            clauses.append("status != 'archived'")
        elif query.status != "all":
            clauses.append("status = ?")
            params.append(query.status)
        for term in query.text.casefold().split():
            clauses.append("instr(search_text, ?) > 0")
            params.append(term)
        if query.course:
            clauses.append("course = ?")
            params.append(query.course)
        wanted = [("category", query.category), ("tag", query.tag)] + [
            ("dietary", flag) for flag in query.dietary
        ]
        for kind, value in wanted:
            if value:
                clauses.append(
                    "EXISTS (SELECT 1 FROM facets WHERE facets.path = current_recipes.path"
                    " AND kind = ? AND value_fold = ?)"
                )
                params += [kind, value.casefold()]
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        # Both interpolated fragments come from fixed tables above, never from the request.
        order = _ORDER_BY.get(query.sort, _ORDER_BY["name"])
        sql = f"SELECT summary FROM current_recipes {where} ORDER BY {order}"  # noqa: S608
        if query.limit is not None:
            sql += " LIMIT ?"
            params.append(query.limit)
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [json.loads(row["summary"]) for row in rows]
