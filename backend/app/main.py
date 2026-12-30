"""DataVision AI — FastAPI Control Plane Entrypoint."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.routes import auth, dashboards, datasets, health, share
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.rate_limit import SecurityHeadersAndRateLimitMiddleware

logger = logging.getLogger(__name__)


def _init_sentry(settings) -> None:
    if settings.sentry_dsn.strip():
        try:
            import sentry_sdk

            sentry_sdk.init(
                dsn=settings.sentry_dsn.strip(),
                environment=settings.app_env,
                traces_sample_rate=0.1,
                send_default_pii=False,
            )
            logger.info("Sentry SDK initialized")
        except Exception as exc:
            logger.warning("Sentry initialization failed: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    _init_sentry(settings)
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    settings.temp_dir.mkdir(parents=True, exist_ok=True)
    logger.info(
        "DataVision AI API starting (env=%s, storage=%s, rate_limit=%s, ai_provider=%s, groq_configured=%s)",
        settings.app_env,
        settings.storage_backend,
        settings.rate_limit_backend,
        settings.ai_provider,
        bool(settings.groq_api_key.strip()),
    )
    yield
    logger.info("DataVision AI API shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        docs_url="/docs" if settings.app_env != "production" else None,
        redoc_url="/redoc" if settings.app_env != "production" else None,
        lifespan=lifespan,
    )

    # Wire TrustedHostMiddleware (SEC-10)
    hosts = settings.trusted_host_list
    if hosts and "*" not in hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Organization-Id", "X-API-Key", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Content-Disposition"],
    )
    app.add_middleware(SecurityHeadersAndRateLimitMiddleware)

    @app.middleware("http")
    async def request_timing(request: Request, call_next):
        t0 = time.monotonic()
        response = await call_next(request)
        duration_ms = round((time.monotonic() - t0) * 1000, 1)
        if not request.url.path.startswith("/health"):
            logger.info(
                "HTTP %s %s -> %s (%.1fms)",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
                extra={
                    "request_id": getattr(request.state, "request_id", None),
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
        return response

    @app.exception_handler(Exception)
    async def safe_global_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal error occurred. Please try again later."},
        )

    app.include_router(health.router)
    app.include_router(auth.router, prefix=settings.api_v1_prefix)
    app.include_router(datasets.router, prefix=settings.api_v1_prefix)
    app.include_router(dashboards.router, prefix=settings.api_v1_prefix)
    app.include_router(share.router, prefix=settings.api_v1_prefix)

    @app.get("/")
    def root():
        return {"service": "DataVision AI", "version": "1.0.0", "status": "running"}

    return app


app = create_app()
