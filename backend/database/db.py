"""SQLAlchemy 2.0 database engine, session management, and health check."""
from contextlib import contextmanager
from typing import Generator
from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker, Session

from backend.config import settings

Base = declarative_base()

connect_args = {}
if settings.DB_SSL_CA:
    connect_args["ssl"] = {"ca": settings.DB_SSL_CA}

engine = create_engine(
    settings.sqlalchemy_database_url,
    pool_pre_ping=True,
    pool_recycle=1800,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    connect_args=connect_args,
    future=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Transactional context manager for scripts and internal tasks."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def check_db_health() -> tuple[bool, str]:
    """Check MySQL connectivity without leaking credentials."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "connected"
    except Exception as exc:
        return False, f"unavailable ({type(exc).__name__})"


def check_db_health_timed() -> tuple[bool, str, float]:
    """Check MySQL connectivity and measure query round-trip latency in milliseconds."""
    import time

    t0 = time.perf_counter()
    ok, status_msg = check_db_health()
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return ok, status_msg, latency_ms
