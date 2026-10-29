"""Builds the web service and serves the two screens.

It creates the one browser pool and filing service the whole process shares,
and closes the browsers again on the way down.
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from api.paths import ARTIFACTS, PROJECT_ROOT, WEB

load_dotenv(PROJECT_ROOT / ".env")

import logs
import metrics
from agent.kit.browser.session import Sessions
from api.v1.router import router as v1_router
from services.filing.service import FilingService

# Every line from here on is JSON on stdout, for a collector to pick up.
# `logs.setup` is also called by the tests that drive a filing without a web
# server, because this used to be the only place it happened and those paths
# ran with no logging configured at all.
logs.setup()
log = logs.get("api.app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Open the browser pool and the file paused filings are written to.

    The checkpointer is what lets a filing that is waiting for a one-time code
    or a signature survive this process restarting. What it cannot bring back
    is the browser: whoever is filing signs in again.
    """
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    sessions = Sessions()
    app.state.sessions = sessions
    async with AsyncSqliteSaver.from_conn_string(
            str(ARTIFACTS / "filings.sqlite")) as saver:
        app.state.filing_service = FilingService(
            sessions, root=PROJECT_ROOT, artifacts=ARTIFACTS,
            checkpointer=saver)
        log.info("civara up",
                 extra={"reads_with": "stagehand",
                        "paused_filings": str(ARTIFACTS / "filings.sqlite")})
        try:
            yield
        finally:
            # No citizen's cookies outlive the process.
            await sessions.shutdown()
            log.info("browsers closed", extra={"open_now": sessions.count})


app = FastAPI(
    title="Civara",
    version="0.1.0",
    lifespan=lifespan,
    summary="A site-agnostic filing agent, and the screen a citizen watches it on.",
    description=(
        "Every filing stops where a person is required: the one-time code, a "
        "dropdown whose options do not match their own words, and the signature. "
        "The agent has no code path that signs a claim.\n\n"
        "Interactive docs here; the raw schema at `/openapi.json`."
    ),
    openapi_tags=[
        {"name": "Filings",
         "description": "Start a filing, read it, answer what it stops for."},
        {"name": "Live signature",
         "description": "The certification page, live, and their clicks relayed "
                         "to it. Available only while a filing is parked at "
                         "the attestation."},
        {"name": "Health", "description": "Is the service up."},
    ],
)
app.include_router(v1_router, prefix="/api/v1")


@app.middleware("http")
async def one_line_per_request(request, call_next):
    """What was asked for, what came back, and how long it took.

    Uvicorn logs this too, in its own format on its own stream. This one is the
    same shape as everything else, so a collector sees one kind of line.
    """
    started = time.monotonic()
    response = await call_next(request)
    log.info("%s %s", request.method, request.url.path,
             extra={"method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "took_ms": round((time.monotonic() - started) * 1000)})
    return response


@app.exception_handler(Exception)
async def unhandled(request, exc):
    """Anything a route did not expect.

    Without this an unhandled error was left to uvicorn's default traceback,
    in a different format, with nothing tying it to the filing it happened in.
    """
    log.exception("unhandled error serving %s %s",
                  request.method, request.url.path,
                  extra={"method": request.method, "path": request.url.path})
    return Response(status_code=500, content='{"detail":{"error":"unhandled"}}',
                    media_type="application/json")

app.mount("/web", StaticFiles(directory=WEB), name="web")


@app.get("/", include_in_schema=False)
def companion() -> FileResponse:
    """The whole thing, on one screen."""
    return FileResponse(WEB / "index.html")


@app.get("/filing", include_in_schema=False)
def filing() -> FileResponse:
    """The filing surface on its own, for rejoining a run by id."""
    return FileResponse(WEB / "filing.html")


@app.get("/healthz", tags=["Health"], summary="Liveness")
def healthz() -> dict:
    """Deliberately unversioned."""
    return {"ok": True}


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics() -> Response:
    """What the service reports about itself, for Prometheus to scrape.

    Outside `/api/v1` on purpose: it is not part of the API a citizen's browser
    talks to, it is not versioned with it, and a monitoring system should not
    have to follow our versioning to find it.
    """
    body, content_type = metrics.latest()
    return Response(content=body, media_type=content_type)
