"""Public endpoints: health, Home Page stats (real DB only), tech stack, comments, company directory."""
from functools import lru_cache
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.database.db import check_db_health_timed, get_db
from backend.database.models import (
    AttendanceScanLog,
    Company,
    FeedbackComment,
    SystemSetting,
    User,
)
from backend.schemas.schemas import CommentCreateRequest
from backend.security.auth import get_optional_user
from backend.security.rate_limit import rate_limiter
from backend.security.auth import get_client_ip
from backend.services.face_engine import face_engine
from backend.services.feedback_service import (
    get_public_feedback_summary,
    list_public_feedback,
    submit_public_feedback,
)

router = APIRouter(tags=["Public"])


@router.get("/health")
def health_check():
    db_ok, db_msg, db_latency_ms = check_db_health_timed()
    cv_status = face_engine.get_status()
    rec_ready = bool(cv_status.get("recognition_ready"))
    return {
        "status": "healthy" if (db_ok and rec_ready) else "degraded",
        "database": db_msg,
        "db_latency_ms": db_latency_ms,
        "recognition_ready": rec_ready,
        "services": {
            "api": "online",
            "database": db_msg,
            "recognition": "ready" if rec_ready else "degraded",
        },
        "service": "face-ai-attendance-api",
    }


@router.get("/public/stats")
def get_public_stats(db: Session = Depends(get_db)):
    """Real database statistics for the Home Page — zero invented numbers."""
    total_users = db.query(func.count(User.id)).filter(User.is_active == True).scalar() or 0
    total_companies = db.query(func.count(Company.id)).filter(Company.status == "Approved").scalar() or 0
    total_pending_companies = db.query(func.count(Company.id)).filter(Company.status == "Pending").scalar() or 0

    rule_setting = db.query(SystemSetting).filter(SystemSetting.setting_key == "public_attendance_rule").first()
    attendance_rule = (
        rule_setting.setting_value
        if rule_setting
        else "Scan your face at the authorized company scanner for Check-In and confirm Leave or Stay on your next scan."
    )

    total_scans = db.query(func.count(AttendanceScanLog.id)).scalar() or 0
    matched_events = ("CHECK_IN", "PROMPT_LEAVE_STAY", "LEAVE_CONFIRMED", "STAY_CONFIRMED", "ALREADY_CHECKED_OUT")
    matched_scans = (
        db.query(func.count(AttendanceScanLog.id))
        .filter(AttendanceScanLog.event_type.in_(matched_events))
        .scalar()
        or 0
    )
    avg_similarity = (
        db.query(func.avg(AttendanceScanLog.similarity_score))
        .filter(AttendanceScanLog.similarity_score.isnot(None))
        .scalar()
    )
    unknown_scans = (
        db.query(func.count(AttendanceScanLog.id))
        .filter(AttendanceScanLog.event_type == "UNKNOWN_FACE")
        .scalar()
        or 0
    )

    return {
        "attendance_rule": attendance_rule,
        "total_users": int(total_users),
        "total_companies": int(total_companies),
        "pending_companies": int(total_pending_companies),
        "recognition_performance": {
            "total_scans": int(total_scans),
            "matched_scans": int(matched_scans),
            "unknown_scans": int(unknown_scans),
            "average_similarity": round(float(avg_similarity), 4) if avg_similarity is not None else None,
            "match_rate_percent": round((matched_scans / total_scans) * 100.0, 2) if total_scans > 0 else None,
        },
    }


@router.get("/public/companies")
def list_registered_companies(
    search: Optional[str] = Query(default=None, max_length=100),
    db: Session = Depends(get_db),
):
    """Searchable list of active and verified registered companies for User registration selection."""
    q = db.query(Company).filter(Company.status == "Approved", Company.verification_status == "Verified")
    if search:
        term = f"%{search.strip()}%"
        q = q.filter(Company.company_name.ilike(term))
    companies = q.order_by(Company.company_name.asc()).limit(100).all()
    return [
        {"id": c.id, "company_name": c.company_name, "company_code": c.company_code}
        for c in companies
    ]


@lru_cache(maxsize=1)
def _build_tech_stack_payload() -> dict:
    """Build and cache runtime tech-stack metadata (avoids repeated importlib checks per request)."""
    import importlib
    import sys

    def _pkg_ver(mod_name: str) -> tuple[bool, Optional[str]]:
        try:
            m = importlib.import_module(mod_name)
            return True, getattr(m, "__version__", "installed")
        except Exception:
            return False, None

    cv_status = face_engine.get_status()
    items = [
        {"name": "Python", "category": "Core Language", "active": True, "version": sys.version.split()[0]},
        {"name": "FastAPI", "category": "Backend API", "active": _pkg_ver("fastapi")[0], "version": _pkg_ver("fastapi")[1]},
        {"name": "SQLAlchemy", "category": "ORM / Database Layer", "active": _pkg_ver("sqlalchemy")[0], "version": _pkg_ver("sqlalchemy")[1]},
        {"name": "MySQL (PyMySQL)", "category": "Database", "active": _pkg_ver("pymysql")[0], "version": _pkg_ver("pymysql")[1]},
        {"name": "Streamlit", "category": "Frontend Web App", "active": _pkg_ver("streamlit")[0], "version": _pkg_ver("streamlit")[1]},
        {"name": "OpenCV", "category": "Computer Vision", "active": cv_status["opencv"]["available"], "version": cv_status["opencv"].get("version")},
        {"name": "YOLOv8-Face", "category": "Face Detection", "active": cv_status["yolov8_face"]["available"], "version": cv_status["yolov8_face"].get("detail")},
        {"name": "MediaPipe", "category": "Landmarks & Head Pose", "active": cv_status["mediapipe"]["available"], "version": cv_status["mediapipe"].get("detail")},
        {"name": "InsightFace / ArcFace", "category": "512-D Face Embeddings", "active": cv_status["insightface_arcface"]["available"], "version": cv_status["insightface_arcface"].get("detail")},
        {"name": "MiniFASNetV2 + V1SE (ONNX)", "category": "Presentation Attack Detection", "active": cv_status.get("anti_spoofing_pad", {}).get("available", False), "version": cv_status.get("anti_spoofing_pad", {}).get("detail")},
        {"name": "Argon2id & PyJWT & Fernet", "category": "Security & Encryption", "active": True, "version": "enabled"},
        {"name": "fpdf2 & openpyxl", "category": "PDF / Excel Reports", "active": _pkg_ver("fpdf")[0] and _pkg_ver("openpyxl")[0], "version": "enabled"},
        {"name": "HTML / CSS / JavaScript", "category": "Browser UI & Styling", "active": True, "version": "enabled"},
    ]
    return {"items": items}


@router.get("/public/tech-stack")
def get_actual_tech_stack():
    """Accurately report technologies actually installed in this runtime."""
    return _build_tech_stack_payload()


@router.get("/public/comments")
def list_public_comments(
    category: str = Query(default="ALL"),
    limit: int = Query(default=500, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    return list_public_feedback(db, category=category, limit=limit, offset=offset)


@router.get("/public/comments/summary")
def public_comments_summary(db: Session = Depends(get_db)):
    return get_public_feedback_summary(db)


@router.post("/public/comments", status_code=status.HTTP_201_CREATED)
def submit_comment(
    payload: CommentCreateRequest,
    request: Request,
    current_user: Optional[User] = Depends(get_optional_user),
    db: Session = Depends(get_db),
):
    rate_limiter.check(f"comment:{get_client_ip(request)}", 10, 60)
    row = submit_public_feedback(
        db,
        author_name=payload.author_name,
        author_email=str(payload.author_email) if payload.author_email else None,
        rating=payload.rating,
        comment_text=payload.comment_text,
        current_user=current_user,
    )
    return {
        "id": row.id,
        "status": row.status,
        "visibility_status": row.visibility_status,
        "sentiment_category": row.sentiment_category,
        "classification_confidence": row.classification_confidence,
        "message": "Thank you! Your feedback has been published.",
    }
