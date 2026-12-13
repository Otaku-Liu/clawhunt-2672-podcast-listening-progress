"""FastAPI application factory."""

from __future__ import annotations

from fastapi import FastAPI

from .rate_limit import RateLimiter, build_limiter
from .routers import podcast


def create_app(rate_limiter: RateLimiter | None = None) -> FastAPI:
    app = FastAPI(
        title="Member Space - Podcast Listening Progress",
        version="1.0.0",
        description=(
            "Continue-listening progress for the member space podcast module. "
            "Not an analytics source of truth."
        ),
    )
    app.state.rate_limiter = rate_limiter or build_limiter()
    app.include_router(podcast.router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
