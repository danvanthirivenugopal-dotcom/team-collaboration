"""
Face Attendance Scanner API — Strictly Company-Authenticated Only (per handwritten Page 4).
Handles:
- /scanner/status: Real CV + PAD engine availability & company scanner summary stats
- /scanner/liveness/init: Randomized single-use active liveness challenge
- /scanner/analyze: 9-step PAD + active liveness + 512-D ArcFace recognition + First/Second scan workflow
- /scanner/decision: Mandatory LEAVE / STAY confirmation endpoint
"""
from datetime import datetime, timezone
import hashlib
import threading
import time
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.db import get_db
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    Company,
    CompanyScanner,
    User,
)
from backend.schemas.schemas import (
    ScannerAnalyzeRequest,
    ScannerDecisionRequest,
    ScannerHeartbeatRequest,
    ScannerMultiAnalyzeRequest,
    ScannerSecondaryVerifyRequest,
    ScannerSessionStartRequest,
    ScannerSessionStopRequest,
)
from backend.security.auth import (
    get_active_company_id,
    get_client_ip,
    require_roles,
)
from backend.security.rate_limit import limit_multi_stream_requests, limit_scanner_requests
from backend.services.attendance_service import (
    apply_leave_or_stay_decision,
    log_scan_event,
    now_in_company_tz,
    verify_decision_token,
)
from backend.services.audit_service import log_audit
from backend.services.face_engine import face_engine
from backend.services.liveness_challenge import challenge_store
from backend.services.scanner_session import SCANNER_SESSION_TTL_SECONDS, scanner_session_store
from backend.services.common_face_scanner import (
    scan_attendance_sequence,
    scan_attendance_stream,
)
from backend.services.security_decision import (
    multi_face_tracker,
    record_security_event,
    verify_secondary_identity_and_mark_attendance,
)

router = APIRouter(prefix="/scanner", tags=["Company Face Scanner"])

SCANNER_ROLES = ("Admin", "Company_Admin")

_frame_replay_lock = threading.Lock()
_recent_frame_hashes: dict[str, float] = {}


def _check_frame_replay(company_id: int, frames: list[str]) -> bool:
    """Return True if the exact same frame sequence payload was already submitted recently (replay)."""
    joined = "|".join(frames)
    digest = hashlib.sha256(joined.encode("utf-8", errors="ignore")).hexdigest()
    bucket_key = f"{company_id}:{digest}"
    now = time.monotonic()
    with _frame_replay_lock:
        expired = [k for k, ts in _recent_frame_hashes.items() if now - ts > 300.0]
        for k in expired:
            _recent_frame_hashes.pop(k, None)
        if bucket_key in _recent_frame_hashes:
            return True
        _recent_frame_hashes[bucket_key] = now
    return False


@router.get("/status")
def scanner_status(
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    company_id = get_active_company_id(current_user)
    if not company_id:
        return {
            "company": None,
            "engine": face_engine.get_status(),
            "stats": {"total_users": 0, "marked_today": 0, "unmarked_today": 0},
            "attendance_rule": None,
        }

    company = db.query(Company).filter(Company.id == company_id).first()
    if not company:
        raise HTTPException(status_code=404, detail="Company not found.")

    today = now_in_company_tz(company).date()
    total_users = (
        db.query(func.count(User.id))
        .filter(User.company_id == company.id, User.is_active == True, User.approval_status == "Approved")
        .scalar()
        or 0
    )
    marked_today = (
        db.query(func.count(AttendanceRecord.id))
        .filter(AttendanceRecord.company_id == company.id, AttendanceRecord.attendance_date == today)
        .scalar()
        or 0
    )
    unmarked_today = max(0, int(total_users) - int(marked_today))

    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == company.id).first()
    rule_data = None
    if rule:
        rule_data = {
            "rule_name": rule.rule_name,
            "shift_start_time": rule.shift_start_time.strftime("%H:%M"),
            "shift_end_time": rule.shift_end_time.strftime("%H:%M"),
            "grace_period_minutes": rule.grace_period_minutes,
            "early_departure_minutes": rule.early_departure_minutes,
            "min_working_hours": float(rule.min_working_hours),
            "crosses_midnight": bool(rule.crosses_midnight),
            "weekly_off_days": getattr(rule, "weekly_off_days", "Sun") or "Sun",
            "rule_description": rule.rule_description,
        }

    scanners = (
        db.query(CompanyScanner)
        .filter(CompanyScanner.company_id == company.id, CompanyScanner.is_active == True)
        .order_by(CompanyScanner.scanner_name.asc())
        .all()
    )

    return {
        "company": {
            "id": company.id,
            "company_name": company.company_name,
            "company_code": company.company_code,
            "scanner_enabled": bool(company.scanner_enabled),
            "timezone": company.timezone,
        },
        "engine": face_engine.get_status(),
        "stats": {
            "date": str(today),
            "total_users": int(total_users),
            "marked_today": int(marked_today),
            "unmarked_today": int(unmarked_today),
        },
        "attendance_rule": rule_data,
        "scanners": [
            {"id": s.id, "scanner_code": s.scanner_code, "scanner_name": s.scanner_name, "location": s.location}
            for s in scanners
        ],
    }


@router.post("/session/start")
def start_scanner_session(
    payload: ScannerSessionStartRequest,
    request: Request,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    """Start a company-scoped attendance scanner session with inactivity timeout & startup audit log."""
    company_id = get_active_company_id(current_user)
    if not company_id:
        raise HTTPException(status_code=400, detail="Select a company before starting the scanner.")
    company = db.query(Company).filter(
        Company.id == company_id,
        Company.status == "Approved",
        Company.verification_status == "Verified",
    ).first()
    if not company:
        raise HTTPException(status_code=403, detail="Company is unverified, not approved, or not found.")
    if not company.scanner_enabled:
        raise HTTPException(status_code=403, detail="Face scanner is disabled in Company Settings.")
    if payload.scanner_code:
        sc = db.query(CompanyScanner).filter(
            CompanyScanner.scanner_code == payload.scanner_code.strip(),
            CompanyScanner.company_id == company.id,
        ).first()
        if not sc or not sc.is_active:
            raise HTTPException(status_code=403, detail="Unauthorized or deactivated scanner terminal.")

    sess = scanner_session_store.create(company.id, current_user.id, payload.scanner_code)
    log_audit(
        db,
        action="SCANNER_SESSION_STARTED",
        details=f"Started scanner session {sess.scanner_session_id[:10]}... (terminal={payload.scanner_code or 'default'})",
        actor_user_id=current_user.id,
        company_id=company.id,
        request=request,
    )
    db.commit()
    return {
        "scanner_session_id": sess.scanner_session_id,
        "company_id": company.id,
        "inactivity_timeout_seconds": SCANNER_SESSION_TTL_SECONDS,
        "status": "active",
    }


@router.post("/session/stop")
def stop_scanner_session(
    payload: ScannerSessionStopRequest,
    request: Request,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    """Close scanner session cleanly on manual stop, camera disconnect, or inactivity timeout."""
    company_id = get_active_company_id(current_user)
    if not company_id:
        raise HTTPException(status_code=400, detail="Company context missing.")
    closed, sess = scanner_session_store.close(payload.scanner_session_id, company_id)
    if not closed and sess is not None:
        log_audit(
            db,
            action="CROSS_COMPANY_SCANNER_SESSION",
            details=f"Cross-company attempt to close scanner session belonging to company #{sess.company_id}",
            actor_user_id=current_user.id,
            company_id=company_id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Cross-company scanner session access denied.")

    act = "SCANNER_CAMERA_DISCONNECTED" if payload.reason == "camera_disconnected" else "SCANNER_SESSION_STOPPED"
    log_audit(
        db,
        action=act,
        details=f"Scanner session closed (reason={payload.reason})",
        actor_user_id=current_user.id,
        company_id=company_id,
        severity="WARNING" if payload.reason == "camera_disconnected" else "INFO",
        request=request,
    )
    db.commit()
    return {"closed": True, "reason": payload.reason, "message": "Scanner session closed."}


def _validate_scanner_session_if_present(
    db: Session,
    scanner_session_id: str | None,
    company_id: int,
    current_user: User,
    request: Request,
) -> None:
    if not scanner_session_id:
        return
    ok, code = scanner_session_store.validate_and_touch(scanner_session_id, company_id)
    if ok:
        return
    if code == "CROSS_COMPANY":
        log_audit(
            db,
            action="CROSS_COMPANY_SCANNER_SESSION",
            details=f"Cross-company scanner_session_id submitted for company #{company_id}",
            actor_user_id=current_user.id,
            company_id=company_id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Cross-company scanner session rejected.")
    log_audit(
        db,
        action="SCANNER_SESSION_EXPIRED",
        details="Inactive or closed scanner session rejected",
        actor_user_id=current_user.id,
        company_id=company_id,
        severity="WARNING",
        request=request,
    )
    db.commit()
    raise HTTPException(status_code=401, detail="Scanner session expired due to inactivity. Please restart the camera scanner.")


@router.post("/heartbeat")
def scanner_heartbeat(
    payload: ScannerHeartbeatRequest,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    company_id = get_active_company_id(current_user)
    sc = (
        db.query(CompanyScanner)
        .filter(CompanyScanner.scanner_code == payload.scanner_code.strip(), CompanyScanner.company_id == company_id)
        .first()
    )
    if not sc:
        raise HTTPException(status_code=404, detail="Scanner not registered for this company.")
    if not sc.is_active:
        raise HTTPException(status_code=403, detail="This scanner has been deactivated.")
    sc.last_heartbeat_at = datetime.now(timezone.utc).replace(tzinfo=None)
    if payload.last_error:
        sc.last_error = payload.last_error[:255]
    db.commit()
    return {"scanner_code": sc.scanner_code, "status": "online", "last_heartbeat_at": sc.last_heartbeat_at.isoformat()}


@router.post("/liveness/init")
def init_liveness_challenge(
    request: Request,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    """Issue a randomized, single-use active liveness challenge for live attendance scanning."""
    limit_scanner_requests(request)
    company_id = get_active_company_id(current_user)
    if not company_id:
        raise HTTPException(status_code=400, detail="Select a company before operating the scanner.")
    company = db.query(Company).filter(Company.id == company_id).first()
    if not company or company.status != "Approved" or getattr(company, "verification_status", "Verified") != "Verified":
        raise HTTPException(status_code=403, detail="Company is not verified/approved or not found.")
    if not company.scanner_enabled:
        raise HTTPException(status_code=403, detail="Face scanner is currently disabled in Company Settings.")

    ch = challenge_store.create(company.id, current_user.id)
    return {
        "challenge_id": ch.challenge_id,
        "challenge_type": ch.challenge_type,
        "axis": ch.axis,
        "instruction": ch.instruction,
        "required_frames": max(4, settings.LIVENESS_MIN_CHALLENGE_FRAMES),
        "expires_in_seconds": settings.LIVENESS_CHALLENGE_TTL_SECONDS,
    }


@router.post("/analyze")
def analyze_face_scan(
    payload: ScannerAnalyzeRequest,
    request: Request,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    limit_scanner_requests(request)
    company_id = get_active_company_id(current_user)
    if not company_id:
        raise HTTPException(status_code=400, detail="Select a company before operating the scanner.")

    company = db.query(Company).filter(Company.id == company_id).first()
    if not company or company.status != "Approved" or getattr(company, "verification_status", "Verified") != "Verified":
        raise HTTPException(status_code=403, detail="Company is not verified/approved or not found.")
    if not company.scanner_enabled:
        raise HTTPException(status_code=403, detail="Face scanner is currently disabled in Company Settings.")
    _validate_scanner_session_if_present(db, payload.scanner_session_id, company.id, current_user, request)

    eng = face_engine.get_status()
    if not eng.get("recognition_ready"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(eng.get("insightface_arcface") or {}).get("detail", "InsightFace/ArcFace model is unavailable."),
        )

    frames_list = list(payload.frames or [])
    if not frames_list and payload.image_base64:
        frames_list = [payload.image_base64]

    ip = get_client_ip(request)
    if frames_list and _check_frame_replay(company.id, frames_list):
        ev = record_security_event(
            db,
            company_id=company.id,
            scanner_id=current_user.id,
            matched_user_id=None,
            detection_category="REPLAYED_FRAME",
            verification_result="POSSIBLE_PRESENTATION_ATTACK",
            risk_level="High",
            metadata={"frame_count": len(frames_list), "reason": "exact_payload_replay"},
            ip_address=ip,
            notify_admins=True,
        )
        log_scan_event(
            db,
            event_type="POSSIBLE_PRESENTATION_ATTACK",
            company_id=company.id,
            scanned_by_user_id=current_user.id,
            message="Replayed identical frame sequence rejected",
            ip_address=ip,
        )
        db.commit()
        return JSONResponse(
            status_code=400,
            content={
                "detail": "Duplicate/replayed camera frame sequence detected. Present a live face.",
                "decision": "POSSIBLE_PRESENTATION_ATTACK",
                "detection_category": "REPLAYED_FRAME",
                "risk_level": "High",
                "event_id": ev.id,
            },
        )

    scanner_dev = None
    if payload.scanner_code:
        scanner_dev = (
            db.query(CompanyScanner)
            .filter(CompanyScanner.scanner_code == payload.scanner_code.strip(), CompanyScanner.company_id == company.id)
            .first()
        )
        if not scanner_dev:
            raise HTTPException(status_code=403, detail="Unauthorized scanner device for this company.")
        if not scanner_dev.is_active:
            raise HTTPException(status_code=403, detail="This scanner terminal has been deactivated by an administrator.")
        scanner_dev.last_heartbeat_at = datetime.now(timezone.utc).replace(tzinfo=None)

    res = scan_attendance_sequence(
        db=db,
        company=company,
        scanner_user=current_user,
        challenge_id=payload.challenge_id,
        frames_b64=frames_list,
        ip_address=ip,
        scanner_device_id=scanner_dev.id if scanner_dev else None,
    )
    if scanner_dev:
        now_u = datetime.now(timezone.utc).replace(tzinfo=None)
        scanner_dev.last_scan_at = now_u
        scanner_dev.last_scan_status = res.get("decision")
        if not res.get("ok"):
            scanner_dev.last_error = (res.get("message") or "")[:255]
        db.commit()
    if res.get("ok") or res.get("decision") == "AMBIGUOUS_IDENTITY":
        return res

    http_code = status.HTTP_404_NOT_FOUND if res["decision"] == "UNKNOWN_FACE" else status.HTTP_400_BAD_REQUEST
    content_payload = {
        "detail": res["message"],
        "decision": res["decision"],
        "detection_category": res["detection_category"],
        "risk_level": res["risk_level"],
        "event_id": res.get("event_id"),
        "metadata": res.get("metadata"),
    }
    if res["decision"] == "UNKNOWN_FACE":
        content_payload["action"] = "GUEST_REGISTRATION_REQUIRED"
        content_payload["company_id"] = company.id
        content_payload["company_name"] = company.company_name
    return JSONResponse(
        status_code=http_code,
        content=content_payload,
    )


@router.post("/decision")
def submit_leave_or_stay_decision(
    payload: ScannerDecisionRequest,
    request: Request,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    limit_scanner_requests(request)
    company_id = get_active_company_id(current_user)
    try:
        token_data = verify_decision_token(payload.decision_token, consume=True)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Confirmation dialog expired. Please scan again.")
    except jwt.InvalidTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc) or "Invalid confirmation token.")

    if int(token_data.get("company_id", -1)) != int(company_id or -2):
        raise HTTPException(status_code=403, detail="Cross-company confirmation rejected.")
    if int(token_data.get("attendance_id", -1)) != int(payload.attendance_id):
        raise HTTPException(status_code=400, detail="Attendance record mismatch.")

    res = apply_leave_or_stay_decision(
        db=db,
        attendance_id=payload.attendance_id,
        decision=payload.decision,
        expected_company_id=int(company_id),
        expected_user_id=int(token_data["user_id"]),
        actor_user_id=current_user.id,
        ip_address=get_client_ip(request),
    )
    multi_face_tracker.notify_decision(payload.attendance_id, res)
    return res


_scanner_hb_cache: dict[int, float] = {}
_SCANNER_HB_INTERVAL_SECONDS = 10.0


def _should_persist_heartbeat(scanner_id: int, force: bool = False) -> bool:
    import time as _t
    now = _t.monotonic()
    last = _scanner_hb_cache.get(scanner_id, 0.0)
    if force or (now - last) >= _SCANNER_HB_INTERVAL_SECONDS:
        _scanner_hb_cache[scanner_id] = now
        return True
    return False


@router.get("/recent-updates")
def get_recent_scanner_updates(
    limit: int = 25,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    """Lightweight read-only feed of recent scan events for open dashboards (zero CV inference)."""
    company_id = get_active_company_id(current_user)
    if not company_id:
        raise HTTPException(status_code=400, detail="No company context associated with this account.")
    safe_limit = max(1, min(100, int(limit)))
    rows = (
        db.query(AttendanceScanLog, User.full_name, User.employee_code)
        .outerjoin(User, User.id == AttendanceScanLog.matched_user_id)
        .filter(AttendanceScanLog.company_id == company_id)
        .order_by(AttendanceScanLog.created_at.desc(), AttendanceScanLog.id.desc())
        .limit(safe_limit)
        .all()
    )
    return {
        "company_id": company_id,
        "events": [
            {
                "id": log.id,
                "event_type": log.event_type,
                "user_name": uname or "Unknown",
                "employee_code": ucode,
                "similarity_score": round(float(log.similarity_score), 4) if log.similarity_score is not None else None,
                "liveness_score": round(float(log.liveness_score), 4) if log.liveness_score is not None else None,
                "message": log.message,
                "created_at": log.created_at.isoformat() if log.created_at else None,
            }
            for log, uname, ucode in rows
        ],
    }


@router.post("/analyze-multi")
def analyze_multi_face_stream(
    payload: ScannerMultiAnalyzeRequest,
    request: Request,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    """Real-time simultaneous multi-face detection, tracking, PAD/liveness, ArcFace recognition & attendance marking."""
    limit_multi_stream_requests(request)
    company_id = get_active_company_id(current_user)
    if not company_id:
        raise HTTPException(status_code=400, detail="Select a company before operating the scanner.")

    company = db.query(Company).filter(Company.id == company_id).first()
    if not company or company.status != "Approved" or getattr(company, "verification_status", "Verified") != "Verified":
        raise HTTPException(status_code=403, detail="Company is not verified/approved or not found.")
    if not company.scanner_enabled:
        raise HTTPException(status_code=403, detail="Face scanner is currently disabled in Company Settings.")
    _validate_scanner_session_if_present(db, payload.scanner_session_id, company.id, current_user, request)

    eng = face_engine.get_status()
    if not eng.get("recognition_ready"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(eng.get("insightface_arcface") or {}).get("detail", "InsightFace/ArcFace model is unavailable."),
        )

    frames_list = list(payload.frames or [])
    if not frames_list and payload.image_base64:
        frames_list = [payload.image_base64]

    ip = get_client_ip(request)
    scanner_dev = None
    if payload.scanner_code:
        scanner_dev = (
            db.query(CompanyScanner)
            .filter(CompanyScanner.scanner_code == payload.scanner_code.strip(), CompanyScanner.company_id == company.id)
            .first()
        )
        if not scanner_dev:
            raise HTTPException(status_code=403, detail="Unauthorized scanner device for this company.")
        if not scanner_dev.is_active:
            raise HTTPException(status_code=403, detail="This scanner terminal has been deactivated by an administrator.")

    res = scan_attendance_stream(
        db=db,
        company=company,
        scanner_user=current_user,
        frames_b64=frames_list,
        session_id=payload.session_id,
        ip_address=ip,
        scanner_device_id=scanner_dev.id if scanner_dev else None,
        reset_tracks=payload.reset_tracks,
    )
    if scanner_dev:
        s_sum = res.get("summary") or {}
        has_event = bool(res.get("events")) or int(s_sum.get("attendance_marked") or 0) > 0
        if _should_persist_heartbeat(scanner_dev.id, force=has_event):
            now_u = datetime.now(timezone.utc).replace(tzinfo=None)
            scanner_dev.last_heartbeat_at = now_u
            scanner_dev.last_scan_at = now_u
            scanner_dev.last_scan_status = f"MULTI:{s_sum.get('total_detected', 0)}F/{s_sum.get('attendance_marked', 0)}M"
            db.commit()
    return res


@router.post("/secondary-verify")
def secondary_verify_attendance(
    payload: ScannerSecondaryVerifyRequest,
    request: Request,
    current_user: User = Depends(require_roles(SCANNER_ROLES)),
    db: Session = Depends(get_db),
):
    """Complete Employee ID + Argon2id personal PIN verification for ambiguous / twin-flagged scans."""
    limit_scanner_requests(request)
    company_id = get_active_company_id(current_user)
    if not company_id:
        raise HTTPException(status_code=400, detail="Select a company before operating the scanner.")

    company = db.query(Company).filter(Company.id == company_id).first()
    if not company or company.status != "Approved" or getattr(company, "verification_status", "Verified") != "Verified":
        raise HTTPException(status_code=403, detail="Company is not verified/approved or not found.")

    scanner_dev = None
    if payload.scanner_code:
        scanner_dev = (
            db.query(CompanyScanner)
            .filter(CompanyScanner.scanner_code == payload.scanner_code.strip(), CompanyScanner.company_id == company.id)
            .first()
        )
        if not scanner_dev or not scanner_dev.is_active:
            raise HTTPException(status_code=403, detail="Unauthorized or deactivated scanner terminal.")

    res = verify_secondary_identity_and_mark_attendance(
        db=db,
        company=company,
        scanner_user=current_user,
        verification_token=payload.verification_token,
        employee_code=payload.employee_code,
        pin=payload.pin,
        ip_address=get_client_ip(request),
        scanner_device_id=scanner_dev.id if scanner_dev else None,
    )
    if not res.get("ok"):
        return JSONResponse(
            status_code=int(res.get("status_code") or 401),
            content={
                "detail": res.get("message", "Identity verification failed."),
                "category": res.get("category", "SECONDARY_VERIFICATION_FAILED"),
                "decision": "IDENTITY_VERIFICATION_FAILED",
            },
        )
    if scanner_dev:
        scanner_dev.last_scan_at = datetime.now(timezone.utc).replace(tzinfo=None)
        scanner_dev.last_scan_status = f"2FA:{res.get('action')}"
        db.commit()
    return res
