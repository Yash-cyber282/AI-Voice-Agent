"""FastAPI application for the Shramii Voice AI Agent.

Routes only: every handler delegates to :class:`app.service.RunService` and
the database modules. All paths start with ``/api``; every error uses the one
shared body ``{"code": ..., "message": ...}`` (with optional ``details``).

Run locally:
    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, export_tracing_env, get_settings
from app.db.mongo import MongoStore
from app.db.postgres import PostgresStore
from app.domain.schemas import (
    EscalationsView,
    InputRequest,
    ReviewRequest,
    RunCreateRequest,
    RunView,
    ScheduleView,
)
from app.graph import Runtime, build_graph
from app.llm.model import ModelGateway
from app.rag.faq import FaqService
from app.service import RunService, ServiceError

logger = logging.getLogger(__name__)

#: The built React simulator (`cd web && npm run build`) is served from here.
WEB_DIST_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"


def _error_response(
    status_code: int, code: str, message: str, details: Any | None = None
) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status_code, content=body)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. ``settings`` can be injected by tests."""
    app_settings = settings or get_settings()
    export_tracing_env(app_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store = PostgresStore(app_settings.postgres_dsn)
        store.migrate()
        checkpoint_conn = psycopg.Connection.connect(
            app_settings.postgres_dsn,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
        )
        saver = PostgresSaver(checkpoint_conn)
        saver.setup()
        mongo = MongoStore(app_settings.mongo_uri, app_settings.mongo_db, timeout_ms=2000)
        mongo.ensure_indexes()
        gateway = ModelGateway(app_settings)
        faq = FaqService(gateway, app_settings)
        runtime = Runtime(store=store, mongo=mongo, gateway=gateway, faq=faq)
        graph = build_graph(runtime, checkpointer=saver)
        app.state.settings = app_settings
        app.state.service = RunService(
            settings=app_settings,
            store=store,
            mongo=mongo,
            gateway=gateway,
            faq=faq,
            graph=graph,
        )
        try:
            yield
        finally:
            try:
                checkpoint_conn.close()
            except Exception:  # pragma: no cover - defensive shutdown
                logger.warning("Closing checkpointer connection failed", exc_info=True)
            store.close()
            mongo.close()

    app = FastAPI(
        title="Shramii Voice AI Agent",
        version="1.0.0",
        description="Evening-before calling and scheduling simulator (mock data).",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )

    def service(request: Request) -> RunService:
        return request.app.state.service

    # -- runs --------------------------------------------------------------

    @app.post("/api/runs", response_model=RunView, status_code=201)
    def start_run(
        request: Request, payload: RunCreateRequest | None = Body(default=None)
    ) -> RunView:
        visit_date = payload.visit_date if payload else None
        return service(request).start_run(visit_date)

    @app.get("/api/runs/{run_id}", response_model=RunView)
    def get_run(run_id: str, request: Request) -> RunView:
        return service(request).get_run(run_id)

    @app.post("/api/runs/{run_id}/input", response_model=RunView)
    def submit_input(run_id: str, payload: InputRequest, request: Request) -> RunView:
        return service(request).submit_input(run_id, payload)

    @app.post("/api/runs/{run_id}/review", response_model=RunView)
    def submit_review(run_id: str, payload: ReviewRequest, request: Request) -> RunView:
        return service(request).submit_review(run_id, payload)

    # -- board / queue -----------------------------------------------------

    @app.get("/api/schedule", response_model=ScheduleView)
    def get_schedule(
        request: Request, visit_date: date = Query(..., alias="date")
    ) -> ScheduleView:
        return service(request).schedule(visit_date)

    @app.get("/api/escalations", response_model=EscalationsView)
    def get_escalations(
        request: Request, visit_date: date = Query(..., alias="date")
    ) -> EscalationsView:
        return service(request).escalations(visit_date)

    @app.get("/api/health")
    def health(request: Request) -> dict[str, Any]:
        svc = service(request)
        return {
            "status": "ok" if svc.store.health() and svc.mongo.health() else "degraded",
            "postgres": svc.store.health(),
            "mongo": svc.mongo.health(),
            "model": svc.gateway.describe(),
            "faq": svc.faq.describe(),
        }

    # -- built simulator (single page, talks only to /api) -----------------

    index_file = WEB_DIST_DIR / "index.html"
    if index_file.is_file():
        assets_dir = WEB_DIST_DIR / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="simulator-assets")

        @app.get("/", include_in_schema=False)
        def simulator_index() -> FileResponse:
            return FileResponse(index_file)

        @app.get("/{full_path:path}", include_in_schema=False)
        def simulator_files(full_path: str) -> FileResponse:
            """Serve static files or the SPA shell; /api stays API-only."""
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")
            candidate = (WEB_DIST_DIR / full_path).resolve()
            try:
                candidate.relative_to(WEB_DIST_DIR.resolve())
            except ValueError:
                raise HTTPException(status_code=404, detail="Not Found") from None
            if candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index_file)

    # -- shared error shape ------------------------------------------------

    @app.exception_handler(ServiceError)
    async def service_error_handler(request: Request, exc: ServiceError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
            for error in exc.errors()
        ]
        return _error_response(422, "VALIDATION_ERROR", "Request validation failed", details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        codes = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}
        code = codes.get(exc.status_code, f"HTTP_{exc.status_code}")
        return _error_response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled API error on %s %s", request.method, request.url.path)
        return _error_response(500, "INTERNAL_ERROR", "Unexpected server error")

    return app


app = create_app()
