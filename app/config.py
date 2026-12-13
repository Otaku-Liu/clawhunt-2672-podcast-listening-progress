"""Application settings.

All configuration is read from environment variables only (12-factor); no
secrets or environment-specific values are committed to the repository.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    # SQLAlchemy URL. Production: postgresql+psycopg://user:pass@host:5432/db
    database_url: str
    # Optional Redis URL. When empty an in-process limiter is used (single
    # worker only - see README "Operational assumptions").
    redis_url: str
    rate_limit_seconds: int
    batch_limit: int
    history_limit: int
    sql_echo: bool


def load_settings() -> Settings:
    return Settings(
        database_url=os.getenv(
            "DATABASE_URL", "sqlite+pysqlite:///./listening_progress.db"
        ),
        redis_url=os.getenv("REDIS_URL", ""),
        rate_limit_seconds=_int("PROGRESS_RATE_LIMIT_SECONDS", 10),
        batch_limit=_int("PROGRESS_BATCH_LIMIT", 30),
        history_limit=_int("PROGRESS_HISTORY_LIMIT", 20),
        sql_echo=os.getenv("SQL_ECHO", "false").lower() in {"1", "true", "yes"},
    )


settings = load_settings()
