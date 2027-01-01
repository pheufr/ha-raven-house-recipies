from __future__ import annotations

import contextlib
import copy
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from recipe_library.config import SUPERVISOR_INGRESS_PROXY, Settings
from recipe_library.ingress import Identity
from recipe_library.main import create_app
from recipe_library.services.library import LibraryService
from recipe_library.services.validation import SchemaRegistry

Record = dict[str, Any]

FIXTURES = Path(__file__).parent / "fixtures"
ALEX_HEADERS = {
    "X-Remote-User-Id": "0f8fad5bd9cb469fa16570867728950e",
    "X-Remote-User-Name": "alex",
    "X-Remote-User-Display-Name": "Alex",
}
ALEX_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
ALEX = Identity(ALEX_ID, "alex", "Alex")
SAM = Identity("7c9e6679-7425-40de-944b-e07fc1f90ae7", "sam", "Sam")

BASE_RECIPE: Record = {
    "name": "Tomato soup",
    "description": "A quick weeknight soup.",
    "status": "active",
    "classification": {"categories": ["Soups"], "tags": ["quick"], "cuisine": "Italian", "course": "main"},
    "yield": {"quantity": 4, "unit": "servings"},
    "timing": {"prep_minutes": 10, "cook_minutes": 25},
    "ingredients": [
        {
            "name": "",
            "items": [
                {"name": "tomatoes", "quantity": 800, "unit": "g", "preparation": "chopped"},
                {"name": "olive oil", "quantity": 2, "unit": "tbsp"},
                {"name": "basil", "quantity_text": "a handful"},
                {"name": "salt", "unit": "to_taste"},
            ],
        }
    ],
    "instructions": [
        {
            "name": "",
            "steps": [
                {"text": "Soften the tomatoes in the oil.", "timer_seconds": 600, "temperature_c": 180},
                {"text": "Blend and season."},
            ],
        }
    ],
    "dietary": {"vegetarian": True},
}


@pytest.fixture
def make_recipe() -> Callable[..., Record]:
    def build(**overrides: Any) -> Record:
        return {**copy.deepcopy(BASE_RECIPE), **overrides}

    return build


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data")


@pytest.fixture
def registry(settings: Settings) -> SchemaRegistry:
    return SchemaRegistry(settings.schema_dir)


@pytest.fixture
def library(settings: Settings, registry: SchemaRegistry) -> Iterator[LibraryService]:
    service = LibraryService(settings, registry)
    service.open()
    yield service
    service.close()


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """A browser session arriving through the Supervisor Ingress proxy as the user Alex."""
    with TestClient(
        create_app(settings), client=(SUPERVISOR_INGRESS_PROXY, 40000), headers=ALEX_HEADERS
    ) as test_client:
        yield test_client


@pytest.fixture
def anonymous(settings: Settings) -> Iterator[TestClient]:
    """Requests through Ingress that carry no user identity."""
    with TestClient(create_app(settings), client=(SUPERVISOR_INGRESS_PROXY, 40000)) as test_client:
        yield test_client


SAM_HEADERS = {
    "X-Remote-User-Id": "7c9e6679742540de944be07fc1f90ae7",
    "X-Remote-User-Name": "sam",
    "X-Remote-User-Display-Name": "Sam",
}


class AiHarness:
    """An app whose AI provider and web fetcher are stand-ins. Alex is an administrator; Sam is not."""

    def __init__(self, settings: Settings, provider: Any, fetcher: Any = None) -> None:
        self.settings = Settings(data_dir=settings.data_dir, admin_users=frozenset({ALEX_ID}))
        self.provider = provider
        self.app = create_app(
            self.settings,
            ai_provider_factory=lambda _: self.provider,
            url_fetcher=fetcher,
            ai_run_inline=True,
        )

    @contextlib.contextmanager
    def client(self, headers: dict[str, str] | None = ALEX_HEADERS) -> Iterator[TestClient]:
        """A browser session for one user. The app itself is started once, by the `ai` fixture."""
        yield TestClient(self.app, client=(SUPERVISOR_INGRESS_PROXY, 40000), headers=headers or {})

    def csrf(self, client: TestClient) -> str:
        return str(client.get("/api/admin/ai").json()["csrf_token"])

    def enable(self, client: TestClient, key: str) -> None:
        headers = {"X-CSRF-Token": self.csrf(client)}
        assert client.put("/api/admin/ai/key", json={"api_key": key}, headers=headers).status_code == 200
        assert client.put("/api/admin/ai", json={"enabled": True}, headers=headers).status_code == 200


def start(harness: AiHarness) -> Iterator[AiHarness]:
    with TestClient(harness.app, client=(SUPERVISOR_INGRESS_PROXY, 40000)):
        yield harness


@pytest.fixture
def ai(settings: Settings) -> Iterator[AiHarness]:
    from tests.ai_helpers import FakeProvider

    yield from start(AiHarness(settings, FakeProvider()))


@pytest.fixture
def ai_client(ai: AiHarness) -> Iterator[TestClient]:
    """Alex, an administrator, with AI import switched on."""
    from tests.ai_helpers import API_KEY

    with ai.client() as test_client:
        ai.enable(test_client, API_KEY)
        yield test_client
