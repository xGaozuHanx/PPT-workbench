"""FastAPI application factory with static Web SPA hosting."""
from __future__ import annotations

from contextlib import asynccontextmanager
import hmac
import mimetypes
import os
from pathlib import Path
import re

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# Windows registry frequently maps .js to text/plain, which causes browsers to
# refuse executing <script type="module"> (white screen). Force standard Web MIME types.
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("application/wasm", ".wasm")

from workbench import __version__
from workbench.config import WEB_DIST_DIR

from .context import WorkbenchRuntime
from .routes_accounts import router as accounts_router
from .routes_events import router as events_router
from .routes_monitor import router as monitor_router
from .routes_settings import router as settings_router
from .routes_tasks import router as tasks_router
from .routes_team_pull import router as team_pull_router


_LOCAL_ORIGIN_REGEX = r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$"
_LOCAL_ORIGIN_RE = re.compile(_LOCAL_ORIGIN_REGEX, re.IGNORECASE)


def create_app(
    runtime: WorkbenchRuntime | None = None,
    *,
    web_dist_dir: Path | None = None,
) -> FastAPI:
    owned_runtime = runtime is None
    dist_dir = Path(web_dist_dir) if web_dist_dir is not None else WEB_DIST_DIR

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not hasattr(app.state, "runtime") or app.state.runtime is None:
            app.state.runtime = WorkbenchRuntime()
        try:
            yield
        finally:
            if owned_runtime and getattr(app.state, "runtime", None) is not None:
                app.state.runtime.close()

    app = FastAPI(
        title="PPT Workbench v2",
        version=__version__,
        lifespan=lifespan,
    )
    if runtime is not None:
        app.state.runtime = runtime

    @app.middleware("http")
    async def no_stale_local_cache(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/assets/") or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.middleware("http")
    async def local_security_boundary(request, call_next):
        path = request.url.path
        if path == "/api" or path.startswith("/api/"):
            origin = str(request.headers.get("origin") or "").strip()
            if origin and not _LOCAL_ORIGIN_RE.match(origin):
                return JSONResponse(
                    {"detail": "Forbidden: cross-origin API request rejected"},
                    status_code=403,
                )
            sec_fetch_site = str(request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site":
                return JSONResponse(
                    {"detail": "Forbidden: cross-site API request rejected"},
                    status_code=403,
                )
            expected_token = str(os.environ.get("WORKBENCH_API_TOKEN") or "").strip()
            if expected_token and request.method.upper() != "OPTIONS":
                provided = (
                    str(request.headers.get("x-workbench-token") or "").strip()
                    or str(request.query_params.get("token") or "").strip()
                    or str(request.cookies.get("workbench_token") or "").strip()
                    or str(request.cookies.get("workbench_api_token") or "").strip()
                )
                if not provided or not hmac.compare_digest(provided, expected_token):
                    return JSONResponse(
                        {"detail": "Unauthorized: invalid or missing API token"},
                        status_code=401,
                    )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=_LOCAL_ORIGIN_REGEX,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(accounts_router)
    app.include_router(tasks_router)
    app.include_router(settings_router)
    app.include_router(events_router)
    app.include_router(monitor_router)
    app.include_router(team_pull_router)

    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    index_file = dist_dir / "index.html"

    @app.get("/", include_in_schema=False)
    def serve_root():
        if index_file.is_file():
            return FileResponse(str(index_file))
        return JSONResponse(
            {
                "ok": True,
                "message": "Workbench v2 API is running. Build web/ frontend or open /docs.",
                "docs": "/docs",
            }
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_fallback(full_path: str):
        if full_path.startswith("api/") or full_path in ("docs", "redoc", "openapi.json"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        candidate = (dist_dir / full_path).resolve()
        try:
            candidate.relative_to(dist_dir.resolve())
            if candidate.is_file():
                return FileResponse(str(candidate))
        except Exception:
            pass
        if index_file.is_file():
            return FileResponse(str(index_file))
        return JSONResponse({"detail": "Web frontend not built yet. Visit /docs."}, status_code=404)

    return app
