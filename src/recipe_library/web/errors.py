"""Translate domain errors into HTTP responses: JSON for the API, a page for everything else."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from recipe_library.errors import (
    AlreadyExistsError,
    BadRequestError,
    ForbiddenError,
    LibraryError,
    NotFoundError,
    RevisionConflict,
    StaleDocumentError,
    UnauthenticatedError,
    UnsafePathError,
    UnsupportedError,
    ValidationFailed,
)
from recipe_library.web.context import render


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/") or request.url.path == "/health"


def _status(error: LibraryError) -> int:
    if isinstance(error, NotFoundError):
        return 404
    if isinstance(error, UnauthenticatedError):
        return 401
    if isinstance(error, ForbiddenError):
        return 403
    if isinstance(error, ValidationFailed):
        return 422
    if isinstance(error, RevisionConflict | StaleDocumentError | AlreadyExistsError):
        return 409
    if isinstance(error, UnsupportedError):
        return 415
    if isinstance(error, BadRequestError | UnsafePathError):
        return 400
    return 500


def _body(error: LibraryError) -> dict[str, object]:
    body: dict[str, object] = {"detail": str(error)}
    if isinstance(error, ValidationFailed):
        body = {"detail": "validation failed", "issues": [issue.as_dict() for issue in error.issues]}
    elif isinstance(error, RevisionConflict):
        body = {
            "detail": "revision conflict",
            "message": str(error),
            "expected_revision": error.expected,
            "current_revision": error.current["metadata"]["revision"],
            "conflict_copy": error.conflict_copy,
            "current": error.current,
        }
    elif isinstance(error, StaleDocumentError):
        body["current"] = error.current
    return body


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(LibraryError)
    async def library_error(request: Request, error: LibraryError) -> Response:
        status = _status(error)
        if _wants_json(request):
            return JSONResponse(_body(error), status_code=status)
        issues = [str(issue) for issue in error.issues] if isinstance(error, ValidationFailed) else []
        title = "Not found" if status == 404 else "That did not work"
        return render(
            request, "error.html", status_code=status, title=title, message=str(error), issues=issues
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> Response:
        if _wants_json(request):
            return JSONResponse(
                {"detail": error.detail}, status_code=error.status_code, headers=error.headers
            )
        title = "Not found" if error.status_code == 404 else "That did not work"
        return render(
            request,
            "error.html",
            status_code=error.status_code,
            title=title,
            message=str(error.detail),
            issues=[],
        )
