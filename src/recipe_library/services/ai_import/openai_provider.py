"""OpenAI Responses API implementation of the extraction provider.

Uses the standard library for HTTP so the API key lives in exactly one code path: it is read from
the secret store for each call, placed in the Authorization header, and never logged or returned.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from recipe_library.services.ai_import import provider as p
from recipe_library.services.ai_import.provider import (
    ExtractionProvider,
    ProviderError,
    ProviderResult,
    SourcePart,
    Usage,
)

Record = dict[str, Any]
log = logging.getLogger(__name__)

MAX_OUTPUT_TOKENS = 32_000
MAX_RETRIES = 2
_KEY_LIKE = re.compile(r"sk-[A-Za-z0-9_\-*.]{6,}")


@dataclass(frozen=True)
class HttpRequest:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None
    timeout: float


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


class TransportError(Exception):
    """The request never produced an HTTP response (DNS, connection, TLS or timeout)."""


Transport = Callable[[HttpRequest], HttpResponse]


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    # Following a redirect would resend the Authorization header to wherever it points.
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def urllib_transport(request: HttpRequest) -> HttpResponse:
    opener = urllib.request.build_opener(_NoRedirects)
    outgoing = urllib.request.Request(  # noqa: S310 - the URL is the configured HTTPS API base
        request.url, data=request.body, headers=request.headers, method=request.method
    )
    try:
        with opener.open(outgoing, timeout=request.timeout) as response:
            return HttpResponse(response.status, response.read(), dict(response.headers.items()))
    except urllib.error.HTTPError as error:
        return HttpResponse(error.code, error.read(), dict(error.headers.items()) if error.headers else {})
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise TransportError(type(reason).__name__ if not isinstance(reason, str) else reason) from None


def redact(text: str, secret: str | None = None) -> str:
    """Remove anything that is, or looks like, an API key from text bound for logs or the screen."""
    if secret:
        text = text.replace(secret, "[redacted]")
    return _KEY_LIKE.sub("sk-[redacted]", text)


def _content(part: SourcePart) -> Record:
    if part.kind == "text":
        return {"type": "input_text", "text": part.text}
    encoded = base64.b64encode(part.data).decode("ascii")
    if part.kind == "image":
        return {
            "type": "input_image",
            "image_url": f"data:{part.media_type};base64,{encoded}",
            "detail": "high",
        }
    return {
        "type": "input_file",
        "filename": part.filename or "document.pdf",
        "file_data": f"data:application/pdf;base64,{encoded}",
    }


class OpenAIProvider(ExtractionProvider):
    name = "openai"

    def __init__(
        self,
        *,
        read_api_key: Callable[[], str | None],
        model: str,
        base_url: str,
        timeout: float,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._read_api_key = read_api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self._sleep = sleep

    # ------------------------------------------------------------------ public

    def extract_json(
        self, parts: list[SourcePart], *, instructions: str, schema_name: str, schema: Record
    ) -> ProviderResult:
        payload = {
            "model": self.model,
            "instructions": instructions,
            "input": [{"role": "user", "content": [_content(part) for part in parts]}],
            "text": {
                "format": {"type": "json_schema", "name": schema_name, "strict": True, "schema": schema}
            },
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            # The source is a household's own document; do not keep it on the provider's side.
            "store": False,
        }
        body, requests = self._call("POST", "/responses", payload)
        text = self._output_text(body)
        try:
            data = json.loads(text)
        except ValueError:
            raise ProviderError(
                p.MALFORMED_RESPONSE, "The AI service returned a reply that is not valid JSON."
            ) from None
        reported = body.get("usage")
        usage: Record = reported if isinstance(reported, dict) else {}
        return ProviderResult(
            data=data,
            usage=Usage(
                input_tokens=int(usage.get("input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                total_tokens=int(usage.get("total_tokens") or 0),
                requests=requests,
            ),
            model=str(body.get("model") or self.model),
        )

    def test_connection(self) -> None:
        # Free: proves the key is accepted and the configured model exists for this account.
        self._call("GET", f"/models/{self.model}", None, retries=0)
        # A few tokens: proves the account can actually generate (quota, billing, Responses API access).
        probe = {
            "model": self.model,
            "input": "Reply with the single word OK.",
            "max_output_tokens": 16,
            "store": False,
        }
        self._call("POST", "/responses", probe, retries=0)

    # ------------------------------------------------------------------ internals

    def _call(
        self, method: str, path: str, payload: Record | None, *, retries: int = MAX_RETRIES
    ) -> tuple[Record, int]:
        api_key = self._read_api_key()
        if not api_key:
            raise ProviderError(p.MISSING_KEY, "No OpenAI API key is configured.")
        headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = HttpRequest(method, f"{self.base_url}{path}", headers, body, self.timeout)

        attempt = 0
        while True:
            attempt += 1
            try:
                error = self._attempt(request, api_key)
            except ProviderError as failure:
                error = failure
            if not isinstance(error, ProviderError):
                return error, attempt
            if not error.retryable or attempt > retries:
                # Operational detail only: never the key, never the source being imported.
                log.warning(
                    "OpenAI %s %s failed (%s) after %d attempt(s)", method, path, error.category, attempt
                )
                raise error
            self._sleep(min(2.0**attempt, 10.0))

    def _attempt(self, request: HttpRequest, api_key: str) -> Record | ProviderError:
        try:
            response = self._transport(request)
        except TransportError as error:
            detail = redact(str(error), api_key)
            return ProviderError(p.NETWORK, f"Could not reach the AI service ({detail}).", retryable=True)
        except Exception as error:
            detail = redact(f"{type(error).__name__}: {error}", api_key)
            return ProviderError(p.NETWORK, f"Could not reach the AI service ({detail}).", retryable=True)
        if response.status == 200:
            try:
                parsed = json.loads(response.body.decode("utf-8"))
            except ValueError:
                return ProviderError(
                    p.MALFORMED_RESPONSE, "The AI service returned a reply that could not be read."
                )
            if not isinstance(parsed, dict):
                return ProviderError(p.MALFORMED_RESPONSE, "The AI service returned an unexpected reply.")
            return parsed
        return self._http_error(response, api_key)

    def _http_error(self, response: HttpResponse, api_key: str) -> ProviderError:
        code, message, param = "", "", ""
        try:
            error = json.loads(response.body.decode("utf-8")).get("error") or {}
            code = str(error.get("code") or error.get("type") or "")
            message = redact(str(error.get("message") or ""), api_key)[:300]
            param = str(error.get("param") or "")
        except (ValueError, AttributeError):
            pass
        status = response.status
        if status == 401:
            return ProviderError(
                p.INVALID_KEY, "OpenAI rejected the API key. Check that it is correct and still active."
            )
        if code == "model_not_found" or (status in {400, 404} and param == "model") or status == 404:
            return ProviderError(
                p.UNSUPPORTED_MODEL,
                f"The model “{self.model}” is not available to this API key. "
                "Choose another model in the AI settings.",
            )
        if status == 403:
            return ProviderError(
                p.INVALID_KEY, "This API key is not permitted to use the OpenAI API or this model."
            )
        if status == 429:
            if code in {"insufficient_quota", "billing_hard_limit_reached", "billing_not_active"}:
                return ProviderError(
                    p.QUOTA,
                    "The OpenAI account has no remaining quota or has a billing problem. "
                    "Check its billing page.",
                )
            return ProviderError(
                p.RATE_LIMITED, "OpenAI is rate limiting this account. Try again in a minute.", retryable=True
            )
        if status >= 500:
            return ProviderError(
                p.SERVICE, f"OpenAI had a problem (HTTP {status}). Try again later.", retryable=True
            )
        if status == 413:
            return ProviderError(
                p.TOO_LARGE, "The source is too large for the AI service. Try fewer pages or a smaller file."
            )
        detail = f" OpenAI said: {message}" if message else ""
        return ProviderError(p.BAD_REQUEST, f"OpenAI could not process the request (HTTP {status}).{detail}")

    @staticmethod
    def _output_text(body: Record) -> str:
        status = body.get("status")
        if status == "incomplete":
            reason = (body.get("incomplete_details") or {}).get("reason")
            if reason == "max_output_tokens":
                raise ProviderError(
                    p.TOO_LARGE,
                    "The source holds more than can be extracted in one go. Import fewer pages at a time.",
                )
            raise ProviderError(
                p.REFUSED, "The AI service stopped before finishing, because of its content filter."
            )
        if status == "failed":
            raise ProviderError(
                p.SERVICE, "The AI service could not complete the extraction. Try again later."
            )
        texts: list[str] = []
        output = body.get("output")
        for item in output if isinstance(output, list) else []:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            contents = item.get("content")
            for content in contents if isinstance(contents, list) else []:
                if not isinstance(content, dict):
                    continue
                if content.get("type") == "refusal":
                    raise ProviderError(p.REFUSED, "The AI service declined to process this source.")
                if content.get("type") == "output_text" and isinstance(content.get("text"), str):
                    texts.append(content["text"])
        if not texts:
            raise ProviderError(p.MALFORMED_RESPONSE, "The AI service returned no text.")
        return "".join(texts)
