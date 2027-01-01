"""Domain errors. The web layer maps these onto HTTP responses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Issue:
    """One validation problem, located by a JSON-pointer-like path into the record."""

    path: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "message": self.message}

    def __str__(self) -> str:
        return f"{self.path}: {self.message}" if self.path else self.message


class LibraryError(Exception):
    """Base class for errors the caller can act on."""


class NotFoundError(LibraryError):
    def __init__(self, kind: str, identifier: str) -> None:
        super().__init__(f"{kind} {identifier} not found")
        self.kind = kind
        self.identifier = identifier


class ValidationFailed(LibraryError):
    def __init__(self, issues: list[Issue]) -> None:
        super().__init__("; ".join(str(issue) for issue in issues) or "validation failed")
        self.issues = issues


class RevisionConflict(LibraryError):
    """A recipe write was based on a revision that is no longer current."""

    def __init__(self, expected: int | None, current: dict[str, Any], conflict_copy: str) -> None:
        current_revision = current["metadata"]["revision"]
        super().__init__(f"expected revision {expected}, but the current revision is {current_revision}")
        self.expected = expected
        self.current = current
        self.conflict_copy = conflict_copy


class StaleDocumentError(LibraryError):
    """A meal plan or shopping list changed since the caller read it."""

    def __init__(self, kind: str, current: dict[str, Any]) -> None:
        super().__init__(f"{kind} was changed by someone else; reload and try again")
        self.kind = kind
        self.current = current


class AlreadyExistsError(LibraryError):
    pass


class UnsafePathError(LibraryError):
    pass


class BadRequestError(LibraryError):
    pass


class UnsupportedError(LibraryError):
    pass


class UnauthenticatedError(LibraryError):
    """The request carries no Home Assistant identity, and the action needs one."""


class ForbiddenError(LibraryError):
    """The identified user is not allowed to do this."""
