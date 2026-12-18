# flake8: noqa: E402
import asyncio
import ipaddress
import logging
import os
import sys
from contextlib import asynccontextmanager

import httpx

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from routers import chat, graph, ingest, jobs, memories, plates, search, syllabus
from services.embedding_service import embedding_service
from utils.errors import AppError
from utils.supabase_client import get_supabase_client

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("cortex.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting up Cortex Backend...")

    supabase_url = os.getenv("SUPABASE_URL")
    if supabase_url:
        logger.info("Supabase URL configured.")
    else:
        logger.warning("Supabase URL missing.")

    try:
        chroma_ping = embedding_service.ping()
        logger.info(f"ChromaDB ping: {chroma_ping}")
    except Exception as e:
        logger.error(f"ChromaDB connection error: {e}")

    yield

    logger.info("Shutting down Cortex Backend gracefully...")


app = FastAPI(title="Cortex API", lifespan=lifespan)

origins = [
    os.getenv("VITE_FRONTEND_URL", "http://localhost:5173"),
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
]

# CORS runs first so OPTIONS preflight is handled before anything else.
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Total-Count"],
)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"]
)


@app.middleware("http")
async def local_access_only(request: Request, call_next):
    """The service-role backed, unauthenticated API is strictly local-only."""
    try:
        local = request.client and ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    if not local:
        return JSONResponse(status_code=403, content={"message": "Local access only"})
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if (origin and origin not in origins) or request.headers.get(
            "sec-fetch-site"
        ) == "cross-site":
            return JSONResponse(
                status_code=403, content={"message": "Origin not allowed"}
            )
    return await call_next(request)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code >= 500:
        logger.error("Upstream request failed: %s", exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={
            "error": "HTTP_ERROR",
            "message": (
                "A required service is unavailable."
                if exc.status_code >= 500
                else exc.detail
            ),
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "error": "VALIDATION_ERROR",
            "details": jsonable_encoder(
                [
                    {"loc": e["loc"], "msg": e["msg"], "type": e["type"]}
                    for e in exc.errors()
                ]
            ),
        },
    )


@app.exception_handler(AppError)
async def app_error_exception_handler(request: Request, exc: AppError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.error_code, "message": exc.message},
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unhandled exception: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "error": "INTERNAL_ERROR",
            # Never leak internal details (paths, SQL, library internals)
            # to clients; they are in the server log above.
            "message": "An unexpected error occurred.",
        },
    )


@app.exception_handler(httpx.RequestError)
async def upstream_connection_error(request: Request, exc: httpx.RequestError):
    logger.warning("A required upstream connection failed: %s", type(exc).__name__)
    return JSONResponse(
        status_code=503,
        content={
            "error": "SERVICE_UNAVAILABLE",
            "message": "A required service is unavailable.",
        },
    )


app.include_router(ingest.router)
app.include_router(search.router)
app.include_router(memories.router)
app.include_router(graph.router)
app.include_router(chat.router)
app.include_router(syllabus.router)
app.include_router(jobs.router)
app.include_router(plates.router)


@app.get("/api/health")
async def health_check():
    chroma_status = "ok" if embedding_service.ping().get("status") == "ok" else "error"
    database_status = "error"
    try:
        supabase = get_supabase_client()
        if supabase:
            await asyncio.wait_for(
                asyncio.to_thread(
                    lambda: supabase.table("user_memories")
                    .select("id")
                    .limit(1)
                    .execute()
                ),
                timeout=5,
            )
            database_status = "ok"
    except Exception:
        logger.warning("Database readiness check failed")
    payload = {
        "api": "ok",
        "database": database_status,
        "chromadb": chroma_status,
    }
    return JSONResponse(
        payload, status_code=200 if database_status == chroma_status == "ok" else 503
    )


if __name__ == "__main__":
    import asyncio
    import sys

    import uvicorn

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

        try:
            import uvicorn.loops.asyncio
            import uvicorn.loops.auto

            uvicorn.loops.auto.auto_loop_setup = lambda: None
            uvicorn.loops.asyncio.asyncio_setup = lambda: None
        except Exception:
            pass

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
