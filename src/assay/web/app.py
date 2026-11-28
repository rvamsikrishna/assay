"""The FastAPI application: security middleware, the JSON API and the built frontend."""

from __future__ import annotations

import html
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response

from assay.services import Services
from assay.web.agents_api import router as agents_router
from assay.web.api import router
from assay.web.follow_up_api import router as follow_up_router
from assay.web.model_source_api import router as model_source_router
from assay.web.probe_api import router as probe_router
from assay.web.rules_api import router as rules_router
from assay.web.secrets_api import router as secrets_router
from assay.web.security import SecurityConfig, security_middleware
from assay.web.spending_api import router as spending_router
from assay.web.updates_api import router as updates_router

# Replaced with the per-session token when index.html is served.
TOKEN_PLACEHOLDER = "__ASSAY_TOKEN__"  # noqa: S105 - a placeholder, not a credential

Hook = Callable[[], None]


def create_app(
    services: Services,
    security: SecurityConfig,
    *,
    static_dir: Path | None = None,
    on_job_queued: Hook | None = None,
    lifespan_hooks: tuple[Hook, Hook] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if lifespan_hooks:
            lifespan_hooks[0]()
        try:
            yield
        finally:
            if lifespan_hooks:
                lifespan_hooks[1]()

    app = FastAPI(
        title="Assay",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.services = services
    app.state.notify = on_job_queued or (lambda: None)
    app.middleware("http")(security_middleware(security))
    app.include_router(router)
    app.include_router(agents_router)
    app.include_router(follow_up_router)
    app.include_router(spending_router)
    app.include_router(updates_router)
    app.include_router(model_source_router)
    app.include_router(rules_router)
    app.include_router(secrets_router)
    app.include_router(probe_router)
    _mount_frontend(app, security, static_dir)
    return app


def _mount_frontend(app: FastAPI, security: SecurityConfig, static_dir: Path | None) -> None:
    index = static_dir / "index.html" if static_dir is not None else None

    def render_index() -> HTMLResponse:
        if index is None or not index.is_file():
            # The token is here too: the dev server reads it from this page (vite.config.ts).
            return HTMLResponse(
                '<!doctype html><title>Assay</title><meta name="assay-token" '
                f'content="{html.escape(security.token)}"><p>The frontend is not '
                "built. Run <code>npm run build</code> in <code>frontend/</code>, or "
                "<code>npm run dev</code> for hot reload.</p>",
                headers={"Cache-Control": "no-store"},
            )
        page = index.read_text(encoding="utf-8").replace(
            TOKEN_PLACEHOLDER, html.escape(security.token)
        )
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> Response:
        if full_path.startswith("api/"):
            raise HTTPException(404, "not found")
        if static_dir is not None and full_path:
            root = static_dir.resolve()
            candidate = (root / full_path).resolve()
            if candidate.is_file() and root in candidate.parents and candidate.name != "index.html":
                return FileResponse(candidate)
        return render_index()
