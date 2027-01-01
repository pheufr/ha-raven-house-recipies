"""Application factory and server entry point."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from recipe_library import __version__
from recipe_library.config import Settings
from recipe_library.ingress import IngressMiddleware
from recipe_library.services.ai_import.extraction import AiImportService, ProviderFactory
from recipe_library.services.ai_import.settings import AiSettingsStore
from recipe_library.services.ai_import.url_fetcher import UrlFetcher
from recipe_library.services.import_export.service import ImportExportService
from recipe_library.services.library import LibraryService
from recipe_library.services.validation import SchemaRegistry
from recipe_library.supervisor import GroupsHeaderTrust, fetch_supervisor_version
from recipe_library.web.context import AppContext, build_templates
from recipe_library.web.errors import install_error_handlers
from recipe_library.web.routes import admin_ai, ai_import, api, pages

WEB_DIR = Path(__file__).resolve().parent / "web"


def create_app(
    settings: Settings | None = None,
    *,
    ai_provider_factory: ProviderFactory | None = None,
    url_fetcher: UrlFetcher | None = None,
    ai_run_inline: bool = False,
    supervisor_version: Callable[[], str | None] = fetch_supervisor_version,
) -> FastAPI:
    """Build the app. The keyword arguments let tests stand in for the AI provider, the web and Supervisor."""
    settings = settings or Settings.from_env()
    registry = SchemaRegistry(settings.schema_dir)
    library = LibraryService(settings, registry)
    ai_settings = AiSettingsStore(settings)
    ai_import_service = AiImportService(
        library,
        ai_settings,
        provider_factory=ai_provider_factory,
        fetcher=url_fetcher,
        run_inline=ai_run_inline,
    )
    ha_groups_trusted = GroupsHeaderTrust(supervisor_version)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        library.open()
        ai_import_service.recover()
        # Ask Supervisor for its version now, off the event loop, so that no page has to wait for it.
        warm_up = asyncio.get_running_loop().run_in_executor(None, ha_groups_trusted)
        try:
            yield
        finally:
            warm_up.cancel()
            ai_import_service.close()
            library.close()

    # The interactive docs load assets from a CDN, which neither Ingress nor the CSP allows.
    app = FastAPI(
        title="Recipe Library",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.context = AppContext(
        settings=settings,
        registry=registry,
        library=library,
        transfers=ImportExportService(library),
        templates=build_templates(str(WEB_DIR / "templates")),
        ai_settings=ai_settings,
        ai_import=ai_import_service,
        ha_groups_trusted=ha_groups_trusted,
    )
    install_error_handlers(app)
    app.include_router(api.router)
    app.include_router(admin_ai.router)
    app.include_router(ai_import.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    app.add_middleware(IngressMiddleware, settings=settings)
    return app


def run() -> None:
    settings = Settings.from_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if settings.allow_untrusted_peers:
        logging.getLogger(__name__).warning(
            "RECIPE_LIBRARY_ALLOW_UNTRUSTED_PEERS is set: any peer may connect. "
            "Never use this inside Home Assistant."
        )
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        # The direct peer address is the security boundary; never let forwarding headers override it.
        proxy_headers=False,
        server_header=False,
        log_level="info",
    )


if __name__ == "__main__":
    run()
