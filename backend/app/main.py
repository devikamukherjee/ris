"""FastAPI application entry point (``uvicorn app.main:app``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlmodel import Session

from app.api import audit, flags, handover, permits, sim
from app.config import Settings, get_settings
from app.db import init_db, load_site_from_db, make_engine
from app.procedure import sync_clauses
from app.rules.config import load_config
from app.sim.service import SimService


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.db_path)
        init_db(engine)
        with Session(engine) as session:
            sync_clauses(session)
            site = load_site_from_db(session)
        app.state.engine = engine
        # Without seeded data the API still answers; simulation endpoints say to run make seed.
        app.state.sim = SimService(engine, site, load_config(), settings.sim_speed) if site else None
        yield
        if app.state.sim is not None:
            await app.state.sim.shutdown()

    # Swagger UI and ReDoc load their JS/CSS from a CDN, which would break the
    # no-external-requests rule, so both are off. /openapi.json stays available.
    app = FastAPI(title="Permit Guardian", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.sim = None

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness check. Does not contact Ollama."""
        return {"status": "ok", "ollama_model": settings.ollama_model}

    for module in (flags, permits, handover, audit, sim):
        app.include_router(module.router)
    return app


app = create_app()
