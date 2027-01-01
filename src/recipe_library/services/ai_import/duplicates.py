"""Likely duplicates of a draft among the recipes already in the library.

Compares the name, the set of ingredient names, the quantities of shared ingredients and the wording
of the method. Everything is computed locally; library contents are never sent to the AI service.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

Record = dict[str, Any]

LIKELY = 0.55
_WEIGHTS = {"name": 0.35, "ingredients": 0.35, "instructions": 0.2, "quantities": 0.1}
_NON_WORD = re.compile(r"[^a-z0-9]+")


def _words(text: str) -> list[str]:
    return [word for word in _NON_WORD.sub(" ", text.casefold()).split() if word]


def _stem(word: str) -> str:
    return (
        word[:-2]
        if word.endswith("es") and len(word) > 4
        else word[:-1]
        if word.endswith("s") and len(word) > 3
        else word
    )


def _ingredients(recipe: Record) -> dict[str, tuple[Any, Any]]:
    found: dict[str, tuple[Any, Any]] = {}
    for group in recipe.get("ingredients") or []:
        for item in group.get("items") or []:
            key = " ".join(_stem(word) for word in _words(str(item.get("name", ""))))
            if key:
                found.setdefault(key, (item.get("quantity"), item.get("unit")))
    return found


def _method_words(recipe: Record) -> set[str]:
    text = " ".join(
        step.get("text", "")
        for section in recipe.get("instructions") or []
        for step in section.get("steps") or []
    )
    return {_stem(word) for word in _words(text) if len(word) > 3}


def _jaccard(left: set[str], right: set[str]) -> float | None:
    return len(left & right) / len(left | right) if left and right else None


def similarity(draft: Record, existing: Record) -> tuple[float, list[str]]:
    """(score from 0 to 1, human-readable reasons)."""
    scores: dict[str, float] = {}
    reasons: list[str] = []
    draft_name, existing_name = (
        " ".join(_words(draft.get("name", ""))),
        " ".join(_words(existing.get("name", ""))),
    )
    if draft_name and existing_name:
        scores["name"] = SequenceMatcher(None, draft_name, existing_name).ratio()
        if scores["name"] >= 0.85:
            reasons.append("same name" if scores["name"] == 1 else "very similar name")

    ours, theirs = _ingredients(draft), _ingredients(existing)
    shared = _jaccard(set(ours), set(theirs))
    if shared is not None:
        scores["ingredients"] = shared
        if shared >= 0.6:
            reasons.append(
                f"{len(set(ours) & set(theirs))} of {len(set(ours) | set(theirs))} ingredients in common"
            )
        comparable = [
            name
            for name in set(ours) & set(theirs)
            if ours[name][0] is not None and theirs[name][0] is not None
        ]
        if comparable:
            scores["quantities"] = sum(1 for name in comparable if ours[name] == theirs[name]) / len(
                comparable
            )
            if scores["quantities"] >= 0.8 and len(comparable) >= 2:
                reasons.append("same quantities")

    method = _jaccard(_method_words(draft), _method_words(existing))
    if method is not None:
        scores["instructions"] = method
        if method >= 0.6:
            reasons.append("similar method")

    weight = sum(_WEIGHTS[name] for name in scores)
    score = sum(_WEIGHTS[name] * value for name, value in scores.items()) / weight if weight else 0.0
    draft_url, existing_url = (
        (draft.get("source") or {}).get("url"),
        (existing.get("source") or {}).get("url"),
    )
    if draft_url and draft_url == existing_url:
        reasons.insert(0, "same web address")
        score = max(score, 0.9)
    elif scores.get("name", 0) >= 0.95:
        score = max(score, LIKELY)
    return round(score, 2), reasons


def find_duplicates(draft: Record, existing: list[Record], limit: int = 5) -> list[Record]:
    matches = []
    for recipe in existing:
        score, reasons = similarity(draft, recipe)
        if score >= LIKELY:
            matches.append(
                {
                    "id": recipe["id"],
                    "name": recipe["name"],
                    "status": recipe.get("status"),
                    "score": score,
                    "reasons": reasons or ["similar overall"],
                }
            )
    return sorted(matches, key=lambda match: match["score"], reverse=True)[:limit]
