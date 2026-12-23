"""FastAPI entry point for the Face AI Attendance System."""
from contextlib import asynccontextmanager
import logging
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from backend.config import settings
from backend.routers import auth, dashboard, developer, public, scanner
from backend.security.auth import get_client_ip
from backend.security.rate_limit import rate_limiter
from backend.services.face_engine import FaceQualityError, face_engine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("faceai.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    status = face_engine.warmup()
    logger.info("Face engine initialized at startup: recognition_ready=%s", status.get("recognition_ready"))
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    description="Secure FastAPI backend for real-time face recognition attendance tracking.",
    docs_url="/docs" if settings.APP_ENV != "production" else None,
    redoc_url="/redoc" if settings.APP_ENV != "production" else None,
    lifespan=lifespan,
)

# CORS — strictly allow configured origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Dashboard-Auth", "X-Confirm-Password", "X-MFA-Code"],
)


@app.middleware("http")
async def security_and_rate_limit_middleware(request: Request, call_next):
    # Enforce maximum request payload size
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > settings.MAX_REQUEST_BYTES:
                return JSONResponse(status_code=413, content={"detail": "Request payload exceeds maximum allowed size."})
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})

    # Global per-IP rate limiting (skips health probe)
    if request.url.path != "/health":
        try:
            rate_limiter.check(f"global:{get_client_ip(request)}", settings.RATE_LIMIT_REQUESTS_PER_MINUTE, 60)
        except Exception as exc:
            detail = getattr(exc, "detail", "Too many requests.")
            status_code = getattr(exc, "status_code", 429)
            return JSONResponse(status_code=status_code, content={"detail": detail})

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(self), microphone=()"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(FaceQualityError)
async def face_quality_exception_handler(request: Request, exc: FaceQualityError):
    return JSONResponse(
        status_code=400,
        content={"detail": str(exc), "decision": exc.decision, "category": exc.category},
    )


@app.exception_handler(SQLAlchemyError)
async def database_exception_handler(request: Request, exc: SQLAlchemyError):
    logger.error("Database failure on %s %s: %s", request.method, request.url.path, type(exc).__name__)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database service temporarily unavailable. Please retry shortly."},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Please check server logs."},
    )


app.include_router(public.router)
app.include_router(auth.router)
app.include_router(scanner.router)
app.include_router(dashboard.router)
app.include_router(developer.router)


@app.get("/")
def root():
    return {
        "name": settings.APP_NAME,
        "status": "running",
        "health": "/health",
    }
