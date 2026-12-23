"""Company Dashboard, Employee Management, Shifts, Rules, Attendance, Leave Requests & Reports."""
from datetime import date, datetime, timezone
from decimal import Decimal
import secrets
from typing import Optional
from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.database.db import get_db
from datetime import timedelta
import hashlib
from typing import Literal
from backend.database.models import (
    AttendanceCorrectionRequest,
    AttendanceRecord,
    AttendanceRule,
    AuditLog,
    Company,
    CompanyAnnouncement,
    CompanyHoliday,
    CompanyLeavePolicy,
    CompanyMembership,
    CompanyScanner,
    CompanyTransferRequest,
    DepartmentTransferLog,
    FaceEmbedding,
    FeedbackComment,
    LeaveRequest,
    Notification,
    RoleConversionLog,
    SecurityEvent,
    Shift,
    User,
    derive_account_status,
)
from backend.schemas.schemas import (
    AccountLifecycleActionRequest,
    AdminCommentUpdateRequest,
    AnnouncementCreateRequest,
    AnnouncementUpdateRequest,
    AttendanceCorrectionReviewRequest,
    AttendanceCorrectionSubmitRequest,
    AttendanceModifyRequest,
    AttendanceRuleUpdateRequest,
    CompanyHolidayCreateRequest,
    CompanySettingsUpdateRequest,
    CompanyTransferDecisionRequest,
    CompanyTransferInitiateRequest,
    DashboardFaceDetectRequest,
    DashboardFaceVerifyRequest,
    EmployeeCreateRequest,
    EmployeeExitRequest,
    EmployeeTransferRequest,
    EmployeeUpdateRequest,
    LeavePolicyUpsertRequest,
    LeaveRequestCreate,
    LeaveReviewRequest,
    OwnershipTransferRequest,
    RoleConversionRequest,
    ScannerRegisterRequest,
    ScannerUpdateRequest,
    SecurityEventReviewRequest,
    ShiftCreateRequest,
    UserApprovalDecisionRequest,
)
from backend.security.auth import (
    can_edit_shift_timing,
    get_active_company_id,
    get_client_ip,
    get_current_user,
    hash_password,
    require_company_permission,
    require_employee_attendance_role,
    require_roles,
    require_verified_company_dashboard,
    revoke_all_user_sessions,
    revoke_dashboard_auth_token,
    validate_password_strength,
    verify_company_access,
    verify_dashboard_auth_token,
    verify_password,
    verify_user_account_access,
)
from backend.security.rate_limit import limit_dashboard_verify_detect, limit_dashboard_verify_requests
from backend.services.attendance_service import (
    compute_late_minutes,
    get_effective_schedule,
    now_in_company_tz,
    reconcile_missed_checkouts,
)
from backend.services.bulk_import_service import execute_bulk_import, parse_employee_upload, validate_bulk_rows
from backend.services.audit_service import log_audit, verify_audit_integrity
from backend.services.feedback_service import moderate_feedback_entry
from backend.services.face_engine import face_engine
from backend.services.liveness_challenge import challenge_store
from backend.services.notification_service import create_notification
from backend.services.profile_image_service import (
    delete_user_profile_image,
    read_user_profile_image_bytes,
    save_user_profile_image,
    user_profile_image_meta,
)
from backend.services.twin_verification_service import hash_secondary_pin
from backend.services.report_service import generate_excel_report, generate_pdf_report
from backend.services.common_face_scanner import scan_dashboard_verification
from backend.services.user_management_service import (
    convert_user_role,
    count_active_company_admins,
    deactivate_user_account,
    get_user_detail_payload,
    permitted_target_roles_for_actor,
    process_user_approval_decision,
    query_users_directory,
    reactivate_user_account,
    suspend_user_account,
)
from backend.config import settings

router = APIRouter(prefix="/dashboard", tags=["Dashboard & Attendance"])

COMPANY_MGMT_ROLES = ("Admin", "Company_Admin")
SHIFT_EDIT_ROLES = ("Company_Admin",)  # Operational Admin cannot modify company shifts, rules, or settings


def _resolve_company_id(
    current_user: User,
    query_company_id: Optional[int] = None,
    db: Optional[Session] = None,
    request: Optional[Request] = None,
) -> int:
    if db is not None:
        return verify_company_access(current_user, query_company_id, db, request=request)
    cid = get_active_company_id(current_user)
    if not cid:
        raise HTTPException(status_code=400, detail="No company context associated with this account.")
    if query_company_id is not None and int(query_company_id) != int(cid):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-company access denied.")
    return int(cid)


# ---------------- INDIVIDUAL USER SELF-SERVICE ----------------

@router.get("/my-attendance")
def my_attendance(
    month: Optional[int] = Query(default=None, ge=1, le=12),
    year: Optional[int] = Query(default=None, ge=2020, le=2100),
    current_user: User = Depends(require_employee_attendance_role()),
    db: Session = Depends(get_db),
):
    comp = db.query(Company).filter(Company.id == current_user.company_id).first() if current_user.company_id else None
    today = now_in_company_tz(comp).date() if comp else date.today()
    target_month = month or today.month
    target_year = year or today.year

    today_rec = (
        db.query(AttendanceRecord)
        .filter(AttendanceRecord.user_id == current_user.id, AttendanceRecord.attendance_date == today)
        .first()
    )
    history = (
        db.query(AttendanceRecord)
        .filter(AttendanceRecord.user_id == current_user.id)
        .order_by(AttendanceRecord.attendance_date.desc())
        .limit(90)
        .all()
    )
    month_recs = [r for r in history if r.attendance_date.month == target_month and r.attendance_date.year == target_year]
    total_hours = sum(float(r.working_hours or 0) for r in month_recs)

    return {
        "today": {
            "date": str(today),
            "status": today_rec.status if today_rec else "Not Marked",
            "check_in_time": today_rec.check_in_time.isoformat() if today_rec and today_rec.check_in_time else None,
            "check_out_time": today_rec.check_out_time.isoformat() if today_rec and today_rec.check_out_time else None,
            "working_hours": float(today_rec.working_hours) if today_rec and today_rec.working_hours is not None else None,
        },
        "monthly_summary": {
            "month": target_month,
            "year": target_year,
            "days_present": len(month_recs),
            "days_late": sum(1 for r in month_recs if r.is_late),
            "total_working_hours": round(total_hours, 2),
            "attendance_points": float(current_user.attendance_points or 0),
        },
        "history": [
            {
                "id": r.id,
                "date": str(r.attendance_date),
                "check_in_time": r.check_in_time.isoformat() if r.check_in_time else None,
                "check_out_time": r.check_out_time.isoformat() if r.check_out_time else None,
                "working_hours": float(r.working_hours) if r.working_hours is not None else None,
                "status": r.status,
                "is_late": r.is_late,
                "is_early_departure": r.is_early_departure,
            }
            for r in history
        ],
    }


@router.get("/my-leaves")
def my_leave_requests(current_user: User = Depends(require_employee_attendance_role()), db: Session = Depends(get_db)):
    rows = (
        db.query(LeaveRequest)
        .filter(LeaveRequest.user_id == current_user.id)
        .order_by(LeaveRequest.created_at.desc())
        .all()
    )
    return [
        {
            "id": r.id,
            "leave_type": r.leave_type,
            "custom_leave_type": getattr(r, "custom_leave_type", None),
            "start_date": str(r.start_date),
            "end_date": str(r.end_date),
            "reason": r.reason,
            "status": r.status,
            "credit_points_awarded": float(r.credit_points_awarded or 0),
            "review_note": r.review_note,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def _compute_leave_balances(db: Session, company_id: Optional[int], user_id: int, year: int) -> list[dict]:
    """Compute per-leave-type allowance, used days, pending days, and remaining balance."""
    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)
    policies = []
    if company_id:
        policies = (
            db.query(CompanyLeavePolicy)
            .filter(CompanyLeavePolicy.company_id == company_id, CompanyLeavePolicy.is_active == True)
            .order_by(CompanyLeavePolicy.leave_type_name.asc())
            .all()
        )
    if policies:
        policy_defs = [
            {
                "id": p.id,
                "leave_type_name": p.leave_type_name,
                "mapped_category": p.mapped_category,
                "annual_allowance": float(p.annual_allowance),
                "requires_approval": bool(p.requires_approval),
                "is_default_fallback": False,
            }
            for p in policies
        ]
    else:
        policy_defs = [
            {"id": None, "leave_type_name": "Casual", "mapped_category": "Casual", "annual_allowance": 12.0, "requires_approval": True, "is_default_fallback": True},
            {"id": None, "leave_type_name": "Sick", "mapped_category": "Sick", "annual_allowance": 10.0, "requires_approval": True, "is_default_fallback": True},
            {"id": None, "leave_type_name": "Emergency", "mapped_category": "Emergency", "annual_allowance": 5.0, "requires_approval": True, "is_default_fallback": True},
            {"id": None, "leave_type_name": "Permission", "mapped_category": "Permission", "annual_allowance": 6.0, "requires_approval": True, "is_default_fallback": True},
        ]

    leaves = (
        db.query(LeaveRequest)
        .filter(
            LeaveRequest.user_id == user_id,
            LeaveRequest.start_date <= year_end,
            LeaveRequest.end_date >= year_start,
            LeaveRequest.status.in_(["Approved", "Pending"]),
        )
        .all()
    )
    results = []
    for pdef in policy_defs:
        used_days = 0.0
        pending_days = 0.0
        pname_lower = pdef["leave_type_name"].strip().lower()
        cat = pdef["mapped_category"]
        for lr in leaves:
            c_name = (lr.custom_leave_type or "").strip().lower()
            matches = (c_name == pname_lower) if c_name else (lr.leave_type == cat)
            if not matches:
                continue
            ov_start = max(lr.start_date, year_start)
            ov_end = min(lr.end_date, year_end)
            days = float(max(0, (ov_end - ov_start).days + 1))
            if lr.status == "Approved":
                used_days += days
            elif lr.status == "Pending":
                pending_days += days
        allowance = float(pdef["annual_allowance"])
        remaining = max(0.0, round(allowance - used_days, 2))
        results.append(
            {
                **pdef,
                "used_days": round(used_days, 2),
                "pending_days": round(pending_days, 2),
                "remaining_days": remaining,
            }
        )
    return results


@router.get("/my-leave-balance")
def my_leave_balance(
    current_user: User = Depends(require_employee_attendance_role()),
    db: Session = Depends(get_db),
):
    year = datetime.now(timezone.utc).year
    if current_user.company_id:
        comp = db.query(Company).filter(Company.id == current_user.company_id).first()
        if comp:
            year = now_in_company_tz(comp).year
    balances = _compute_leave_balances(db, current_user.company_id, current_user.id, year)
    return {"year": year, "balances": balances}


@router.post("/my-leaves", status_code=status.HTTP_201_CREATED)
def submit_leave_request(
    payload: LeaveRequestCreate,
    request: Request,
    current_user: User = Depends(require_employee_attendance_role()),
    db: Session = Depends(get_db),
):
    if payload.end_date < payload.start_date:
        raise HTTPException(status_code=400, detail="End date cannot be earlier than start date.")
    leave_type_val = payload.leave_type
    custom_name = payload.custom_leave_type.strip() if payload.custom_leave_type else None
    initial_status = "Pending"

    requested_days = float((payload.end_date - payload.start_date).days + 1)
    if current_user.company_id:
        policies = (
            db.query(CompanyLeavePolicy)
            .filter(CompanyLeavePolicy.company_id == current_user.company_id, CompanyLeavePolicy.is_active == True)
            .all()
        )
        matched_policy = None
        if custom_name:
            matched_policy = next((p for p in policies if p.leave_type_name.lower() == custom_name.lower()), None)
            if matched_policy:
                leave_type_val = matched_policy.mapped_category
                custom_name = matched_policy.leave_type_name
        else:
            matched_policy = next((p for p in policies if p.mapped_category == leave_type_val), None)
        if matched_policy:
            if not matched_policy.requires_approval:
                initial_status = "Approved"
            if float(matched_policy.annual_allowance) > 0:
                balances = _compute_leave_balances(db, current_user.company_id, current_user.id, payload.start_date.year)
                bal_row = next((b for b in balances if b["leave_type_name"].lower() == matched_policy.leave_type_name.lower()), None)
                if bal_row and requested_days > bal_row["remaining_days"]:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Insufficient '{matched_policy.leave_type_name}' balance: requested {requested_days:.0f} day(s), remaining {bal_row['remaining_days']:.1f} day(s).",
                    )

    lr = LeaveRequest(
        user_id=current_user.id,
        company_id=current_user.company_id,
        leave_type=leave_type_val,
        custom_leave_type=custom_name,
        start_date=payload.start_date,
        end_date=payload.end_date,
        reason=payload.reason.strip(),
        status=initial_status,
    )
    db.add(lr)
    label = custom_name or leave_type_val
    log_audit(
        db,
        action="LEAVE_REQUESTED",
        details=f"{label} ({initial_status}): {payload.start_date} to {payload.end_date}",
        actor_user_id=current_user.id,
        company_id=current_user.company_id,
        request=request,
    )
    if current_user.company_id:
        create_notification(
            db,
            title="New Leave Request",
            message=f"{current_user.full_name} submitted {label} leave ({payload.start_date} to {payload.end_date}) — {initial_status}.",
            notification_type="LEAVE",
            company_id=current_user.company_id,
        )
    db.commit()
    return {"id": lr.id, "status": lr.status, "message": f"Leave request submitted ({lr.status})."}


# ---------------- COMPANY ADMIN / HR OVERVIEW ----------------

@router.get("/my-context")
def get_my_dashboard_context(
    request: Request,
    target_user_id: Optional[int] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """
    Return the server-verified individual dashboard context bound to the authenticated session.
    Rejects any client-supplied target_user_id or company_id mismatch to prevent dashboard impersonation.
    """
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    if target_user_id is not None and int(target_user_id) != int(current_user.id):
        log_audit(
            db,
            action="DASHBOARD_IMPERSONATION_DENIED",
            details=f"User #{current_user.id} ({current_user.role}) attempted to open dashboard for user #{target_user_id}",
            actor_user_id=current_user.id,
            company_id=cid,
            target_user_id=int(target_user_id),
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you may only access your own authenticated dashboard.",
        )

    company = db.query(Company).filter(Company.id == cid).first()
    if not company:
        raise HTTPException(status_code=404, detail="Company not found.")

    raw_jti = getattr(current_user, "_token_jti", None) or ""
    session_ref = hashlib.sha256(raw_jti.encode("utf-8")).hexdigest()[:12] if raw_jti else "direct"
    is_ca = current_user.role == "Company_Admin"
    return {
        "user_id": current_user.id,
        "full_name": current_user.full_name,
        "email": current_user.email,
        "employee_code": current_user.employee_code,
        "role": current_user.role,
        "company_id": cid,
        "company_name": company.company_name,
        "session_id": session_ref,
        "dashboard_scope": "company_admin_individual" if is_ca else "admin_individual",
        "is_company_admin": is_ca,
        "permissions": {
            "manage_employees": True,
            "approve_guests": True,
            "manage_admins": is_ca,
            "edit_shifts_and_rules": is_ca,
            "company_settings": is_ca,
            "moderate_comments": is_ca,
            "system_diagnostics": is_ca,
            "operate_scanner": True,
            "view_private_other_admin_dashboard": False,
        },
    }


@router.get("/my-account")
def get_my_personal_account(
    request: Request,
    user_id: Optional[int] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_company_permission(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """
    Personal Account Dashboard endpoint — strictly scoped to the authenticated administrator.
    Rejects any client-supplied user_id or company_id mismatch with HTTP 403 + security audit log.
    """
    cid = verify_company_access(current_user, company_id, db, request=request)
    if user_id is not None:
        verify_user_account_access(current_user, user_id, db, request=request, resource_type="personal_admin_dashboard")

    from backend.database.models import UserSession
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    active_sessions = (
        db.query(func.count(UserSession.id))
        .filter(
            UserSession.user_id == current_user.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .scalar()
        or 0
    )
    company = db.query(Company).filter(Company.id == cid).first()
    raw_jti = getattr(current_user, "_token_jti", None) or ""
    session_ref = hashlib.sha256(raw_jti.encode("utf-8")).hexdigest()[:12] if raw_jti else "direct"
    return {
        "user_id": current_user.id,
        "employee_code": current_user.employee_code,
        "full_name": current_user.full_name,
        "email": current_user.email,
        "phone_number": current_user.phone_number,
        "department": current_user.department,
        "designation": getattr(current_user, "designation", None),
        "role": current_user.role,
        "company_id": cid,
        "company_name": company.company_name if company else None,
        "account_status": derive_account_status(current_user.approval_status, bool(current_user.is_active)),
        "face_enrolled": bool(current_user.face_enrolled),
        "mfa_enabled": bool(current_user.mfa_enabled),
        "last_login_at": current_user.last_login_at.isoformat() if current_user.last_login_at else None,
        "active_sessions_count": int(active_sessions),
        "current_session_ref": session_ref,
        "scope": "personal_account_only",
        **user_profile_image_meta(current_user, use_self_url=True),
    }


@router.get("/my-account/activity")
def get_my_personal_activity(
    request: Request,
    user_id: Optional[int] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_company_permission(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Return ONLY the authenticated administrator's own activity logs."""
    cid = verify_company_access(current_user, company_id, db, request=request)
    if user_id is not None:
        verify_user_account_access(current_user, user_id, db, request=request, resource_type="personal_admin_activity")
    rows = (
        db.query(AuditLog)
        .filter(AuditLog.actor_user_id == current_user.id, AuditLog.company_id == cid)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": a.id,
            "action": a.action,
            "details": a.details,
            "severity": a.severity,
            "ip_address": a.ip_address,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in rows
    ]


@router.get("/overview")
def company_overview(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    target_user_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    if target_user_id is not None and int(target_user_id) != int(current_user.id):
        log_audit(
            db,
            action="DASHBOARD_IMPERSONATION_DENIED",
            details=f"User #{current_user.id} attempted /overview for user #{target_user_id}",
            actor_user_id=current_user.id,
            company_id=cid,
            target_user_id=int(target_user_id),
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-administrator dashboard access denied.")
    company = db.query(Company).filter(Company.id == cid).first()
    if not company:
        raise HTTPException(status_code=404, detail="Company not found.")

    today = now_in_company_tz(company).date()
    emp_q = db.query(User).filter(User.company_id == cid, User.is_active == True)
    total_employees = emp_q.filter(User.approval_status == "Approved").count()
    pending_approvals = emp_q.filter(User.approval_status == "Pending").count()

    today_recs = (
        db.query(AttendanceRecord)
        .filter(AttendanceRecord.company_id == cid, AttendanceRecord.attendance_date == today)
        .all()
    )
    present_ids = {r.user_id for r in today_recs}
    present_count = len(today_recs)
    checked_in_now = sum(1 for r in today_recs if r.check_out_time is None)
    checked_out_count = sum(1 for r in today_recs if r.check_out_time is not None)
    late_count = sum(1 for r in today_recs if r.is_late)

    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).first()
    holiday_today = (
        db.query(CompanyHoliday)
        .filter(CompanyHoliday.company_id == cid, CompanyHoliday.holiday_date == today)
        .first()
    )
    off_tokens = {d.strip()[:3].lower() for d in (getattr(rule, "weekly_off_days", "Sun") or "Sun").split(",") if d.strip()}
    day_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    is_weekly_off_today = day_names[today.weekday()] in off_tokens
    on_leave_rows = (
        db.query(LeaveRequest.user_id)
        .filter(
            LeaveRequest.company_id == cid,
            LeaveRequest.status == "Approved",
            LeaveRequest.start_date <= today,
            LeaveRequest.end_date >= today,
        )
        .all()
    )
    on_leave_ids = {row[0] for row in on_leave_rows if row[0] not in present_ids}
    if holiday_today is not None or is_weekly_off_today:
        absent_count = 0
    else:
        approved_active = emp_q.filter(User.approval_status == "Approved").all()
        absent_count = sum(
            1
            for u in approved_active
            if u.id not in present_ids
            and u.id not in on_leave_ids
            and (getattr(u, "joining_date", None) is None or u.joining_date <= today)
        )

    # Participation breakdown (6-Role Architecture)
    all_company_users = db.query(User).filter(User.company_id == cid).all()
    role_counts = {
        "total_users": len(all_company_users),
        "total_regular_users": sum(1 for u in all_company_users if u.role == "User"),
        "total_guests": sum(1 for u in all_company_users if u.role == "Guest"),
        "total_premium_users": sum(1 for u in all_company_users if u.role == "Premium_User"),
        "total_developers": sum(1 for u in all_company_users if u.role == "Developer"),
        "total_admins": sum(1 for u in all_company_users if u.role in ("Admin", "Company_Admin")),
        "pending_approvals": sum(1 for u in all_company_users if u.approval_status == "Pending"),
        "approved_accounts": sum(1 for u in all_company_users if u.approval_status == "Approved"),
        "rejected_accounts": sum(1 for u in all_company_users if u.approval_status == "Rejected"),
        "total_accounts": len(all_company_users),
    }

    return {
        "company": {
            "id": company.id,
            "company_name": company.company_name,
            "company_code": company.company_code,
            "status": company.status,
            "scanner_enabled": company.scanner_enabled,
            "timezone": company.timezone,
        },
        "can_edit_shifts": can_edit_shift_timing(current_user),
        "today": str(today),
        "metrics": {
            "total_employees": total_employees,
            "present": present_count,
            "absent": absent_count,
            "on_leave": len(on_leave_ids),
            "currently_checked_in": checked_in_now,
            "checked_out": checked_out_count,
            "late_arrivals": late_count,
            "pending_approvals": pending_approvals,
            "is_holiday_today": holiday_today is not None,
            "holiday_name": holiday_today.holiday_name if holiday_today else None,
            "is_weekly_off_today": is_weekly_off_today,
        },
        "participation": role_counts,
    }


# ---------------- EMPLOYEE MANAGEMENT ----------------

@router.get("/employees")
def list_employees(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    users = db.query(User).filter(User.company_id == cid).order_by(User.created_at.desc()).all()
    shifts_map = {s.id: s.shift_name for s in db.query(Shift).filter(Shift.company_id == cid).all()}
    return [
        {
            "id": u.id,
            "employee_code": u.employee_code,
            "full_name": u.full_name,
            "email": u.email,
            "phone_number": u.phone_number,
            "department": u.department,
            "designation": getattr(u, "designation", None),
            "employment_status": getattr(u, "employment_status", "Active") or "Active",
            "joining_date": str(u.joining_date) if getattr(u, "joining_date", None) else None,
            "resignation_date": str(u.resignation_date) if getattr(u, "resignation_date", None) else None,
            "exit_date": str(u.exit_date) if getattr(u, "exit_date", None) else None,
            "exit_reason": getattr(u, "exit_reason", None),
            "role": u.role,
            "shift_id": u.shift_id,
            "shift_name": shifts_map.get(u.shift_id),
            "approval_status": u.approval_status,
            "account_status": getattr(u, "account_status", None) or derive_account_status(u.approval_status, bool(u.is_active)),
            "is_active": u.is_active,
            "face_enrolled": u.face_enrolled,
            "attendance_points": float(u.attendance_points or 0),
            "require_secondary_verification": bool(getattr(u, "require_secondary_verification", False)),
            "has_secondary_pin": bool(getattr(u, "secondary_pin_hash", None)),
            **user_profile_image_meta(u, use_self_url=False),
        }
        for u in users
    ]


@router.post("/employees", status_code=status.HTTP_201_CREATED)
def create_employee(
    payload: EmployeeCreateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="Email already registered.")
    if payload.shift_id is not None:
        if not db.query(Shift).filter(Shift.id == payload.shift_id, Shift.company_id == cid).first():
            raise HTTPException(status_code=400, detail="Invalid shift for this company.")
    ok, _, issues = validate_password_strength(payload.password)
    if not ok:
        raise HTTPException(status_code=400, detail="Weak password: " + " ".join(issues))

    emp_code = f"C{cid}-{secrets.token_hex(3).upper()}"
    user = User(
        employee_code=emp_code,
        full_name=payload.full_name.strip(),
        email=email,
        phone_number=payload.phone_number.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        account_type="Company" if payload.role == "Company_Admin" else "Individual",
        company_id=cid,
        shift_id=payload.shift_id,
        department=payload.department.strip() if payload.department else None,
        designation=payload.designation.strip() if payload.designation else None,
        employment_status="Active" if payload.approval_status == "Approved" else "Onboarding",
        joining_date=payload.joining_date,
        approval_status=payload.approval_status,
        account_status="Active" if payload.approval_status == "Approved" else "Pending",
        is_active=True,
        terms_accepted=True,
        require_secondary_verification=bool(payload.require_secondary_verification),
        secondary_pin_hash=hash_secondary_pin(payload.secondary_pin) if payload.secondary_pin else None,
        secondary_pin_updated_at=datetime.now(timezone.utc).replace(tzinfo=None) if payload.secondary_pin else None,
    )
    db.add(user)
    db.flush()
    db.add(CompanyMembership(user_id=user.id, company_id=cid, membership_role=payload.role, is_primary=True))
    log_audit(
        db,
        action="EMPLOYEE_CREATED",
        details=f"Added {user.email} as {user.role} ({user.designation or 'No designation'})",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=user.id,
        request=request,
    )
    db.commit()
    return {"id": user.id, "employee_code": user.employee_code, "message": "Employee added successfully."}


@router.put("/employees/{user_id}")
def update_employee(
    user_id: int,
    payload: EmployeeUpdateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    target = db.query(User).filter(User.id == user_id, User.company_id == cid).first()
    if not target:
        raise HTTPException(status_code=404, detail="Employee not found in this company.")
    if current_user.role == "Admin" and target.role in ("Admin", "Company_Admin") and target.id != current_user.id:
        log_audit(
            db,
            action="UNAUTHORIZED_PROFILE_MODIFICATION",
            details=f"Admin #{current_user.id} attempted to modify {target.role} #{target.id}",
            actor_user_id=current_user.id,
            company_id=cid,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Admin cannot modify Admin or Company Admin accounts.")
    if (
        current_user.role == "Company_Admin"
        and target.role == "Company_Admin"
        and target.id != current_user.id
        and (payload.full_name is not None or payload.phone_number is not None)
    ):
        log_audit(
            db,
            action="UNAUTHORIZED_PROFILE_MODIFICATION",
            details=f"Company_Admin #{current_user.id} attempted to alter personal profile of Company_Admin #{target.id}",
            actor_user_id=current_user.id,
            company_id=cid,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Cannot modify another Company Administrator's personal profile.")

    if payload.full_name is not None:
        target.full_name = payload.full_name.strip()
    if payload.phone_number is not None:
        target.phone_number = payload.phone_number.strip()
    if payload.department is not None:
        target.department = payload.department.strip()
    if payload.designation is not None:
        target.designation = payload.designation.strip()
    if payload.employment_status is not None:
        target.employment_status = payload.employment_status
    if payload.joining_date is not None:
        target.joining_date = payload.joining_date
    if payload.resignation_date is not None:
        target.resignation_date = payload.resignation_date
    if payload.role is not None and payload.role != target.role:
        if target.id == current_user.id:
            raise HTTPException(status_code=400, detail="You cannot modify your own role.")
        allowed_r = permitted_target_roles_for_actor(current_user, target.role)
        if payload.role not in allowed_r:
            raise HTTPException(
                status_code=403,
                detail=f"Role transition '{target.role} -> {payload.role}' is not permitted for {current_user.role}.",
            )
        if target.role == "Company_Admin" and payload.role != "Company_Admin":
            if count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot demote the last active Company Admin without another approved replacement.",
                )
        target.role = payload.role
        target.account_type = "Company" if payload.role == "Company_Admin" else "Individual"
    if payload.shift_id is not None:
        if not can_edit_shift_timing(current_user):
            raise HTTPException(status_code=403, detail="Admin cannot modify shift assignments or timings.")
        if not db.query(Shift).filter(Shift.id == payload.shift_id, Shift.company_id == cid).first():
            raise HTTPException(status_code=400, detail="Invalid shift for this company.")
        target.shift_id = payload.shift_id
    if payload.approval_status is not None:
        if target.role == "Company_Admin" and payload.approval_status in ("Rejected", "Suspended"):
            if count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
                raise HTTPException(status_code=400, detail="Cannot suspend the last active Company Admin.")
        target.approval_status = payload.approval_status
    if payload.is_active is not None:
        if target.role == "Company_Admin" and not payload.is_active:
            if count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
                raise HTTPException(status_code=400, detail="Cannot deactivate the last active Company Admin.")
        target.is_active = payload.is_active
    if payload.account_status is not None:
        if target.id == current_user.id and payload.account_status in ("Suspended", "Inactive", "Rejected"):
            raise HTTPException(status_code=400, detail="Cannot suspend or deactivate your own logged-in account.")
        if target.role == "Company_Admin" and payload.account_status != "Active":
            if count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
                raise HTTPException(status_code=400, detail="Cannot suspend or deactivate the last active Company Admin.")
        target.account_status = payload.account_status
        if payload.account_status == "Active":
            target.approval_status = "Approved"
            target.is_active = True
        elif payload.account_status == "Inactive":
            target.approval_status = "Approved"
            target.is_active = False
        elif payload.account_status == "Suspended":
            target.approval_status = "Suspended"
            target.is_active = False
        elif payload.account_status == "Rejected":
            target.approval_status = "Rejected"
            target.is_active = False
        elif payload.account_status == "Pending":
            target.approval_status = "Pending"
            target.is_active = False
    else:
        target.account_status = derive_account_status(target.approval_status, bool(target.is_active))

    if payload.require_secondary_verification is not None:
        target.require_secondary_verification = bool(payload.require_secondary_verification)
    if payload.secondary_pin is not None and payload.secondary_pin.strip():
        target.secondary_pin_hash = hash_secondary_pin(payload.secondary_pin)
        target.secondary_pin_attempts = 0
        target.secondary_pin_lockout_until = None
        target.secondary_pin_updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

    if not target.is_active or target.approval_status in ("Rejected", "Suspended"):
        revoke_all_user_sessions(db, target.id)

    log_audit(
        db,
        action="EMPLOYEE_UPDATED",
        details=f"Updated {target.email} (role={target.role}, status={target.approval_status}, active={target.is_active}, emp_status={target.employment_status})",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=target.id,
        request=request,
    )
    db.commit()
    face_engine.invalidate_company_cache(cid)
    return {"message": "Employee updated successfully."}


@router.get("/users/directory")
def company_users_directory(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=120),
    role: Optional[str] = Query(default="All"),
    approval_status: Optional[str] = Query(default="All"),
    active_status: Optional[str] = Query(default="All"),
    sort_by: str = Query(default="created_at"),
    sort_dir: str = Query(default="desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=15, ge=1, le=100),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Company-isolated searchable, filterable, paginated user directory."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return query_users_directory(
        db,
        scoped_company_id=cid,
        search=search,
        role_filter=role,
        approval_filter=approval_status,
        active_filter=active_status,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get("/users/{user_id}")
def company_user_detail(
    user_id: int,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return get_user_detail_payload(db, actor=current_user, target_user_id=user_id, scoped_company_id=cid, request=request)


@router.post("/users/{user_id}/approve")
def company_approve_user(
    user_id: int,
    request: Request,
    payload: Optional[UserApprovalDecisionRequest] = None,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return process_user_approval_decision(
        db,
        actor=current_user,
        target_user_id=user_id,
        decision="Approved",
        reason=payload.reason if payload else None,
        verification_confirmed=payload.verification_confirmed if payload else True,
        scoped_company_id=cid,
        request=request,
    )


@router.post("/users/{user_id}/reject")
def company_reject_user(
    user_id: int,
    request: Request,
    payload: Optional[UserApprovalDecisionRequest] = None,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return process_user_approval_decision(
        db,
        actor=current_user,
        target_user_id=user_id,
        decision="Rejected",
        reason=payload.reason if payload else None,
        scoped_company_id=cid,
        request=request,
    )


@router.post("/users/{user_id}/convert-role")
def company_convert_user_role(
    user_id: int,
    payload: RoleConversionRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return convert_user_role(
        db,
        actor=current_user,
        target_user_id=user_id,
        new_role=payload.new_role,
        reason=payload.reason,
        scoped_company_id=cid,
        request=request,
    )


@router.post("/users/{user_id}/suspend")
def company_suspend_user(
    user_id: int,
    payload: AccountLifecycleActionRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return suspend_user_account(
        db,
        actor=current_user,
        target_user_id=user_id,
        reason=payload.reason,
        scoped_company_id=cid,
        request=request,
    )


@router.post("/users/{user_id}/deactivate")
def company_deactivate_user(
    user_id: int,
    payload: AccountLifecycleActionRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Deactivate resigned/retired/completed intern account while preserving historical attendance."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return deactivate_user_account(
        db,
        actor=current_user,
        target_user_id=user_id,
        reason=payload.reason,
        deactivation_category=payload.deactivation_category,
        scoped_company_id=cid,
        request=request,
    )


@router.post("/users/{user_id}/reactivate")
def company_reactivate_user(
    user_id: int,
    payload: AccountLifecycleActionRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return reactivate_user_account(
        db,
        actor=current_user,
        target_user_id=user_id,
        reason=payload.reason,
        scoped_company_id=cid,
        request=request,
    )


@router.post("/ownership/transfer")
def transfer_company_ownership(
    payload: OwnershipTransferRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    """Transfer primary Company Admin ownership to another approved employee in the same company."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Confirm your password via X-Confirm-Password before transferring Company Admin ownership.",
        )
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    if payload.target_user_id == current_user.id:
        raise HTTPException(status_code=400, detail="Select another company member to receive Company Admin ownership.")

    target = db.query(User).filter(User.id == payload.target_user_id).with_for_update().first()
    if not target or target.company_id != cid:
        raise HTTPException(status_code=403, detail="Ownership transfer target must belong to your own company.")
    if target.approval_status != "Approved" or not target.is_active:
        raise HTTPException(status_code=400, detail="Target account must be Approved and Active before ownership transfer.")

    prev_target_role = target.role
    clean_reason = payload.reason.strip()[:255]
    if target.role != "Company_Admin":
        target.role = "Company_Admin"
        target.account_type = "Company"
        target.account_status = "Active"
        mem = db.query(CompanyMembership).filter(CompanyMembership.user_id == target.id, CompanyMembership.company_id == cid).first()
        if mem:
            mem.membership_role = "Company_Admin"
            mem.is_active = True
        else:
            db.add(CompanyMembership(user_id=target.id, company_id=cid, membership_role="Company_Admin", is_primary=True, is_active=True))
        db.add(
            RoleConversionLog(
                target_user_id=target.id,
                company_id=cid,
                actor_user_id=current_user.id,
                actor_role=current_user.role,
                previous_role=prev_target_role,
                new_role="Company_Admin",
                reason=f"Company Admin Ownership Transfer: {clean_reason}"[:255],
                operation_status="SUCCESS",
            )
        )
        revoke_all_user_sessions(db, target.id)

    stepped_to = current_user.role
    if payload.step_down_to_role:
        db.flush()
        other_cnt = count_active_company_admins(db, cid, exclude_user_id=current_user.id)
        if other_cnt < 1:
            raise HTTPException(status_code=400, detail="Ownership transfer requires at least one remaining active Company Admin.")
        stepped_to = payload.step_down_to_role
        current_user.role = stepped_to
        current_user.account_type = "Individual"
        cur_mem = db.query(CompanyMembership).filter(CompanyMembership.user_id == current_user.id, CompanyMembership.company_id == cid).first()
        if cur_mem:
            cur_mem.membership_role = stepped_to
        db.add(
            RoleConversionLog(
                target_user_id=current_user.id,
                company_id=cid,
                actor_user_id=current_user.id,
                actor_role="Company_Admin",
                previous_role="Company_Admin",
                new_role=stepped_to,
                reason=f"Stepped down via ownership transfer: {clean_reason}"[:255],
                operation_status="SUCCESS",
            )
        )
        revoke_all_user_sessions(db, current_user.id)

    log_audit(
        db,
        action="COMPANY_OWNERSHIP_TRANSFERRED",
        details=f"Ownership granted to {target.email} (prev={prev_target_role}); actor new_role={stepped_to} | Reason: {clean_reason}",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=target.id,
        severity="SECURITY",
        request=request,
    )
    create_notification(
        db,
        title="Company Admin Ownership Transferred",
        message=f"You have been granted Company Admin ownership. Reason: {clean_reason}",
        notification_type="SECURITY",
        user_id=target.id,
        company_id=cid,
    )
    db.commit()
    return {
        "company_id": cid,
        "new_company_admin_id": target.id,
        "actor_new_role": stepped_to,
        "message": f"Company Admin ownership transferred to {target.full_name}.",
    }


@router.get("/company-transfers/eligible-companies")
def list_eligible_transfer_companies(
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    cid = get_active_company_id(current_user)
    rows = db.query(Company).filter(Company.status == "Approved", Company.id != cid).order_by(Company.company_name.asc()).all()
    return [{"id": c.id, "company_name": c.company_name, "company_code": c.company_code} for c in rows]


@router.get("/company-transfers")
def list_company_transfers(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    """List outgoing (from this company) and incoming (to this company) inter-company employee transfers."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    from sqlalchemy import or_

    rows = (
        db.query(CompanyTransferRequest)
        .filter(or_(CompanyTransferRequest.from_company_id == cid, CompanyTransferRequest.to_company_id == cid))
        .order_by(CompanyTransferRequest.created_at.desc())
        .limit(100)
        .all()
    )
    uids = {r.user_id for r in rows}
    cids = {r.from_company_id for r in rows} | {r.to_company_id for r in rows}
    umap = {u.id: u for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    cmap = {c.id: c.company_name for c in db.query(Company).filter(Company.id.in_(cids)).all()} if cids else {}

    def _ser(r: CompanyTransferRequest) -> dict:
        u = umap.get(r.user_id)
        return {
            "id": r.id,
            "user_id": r.user_id,
            "employee_name": u.full_name if u else f"User #{r.user_id}",
            "employee_email": u.email if u else "",
            "from_company_id": r.from_company_id,
            "from_company_name": cmap.get(r.from_company_id, f"#{r.from_company_id}"),
            "to_company_id": r.to_company_id,
            "to_company_name": cmap.get(r.to_company_id, f"#{r.to_company_id}"),
            "status": r.status,
            "reason": r.reason,
            "preserve_attendance": bool(r.preserve_attendance),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "decided_at": r.decided_at.isoformat() if r.decided_at else None,
        }

    return {
        "outgoing": [_ser(r) for r in rows if r.from_company_id == cid],
        "incoming": [_ser(r) for r in rows if r.to_company_id == cid],
    }


@router.post("/company-transfers", status_code=status.HTTP_201_CREATED)
def initiate_company_transfer(
    payload: CompanyTransferInitiateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    """Step 1: Source Company Admin authorizes employee transfer out to a target approved company."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(status_code=403, detail="Confirm your password via X-Confirm-Password before initiating a company transfer.")
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    if payload.to_company_id == cid:
        raise HTTPException(status_code=400, detail="Destination company must differ from current company.")
    dest_comp = db.query(Company).filter(Company.id == payload.to_company_id, Company.status == "Approved").first()
    if not dest_comp:
        raise HTTPException(status_code=404, detail="Destination company not found or not approved.")

    target = db.query(User).filter(User.id == payload.user_id).with_for_update().first()
    if not target or target.company_id != cid:
        raise HTTPException(status_code=403, detail="Employee does not belong to your company.")
    if target.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot transfer your own active administrator account.")
    if target.role == "Company_Admin" and count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
        raise HTTPException(status_code=400, detail="Cannot transfer the last active Company Admin out of the company.")

    existing_pend = (
        db.query(CompanyTransferRequest)
        .filter(CompanyTransferRequest.user_id == target.id, CompanyTransferRequest.status == "Pending_Destination")
        .first()
    )
    if existing_pend:
        raise HTTPException(status_code=409, detail="An inter-company transfer is already pending for this employee.")

    tr = CompanyTransferRequest(
        user_id=target.id,
        from_company_id=cid,
        to_company_id=dest_comp.id,
        initiated_by=current_user.id,
        status="Pending_Destination",
        reason=payload.reason.strip()[:255],
        preserve_attendance=True,
    )
    db.add(tr)
    db.flush()
    log_audit(
        db,
        action="COMPANY_TRANSFER_INITIATED",
        details=f"Initiated transfer of {target.email} from company #{cid} to #{dest_comp.id} ({dest_comp.company_name})",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=target.id,
        severity="SECURITY",
        request=request,
    )
    create_notification(
        db,
        title="Incoming Employee Transfer Request",
        message=f"Transfer request #{tr.id} initiated for {target.full_name} into {dest_comp.company_name}.",
        notification_type="APPROVAL",
        company_id=dest_comp.id,
    )
    db.commit()
    return {"id": tr.id, "status": tr.status, "message": f"Transfer request #{tr.id} awaiting {dest_comp.company_name} Company Admin authorization."}


@router.post("/company-transfers/{transfer_id}/decision")
def decide_company_transfer(
    transfer_id: int,
    payload: CompanyTransferDecisionRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    """Step 2: Destination Company Admin approves or rejects incoming transfer; preserves historical source attendance."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(status_code=403, detail="Confirm your password via X-Confirm-Password before authorizing transfer.")
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    tr = db.query(CompanyTransferRequest).filter(CompanyTransferRequest.id == transfer_id).with_for_update().first()
    if not tr:
        raise HTTPException(status_code=404, detail="Transfer request not found.")
    if tr.to_company_id != cid:
        log_audit(
            db,
            action="UNAUTHORIZED_TRANSFER_DECISION",
            details=f"Denied transfer #{transfer_id} authorization from non-destination company #{cid}",
            actor_user_id=current_user.id,
            company_id=cid,
            target_user_id=tr.user_id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Only the destination Company Admin can approve or reject this transfer.")
    if tr.status != "Pending_Destination":
        raise HTTPException(status_code=409, detail=f"Transfer request is already {tr.status}.")

    now_u = datetime.now(timezone.utc).replace(tzinfo=None)
    target = db.query(User).filter(User.id == tr.user_id).with_for_update().first()
    if not target:
        raise HTTPException(status_code=404, detail="Transfer employee account not found.")

    tr.approved_by = current_user.id
    tr.decided_at = now_u
    if payload.decision == "Rejected":
        tr.status = "Rejected"
        log_audit(
            db,
            action="COMPANY_TRANSFER_REJECTED",
            details=f"Rejected incoming transfer #{tr.id} for {target.email} | Note: {payload.reason or 'N/A'}",
            actor_user_id=current_user.id,
            company_id=cid,
            target_user_id=target.id,
            severity="INFO",
            request=request,
        )
        db.commit()
        return {"id": tr.id, "status": tr.status, "message": "Incoming transfer request rejected."}

    # Approved: revoke all prior sessions & old company access, preserve AttendanceRecord rows in old company!
    from_cid = tr.from_company_id
    revoked = revoke_all_user_sessions(db, target.id)
    db.query(CompanyMembership).filter(
        CompanyMembership.user_id == target.id,
        CompanyMembership.company_id == from_cid,
    ).update({"is_active": False, "is_primary": False}, synchronize_session=False)

    # Reset privileged source-company roles on entry into new company (employee-level User unless standard User/Developer)
    prev_role = target.role
    if prev_role in ("Admin", "Company_Admin"):
        target.role = "User"
        target.account_type = "Individual"
    target.company_id = cid
    target.shift_id = None

    new_mem = db.query(CompanyMembership).filter(CompanyMembership.user_id == target.id, CompanyMembership.company_id == cid).first()
    if new_mem:
        new_mem.membership_role = target.role
        new_mem.is_primary = True
        new_mem.is_active = True
    else:
        db.add(CompanyMembership(user_id=target.id, company_id=cid, membership_role=target.role, is_primary=True, is_active=True))

    # Associate active face templates with the new company so recognition works ONLY in destination company
    db.query(FaceEmbedding).filter(FaceEmbedding.user_id == target.id, FaceEmbedding.status == "Active").update(
        {"company_id": cid}, synchronize_session=False
    )
    tr.status = "Approved"

    log_audit(
        db,
        action="COMPANY_TRANSFER_APPROVED",
        details=(
            f"Approved transfer #{tr.id} for {target.email}: company #{from_cid} -> #{cid}; "
            f"old access revoked (sessions={revoked}); historical attendance preserved in company #{from_cid}"
        ),
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=target.id,
        severity="SECURITY",
        request=request,
    )
    create_notification(
        db,
        title="Company Transfer Completed",
        message=f"You have been transferred to your new company workspace (historical attendance retained with prior company).",
        notification_type="INFO",
        user_id=target.id,
        company_id=cid,
    )
    db.commit()
    face_engine.invalidate_company_cache(from_cid)
    face_engine.invalidate_company_cache(cid)
    return {
        "id": tr.id,
        "status": tr.status,
        "user_id": target.id,
        "from_company_id": from_cid,
        "to_company_id": cid,
        "sessions_revoked": revoked,
        "attendance_preserved_in_source": True,
        "message": f"{target.full_name} transferred to company #{cid}; prior company access revoked.",
    }


@router.get("/approval-history")
def company_approval_and_conversion_history(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    audit_rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.company_id == cid,
            AuditLog.action.in_([
                "USER_REGISTERED",
                "USER_REGISTRATION_APPROVED",
                "USER_REGISTRATION_REJECTED",
                "ROLE_CONVERTED",
                "UNAUTHORIZED_APPROVAL_ATTEMPT",
                "UNAUTHORIZED_ROLE_CONVERSION_ATTEMPT",
            ]),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(100)
        .all()
    )
    conv_rows = (
        db.query(RoleConversionLog)
        .filter(RoleConversionLog.company_id == cid)
        .order_by(RoleConversionLog.created_at.desc())
        .limit(100)
        .all()
    )
    uids = {r.actor_user_id for r in audit_rows if r.actor_user_id} | {r.target_user_id for r in audit_rows if r.target_user_id}
    uids |= {r.actor_user_id for r in conv_rows if r.actor_user_id} | {r.target_user_id for r in conv_rows if r.target_user_id}
    umap = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(uids)).all()} if uids else {}
    return {
        "approval_events": [
            {
                "id": a.id,
                "action": a.action,
                "actor": umap.get(a.actor_user_id, "System"),
                "target": umap.get(a.target_user_id, f"#{a.target_user_id}"),
                "details": a.details,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in audit_rows
        ],
        "role_conversions": [
            {
                "id": c.id,
                "target_user_id": c.target_user_id,
                "company_id": c.company_id,
                "actor_user_id": c.actor_user_id,
                "actor_role": getattr(c, "actor_role", None),
                "actor": umap.get(c.actor_user_id, "Administrator"),
                "target": umap.get(c.target_user_id, f"#{c.target_user_id}"),
                "previous_role": c.previous_role,
                "new_role": c.new_role,
                "reason": c.reason,
                "operation_status": getattr(c, "operation_status", "SUCCESS") or "SUCCESS",
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in conv_rows
        ],
    }


@router.post("/employees/{user_id}/transfer")
def transfer_employee(
    user_id: int,
    payload: EmployeeTransferRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    """Transfer an employee across departments/designations/shifts with audit trail."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    target = db.query(User).filter(User.id == user_id, User.company_id == cid).first()
    if not target:
        raise HTTPException(status_code=404, detail="Employee not found in this company.")
    if target.role == "Company_Admin":
        if count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
            raise HTTPException(status_code=400, detail="Cannot transfer or remove the last active Company Admin.")
    if payload.new_shift_id is not None:
        if not db.query(Shift).filter(Shift.id == payload.new_shift_id, Shift.company_id == cid).first():
            raise HTTPException(status_code=400, detail="Invalid shift for this company.")
        target.shift_id = payload.new_shift_id
    old_dept = target.department or "Unassigned"
    old_desig = target.designation or "Unassigned"
    target.department = payload.new_department.strip()
    if payload.new_designation is not None:
        target.designation = payload.new_designation.strip()
    db.add(
        DepartmentTransferLog(
            company_id=cid,
            user_id=target.id,
            actor_user_id=current_user.id,
            previous_department=old_dept,
            new_department=target.department,
            previous_designation=old_desig,
            new_designation=target.designation,
            effective_date=payload.effective_date,
            reason=payload.reason.strip(),
        )
    )
    log_audit(
        db,
        action="EMPLOYEE_TRANSFERRED",
        details=f"{target.email}: Dept {old_dept}->{target.department}, Desig {old_desig}->{target.designation or '-'} | Reason: {payload.reason.strip()}",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=target.id,
        request=request,
    )
    create_notification(
        db,
        title="Department Transfer Updated",
        message=f"Your department has been updated from {old_dept} to {target.department}.",
        notification_type="INFO",
        user_id=target.id,
        company_id=cid,
    )
    db.commit()
    return {"message": f"{target.full_name} transferred to {target.department}."}


@router.post("/employees/{user_id}/exit")
def process_employee_exit(
    user_id: int,
    payload: EmployeeExitRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    """Process employee offboarding/exit: revoke sessions, deactivate access, optionally purge biometrics."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(status_code=403, detail="Confirm your password via X-Confirm-Password before processing employee exit.")
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    target = db.query(User).filter(User.id == user_id, User.company_id == cid).first()
    if not target:
        raise HTTPException(status_code=404, detail="Employee not found in this company.")
    if target.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot process exit for your own logged-in account.")
    if target.role == "Company_Admin":
        if count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
            raise HTTPException(status_code=400, detail="Cannot offboard the last active Company Admin.")

    comp = db.query(Company).filter(Company.id == cid).first()
    exit_dt = payload.exit_date or (now_in_company_tz(comp).date() if comp else datetime.now(timezone.utc).date())
    target.employment_status = "Exited"
    target.exit_date = exit_dt
    target.exit_reason = payload.exit_reason.strip()
    target.is_active = False
    target.approval_status = "Suspended"
    target.account_status = "Inactive"
    revoke_all_user_sessions(db, target.id)

    deleted_embeddings = 0
    if payload.delete_biometrics:
        deleted_embeddings = db.query(FaceEmbedding).filter(FaceEmbedding.user_id == target.id).delete()
        target.face_enrolled = False

    log_audit(
        db,
        action="EMPLOYEE_EXITED",
        details=f"{target.email} exited on {exit_dt} (biometrics_purged={deleted_embeddings}) | Reason: {target.exit_reason}",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=target.id,
        severity="WARNING",
        request=request,
    )
    db.commit()
    face_engine.invalidate_company_cache(cid)
    return {
        "message": f"Exit processed for {target.full_name}. Sessions revoked and {deleted_embeddings} biometric template(s) purged.",
        "exit_date": str(exit_dt),
        "biometrics_purged": deleted_embeddings,
    }


@router.delete("/employees/{user_id}")
def delete_employee_and_biometrics(
    user_id: int,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    """Permanently delete a company employee and all associated biometric templates (password-confirmed)."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(status_code=403, detail="Confirm your password via X-Confirm-Password before deleting an employee.")
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    target = db.query(User).filter(User.id == user_id, User.company_id == cid).first()
    if not target:
        raise HTTPException(status_code=404, detail="Employee not found in this company.")
    if target.id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own account from employee management.")
    if target.role == "Company_Admin":
        if count_active_company_admins(db, cid, exclude_user_id=target.id) < 1:
            raise HTTPException(status_code=400, detail="Cannot delete the last active Company Admin without an approved replacement.")

    emp_email = target.email
    emp_name = target.full_name
    revoke_all_user_sessions(db, target.id)
    db.query(FaceEmbedding).filter(FaceEmbedding.user_id == target.id).delete()
    db.delete(target)
    log_audit(
        db,
        action="EMPLOYEE_DELETED_PERMANENTLY",
        details=f"Deleted employee {emp_name} ({emp_email}) and purged biometric templates",
        actor_user_id=current_user.id,
        company_id=cid,
        severity="WARNING",
        request=request,
    )
    db.commit()
    face_engine.invalidate_company_cache(cid)
    return {"message": f"Employee {emp_name} and all biometric data permanently deleted."}


# ---------------- ATTENDANCE RECORDS & REPORTS ----------------

@router.get("/attendance")
def company_attendance(
    request: Request,
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    department: Optional[str] = Query(default=None),
    designation: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    user_id: Optional[int] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    q = (
        db.query(AttendanceRecord, User)
        .join(User, User.id == AttendanceRecord.user_id)
        .filter(AttendanceRecord.company_id == cid)
    )
    if start_date:
        q = q.filter(AttendanceRecord.attendance_date >= start_date)
    if end_date:
        q = q.filter(AttendanceRecord.attendance_date <= end_date)
    if department and department != "All":
        q = q.filter(User.department == department)
    if designation and designation != "All":
        q = q.filter(User.designation == designation)
    if status_filter and status_filter != "All":
        q = q.filter(AttendanceRecord.status == status_filter)
    if user_id:
        q = q.filter(AttendanceRecord.user_id == user_id)
    rows = q.order_by(AttendanceRecord.attendance_date.desc(), AttendanceRecord.check_in_time.desc()).limit(500).all()
    return [
        {
            "id": rec.id,
            "user_id": u.id,
            "employee_code": u.employee_code,
            "full_name": u.full_name,
            "department": u.department,
            "designation": getattr(u, "designation", None),
            "role": u.role,
            "attendance_date": str(rec.attendance_date),
            "check_in_time": rec.check_in_time.strftime("%Y-%m-%d %H:%M:%S") if rec.check_in_time else None,
            "check_out_time": rec.check_out_time.strftime("%Y-%m-%d %H:%M:%S") if rec.check_out_time else None,
            "working_hours": float(rec.working_hours) if rec.working_hours is not None else None,
            "status": rec.status,
            "is_late": rec.is_late,
            "is_early_departure": rec.is_early_departure,
            "confidence": rec.check_in_confidence,
        }
        for rec, u in rows
    ]


def _build_company_analytics(
    db: Session,
    cid: int,
    start_date: Optional[date],
    end_date: Optional[date],
    department: Optional[str] = None,
    designation: Optional[str] = None,
) -> dict:
    comp = db.query(Company).filter(Company.id == cid).first()
    today = now_in_company_tz(comp).date() if comp else datetime.now(timezone.utc).date()
    eff_end = end_date or today
    eff_start = start_date or (eff_end - timedelta(days=29))
    if eff_end < eff_start:
        eff_start, eff_end = eff_end, eff_start

    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).first()
    off_tokens = {d.strip()[:3].lower() for d in (getattr(rule, "weekly_off_days", "Sun") or "Sun").split(",") if d.strip()}
    holiday_dates = {
        h.holiday_date
        for h in db.query(CompanyHoliday)
        .filter(
            CompanyHoliday.company_id == cid,
            CompanyHoliday.holiday_date >= eff_start,
            CompanyHoliday.holiday_date <= eff_end,
        )
        .all()
    }
    day_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    working_dates: list[date] = []
    cur = eff_start
    while cur <= eff_end:
        if day_names[cur.weekday()] not in off_tokens and cur not in holiday_dates:
            working_dates.append(cur)
        cur += timedelta(days=1)
    working_days = max(1, len(working_dates))

    emp_q = db.query(User).filter(User.company_id == cid, User.is_active == True, User.approval_status == "Approved")
    if department and department != "All":
        emp_q = emp_q.filter(User.department == department)
    if designation and designation != "All":
        emp_q = emp_q.filter(User.designation == designation)
    employees = emp_q.order_by(User.full_name.asc()).all()
    emp_ids = [e.id for e in employees]

    if emp_ids:
        recs = (
            db.query(AttendanceRecord)
            .filter(
                AttendanceRecord.company_id == cid,
                AttendanceRecord.user_id.in_(emp_ids),
                AttendanceRecord.attendance_date >= eff_start,
                AttendanceRecord.attendance_date <= eff_end,
            )
            .all()
        )
        approved_leaves = (
            db.query(LeaveRequest)
            .filter(
                LeaveRequest.company_id == cid,
                LeaveRequest.user_id.in_(emp_ids),
                LeaveRequest.status == "Approved",
                LeaveRequest.start_date <= eff_end,
                LeaveRequest.end_date >= eff_start,
            )
            .all()
        )
    else:
        recs = []
        approved_leaves = []

    emp_by_id = {e.id: e for e in employees}
    leave_days_by_dept: dict[str, int] = {}
    leave_days_approved = 0
    for lr in approved_leaves:
        ov_s = max(lr.start_date, eff_start)
        ov_e = min(lr.end_date, eff_end)
        days_cnt = max(0, (ov_e - ov_s).days + 1)
        leave_days_approved += days_cnt
        dept_k = (emp_by_id.get(lr.user_id).department if emp_by_id.get(lr.user_id) else None) or "Unassigned"
        leave_days_by_dept[dept_k] = leave_days_by_dept.get(dept_k, 0) + days_cnt

    rec_by_user: dict[int, list[AttendanceRecord]] = {}
    daily_bucket: dict[date, dict] = {}
    weekly_bucket: dict[str, dict] = {}
    monthly_bucket: dict[str, dict] = {}
    for wd in working_dates:
        daily_bucket[wd] = {"date": str(wd), "present": 0, "late": 0, "early_departure": 0, "absent": 0}
        iso_y, iso_w, _ = wd.isocalendar()
        wk_key = f"{iso_y}-W{iso_w:02d}"
        weekly_bucket.setdefault(wk_key, {"week": wk_key, "present": 0, "late": 0, "working_days": 0})
        weekly_bucket[wk_key]["working_days"] += 1
        mo_key = wd.strftime("%Y-%m")
        monthly_bucket.setdefault(mo_key, {"month": mo_key, "present": 0, "late": 0, "working_days": 0})
        monthly_bucket[mo_key]["working_days"] += 1

    for r in recs:
        rec_by_user.setdefault(r.user_id, []).append(r)
        if r.attendance_date in daily_bucket:
            daily_bucket[r.attendance_date]["present"] += 1
            if r.is_late:
                daily_bucket[r.attendance_date]["late"] += 1
            if r.is_early_departure:
                daily_bucket[r.attendance_date]["early_departure"] += 1
        iso_y, iso_w, _ = r.attendance_date.isocalendar()
        wk_key = f"{iso_y}-W{iso_w:02d}"
        if wk_key in weekly_bucket:
            weekly_bucket[wk_key]["present"] += 1
            if r.is_late:
                weekly_bucket[wk_key]["late"] += 1
        mo_key = r.attendance_date.strftime("%Y-%m")
        if mo_key in monthly_bucket:
            monthly_bucket[mo_key]["present"] += 1
            if r.is_late:
                monthly_bucket[mo_key]["late"] += 1

    for wd, dbk in daily_bucket.items():
        on_leave_wd = sum(1 for lr in approved_leaves if lr.start_date <= wd <= lr.end_date)
        dbk["absent"] = max(0, len(employees) - dbk["present"] - on_leave_wd)

    per_employee = []
    dept_map: dict[str, dict] = {}
    for emp in employees:
        u_recs = rec_by_user.get(emp.id, [])
        present_days = len(u_recs)
        late_days = sum(1 for r in u_recs if r.is_late)
        early_days = sum(1 for r in u_recs if r.is_early_departure)
        half_days = sum(1 for r in u_recs if r.status == "Half_Day")
        total_hours = round(sum(float(r.working_hours or 0) for r in u_recs), 2)
        att_pct = min(100.0, round((present_days / working_days) * 100.0, 1))
        dept = emp.department or "Unassigned"
        per_employee.append(
            {
                "user_id": emp.id,
                "employee_code": emp.employee_code,
                "full_name": emp.full_name,
                "department": dept,
                "designation": getattr(emp, "designation", None),
                "present_days": present_days,
                "late_days": late_days,
                "early_departures": early_days,
                "half_days": half_days,
                "total_hours": total_hours,
                "attendance_percent": att_pct,
            }
        )
        dm = dept_map.setdefault(dept, {"department": dept, "employees": 0, "present_records": 0, "late_records": 0, "total_hours": 0.0})
        dm["employees"] += 1
        dm["present_records"] += present_days
        dm["late_records"] += late_days
        dm["total_hours"] = round(dm["total_hours"] + total_hours, 2)

    dept_breakdown = []
    for dm in dept_map.values():
        denom = max(1, dm["employees"] * working_days)
        on_l = leave_days_by_dept.get(dm["department"], 0)
        absent_rec = max(0, denom - dm["present_records"] - on_l)
        dept_breakdown.append(
            {
                **dm,
                "on_leave_days": on_l,
                "absent_records": absent_rec,
                "avg_hours": round(dm["total_hours"] / max(1, dm["present_records"]), 2),
                "attendance_percent": min(100.0, round((dm["present_records"] / denom) * 100.0, 1)),
            }
        )

    records_count = len(recs)
    late_count = sum(1 for r in recs if r.is_late)
    early_count = sum(1 for r in recs if r.is_early_departure)
    half_count = sum(1 for r in recs if r.status == "Half_Day")
    total_hours = round(sum(float(r.working_hours or 0) for r in recs), 2)
    denom_all = max(1, len(employees) * working_days)
    return {
        "start_date": str(eff_start),
        "end_date": str(eff_end),
        "working_days": working_days,
        "weekly_off_days": getattr(rule, "weekly_off_days", "Sun") or "Sun",
        "total_employees": len(employees),
        "records_count": records_count,
        "late_count": late_count,
        "early_departure_count": early_count,
        "half_day_count": half_count,
        "total_working_hours": total_hours,
        "leave_days_approved": leave_days_approved,
        "attendance_rate_percent": min(100.0, round((records_count / denom_all) * 100.0, 1)) if employees else 0.0,
        "late_rate_percent": round((late_count / records_count) * 100.0, 1) if records_count else 0.0,
        "early_departure_rate_percent": round((early_count / records_count) * 100.0, 1) if records_count else 0.0,
        "per_employee_summary": per_employee,
        "department_breakdown": dept_breakdown,
        "daily_trends": list(daily_bucket.values()),
        "weekly_trends": list(weekly_bucket.values()),
        "monthly_trends": list(monthly_bucket.values()),
    }


@router.get("/analytics")
def company_analytics(
    request: Request,
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    department: Optional[str] = Query(default=None),
    designation: Optional[str] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return _build_company_analytics(db, cid, start_date, end_date, department=department, designation=designation)


@router.get("/reports/export")
def export_report(
    request: Request,
    fmt: str = Query(pattern="^(pdf|xlsx)$"),
    report_type: Literal["daily", "attendance", "weekly", "monthly", "late_arrivals", "leaves", "employee_summary"] = Query(default="attendance"),
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    department: Optional[str] = Query(default=None),
    designation: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    user_id: Optional[int] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    comp = db.query(Company).filter(Company.id == cid).first()
    today = now_in_company_tz(comp).date() if comp else datetime.now(timezone.utc).date()

    eff_start = start_date
    eff_end = end_date
    if report_type == "daily":
        eff_start = eff_start or today
        eff_end = eff_end or eff_start
    elif report_type == "weekly" and not eff_start:
        eff_end = eff_end or today
        eff_start = eff_end - timedelta(days=6)
    elif report_type == "monthly" and not eff_start:
        eff_end = eff_end or today
        eff_start = eff_end.replace(day=1)

    comp_label = comp.company_name if comp else "Company"
    comp_code = comp.company_code if comp else "-"
    summary_rows: list[tuple[str, str]] = [
        ("Company", f"{comp_label} ({comp_code})"),
        ("Period", f"{eff_start or 'All'} to {eff_end or 'Today'}"),
    ]
    if department and department != "All":
        summary_rows.append(("Department", department))
    if designation and designation != "All":
        summary_rows.append(("Designation", designation))

    if report_type == "leaves":
        lq = db.query(LeaveRequest, User).join(User, User.id == LeaveRequest.user_id).filter(LeaveRequest.company_id == cid)
        if eff_start:
            lq = lq.filter(LeaveRequest.end_date >= eff_start)
        if eff_end:
            lq = lq.filter(LeaveRequest.start_date <= eff_end)
        if department and department != "All":
            lq = lq.filter(User.department == department)
        if user_id:
            lq = lq.filter(LeaveRequest.user_id == user_id)
        leave_rows = lq.order_by(LeaveRequest.created_at.desc()).limit(500).all()
        headers = ["Emp Code", "Name", "Department", "Leave Type", "Start Date", "End Date", "Days", "Status", "Review Note"]
        rows = [
            [
                u.employee_code,
                u.full_name,
                u.department or "-",
                lr.custom_leave_type or lr.leave_type,
                str(lr.start_date),
                str(lr.end_date),
                str((lr.end_date - lr.start_date).days + 1),
                lr.status,
                lr.review_note or "-",
            ]
            for lr, u in leave_rows
        ]
        summary_rows.append(("Total Leave Records", str(len(rows))))
        title = f"{comp_label} - Leave Report"
        fname = "leave_report"
    elif report_type == "employee_summary":
        analytics = _build_company_analytics(db, cid, eff_start, eff_end, department=department, designation=designation)
        headers = ["Emp Code", "Name", "Department", "Designation", "Present Days", "Late Days", "Early Dep", "Half Days", "Total Hours", "Attendance %"]
        rows = [
            [
                e["employee_code"],
                e["full_name"],
                e["department"],
                e["designation"] or "-",
                str(e["present_days"]),
                str(e["late_days"]),
                str(e["early_departures"]),
                str(e["half_days"]),
                f"{e['total_hours']:.2f}",
                f"{e['attendance_percent']:.1f}%",
            ]
            for e in analytics["per_employee_summary"]
        ]
        summary_rows.append(("Employees", str(analytics["total_employees"])))
        summary_rows.append(("Overall Attendance Rate", f"{analytics['attendance_rate_percent']}%"))
        title = f"{comp_label} - Employee Attendance Percentage Report"
        fname = "employee_summary_report"
    else:
        data = company_attendance(
            request=request,
            start_date=eff_start,
            end_date=eff_end,
            department=department,
            designation=designation,
            status_filter=status_filter,
            user_id=user_id,
            company_id=cid,
            current_user=current_user,
            db=db,
        )
        if report_type == "late_arrivals":
            data = [r for r in data if r["is_late"]]
            title = f"{comp_label} - Late Arrivals Report"
            fname = "late_arrivals_report"
        elif report_type == "daily":
            title = f"{comp_label} - Daily Attendance Report"
            fname = "daily_attendance_report"
        elif report_type == "weekly":
            title = f"{comp_label} - Weekly Attendance Report"
            fname = "weekly_attendance_report"
        elif report_type == "monthly":
            title = f"{comp_label} - Monthly Attendance Report"
            fname = "monthly_attendance_report"
        else:
            title = f"{comp_label} - Attendance Report"
            fname = "attendance_report"
        headers = ["Emp Code", "Name", "Department", "Date", "Check-In", "Check-Out", "Hours", "Status", "Late"]
        rows = [
            [
                r["employee_code"],
                r["full_name"],
                r["department"] or "-",
                r["attendance_date"],
                r["check_in_time"] or "-",
                r["check_out_time"] or "-",
                f"{r['working_hours']:.2f}" if r["working_hours"] is not None else "-",
                r["status"],
                "Yes" if r["is_late"] else "No",
            ]
            for r in data
        ]
        summary_rows.append(("Total Records", str(len(rows))))
        summary_rows.append(("Late Records", str(sum(1 for r in data if r["is_late"]))))

    subtitle = f"Period: {eff_start or 'All'} to {eff_end or 'Today'} | Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    if fmt == "xlsx":
        content = generate_excel_report(
            title,
            headers,
            rows,
            metadata={"Company": comp_label, "Company Code": comp_code, "Generated UTC": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")},
            summary_rows=summary_rows,
        )
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}.xlsx"'},
        )
    content = generate_pdf_report(title, subtitle, headers, rows, summary_rows=summary_rows, company_name=comp_label)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}.pdf"'},
    )


@router.put("/attendance/{attendance_id}")
def modify_attendance_record(
    attendance_id: int,
    payload: AttendanceModifyRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Authorized attendance correction with password confirmation, mandatory reason, and tamper-evident audit log."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Confirm your password via X-Confirm-Password before modifying attendance records.",
        )
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rec = db.query(AttendanceRecord).filter(AttendanceRecord.id == attendance_id, AttendanceRecord.company_id == cid).first()
    if not rec:
        raise HTTPException(status_code=404, detail="Attendance record not found in this company.")
    old_status = rec.status
    orig_in = rec.check_in_time.isoformat() if rec.check_in_time else "-"
    orig_out = rec.check_out_time.isoformat() if rec.check_out_time else "-"
    rec.status = payload.status
    rec.notes = payload.notes.strip()
    log_audit(
        db,
        action="ATTENDANCE_MODIFIED",
        details=(
            f"Record #{rec.id}: {old_status} -> {rec.status} "
            f"(orig_in={orig_in}, orig_out={orig_out}) | Reason: {rec.notes}"
        ),
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=rec.user_id,
        severity="WARNING",
        request=request,
    )
    create_notification(
        db,
        title="Attendance Record Adjusted",
        message=f"Your attendance on {rec.attendance_date} was updated from {old_status} to {rec.status}. Note: {rec.notes}",
        notification_type="ATTENDANCE",
        user_id=rec.user_id,
        company_id=cid,
    )
    db.commit()
    return {"message": "Attendance record updated.", "old_status": old_status, "new_status": rec.status}


@router.post("/attendance/reconcile-missed")
def reconcile_company_missed_checkouts(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Close prior-day open check-in records after missed check-out or scanner interruption."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    comp = db.query(Company).filter(Company.id == cid).first()
    if not comp:
        raise HTTPException(status_code=404, detail="Company not found.")
    return reconcile_missed_checkouts(db, comp, actor_user_id=current_user.id)


# ---------------- SHIFTS & ATTENDANCE RULES (HR Admin READ-ONLY!) ----------------

@router.get("/shifts")
def list_shifts(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    shifts = db.query(Shift).filter(Shift.company_id == cid).order_by(Shift.is_default.desc(), Shift.shift_name.asc()).all()
    return [
        {
            "id": s.id,
            "shift_name": s.shift_name,
            "shift_category": getattr(s, "shift_category", "Morning") or "Morning",
            "start_time": s.start_time.strftime("%H:%M"),
            "end_time": s.end_time.strftime("%H:%M"),
            "grace_period_minutes": s.grace_period_minutes,
            "early_departure_minutes": s.early_departure_minutes,
            "min_working_hours": float(s.min_working_hours),
            "half_day_hours": float(s.half_day_hours),
            "crosses_midnight": bool(s.crosses_midnight),
            "weekly_off_days": getattr(s, "weekly_off_days", "Sun") or "Sun",
            "is_default": bool(s.is_default),
            "is_active": bool(s.is_active),
        }
        for s in shifts
    ]


@router.post("/shifts", status_code=status.HTTP_201_CREATED)
def create_shift(
    payload: ShiftCreateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    if payload.is_default:
        db.query(Shift).filter(Shift.company_id == cid).update({"is_default": False})
    shift = Shift(
        company_id=cid,
        shift_name=payload.shift_name.strip(),
        shift_category=payload.shift_category,
        start_time=payload.start_time,
        end_time=payload.end_time,
        grace_period_minutes=payload.grace_period_minutes,
        early_departure_minutes=payload.early_departure_minutes,
        min_working_hours=Decimal(str(payload.min_working_hours)),
        half_day_hours=Decimal(str(payload.half_day_hours)),
        crosses_midnight=payload.crosses_midnight,
        weekly_off_days=payload.weekly_off_days.strip() or "Sun",
        is_default=payload.is_default,
        is_active=True,
    )
    db.add(shift)
    log_audit(db, action="SHIFT_CREATED", details=f"Shift '{shift.shift_name}' [{shift.shift_category}] ({shift.start_time}-{shift.end_time}, off={shift.weekly_off_days})", actor_user_id=current_user.id, company_id=cid, request=request)
    db.commit()
    return {"id": shift.id, "message": "Shift created successfully."}


@router.get("/rules")
def get_attendance_rules(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).first()
    if not rule:
        return None
    return {
        "rule_name": rule.rule_name,
        "shift_start_time": rule.shift_start_time.strftime("%H:%M"),
        "shift_end_time": rule.shift_end_time.strftime("%H:%M"),
        "grace_period_minutes": rule.grace_period_minutes,
        "early_departure_minutes": rule.early_departure_minutes,
        "min_working_hours": float(rule.min_working_hours),
        "crosses_midnight": bool(rule.crosses_midnight),
        "weekly_off_days": getattr(rule, "weekly_off_days", "Sun") or "Sun",
        "allow_multiple_stays": bool(rule.allow_multiple_stays),
        "leave_credit_points": float(rule.leave_credit_points),
        "rule_description": rule.rule_description,
        "can_edit": can_edit_shift_timing(current_user),
    }


@router.put("/rules")
def update_attendance_rules(
    payload: AttendanceRuleUpdateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).first()
    if not rule:
        rule = AttendanceRule(company_id=cid)
        db.add(rule)
    rule.rule_name = payload.rule_name.strip()
    rule.shift_start_time = payload.shift_start_time
    rule.shift_end_time = payload.shift_end_time
    rule.grace_period_minutes = payload.grace_period_minutes
    rule.early_departure_minutes = payload.early_departure_minutes
    rule.min_working_hours = Decimal(str(payload.min_working_hours))
    rule.crosses_midnight = payload.crosses_midnight
    rule.weekly_off_days = payload.weekly_off_days.strip() or "Sun"
    rule.allow_multiple_stays = payload.allow_multiple_stays
    rule.leave_credit_points = Decimal(str(payload.leave_credit_points))
    rule.rule_description = payload.rule_description
    rule.updated_by = current_user.id

    log_audit(db, action="ATTENDANCE_RULE_UPDATED", details=f"{rule.shift_start_time}-{rule.shift_end_time}, grace={rule.grace_period_minutes}m, off={rule.weekly_off_days}", actor_user_id=current_user.id, company_id=cid, request=request)
    db.commit()
    return {"message": "Attendance rules updated successfully."}


# ---------------- LEAVE REQUEST MANAGEMENT (MESSAGES) ----------------

@router.get("/leaves")
def list_company_leaves(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rows = (
        db.query(LeaveRequest, User)
        .join(User, User.id == LeaveRequest.user_id)
        .filter(LeaveRequest.company_id == cid)
        .order_by(LeaveRequest.created_at.desc())
        .all()
    )
    return [
        {
            "id": lr.id,
            "user_id": u.id,
            "full_name": u.full_name,
            "role": u.role,
            "employee_code": u.employee_code,
            "leave_type": lr.leave_type,
            "custom_leave_type": getattr(lr, "custom_leave_type", None),
            "start_date": str(lr.start_date),
            "end_date": str(lr.end_date),
            "reason": lr.reason,
            "status": lr.status,
            "credit_points_awarded": float(lr.credit_points_awarded or 0),
            "review_note": lr.review_note,
            "created_at": lr.created_at.isoformat() if lr.created_at else None,
        }
        for lr, u in rows
    ]


@router.put("/leaves/{leave_id}")
def review_leave_request(
    leave_id: int,
    payload: LeaveReviewRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    lr = db.query(LeaveRequest).filter(LeaveRequest.id == leave_id, LeaveRequest.company_id == cid).first()
    if not lr:
        raise HTTPException(status_code=404, detail="Leave request not found.")
    if lr.status != "Pending":
        raise HTTPException(status_code=400, detail="This leave request has already been reviewed.")

    lr.status = payload.status
    lr.review_note = (payload.review_note or "").strip()[:255] or None
    lr.reviewed_by = current_user.id
    lr.reviewed_at = datetime.now(timezone.utc).replace(tzinfo=None)

    points = Decimal("0.00")
    if payload.status == "Approved" and payload.award_credit_points:
        rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).first()
        points = rule.leave_credit_points if rule else Decimal("1.00")
        lr.credit_points_awarded = points
        emp = db.query(User).filter(User.id == lr.user_id).first()
        if emp:
            emp.attendance_points = (emp.attendance_points or Decimal("0.00")) + points

    create_notification(
        db,
        title=f"Leave Request {payload.status}",
        message=f"Your {lr.leave_type} leave ({lr.start_date} to {lr.end_date}) was {payload.status}." + (f" Attendance points added: +{points}" if points > 0 else ""),
        notification_type="LEAVE",
        user_id=lr.user_id,
        company_id=cid,
    )
    log_audit(
        db,
        action=f"LEAVE_{payload.status.upper()}",
        details=f"Leave #{lr.id} for user #{lr.user_id}, points={points}",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=lr.user_id,
        request=request,
    )
    db.commit()
    return {"message": f"Leave request {payload.status}.", "credit_points_awarded": float(points)}


# ---------------- AUDIT LOGS & COMPANY SETTINGS ----------------

@router.get("/audit-logs")
def company_audit_logs(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.company_id == cid)
        .order_by(AuditLog.created_at.desc())
        .limit(200)
        .all()
    )
    return [
        {
            "id": l.id,
            "action": l.action,
            "details": l.details,
            "severity": l.severity,
            "actor_user_id": l.actor_user_id,
            "ip_address": l.ip_address,
            "entry_hash": l.entry_hash,
            "created_at": l.created_at.isoformat() if l.created_at else None,
        }
        for l in logs
    ]


@router.get("/audit-logs/verify")
def verify_company_audit_logs(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    return verify_audit_integrity(db, company_id=cid)


@router.get("/security-alerts")
def company_security_alerts(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.company_id == cid, AuditLog.severity.in_(["WARNING", "ERROR", "SECURITY"]))
        .order_by(AuditLog.created_at.desc())
        .limit(100)
        .all()
    )
    return [
        {
            "id": l.id,
            "action": l.action,
            "severity": l.severity,
            "details": l.details,
            "actor_user_id": l.actor_user_id,
            "ip_address": l.ip_address,
            "created_at": l.created_at.isoformat() if l.created_at else None,
        }
        for l in logs
    ]


@router.get("/security-events")
def list_company_security_events(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    verification_result: Optional[str] = Query(default=None),
    risk_level: Optional[str] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Company-isolated anti-spoofing and malpractice monitoring events (no raw frames or biometrics)."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    q = db.query(SecurityEvent).filter(SecurityEvent.company_id == cid)
    if verification_result and verification_result != "All":
        q = q.filter(SecurityEvent.verification_result == verification_result)
    if risk_level and risk_level != "All":
        q = q.filter(SecurityEvent.risk_level == risk_level)
    rows = q.order_by(SecurityEvent.created_at.desc()).limit(200).all()
    return [
        {
            "event_id": r.id,
            "timestamp": r.created_at.isoformat() if r.created_at else None,
            "company_id": r.company_id,
            "scanner_id": r.scanner_id,
            "matched_user_id": r.matched_user_id,
            "detection_category": r.detection_category,
            "verification_result": r.verification_result,
            "risk_level": r.risk_level,
            "review_status": r.review_status,
            "technical_metadata": r.technical_metadata,
        }
        for r in rows
    ]


@router.put("/security-events/{event_id}")
def review_company_security_event(
    event_id: int,
    payload: SecurityEventReviewRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    ev = db.query(SecurityEvent).filter(SecurityEvent.id == event_id, SecurityEvent.company_id == cid).first()
    if not ev:
        raise HTTPException(status_code=404, detail="Security event not found in this company.")
    ev.review_status = payload.review_status
    log_audit(
        db,
        action="SECURITY_EVENT_REVIEWED",
        details=f"Event #{ev.id} marked {payload.review_status}",
        actor_user_id=current_user.id,
        company_id=cid,
        severity="INFO",
        request=request,
    )
    db.commit()
    return {"message": f"Security event #{ev.id} marked {payload.review_status}."}


@router.put("/settings")
def update_company_settings(
    payload: CompanySettingsUpdateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    company = db.query(Company).filter(Company.id == cid).first()
    if not company:
        raise HTTPException(status_code=404, detail="Company not found.")

    if payload.company_name is not None:
        company.company_name = payload.company_name.strip()
    if payload.contact_person_name is not None:
        company.contact_person_name = payload.contact_person_name.strip()
    if payload.phone_number is not None:
        company.phone_number = payload.phone_number.strip()
    if payload.address is not None:
        company.address = payload.address.strip()
    if payload.timezone is not None:
        company.timezone = payload.timezone.strip()
    if payload.scanner_enabled is not None:
        company.scanner_enabled = payload.scanner_enabled

    log_audit(db, action="COMPANY_SETTINGS_UPDATED", details=f"Updated settings for {company.company_name}", actor_user_id=current_user.id, company_id=cid, request=request)
    db.commit()
    return {"message": "Company settings updated successfully."}


# ---------------- CONFIGURABLE LEAVE POLICIES ----------------

@router.get("/leave-policies")
def list_leave_policies(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rows = db.query(CompanyLeavePolicy).filter(CompanyLeavePolicy.company_id == cid).order_by(CompanyLeavePolicy.leave_type_name.asc()).all()
    return [
        {
            "id": p.id,
            "leave_type_name": p.leave_type_name,
            "mapped_category": p.mapped_category,
            "annual_allowance": float(p.annual_allowance),
            "requires_approval": bool(p.requires_approval),
            "is_active": bool(p.is_active),
        }
        for p in rows
    ]


@router.post("/leave-policies", status_code=status.HTTP_201_CREATED)
def upsert_leave_policy(
    payload: LeavePolicyUpsertRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    name = payload.leave_type_name.strip()
    existing = (
        db.query(CompanyLeavePolicy)
        .filter(CompanyLeavePolicy.company_id == cid, CompanyLeavePolicy.leave_type_name == name)
        .first()
    )
    if existing:
        existing.mapped_category = payload.mapped_category
        existing.annual_allowance = Decimal(str(payload.annual_allowance))
        existing.requires_approval = payload.requires_approval
        existing.is_active = payload.is_active
        policy = existing
        action = "LEAVE_POLICY_UPDATED"
    else:
        policy = CompanyLeavePolicy(
            company_id=cid,
            leave_type_name=name,
            mapped_category=payload.mapped_category,
            annual_allowance=Decimal(str(payload.annual_allowance)),
            requires_approval=payload.requires_approval,
            is_active=payload.is_active,
        )
        db.add(policy)
        action = "LEAVE_POLICY_CREATED"
    db.flush()
    log_audit(
        db,
        action=action,
        details=f"Leave type '{name}' ({payload.mapped_category}), allowance={payload.annual_allowance} days, approval={payload.requires_approval}",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {"id": policy.id, "leave_type_name": policy.leave_type_name, "message": "Leave policy saved successfully."}


@router.delete("/leave-policies/{policy_id}")
def delete_leave_policy(
    policy_id: int,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    pol = db.query(CompanyLeavePolicy).filter(CompanyLeavePolicy.id == policy_id, CompanyLeavePolicy.company_id == cid).first()
    if not pol:
        raise HTTPException(status_code=404, detail="Leave policy not found in this company.")
    name = pol.leave_type_name
    db.delete(pol)
    log_audit(db, action="LEAVE_POLICY_DELETED", details=f"Deleted leave policy '{name}'", actor_user_id=current_user.id, company_id=cid, request=request)
    db.commit()
    return {"message": f"Leave policy '{name}' removed."}


# ---------------- MULTI-SCANNER MANAGEMENT ----------------

@router.get("/scanners")
def list_company_scanners(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = db.query(CompanyScanner).filter(CompanyScanner.company_id == cid).order_by(CompanyScanner.created_at.desc()).all()
    items = []
    for s in rows:
        online = bool(s.is_active and s.last_heartbeat_at and (now_utc - s.last_heartbeat_at).total_seconds() <= 180)
        items.append(
            {
                "id": s.id,
                "scanner_code": s.scanner_code,
                "scanner_name": s.scanner_name,
                "location": s.location,
                "is_active": bool(s.is_active),
                "connectivity": "Online" if online else ("Disabled" if not s.is_active else "Idle/Offline"),
                "last_heartbeat_at": s.last_heartbeat_at.isoformat() if s.last_heartbeat_at else None,
                "last_scan_at": s.last_scan_at.isoformat() if s.last_scan_at else None,
                "last_scan_status": s.last_scan_status,
                "last_error": s.last_error,
            }
        )
    return items


@router.post("/scanners", status_code=status.HTTP_201_CREATED)
def register_company_scanner(
    payload: ScannerRegisterRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    scanner_code = f"SCN-{cid}-{secrets.token_hex(3).upper()}"
    raw_secret = secrets.token_urlsafe(24)
    secret_hash = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
    sc = CompanyScanner(
        company_id=cid,
        scanner_code=scanner_code,
        scanner_name=payload.scanner_name.strip(),
        location=payload.location.strip() if payload.location else None,
        auth_secret_hash=secret_hash,
        is_active=True,
        created_by=current_user.id,
    )
    db.add(sc)
    log_audit(
        db,
        action="SCANNER_REGISTERED",
        details=f"Registered scanner {scanner_code} ({sc.scanner_name})",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {
        "id": sc.id,
        "scanner_code": sc.scanner_code,
        "scanner_name": sc.scanner_name,
        "scanner_secret": raw_secret,
        "message": "Scanner authorized. Save the scanner secret now; it is only displayed once.",
    }


@router.put("/scanners/{scanner_id}")
def update_company_scanner(
    scanner_id: int,
    payload: ScannerUpdateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    sc = db.query(CompanyScanner).filter(CompanyScanner.id == scanner_id, CompanyScanner.company_id == cid).first()
    if not sc:
        raise HTTPException(status_code=404, detail="Scanner not found in this company.")
    if payload.scanner_name is not None:
        sc.scanner_name = payload.scanner_name.strip()
    if payload.location is not None:
        sc.location = payload.location.strip()
    if payload.is_active is not None:
        sc.is_active = payload.is_active
    log_audit(
        db,
        action="SCANNER_UPDATED",
        details=f"Scanner {sc.scanner_code} updated (active={sc.is_active})",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {"message": f"Scanner {sc.scanner_code} updated."}


# ---------------- COMPANY ANNOUNCEMENTS ----------------

@router.post("/announcements", status_code=status.HTTP_201_CREATED)
def publish_company_announcement(
    payload: AnnouncementCreateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    comp = db.query(Company).filter(Company.id == cid).first()
    now_local = now_in_company_tz(comp) if comp else datetime.now(timezone.utc).replace(tzinfo=None)
    ann = CompanyAnnouncement(
        company_id=cid,
        title=payload.title.strip(),
        message=payload.message.strip(),
        target_department=payload.target_department.strip() if payload.target_department else None,
        target_role=payload.target_role.strip() if payload.target_role else None,
        published_at=now_local,
        expires_at=payload.expires_at,
        is_active=bool(payload.is_active),
        created_by=current_user.id,
    )
    db.add(ann)
    db.flush()

    notif = create_notification(
        db,
        title=f"[Announcement] {ann.title}",
        message=ann.message,
        notification_type="INFO",
        user_id=None,
        company_id=cid,
    )
    log_audit(
        db,
        action="ANNOUNCEMENT_PUBLISHED",
        details=f"Announcement #{ann.id}: {ann.title}",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {"id": ann.id, "notification_id": notif.id, "message": "Announcement broadcast to company employees."}


# ---------------- ADMINISTRATOR FACE-VERIFIED DASHBOARD ACCESS ----------------

@router.post("/face-verify/init")
def init_admin_dashboard_face_verification(
    request: Request,
    current_user: User = Depends(require_roles(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    """Initialize a randomized single-use active liveness challenge for Company Dashboard unlock."""
    limit_dashboard_verify_requests(request, current_user.id, is_init=True)
    cid = get_active_company_id(current_user)
    if not cid:
        raise HTTPException(status_code=400, detail="No company context associated with this administrator account.")
    company = db.query(Company).filter(Company.id == cid).first()
    if not company or company.status != "Approved":
        raise HTTPException(status_code=403, detail="Company is not approved or is suspended.")
    if not current_user.face_enrolled:
        raise HTTPException(status_code=403, detail="Administrator biometric face enrollment is required before verification.")

    ch = challenge_store.create(company.id, current_user.id, purpose="dashboard_face_verify")
    return {
        "challenge_id": ch.challenge_id,
        "challenge_type": ch.challenge_type,
        "axis": ch.axis,
        "pose_mode": "single_front_pose",
        "instruction": ch.instruction,
        "required_frames": max(4, settings.LIVENESS_MIN_CHALLENGE_FRAMES),
        "expires_in_seconds": settings.LIVENESS_CHALLENGE_TTL_SECONDS,
        "company_name": company.company_name,
        "admin_name": current_user.full_name,
        "admin_email": current_user.email,
    }


@router.post("/face-verify/detect")
def detect_admin_dashboard_face_box(
    payload: DashboardFaceDetectRequest,
    request: Request,
    current_user: User = Depends(require_roles(("Company_Admin",))),
):
    """Lightweight live YOLOv8 face-box tracking during Administrator Verification (never marks attendance or queries DB)."""
    limit_dashboard_verify_detect(request, current_user.id)
    img_bgr = face_engine.decode_base64_image(payload.image_base64)
    boxes, _, detector = face_engine.detect_multi_face_boxes(img_bgr, max_faces=4, run_insight=False)
    norm_boxes = [face_engine._normalize_box(b, img_bgr.shape) for b in boxes]
    return {
        "faces_detected": len(norm_boxes),
        "detector": detector,
        "face_box": norm_boxes[0] if norm_boxes else None,
        "face_boxes": norm_boxes,
    }


@router.post("/face-verify/verify")
def verify_admin_dashboard_face(
    payload: DashboardFaceVerifyRequest,
    request: Request,
    current_user: User = Depends(require_roles(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    """Verify live face + PAD + active liveness strictly against authenticated Company_Admin before dashboard access."""
    limit_dashboard_verify_requests(request, current_user.id, is_init=False)
    cid = get_active_company_id(current_user)
    if not cid:
        raise HTTPException(status_code=400, detail="No company context associated with this administrator account.")
    company = db.query(Company).filter(Company.id == cid).first()
    if not company or company.status != "Approved":
        raise HTTPException(status_code=403, detail="Company is not approved or is suspended.")

    eng = face_engine.get_status()
    if not eng.get("recognition_ready"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(eng.get("insightface_arcface") or {}).get("detail", "InsightFace/ArcFace model is unavailable."),
        )

    res = scan_dashboard_verification(
        db=db,
        company=company,
        admin_user=current_user,
        challenge_id=payload.challenge_id,
        frames_b64=payload.frames,
        ip_address=get_client_ip(request),
    )
    if res.get("ok"):
        return res

    return JSONResponse(
        status_code=int(res.get("http_status", 403)),
        content={
            "detail": res["detail"],
            "outcome": res["outcome"],
            "title": res["title"],
            "visual_status": res["visual_status"],
            "status_label": res.get("status_label", "ACCESS DENIED"),
            "recognized_name": res.get("recognized_name"),
            "face_box": res.get("face_box"),
            "liveness_verified": False,
            "face_matched": False,
        },
    )


@router.get("/face-verify/status")
def check_admin_dashboard_face_status(
    x_dashboard_auth: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Check whether current Company_Admin has an active, valid face-verified dashboard authorization."""
    if current_user.role != "Company_Admin":
        return {"required": False, "verified": True, "role": current_user.role}
    if not x_dashboard_auth:
        return {"required": True, "verified": False, "reason": "Administrator face verification required."}
    try:
        payload = verify_dashboard_auth_token(x_dashboard_auth, current_user, db)
        return {"required": True, "verified": True, "exp": payload.get("exp")}
    except HTTPException as exc:
        return {"required": True, "verified": False, "reason": exc.detail}


@router.post("/face-verify/revoke")
def revoke_admin_dashboard_face_auth(
    request: Request,
    x_dashboard_auth: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Explicitly invalidate the current Company Dashboard face-verification authorization token."""
    revoke_dashboard_auth_token(x_dashboard_auth)
    log_audit(
        db,
        action="ADMIN_DASHBOARD_AUTH_REVOKED",
        details="Company dashboard face verification authorization revoked.",
        actor_user_id=current_user.id,
        company_id=get_active_company_id(current_user),
        request=request,
    )
    db.commit()
    return {"revoked": True, "message": "Dashboard authorization invalidated."}


# ---------------- SYNCED DIGITAL ID CARD & COMPANY TEAM PROFILE PHOTOS ----------------

def _user_has_active_company_membership(db: Session, user: User, cid: int) -> bool:
    if user.approval_status != "Approved" or not user.is_active:
        return False
    if getattr(user, "employment_status", "Active") == "Exited":
        return False
    if user.company_id == cid:
        return True
    mem = (
        db.query(CompanyMembership.id)
        .filter(
            CompanyMembership.user_id == user.id,
            CompanyMembership.company_id == cid,
            CompanyMembership.is_active == True,
        )
        .first()
    )
    return mem is not None


@router.get("/id-card")
def get_my_id_card(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    cid = get_active_company_id(current_user)
    comp = db.query(Company).filter(Company.id == cid).first() if cid else None
    today_status = "Not Marked"
    if comp:
        today = now_in_company_tz(comp).date()
        rec = (
            db.query(AttendanceRecord)
            .filter(
                AttendanceRecord.user_id == current_user.id,
                AttendanceRecord.company_id == comp.id,
                AttendanceRecord.attendance_date == today,
            )
            .first()
        )
        if rec:
            today_status = rec.status

    return {
        "id": current_user.id,
        "employee_code": current_user.employee_code,
        "full_name": current_user.full_name,
        "role": current_user.role,
        "department": current_user.department,
        "designation": getattr(current_user, "designation", None),
        "company_id": cid,
        "company_name": comp.company_name if comp else None,
        "face_enrolled": bool(current_user.face_enrolled),
        "attendance_points": float(current_user.attendance_points or 0),
        "today_status": today_status,
        **user_profile_image_meta(current_user, use_self_url=True),
    }


@router.get("/team")
def get_company_team_directory(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Company-isolated Team & Roles directory for authenticated active company members & admins.
    Never exposes private employee contact info, biometrics, or members of another company.
    """
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    company = db.query(Company).filter(Company.id == cid).first()
    if not company or company.status != "Approved":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Company is not active.")
    if not _user_has_active_company_membership(db, current_user, cid):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Authorized company membership required.")

    membership_rows = (
        db.query(CompanyMembership)
        .filter(CompanyMembership.company_id == cid, CompanyMembership.is_active == True)
        .all()
    )
    mem_role_by_uid = {m.user_id: m.membership_role for m in membership_rows}
    member_user_ids = list(mem_role_by_uid.keys())

    q = db.query(User).filter(
        User.approval_status == "Approved",
        User.is_active == True,
        User.employment_status != "Exited",
    )
    if member_user_ids:
        q = q.filter((User.company_id == cid) | (User.id.in_(member_user_ids)))
    else:
        q = q.filter(User.company_id == cid)

    users = q.order_by(User.full_name.asc(), User.id.asc()).all()
    members = []
    for u in users:
        eff_role = mem_role_by_uid.get(u.id, u.role)
        if eff_role == "Guest":
            continue
        members.append(
            {
                "id": u.id,
                "full_name": u.full_name,
                "employee_code": u.employee_code,
                "role": eff_role,
                "department": u.department,
                "designation": getattr(u, "designation", None),
                **user_profile_image_meta(u, use_self_url=False),
            }
        )

    return {
        "company_id": company.id,
        "company_name": company.company_name,
        "company_code": company.company_code,
        "total_members": len(members),
        "members": members,
    }


def _authorize_profile_image_read(db: Session, caller: User, target: User, request: Request) -> None:
    if caller.id == target.id:
        return
    cid = get_active_company_id(caller)
    if not cid or caller.approval_status != "Approved" or not caller.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized to access this image.")
    if not _user_has_active_company_membership(db, target, cid):
        log_audit(
            db,
            action="CROSS_COMPANY_ACCESS_DENIED",
            details=f"Denied profile image read for user_id={target.id} from company_id={cid}",
            actor_user_id=caller.id,
            company_id=cid,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-company image access denied.")


@router.get("/users/{user_id}/profile-image")
def get_company_user_profile_image(
    user_id: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    _authorize_profile_image_read(db, current_user, target, request)

    img_bytes = read_user_profile_image_bytes(target)
    if not img_bytes:
        raise HTTPException(status_code=404, detail="Profile photo not configured.")
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-cache"},
    )


def _authorize_profile_image_write(
    db: Session,
    caller: User,
    target: User,
    x_dashboard_auth: Optional[str],
    request: Request,
) -> None:
    if caller.id == target.id:
        return
    if caller.role not in COMPANY_MGMT_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized to update another employee's photo.")
    if caller.role == "Company_Admin":
        verify_dashboard_auth_token(x_dashboard_auth, caller, db)
    cid = get_active_company_id(caller)
    if not cid or (target.company_id != cid and not _user_has_active_company_membership(db, target, cid)):
        log_audit(
            db,
            action="CROSS_COMPANY_ACCESS_DENIED",
            details=f"Denied profile photo update for user_id={target.id} from company_id={cid}",
            actor_user_id=caller.id,
            company_id=cid,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-company photo update denied.")
    if caller.role == "Admin" and target.role in ("Admin", "Company_Admin"):
        log_audit(
            db,
            action="UNAUTHORIZED_PROFILE_MODIFICATION",
            details=f"Admin #{caller.id} attempted to modify photo of {target.role} #{target.id}",
            actor_user_id=caller.id,
            company_id=cid,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin cannot modify Admin or Company Admin photo.")
    if caller.role == "Company_Admin" and target.role == "Company_Admin" and target.id != caller.id:
        log_audit(
            db,
            action="UNAUTHORIZED_PROFILE_MODIFICATION",
            details=f"Company_Admin #{caller.id} attempted to modify photo of Company_Admin #{target.id}",
            actor_user_id=caller.id,
            company_id=cid,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot modify another Company Administrator's personal photo.")


@router.put("/employees/{user_id}/profile-image")
async def update_employee_profile_image(
    user_id: int,
    request: Request,
    file: UploadFile = File(...),
    x_dashboard_auth: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    _authorize_profile_image_write(db, current_user, target, x_dashboard_auth, request)

    max_bytes = int(getattr(settings, "PROFILE_IMAGE_MAX_BYTES", 2 * 1024 * 1024))
    raw_bytes = await file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise HTTPException(status_code=400, detail="Profile image exceeds maximum allowed size of 2.0 MB.")
    save_user_profile_image(db, target, raw_bytes, actor=current_user, request=request)
    db.commit()
    db.refresh(target)
    return {
        "message": f"Profile photo updated for {target.full_name}.",
        **user_profile_image_meta(target, use_self_url=(current_user.id == target.id)),
    }


@router.delete("/employees/{user_id}/profile-image")
def remove_employee_profile_image(
    user_id: int,
    request: Request,
    x_dashboard_auth: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    _authorize_profile_image_write(db, current_user, target, x_dashboard_auth, request)

    delete_user_profile_image(db, target, actor=current_user, request=request)
    db.commit()
    db.refresh(target)
    return {
        "message": f"Profile photo removed for {target.full_name}.",
        **user_profile_image_meta(target, use_self_url=(current_user.id == target.id)),
    }


# ---------------- ENTERPRISE MONITORING, HOLIDAYS, CORRECTIONS, BULK IMPORT & ANNOUNCEMENTS ----------------

def _format_duration_str(rec: Optional[AttendanceRecord], now_local: datetime) -> str:
    if not rec or not rec.check_in_time:
        return "-"
    if rec.working_hours is not None:
        mins_total = int(round(float(rec.working_hours) * 60))
    else:
        end_dt = rec.check_out_time or now_local
        mins_total = max(0, int((end_dt - rec.check_in_time).total_seconds() // 60))
    hrs, rem = divmod(mins_total, 60)
    return f"{hrs}h {rem:02d}m"


@router.get("/activity")
def company_live_activity(
    request: Request,
    target_date: Optional[date] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=120),
    department: Optional[str] = Query(default=None),
    role: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Company-isolated live & daily employee attendance activity with synced photos and durations."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    comp = db.query(Company).filter(Company.id == cid).first()
    now_local = now_in_company_tz(comp) if comp else datetime.now(timezone.utc).replace(tzinfo=None)
    eff_date = target_date or now_local.date()

    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).first()
    holiday = db.query(CompanyHoliday).filter(CompanyHoliday.company_id == cid, CompanyHoliday.holiday_date == eff_date).first()
    off_tokens = {d.strip()[:3].lower() for d in (getattr(rule, "weekly_off_days", "Sun") or "Sun").split(",") if d.strip()}
    day_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    is_weekly_off = day_names[eff_date.weekday()] in off_tokens

    employees = (
        db.query(User)
        .filter(User.company_id == cid, User.is_active == True, User.approval_status == "Approved")
        .order_by(User.full_name.asc())
        .all()
    )
    recs = (
        db.query(AttendanceRecord)
        .filter(AttendanceRecord.company_id == cid, AttendanceRecord.attendance_date == eff_date)
        .all()
    )
    rec_by_uid = {r.user_id: r for r in recs}
    leave_rows = (
        db.query(LeaveRequest.user_id)
        .filter(
            LeaveRequest.company_id == cid,
            LeaveRequest.status == "Approved",
            LeaveRequest.start_date <= eff_date,
            LeaveRequest.end_date >= eff_date,
        )
        .all()
    )
    on_leave_uids = {row[0] for row in leave_rows}

    items: list[dict] = []
    counts = {"present": 0, "checked_in": 0, "checked_out": 0, "late": 0, "on_leave": 0, "absent": 0}
    sched_cache: dict[Optional[int], dict] = {}
    for u in employees:
        rec = rec_by_uid.get(u.id)
        if comp:
            if u.shift_id not in sched_cache:
                sched_cache[u.shift_id] = get_effective_schedule(db, u, comp)
            sched = sched_cache[u.shift_id]
        else:
            sched = {}
        late_mins = 0
        if rec:
            counts["present"] += 1
            if rec.check_out_time is None:
                counts["checked_in"] += 1
            else:
                counts["checked_out"] += 1
            if rec.is_late:
                counts["late"] += 1
                late_mins, _ = compute_late_minutes(rec.check_in_time, eff_date, sched)
            emp_status = rec.status
        elif u.id in on_leave_uids:
            counts["on_leave"] += 1
            emp_status = "On_Leave"
        elif holiday is not None:
            emp_status = "Holiday"
        elif is_weekly_off:
            emp_status = "Weekly_Off"
        elif getattr(u, "joining_date", None) and u.joining_date > eff_date:
            emp_status = "Not_Joined"
        else:
            counts["absent"] += 1
            emp_status = "Absent"

        items.append(
            {
                "user_id": u.id,
                "employee_code": u.employee_code,
                "full_name": u.full_name,
                "department": u.department or "Unassigned",
                "designation": getattr(u, "designation", None),
                "role": u.role,
                "attendance_id": rec.id if rec else None,
                "status": emp_status,
                "check_in_time": rec.check_in_time.strftime("%H:%M:%S") if (rec and rec.check_in_time) else None,
                "check_out_time": rec.check_out_time.strftime("%H:%M:%S") if (rec and rec.check_out_time) else None,
                "working_duration": _format_duration_str(rec, now_local),
                "working_hours": float(rec.working_hours) if (rec and rec.working_hours is not None) else None,
                "is_late": bool(rec.is_late) if rec else False,
                "late_minutes": late_mins,
                **user_profile_image_meta(u, use_self_url=False),
            }
        )

    filtered = items
    if search and search.strip():
        q_low = search.strip().lower()
        filtered = [
            it
            for it in filtered
            if q_low in (it["full_name"] or "").lower()
            or q_low in (it["employee_code"] or "").lower()
            or q_low in (it["department"] or "").lower()
        ]
    if department and department != "All":
        filtered = [it for it in filtered if it["department"] == department]
    if role and role != "All":
        filtered = [it for it in filtered if it["role"] == role]
    if status_filter and status_filter != "All":
        filtered = [it for it in filtered if it["status"] == status_filter]

    total = len(filtered)
    start_idx = (page - 1) * page_size
    paged = filtered[start_idx : start_idx + page_size]

    return {
        "date": str(eff_date),
        "is_holiday": holiday is not None,
        "holiday_name": holiday.holiday_name if holiday else None,
        "is_weekly_off": is_weekly_off,
        "summary": counts,
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": paged,
    }


@router.get("/late-arrivals")
def company_late_arrivals(
    request: Request,
    start_date: Optional[date] = Query(default=None),
    end_date: Optional[date] = Query(default=None),
    department: Optional[str] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Return late arrivals with scheduled shift start, grace period, actual check-in, and exact late minutes."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    comp = db.query(Company).filter(Company.id == cid).first()
    today = now_in_company_tz(comp).date() if comp else datetime.now(timezone.utc).date()
    eff_end = end_date or today
    eff_start = start_date or eff_end

    q = (
        db.query(AttendanceRecord, User)
        .join(User, User.id == AttendanceRecord.user_id)
        .filter(
            AttendanceRecord.company_id == cid,
            AttendanceRecord.is_late == True,
            AttendanceRecord.attendance_date >= eff_start,
            AttendanceRecord.attendance_date <= eff_end,
        )
    )
    if department and department != "All":
        q = q.filter(User.department == department)
    rows = q.order_by(AttendanceRecord.attendance_date.desc(), AttendanceRecord.check_in_time.desc()).limit(300).all()

    out = []
    sched_cache: dict[Optional[int], dict] = {}
    for rec, u in rows:
        if comp:
            if u.shift_id not in sched_cache:
                sched_cache[u.shift_id] = get_effective_schedule(db, u, comp)
            sched = sched_cache[u.shift_id]
        else:
            sched = {}
        late_mins, sched_str = compute_late_minutes(rec.check_in_time, rec.attendance_date, sched)
        out.append(
            {
                "attendance_id": rec.id,
                "user_id": u.id,
                "employee_code": u.employee_code,
                "full_name": u.full_name,
                "department": u.department or "Unassigned",
                "attendance_date": str(rec.attendance_date),
                "shift_name": sched.get("shift_name", "Default"),
                "scheduled_start": sched_str,
                "grace_minutes": int(sched.get("grace_period_minutes") or sched.get("grace_minutes") or 0),
                "actual_check_in": rec.check_in_time.strftime("%H:%M:%S") if rec.check_in_time else "-",
                "late_minutes": late_mins,
                "status": rec.status,
            }
        )
    return out


@router.get("/absent")
def company_absent_employees(
    request: Request,
    target_date: Optional[date] = Query(default=None),
    department: Optional[str] = Query(default=None),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Return genuinely absent employees for a date, excluding approved leave, holidays, and weekly off days."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    comp = db.query(Company).filter(Company.id == cid).first()
    eff_date = target_date or (now_in_company_tz(comp).date() if comp else datetime.now(timezone.utc).date())

    rule = db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).first()
    holiday = db.query(CompanyHoliday).filter(CompanyHoliday.company_id == cid, CompanyHoliday.holiday_date == eff_date).first()
    off_tokens = {d.strip()[:3].lower() for d in (getattr(rule, "weekly_off_days", "Sun") or "Sun").split(",") if d.strip()}
    day_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    is_weekly_off = day_names[eff_date.weekday()] in off_tokens

    if holiday is not None or is_weekly_off:
        return {
            "date": str(eff_date),
            "is_holiday": holiday is not None,
            "holiday_name": holiday.holiday_name if holiday else None,
            "is_weekly_off": is_weekly_off,
            "absent_count": 0,
            "absent_employees": [],
        }

    emp_q = db.query(User).filter(User.company_id == cid, User.is_active == True, User.approval_status == "Approved")
    if department and department != "All":
        emp_q = emp_q.filter(User.department == department)
    employees = emp_q.order_by(User.full_name.asc()).all()

    present_ids = {
        row[0]
        for row in db.query(AttendanceRecord.user_id)
        .filter(AttendanceRecord.company_id == cid, AttendanceRecord.attendance_date == eff_date)
        .all()
    }
    leave_ids = {
        row[0]
        for row in db.query(LeaveRequest.user_id)
        .filter(
            LeaveRequest.company_id == cid,
            LeaveRequest.status == "Approved",
            LeaveRequest.start_date <= eff_date,
            LeaveRequest.end_date >= eff_date,
        )
        .all()
    }
    shifts_map = {s.id: s.shift_name for s in db.query(Shift).filter(Shift.company_id == cid).all()}

    absent_list = []
    for u in employees:
        if u.id in present_ids or u.id in leave_ids:
            continue
        if getattr(u, "joining_date", None) and u.joining_date > eff_date:
            continue
        if getattr(u, "exit_date", None) and u.exit_date <= eff_date:
            continue
        absent_list.append(
            {
                "user_id": u.id,
                "employee_code": u.employee_code,
                "full_name": u.full_name,
                "department": u.department or "Unassigned",
                "designation": getattr(u, "designation", None),
                "shift_name": shifts_map.get(u.shift_id, "Default"),
            }
        )

    return {
        "date": str(eff_date),
        "is_holiday": False,
        "holiday_name": None,
        "is_weekly_off": False,
        "absent_count": len(absent_list),
        "absent_employees": absent_list,
    }


@router.get("/holidays")
def list_company_holidays(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rows = db.query(CompanyHoliday).filter(CompanyHoliday.company_id == cid).order_by(CompanyHoliday.holiday_date.asc()).all()
    return [
        {
            "id": h.id,
            "holiday_date": str(h.holiday_date),
            "holiday_name": h.holiday_name,
            "is_optional": bool(h.is_optional),
        }
        for h in rows
    ]


@router.post("/holidays", status_code=status.HTTP_201_CREATED)
def create_company_holiday(
    payload: CompanyHolidayCreateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    existing = (
        db.query(CompanyHoliday)
        .filter(CompanyHoliday.company_id == cid, CompanyHoliday.holiday_date == payload.holiday_date)
        .first()
    )
    if existing:
        raise HTTPException(status_code=409, detail="A company holiday is already configured for that date.")
    hol = CompanyHoliday(
        company_id=cid,
        holiday_date=payload.holiday_date,
        holiday_name=payload.holiday_name.strip(),
        is_optional=bool(payload.is_optional),
        created_by=current_user.id,
    )
    db.add(hol)
    log_audit(
        db,
        action="COMPANY_HOLIDAY_CREATED",
        details=f"Holiday {hol.holiday_date}: {hol.holiday_name}",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {"id": hol.id, "holiday_date": str(hol.holiday_date), "holiday_name": hol.holiday_name}


@router.delete("/holidays/{holiday_id}")
def delete_company_holiday(
    holiday_id: int,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    hol = db.query(CompanyHoliday).filter(CompanyHoliday.id == holiday_id, CompanyHoliday.company_id == cid).first()
    if not hol:
        raise HTTPException(status_code=404, detail="Holiday not found in this company.")
    name = hol.holiday_name
    db.delete(hol)
    log_audit(
        db,
        action="COMPANY_HOLIDAY_DELETED",
        details=f"Removed holiday #{holiday_id}: {name}",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {"message": f"Holiday '{name}' deleted."}


@router.post("/my-attendance/corrections", status_code=status.HTTP_201_CREATED)
def submit_my_attendance_correction(
    payload: AttendanceCorrectionSubmitRequest,
    request: Request,
    current_user: User = Depends(require_employee_attendance_role()),
    db: Session = Depends(get_db),
):
    cid = get_active_company_id(current_user)
    if not cid:
        raise HTTPException(status_code=400, detail="No company context associated with your account.")

    rec = None
    if payload.attendance_id is not None:
        rec = (
            db.query(AttendanceRecord)
            .filter(
                AttendanceRecord.id == payload.attendance_id,
                AttendanceRecord.user_id == current_user.id,
                AttendanceRecord.company_id == cid,
            )
            .first()
        )
        if not rec:
            raise HTTPException(status_code=404, detail="Attendance record not found for your account.")
    else:
        rec = (
            db.query(AttendanceRecord)
            .filter(
                AttendanceRecord.user_id == current_user.id,
                AttendanceRecord.company_id == cid,
                AttendanceRecord.attendance_date == payload.attendance_date,
            )
            .first()
        )

    req_row = AttendanceCorrectionRequest(
        company_id=cid,
        attendance_id=rec.id if rec else None,
        user_id=current_user.id,
        requested_by=current_user.id,
        attendance_date=payload.attendance_date,
        original_status=rec.status if rec else "Absent",
        original_check_in=rec.check_in_time if rec else None,
        original_check_out=rec.check_out_time if rec else None,
        requested_status=payload.requested_status,
        requested_check_in=payload.requested_check_in,
        requested_check_out=payload.requested_check_out,
        reason=payload.reason.strip(),
        status="Pending",
    )
    db.add(req_row)
    db.flush()
    log_audit(
        db,
        action="ATTENDANCE_CORRECTION_REQUESTED",
        details=f"Correction #{req_row.id} for {req_row.attendance_date} -> {req_row.requested_status}",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=current_user.id,
        request=request,
    )
    db.commit()
    return {"id": req_row.id, "status": req_row.status, "message": "Attendance correction request submitted."}


@router.get("/my-attendance/corrections")
def list_my_attendance_corrections(
    current_user: User = Depends(require_employee_attendance_role()),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(AttendanceCorrectionRequest)
        .filter(AttendanceCorrectionRequest.user_id == current_user.id)
        .order_by(AttendanceCorrectionRequest.created_at.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "id": r.id,
            "attendance_date": str(r.attendance_date),
            "original_status": r.original_status,
            "requested_status": r.requested_status,
            "reason": r.reason,
            "status": r.status,
            "review_note": r.review_note,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.get("/attendance/corrections")
def list_company_attendance_corrections(
    request: Request,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    q = (
        db.query(AttendanceCorrectionRequest, User)
        .join(User, User.id == AttendanceCorrectionRequest.user_id)
        .filter(AttendanceCorrectionRequest.company_id == cid)
    )
    if status_filter and status_filter != "All":
        q = q.filter(AttendanceCorrectionRequest.status == status_filter)
    rows = q.order_by(AttendanceCorrectionRequest.created_at.desc()).limit(200).all()
    return [
        {
            "id": cr.id,
            "attendance_id": cr.attendance_id,
            "user_id": u.id,
            "employee_code": u.employee_code,
            "full_name": u.full_name,
            "department": u.department or "Unassigned",
            "attendance_date": str(cr.attendance_date),
            "original_status": cr.original_status,
            "original_check_in": cr.original_check_in.isoformat() if cr.original_check_in else None,
            "original_check_out": cr.original_check_out.isoformat() if cr.original_check_out else None,
            "requested_status": cr.requested_status,
            "requested_check_in": cr.requested_check_in.isoformat() if cr.requested_check_in else None,
            "requested_check_out": cr.requested_check_out.isoformat() if cr.requested_check_out else None,
            "reason": cr.reason,
            "status": cr.status,
            "review_note": cr.review_note,
            "reviewed_at": cr.reviewed_at.isoformat() if cr.reviewed_at else None,
            "created_at": cr.created_at.isoformat() if cr.created_at else None,
        }
        for cr, u in rows
    ]


@router.put("/attendance/corrections/{correction_id}")
def review_attendance_correction(
    correction_id: int,
    payload: AttendanceCorrectionReviewRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    """Approve or reject an attendance correction while preserving original check-in/out history."""
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    cr = (
        db.query(AttendanceCorrectionRequest)
        .filter(AttendanceCorrectionRequest.id == correction_id, AttendanceCorrectionRequest.company_id == cid)
        .first()
    )
    if not cr:
        raise HTTPException(status_code=404, detail="Correction request not found in this company.")
    if cr.status != "Pending":
        raise HTTPException(status_code=400, detail=f"Correction request already {cr.status}.")

    cr.status = payload.decision
    cr.reviewed_by = current_user.id
    cr.review_note = payload.review_note.strip() if payload.review_note else None
    cr.reviewed_at = datetime.now(timezone.utc).replace(tzinfo=None)

    if payload.decision == "Approved":
        rec = None
        if cr.attendance_id:
            rec = db.query(AttendanceRecord).filter(AttendanceRecord.id == cr.attendance_id, AttendanceRecord.company_id == cid).first()
        if not rec:
            rec = (
                db.query(AttendanceRecord)
                .filter(
                    AttendanceRecord.company_id == cid,
                    AttendanceRecord.user_id == cr.user_id,
                    AttendanceRecord.attendance_date == cr.attendance_date,
                )
                .first()
            )
        if rec:
            cr.original_status = cr.original_status or rec.status
            cr.original_check_in = cr.original_check_in or rec.check_in_time
            cr.original_check_out = cr.original_check_out or rec.check_out_time
            rec.status = cr.requested_status
            if cr.requested_check_in is not None:
                rec.check_in_time = cr.requested_check_in
            if cr.requested_check_out is not None:
                rec.check_out_time = cr.requested_check_out
            if rec.check_in_time and rec.check_out_time:
                rec.working_hours = Decimal(str(round(max(0.0, (rec.check_out_time - rec.check_in_time).total_seconds()) / 3600.0, 2)))
            rec.notes = f"[Correction #{cr.id}] {cr.reason}"
        else:
            in_dt = cr.requested_check_in or datetime.combine(cr.attendance_date, datetime.min.time().replace(hour=9))
            out_dt = cr.requested_check_out
            hrs = Decimal(str(round(max(0.0, (out_dt - in_dt).total_seconds()) / 3600.0, 2))) if out_dt else None
            rec = AttendanceRecord(
                company_id=cid,
                user_id=cr.user_id,
                attendance_date=cr.attendance_date,
                check_in_time=in_dt,
                check_out_time=out_dt,
                working_hours=hrs,
                status=cr.requested_status,
                notes=f"[Correction #{cr.id}] {cr.reason}",
            )
            db.add(rec)
            db.flush()
            cr.attendance_id = rec.id

    log_audit(
        db,
        action=f"ATTENDANCE_CORRECTION_{payload.decision.upper()}",
        details=f"Correction #{cr.id} ({cr.original_status} -> {cr.requested_status}): {cr.review_note or cr.reason}",
        actor_user_id=current_user.id,
        company_id=cid,
        target_user_id=cr.user_id,
        severity="WARNING" if payload.decision == "Approved" else "INFO",
        request=request,
    )
    create_notification(
        db,
        title=f"Attendance Correction {payload.decision}",
        message=f"Your correction request for {cr.attendance_date} was {payload.decision.lower()}.",
        notification_type="ATTENDANCE",
        user_id=cr.user_id,
        company_id=cid,
    )
    db.commit()
    return {"id": cr.id, "status": cr.status, "message": f"Correction request {payload.decision.lower()}."}


@router.post("/employees/bulk-preview")
async def preview_bulk_employees(
    request: Request,
    file: UploadFile = File(...),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    raw_bytes = await file.read(5 * 1024 * 1024 + 1)
    if len(raw_bytes) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Bulk upload file exceeds 5 MB limit.")
    try:
        rows = parse_employee_upload(file.filename or "", raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    report = validate_bulk_rows(db, cid, rows)
    return {
        "total_rows": report["total_rows"],
        "valid_count": report["valid_count"],
        "error_count": report["error_count"],
        "valid_preview": [
            {k: v for k, v in item.items() if k != "password"} for item in report["valid_rows"]
        ],
        "errors": report["errors"],
    }


@router.post("/employees/bulk-import")
async def import_bulk_employees(
    request: Request,
    file: UploadFile = File(...),
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(SHIFT_EDIT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    comp = db.query(Company).filter(Company.id == cid).first()
    if not comp:
        raise HTTPException(status_code=404, detail="Company not found.")
    raw_bytes = await file.read(5 * 1024 * 1024 + 1)
    if len(raw_bytes) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Bulk upload file exceeds 5 MB limit.")
    try:
        rows = parse_employee_upload(file.filename or "", raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return execute_bulk_import(db, comp, current_user, rows, ip_address=get_client_ip(request))


@router.get("/department-transfers")
def list_department_transfers(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rows = (
        db.query(DepartmentTransferLog, User)
        .join(User, User.id == DepartmentTransferLog.user_id)
        .filter(DepartmentTransferLog.company_id == cid)
        .order_by(DepartmentTransferLog.created_at.desc())
        .limit(200)
        .all()
    )
    return [
        {
            "id": t.id,
            "user_id": u.id,
            "employee_code": u.employee_code,
            "full_name": u.full_name,
            "previous_department": t.previous_department,
            "new_department": t.new_department,
            "previous_designation": t.previous_designation,
            "new_designation": t.new_designation,
            "effective_date": str(t.effective_date) if t.effective_date else None,
            "reason": t.reason,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t, u in rows
    ]


@router.get("/announcements")
def list_company_announcements(
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    rows = (
        db.query(CompanyAnnouncement)
        .filter(CompanyAnnouncement.company_id == cid)
        .order_by(CompanyAnnouncement.published_at.desc())
        .limit(100)
        .all()
    )
    return [
        {
            "id": a.id,
            "title": a.title,
            "message": a.message,
            "target_department": a.target_department,
            "target_role": a.target_role,
            "published_at": a.published_at.isoformat() if a.published_at else None,
            "expires_at": a.expires_at.isoformat() if a.expires_at else None,
            "is_active": bool(a.is_active),
        }
        for a in rows
    ]


@router.put("/announcements/{announcement_id}")
def update_company_announcement(
    announcement_id: int,
    payload: AnnouncementUpdateRequest,
    request: Request,
    company_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(COMPANY_MGMT_ROLES)),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, company_id, db=db, request=request)
    ann = (
        db.query(CompanyAnnouncement)
        .filter(CompanyAnnouncement.id == announcement_id, CompanyAnnouncement.company_id == cid)
        .first()
    )
    if not ann:
        raise HTTPException(status_code=404, detail="Announcement not found in this company.")
    if payload.title is not None:
        ann.title = payload.title.strip()
    if payload.message is not None:
        ann.message = payload.message.strip()
    if payload.target_department is not None:
        ann.target_department = payload.target_department.strip() or None
    if payload.target_role is not None:
        ann.target_role = payload.target_role.strip() or None
    if payload.expires_at is not None:
        ann.expires_at = payload.expires_at
    if payload.is_active is not None:
        ann.is_active = bool(payload.is_active)
    log_audit(
        db,
        action="ANNOUNCEMENT_UPDATED",
        details=f"Announcement #{ann.id} updated (active={ann.is_active})",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {"id": ann.id, "is_active": bool(ann.is_active), "message": "Announcement updated."}


@router.get("/my-announcements")
def list_my_company_announcements(
    current_user: User = Depends(require_employee_attendance_role()),
    db: Session = Depends(get_db),
):
    cid = get_active_company_id(current_user)
    if not cid:
        return []
    comp = db.query(Company).filter(Company.id == cid).first()
    now_local = now_in_company_tz(comp) if comp else datetime.now(timezone.utc).replace(tzinfo=None)
    rows = (
        db.query(CompanyAnnouncement)
        .filter(CompanyAnnouncement.company_id == cid, CompanyAnnouncement.is_active == True)
        .order_by(CompanyAnnouncement.published_at.desc())
        .limit(50)
        .all()
    )
    out = []
    for a in rows:
        if a.expires_at and a.expires_at < now_local:
            continue
        if a.target_department and (current_user.department or "").strip().lower() != a.target_department.strip().lower():
            continue
        if a.target_role and current_user.role != a.target_role:
            continue
        out.append(
            {
                "id": a.id,
                "title": a.title,
                "message": a.message,
                "target_department": a.target_department,
                "target_role": a.target_role,
                "published_at": a.published_at.isoformat() if a.published_at else None,
                "expires_at": a.expires_at.isoformat() if a.expires_at else None,
            }
        )
    return out


# ---------------- COMPANY ADMIN BACKUPS & FEEDBACK MODERATION ----------------

@router.get("/backups")
def company_admin_list_backups(
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
):
    from backend.scripts.backup_db import list_backups

    return {"backups": list_backups()}


@router.post("/backups/run")
def company_admin_run_backup(
    request: Request,
    retain: int = Query(default=10, ge=1, le=100),
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    from backend.scripts.backup_db import backup_to_json, enforce_backup_retention, list_backups

    cid = _resolve_company_id(current_user, None, db=db, request=request)
    backup_path = backup_to_json(output_dir="backups")
    pruned = enforce_backup_retention(output_dir="backups", keep=retain)
    log_audit(
        db,
        action="DATABASE_BACKUP_EXECUTED",
        details=f"Company Admin created backup {backup_path.name}; retention={retain}; pruned={pruned}",
        actor_user_id=current_user.id,
        company_id=cid,
        severity="INFO",
        request=request,
    )
    db.commit()
    return {
        "message": "Database backup created successfully.",
        "filename": backup_path.name,
        "pruned_old_backups": pruned,
        "retention_keep": retain,
        "backups": list_backups(),
    }


@router.get("/comments")
def company_admin_list_comments(
    sentiment_category: Optional[str] = Query(default=None),
    visibility_status: Optional[str] = Query(default=None),
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    q = db.query(FeedbackComment)
    if sentiment_category and sentiment_category not in ("All", "ALL", "HIDDEN"):
        q = q.filter(FeedbackComment.sentiment_category == sentiment_category)
    if visibility_status and visibility_status not in ("All", "ALL"):
        q = q.filter(FeedbackComment.visibility_status == visibility_status)
    rows = q.order_by(FeedbackComment.created_at.desc(), FeedbackComment.id.desc()).limit(500).all()
    return [
        {
            "id": r.id,
            "author_name": r.author_name,
            "rating": r.rating,
            "comment_text": r.comment_text,
            "status": r.status,
            "sentiment_category": getattr(r, "sentiment_category", "POSITIVE") or "POSITIVE",
            "visibility_status": getattr(r, "visibility_status", "PUBLIC") or "PUBLIC",
            "moderation_status": getattr(r, "moderation_status", "AUTO_PUBLISHED") or "AUTO_PUBLISHED",
            "classification_confidence": float(getattr(r, "classification_confidence", 0.9) or 0.9),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.put("/comments/{comment_id}")
def company_admin_update_comment(
    comment_id: int,
    payload: AdminCommentUpdateRequest,
    request: Request,
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, None, db=db, request=request)
    c = moderate_feedback_entry(
        db,
        actor=current_user,
        comment_id=comment_id,
        sentiment_category=payload.sentiment_category,
        visibility_status=payload.visibility_status,
        request=request,
    )
    db.commit()
    return {
        "id": c.id,
        "sentiment_category": c.sentiment_category,
        "visibility_status": c.visibility_status,
        "moderation_status": c.moderation_status,
        "message": "Feedback updated.",
    }


@router.delete("/comments/{comment_id}")
def company_admin_delete_comment(
    comment_id: int,
    request: Request,
    current_user: User = Depends(require_verified_company_dashboard(("Company_Admin",))),
    db: Session = Depends(get_db),
):
    cid = _resolve_company_id(current_user, None, db=db, request=request)
    c = db.query(FeedbackComment).filter(FeedbackComment.id == comment_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Comment not found.")
    db.delete(c)
    log_audit(
        db,
        action="COMMENT_DELETED",
        details=f"Comment #{comment_id} deleted",
        actor_user_id=current_user.id,
        company_id=cid,
        request=request,
    )
    db.commit()
    return {"message": f"Comment #{comment_id} deleted."}
