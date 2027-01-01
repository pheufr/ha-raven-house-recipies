"""Provider interface for recipe extraction, independent of any one AI vendor."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

Record = dict[str, Any]

# Why a provider call failed, in terms an administrator can act on.
MISSING_KEY = "missing_key"
INVALID_KEY = "invalid_key"
QUOTA = "quota"
RATE_LIMITED = "rate_limited"
NETWORK = "network"
SERVICE = "service"
UNSUPPORTED_MODEL = "unsupported_model"
BAD_REQUEST = "bad_request"
MALFORMED_RESPONSE = "malformed_response"
REFUSED = "refused"
TOO_LARGE = "too_large"


class ProviderError(Exception):
    """A failed provider call. `message` is safe to show: it never contains credentials."""

    def __init__(self, category: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.category = category
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class SourcePart:
    """One piece of the source to extract from: text, an image or a PDF."""

    kind: str  # "text" | "image" | "pdf"
    text: str = ""
    data: bytes = b""
    media_type: str = ""
    filename: str = ""


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    requests: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "requests": self.requests,
        }


@dataclass(frozen=True)
class ProviderResult:
    data: Any
    usage: Usage
    model: str


class ExtractionProvider(ABC):
    """Turns source material into JSON that follows a given schema. Knows nothing about recipes."""

    name: str

    @abstractmethod
    def extract_json(
        self, parts: list[SourcePart], *, instructions: str, schema_name: str, schema: Record
    ) -> ProviderResult:
        """Return data matching `schema`. Raises ProviderError."""

    @abstractmethod
    def test_connection(self) -> None:
        """Check credentials and model access cheaply. Raises ProviderError when something is wrong."""
