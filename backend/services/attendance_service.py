"""Attendance workflow engine: Check-In, mandatory Leave/Stay prompt, midnight shifts."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import secrets
import threading
import time as time_mod
from typing import Optional
from zoneinfo import ZoneInfo
import jwt
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    Company,
    Shift,
    User,
)
from backend.security.auth import _jwt_secret
from backend.services.audit_service import log_audit
from backend.services.notification_service import create_notification


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _get_tz(tz_name: Optional[str] = None) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or settings.TIMEZONE)
    except Exception:
        return ZoneInfo("UTC")


def now_in_company_tz(company: Optional[Company]) -> datetime:
    """Return timezone-naive local datetime aligned to company's configured timezone."""
    tz = _get_tz(company.timezone if company else settings.TIMEZONE)
    return datetime.now(tz).replace(tzinfo=None)


def get_effective_schedule(db: Session, user: User, company: Company) -> dict:
    """Resolve user's shift timings, falling back to company attendance rule and defaults."""
    shift = None
    if user.shift_id:
        shift = db.query(Shift).filter(Shift.id == user.shift_id, Shift.company_id == company.id, Shift.is_active == True).first()
    if not shift:
        shift = db.query(Shift).filter(Shift.company_id == company.id, Shift.is_default == True, Shift.is_active == True).first()
    if shift:
        return {
            "shift_id": shift.id,
            "shift_name": shift.shift_name,
            "shift_category": getattr(shift, "shift_category", "Morning") or "Morning",
            "start_time": shift.start_time,
            "end_time": shift.end_time,
            "grace_period_minutes": shift.grace_period_minutes,
            "early_departure_minutes": shift.early_departure_minutes,
            "min_working_hours": float(shift.min_working_hours),
            "half_day_hours": float(shift.half_day_hours),
            "crosses_midnight": bool(shift.crosses_midnight),
            "weekly_off_days": getattr(shift, "weekly_off_days", "Sun") or "Sun",
        }

    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == company.id).first()
    if rule:
        min_h = float(rule.min_working_hours)
        return {
            "shift_id": None,
            "shift_name": "Standard",
            "shift_category": "Standard",
            "start_time": rule.shift_start_time,
            "end_time": rule.shift_end_time,
            "grace_period_minutes": rule.grace_period_minutes,
            "early_departure_minutes": rule.early_departure_minutes,
            "min_working_hours": min_h,
            "half_day_hours": round(min_h / 2.0, 2),
            "crosses_midnight": bool(rule.crosses_midnight),
            "weekly_off_days": getattr(rule, "weekly_off_days", "Sun") or "Sun",
        }

    sh, sm = [int(x) for x in settings.DEFAULT_SHIFT_START.split(":")]
    eh, em = [int(x) for x in settings.DEFAULT_SHIFT_END.split(":")]
    return {
        "shift_id": None,
        "shift_name": "Default",
        "shift_category": "Morning",
        "start_time": time(sh, sm),
        "end_time": time(eh, em),
        "grace_period_minutes": settings.DEFAULT_GRACE_MINUTES,
        "early_departure_minutes": settings.DEFAULT_GRACE_MINUTES,
        "min_working_hours": 8.0,
        "half_day_hours": 4.0,
        "crosses_midnight": False,
        "weekly_off_days": "Sun",
    }


def resolve_attendance_date(now_local: datetime, schedule: dict) -> date:
    """Handle midnight-crossing shifts accurately."""
    if schedule["crosses_midnight"]:
        end_t: time = schedule["end_time"]
        # If scanning after midnight before end_time (+ 4h buffer), belongs to previous day's shift
        cutoff = (datetime.combine(now_local.date(), end_t) + timedelta(hours=4)).time()
        if now_local.time() <= cutoff and now_local.time() < schedule["start_time"]:
            return now_local.date() - timedelta(days=1)
    return now_local.date()


def create_decision_token(attendance_id: int, user_id: int, company_id: int, ttl_seconds: int = 180) -> str:
    """Short-lived signed token binding LEAVE/STAY decision to the scanned record."""
    now = datetime.now(timezone.utc)
    payload = {
        "purpose": "leave_stay_decision",
        "attendance_id": attendance_id,
        "user_id": user_id,
        "company_id": company_id,
        "jti": secrets.token_hex(8),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=settings.JWT_ALGORITHM)


_decision_lock = threading.Lock()
_consumed_decision_jtis: dict[str, float] = {}


def verify_decision_token(token: str, consume: bool = False) -> dict:
    payload = jwt.decode(token, _jwt_secret(), algorithms=[settings.JWT_ALGORITHM])
    if payload.get("purpose") != "leave_stay_decision":
        raise jwt.InvalidTokenError("Invalid decision token purpose.")
    jti = payload.get("jti")
    if consume and jti:
        now_ts = time_mod.time()
        with _decision_lock:
            expired = [k for k, exp_ts in _consumed_decision_jtis.items() if exp_ts < now_ts]
            for k in expired:
                _consumed_decision_jtis.pop(k, None)
            if jti in _consumed_decision_jtis:
                raise jwt.InvalidTokenError("Decision token already used (replay rejected).")
            _consumed_decision_jtis[jti] = float(payload.get("exp", now_ts + 180))
    return payload


def log_scan_event(
    db: Session,
    event_type: str,
    company_id: Optional[int] = None,
    matched_user_id: Optional[int] = None,
    scanned_by_user_id: Optional[int] = None,
    scanner_device_id: Optional[int] = None,
    similarity_score: Optional[float] = None,
    liveness_score: Optional[float] = None,
    blur_score: Optional[float] = None,
    brightness_score: Optional[float] = None,
    message: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> None:
    db.add(
        AttendanceScanLog(
            company_id=company_id,
            matched_user_id=matched_user_id,
            scanned_by_user_id=scanned_by_user_id,
            scanner_device_id=scanner_device_id,
            event_type=event_type,
            similarity_score=similarity_score,
            liveness_score=liveness_score,
            blur_score=blur_score,
            brightness_score=brightness_score,
            message=(message or "")[:255] if message else None,
            ip_address=ip_address,
        )
    )
    db.flush()


def process_recognized_scan(
    db: Session,
    user: User,
    company: Company,
    similarity_score: float,
    liveness_score: float,
    blur_score: float,
    brightness_score: float,
    actor_user_id: Optional[int] = None,
    ip_address: Optional[str] = None,
    scanner_device_id: Optional[int] = None,
) -> dict:
    """
    Execute the mandatory First-Scan / Second-Scan attendance state machine safely.
    Uses SELECT ... FOR UPDATE + InnoDB deadlock/unique-constraint retry to handle
    simultaneous scans cleanly without duplicates or 500 errors.
    """
    if user.role == "Guest" or user.approval_status != "Approved":
        log_scan_event(
            db,
            event_type="GUEST_ATTENDANCE_BLOCKED",
            company_id=company.id,
            matched_user_id=user.id,
            scanned_by_user_id=actor_user_id,
            scanner_device_id=scanner_device_id,
            similarity_score=similarity_score,
            liveness_score=liveness_score,
            blur_score=blur_score,
            brightness_score=brightness_score,
            message="Guest account requires administrator promotion before marking attendance",
            ip_address=ip_address,
        )
        db.commit()
        return {
            "action": "GUEST_PENDING_PROMOTION",
            "user_id": user.id,
            "user_name": user.full_name,
            "company_name": company.company_name,
            "headline": f"Guest Account: {user.full_name}",
            "message": "Guest account cannot mark attendance until approved and promoted by an Admin or Company Admin.",
        }

    if user.role == "Premium_User":
        log_scan_event(
            db,
            event_type="PREMIUM_ATTENDANCE_BLOCKED",
            company_id=company.id,
            matched_user_id=user.id,
            scanned_by_user_id=actor_user_id,
            scanner_device_id=scanner_device_id,
            similarity_score=similarity_score,
            liveness_score=liveness_score,
            blur_score=blur_score,
            brightness_score=brightness_score,
            message="Premium User holds ID card access only and cannot mark attendance",
            ip_address=ip_address,
        )
        db.commit()
        return {
            "action": "ATTENDANCE_NOT_PERMITTED",
            "user_id": user.id,
            "user_name": user.full_name,
            "company_name": company.company_name,
            "headline": f"ID Card Access Only: {user.full_name}",
            "message": "Premium Users hold ID card access only and are restricted from attendance marking.",
        }

    now_local = now_in_company_tz(company)
    schedule = get_effective_schedule(db, user, company)
    att_date = resolve_attendance_date(now_local, schedule)

    existing = None
    for attempt in range(4):
        try:
            existing = (
                db.query(AttendanceRecord)
                .filter(
                    AttendanceRecord.user_id == user.id,
                    AttendanceRecord.company_id == company.id,
                    AttendanceRecord.attendance_date == att_date,
                )
                .with_for_update()
                .first()
            )

            # ---- CASE 1: FIRST SCAN -> CHECK-IN ----
            if existing is None:
                shift_start_dt = datetime.combine(att_date, schedule["start_time"])
                grace_deadline = shift_start_dt + timedelta(minutes=schedule["grace_period_minutes"])
                is_late = now_local > grace_deadline

                record = AttendanceRecord(
                    user_id=user.id,
                    company_id=company.id,
                    shift_id=schedule["shift_id"],
                    attendance_date=att_date,
                    check_in_time=now_local,
                    status="Late" if is_late else "Checked_In",
                    is_late=is_late,
                    check_in_confidence=round(float(similarity_score), 4),
                    stay_count=0,
                )
                db.add(record)
                db.flush()
                log_scan_event(
                    db,
                    event_type="CHECK_IN",
                    company_id=company.id,
                    matched_user_id=user.id,
                    scanned_by_user_id=actor_user_id,
                    scanner_device_id=scanner_device_id,
                    similarity_score=similarity_score,
                    liveness_score=liveness_score,
                    blur_score=blur_score,
                    brightness_score=brightness_score,
                    message="First scan check-in recorded",
                    ip_address=ip_address,
                )
                create_notification(
                    db,
                    title="Late Arrival Check-In" if is_late else "Check-In Recorded",
                    message=(
                        f"Checked in at {now_local.strftime('%H:%M')} on {att_date} "
                        f"({'Late arrival past grace period' if is_late else 'On time'})."
                    ),
                    notification_type="ATTENDANCE",
                    user_id=user.id,
                    company_id=company.id,
                )
                if is_late:
                    create_notification(
                        db,
                        title="Employee Late Arrival Alert",
                        message=f"{user.full_name} checked in late at {now_local.strftime('%H:%M')} on {att_date}.",
                        notification_type="ATTENDANCE",
                        user_id=None,
                        company_id=company.id,
                    )
                log_audit(
                    db,
                    action="ATTENDANCE_CHECK_IN",
                    details=f"Check-in marked for {user.email} on {att_date} (status={record.status})",
                    actor_user_id=actor_user_id,
                    company_id=company.id,
                    target_user_id=user.id,
                )
                db.commit()
                return {
                    "action": "CHECK_IN",
                    "requires_decision": False,
                    "user_id": user.id,
                    "user_name": user.full_name,
                    "company_name": company.company_name,
                    "attendance_id": record.id,
                    "attendance_date": str(att_date),
                    "check_in_time": now_local.isoformat(),
                    "check_out_time": None,
                    "is_late": is_late,
                    "status": record.status,
                    "similarity": round(float(similarity_score), 4),
                    "headline": f"Welcome, {user.full_name}",
                    "message": "Attendance successfully marked.",
                }
            break
        except IntegrityError:
            db.rollback()
            existing = (
                db.query(AttendanceRecord)
                .filter(
                    AttendanceRecord.user_id == user.id,
                    AttendanceRecord.company_id == company.id,
                    AttendanceRecord.attendance_date == att_date,
                )
                .with_for_update()
                .first()
            )
            if existing is not None:
                break
        except OperationalError as exc:
            db.rollback()
            err_code = getattr(exc.orig, "args", [None])[0]
            if err_code in (1213, 1205) and attempt < 3:
                continue
            raise

    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not process concurrent attendance scan. Please try again.",
        )

    # ---- CASE 3: ALREADY CHECKED OUT -> NO DUPLICATE CHECK-OUT ----
    if existing.check_out_time is not None:
        log_scan_event(
            db,
            event_type="ALREADY_CHECKED_OUT",
            company_id=company.id,
            matched_user_id=user.id,
            scanned_by_user_id=actor_user_id,
            scanner_device_id=scanner_device_id,
            similarity_score=similarity_score,
            liveness_score=liveness_score,
            blur_score=blur_score,
            brightness_score=brightness_score,
            message="Subsequent scan ignored after check-out",
            ip_address=ip_address,
        )
        db.commit()
        return {
            "action": "ALREADY_CHECKED_OUT",
            "requires_decision": False,
            "user_id": user.id,
            "user_name": user.full_name,
            "company_name": company.company_name,
            "attendance_id": existing.id,
            "attendance_date": str(existing.attendance_date),
            "check_in_time": existing.check_in_time.isoformat(),
            "check_out_time": existing.check_out_time.isoformat(),
            "working_hours": float(existing.working_hours) if existing.working_hours is not None else None,
            "status": existing.status,
            "similarity": round(float(similarity_score), 4),
            "headline": f"Already checked out, {user.full_name}",
            "message": "Your attendance for this day is already complete.",
        }

    # ---- CASE 2: SECOND (OR SUBSEQUENT WHILE ACTIVE) SCAN -> LEAVE OR STAY ----
    token = create_decision_token(existing.id, user.id, company.id)
    log_scan_event(
        db,
        event_type="PROMPT_LEAVE_STAY",
        company_id=company.id,
        matched_user_id=user.id,
        scanned_by_user_id=actor_user_id,
        scanner_device_id=scanner_device_id,
        similarity_score=similarity_score,
        liveness_score=liveness_score,
        blur_score=blur_score,
        brightness_score=brightness_score,
        message="Prompted user for LEAVE or STAY confirmation",
        ip_address=ip_address,
    )
    db.commit()

    return {
        "action": "LEAVE_OR_STAY_PROMPT",
        "requires_decision": True,
        "decision_token": token,
        "user_id": user.id,
        "user_name": user.full_name,
        "company_name": company.company_name,
        "attendance_id": existing.id,
        "attendance_date": str(existing.attendance_date),
        "check_in_time": existing.check_in_time.isoformat(),
        "check_out_time": None,
        "status": existing.status,
        "similarity": round(float(similarity_score), 4),
        "headline": f"{user.full_name}, are you leaving now?",
        "message": "Please select LEAVE to check out or STAY to remain checked in.",
    }


def compute_late_minutes(
    check_in_time: Optional[datetime],
    attendance_date,
    schedule: dict,
) -> tuple[int, str]:
    """Compute exact minutes late beyond scheduled start + grace period, returning (late_minutes, scheduled_str)."""
    start_t = schedule.get("start_time")
    grace_mins = int(schedule.get("grace_period_minutes") or schedule.get("grace_minutes") or 0)
    if start_t is None or attendance_date is None:
        return 0, "-"
    scheduled_dt = datetime.combine(attendance_date, start_t)
    grace_cutoff = scheduled_dt + timedelta(minutes=grace_mins)
    if check_in_time is None or check_in_time <= grace_cutoff:
        return 0, start_t.strftime("%H:%M")
    diff_mins = int((check_in_time - grace_cutoff).total_seconds() // 60)
    return max(0, diff_mins), start_t.strftime("%H:%M")


def apply_leave_or_stay_decision(
    db: Session,
    attendance_id: int,
    decision: str,
    expected_company_id: int,
    expected_user_id: int,
    actor_user_id: Optional[int] = None,
    ip_address: Optional[str] = None,
) -> dict:
    """Apply confirmed LEAVE or STAY choice safely with row locking."""
    record = (
        db.query(AttendanceRecord)
        .filter(
            AttendanceRecord.id == attendance_id,
            AttendanceRecord.company_id == expected_company_id,
            AttendanceRecord.user_id == expected_user_id,
        )
        .with_for_update()
        .first()
    )
    if not record:
        raise ValueError("Attendance record not found for this decision.")

    user = db.query(User).filter(User.id == record.user_id).first()
    company = db.query(Company).filter(Company.id == record.company_id).first()
    user_name = user.full_name if user else "Employee"

    if decision == "STAY":
        if record.check_out_time is not None:
            return {
                "action": "ALREADY_CHECKED_OUT",
                "user_name": user_name,
                "message": "Already checked out earlier.",
                "check_in_time": record.check_in_time.isoformat(),
                "check_out_time": record.check_out_time.isoformat(),
            }
        record.stay_count = (record.stay_count or 0) + 1
        log_scan_event(
            db,
            event_type="STAY_CONFIRMED",
            company_id=record.company_id,
            matched_user_id=record.user_id,
            scanned_by_user_id=actor_user_id,
            message="User selected STAY; check-in preserved",
            ip_address=ip_address,
        )
        db.commit()
        return {
            "action": "STAY",
            "user_name": user_name,
            "attendance_id": record.id,
            "check_in_time": record.check_in_time.isoformat(),
            "check_out_time": None,
            "status": record.status,
            "headline": f"Stay confirmed, {user_name}",
            "message": "You are still checked in.",
        }

    # decision == "LEAVE"
    if record.check_out_time is not None:
        return {
            "action": "ALREADY_CHECKED_OUT",
            "user_name": user_name,
            "attendance_id": record.id,
            "check_in_time": record.check_in_time.isoformat(),
            "check_out_time": record.check_out_time.isoformat(),
            "working_hours": float(record.working_hours) if record.working_hours is not None else None,
            "status": record.status,
            "headline": f"Already checked out, {user_name}",
            "message": "Duplicate check-out prevented.",
        }

    now_local = now_in_company_tz(company)
    schedule = get_effective_schedule(db, user, company)
    duration_seconds = max(0.0, (now_local - record.check_in_time).total_seconds())
    working_hours = round(duration_seconds / 3600.0, 2)

    end_date = record.attendance_date + (timedelta(days=1) if schedule["crosses_midnight"] else timedelta(days=0))
    shift_end_dt = datetime.combine(end_date, schedule["end_time"])
    early_cutoff = shift_end_dt - timedelta(minutes=schedule["early_departure_minutes"])
    is_early = now_local < early_cutoff

    record.check_out_time = now_local
    record.working_hours = Decimal(str(working_hours))
    record.is_early_departure = is_early
    half_cutoff = schedule.get("half_day_hours", schedule["min_working_hours"] / 2.0)
    if working_hours < half_cutoff:
        record.status = "Half_Day"
    elif is_early:
        record.status = "Early_Departure"
    elif record.is_late:
        record.status = "Late"
    else:
        record.status = "Checked_Out"

    log_scan_event(
        db,
        event_type="LEAVE_CONFIRMED",
        company_id=record.company_id,
        matched_user_id=record.user_id,
        scanned_by_user_id=actor_user_id,
        message=f"Check-out recorded ({working_hours} hrs)",
        ip_address=ip_address,
    )
    create_notification(
        db,
        title="Check-Out Recorded",
        message=f"Checked out at {now_local.strftime('%H:%M')} on {record.attendance_date}. Total duration: {working_hours:.2f} hrs ({record.status}).",
        notification_type="ATTENDANCE",
        user_id=record.user_id,
        company_id=record.company_id,
    )
    log_audit(
        db,
        action="ATTENDANCE_CHECK_OUT",
        details=f"Check-out for {user_name} ({working_hours:.2f} hrs, status={record.status})",
        actor_user_id=actor_user_id,
        company_id=record.company_id,
        target_user_id=record.user_id,
    )
    db.commit()

    return {
        "action": "LEAVE",
        "user_name": user_name,
        "attendance_id": record.id,
        "check_in_time": record.check_in_time.isoformat(),
        "check_out_time": record.check_out_time.isoformat(),
        "working_hours": working_hours,
        "is_early_departure": is_early,
        "status": record.status,
        "headline": f"Goodbye, {user_name}",
        "message": f"Check-out successfully recorded. Total duration: {working_hours:.2f} hours.",
    }


def reconcile_missed_checkouts(
    db: Session,
    company: Company,
    *,
    actor_user_id: Optional[int] = None,
) -> dict:
    """Safely close prior-day open attendance records where check-out was missed or scanner interrupted."""
    now_local = now_in_company_tz(company)
    today_local = now_local.date()
    open_rows = (
        db.query(AttendanceRecord)
        .filter(
            AttendanceRecord.company_id == company.id,
            AttendanceRecord.attendance_date < today_local,
            AttendanceRecord.check_out_time.is_(None),
        )
        .with_for_update()
        .all()
    )
    if not open_rows:
        return {"reconciled_count": 0, "record_ids": []}

    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == company.id).first()
    shift_end_default = rule.shift_end_time if rule else time(18, 0, 0)
    shifts_map = {s.id: s for s in db.query(Shift).filter(Shift.company_id == company.id).all()}

    reconciled_ids: list[int] = []
    for rec in open_rows:
        sh = shifts_map.get(rec.shift_id)
        end_t = sh.end_time if sh else shift_end_default
        crosses = bool(sh.crosses_midnight) if sh else bool(getattr(rule, "crosses_midnight", False))
        # Skip an overnight shift that just started yesterday evening and hasn't passed shift_end + 4h yet
        sched_end_dt = datetime.combine(rec.attendance_date + (timedelta(days=1) if crosses else timedelta(days=0)), end_t)
        if now_local < sched_end_dt + timedelta(hours=2):
            continue
        if rec.check_in_time and sched_end_dt < rec.check_in_time:
            sched_end_dt = rec.check_in_time
        dur = round(max(0.0, (sched_end_dt - rec.check_in_time).total_seconds()) / 3600.0, 2) if rec.check_in_time else 0.0
        rec.check_out_time = sched_end_dt
        rec.working_hours = Decimal(str(dur))
        half_cut = float(getattr(sh, "half_day_hours", 4.0) or 4.0)
        if dur < half_cut:
            rec.status = "Half_Day"
        elif not rec.is_late:
            rec.status = "Checked_Out"
        existing_note = (rec.notes or "").strip()
        tag_note = "Auto-closed missed check-out"
        rec.notes = f"{existing_note} | {tag_note}".strip(" |") if tag_note not in existing_note else existing_note
        reconciled_ids.append(rec.id)

    if reconciled_ids:
        log_audit(
            db,
            action="MISSED_CHECKOUT_RECONCILED",
            details=f"Closed {len(reconciled_ids)} missed check-out record(s): {reconciled_ids}",
            actor_user_id=actor_user_id,
            company_id=company.id,
        )
        db.commit()
    return {"reconciled_count": len(reconciled_ids), "record_ids": reconciled_ids}
