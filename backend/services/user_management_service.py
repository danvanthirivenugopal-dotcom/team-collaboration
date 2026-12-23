"""
Shared User Management, Company-Scoped Approval & Role Conversion Service.
Enforces strict multi-tenant isolation, RBAC transitions, atomic locking,
session revocation on privilege changes, and immutable audit + role conversion history.
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException, Request, status
from sqlalchemy import asc, desc, func, or_
from sqlalchemy.orm import Session

from backend.database.models import (
    AttendanceRecord,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    MEMBERSHIP_ROLES,
    RoleConversionLog,
    User,
    derive_account_status,
)
from backend.security.auth import revoke_all_user_sessions
from backend.services.audit_service import log_audit
from backend.services.face_engine import face_engine
from backend.services.notification_service import create_notification

STANDARD_CONVERTIBLE_ROLES = ("Guest", "User", "Premium_User", "Developer")

ROLE_PERMISSION_SUMMARY: dict[str, str] = {
    "Guest": "Pending/unknown enrollment bound to company; no dashboard, attendance, or admin access until promoted.",
    "User": "Company Employee Dashboard (digital ID card, personal attendance history, check-in/out records, profile & leave requests).",
    "Premium_User": "Former/retired employee or intern retaining Employee Digital ID Card access only (no attendance or admin functions).",
    "Developer": "Company Employee Dashboard with identical employee-level access as User (no system/DB admin privileges).",
    "Admin": "Operational Company Administrator: manages assigned employees, attendance, corrections, leaves, reports, scanner & Guest->User/Developer promotions.",
    "Company_Admin": "Highest authority within own company: full control over all 6 roles, Admin/Company Admin accounts, shifts, rules, scanners, security & reports.",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def count_active_company_admins(db: Session, company_id: Optional[int], exclude_user_id: Optional[int] = None) -> int:
    if not company_id:
        return 0
    q = db.query(func.count(User.id)).filter(
        User.company_id == company_id,
        User.role == "Company_Admin",
        User.is_active == True,
        User.approval_status == "Approved",
    )
    if exclude_user_id is not None:
        q = q.filter(User.id != exclude_user_id)
    return int(q.scalar() or 0)


def permitted_target_roles_for_actor(actor: User, current_target_role: str) -> list[str]:
    """Return allowed destination roles an actor may assign to a target user (excluding current role)."""
    if actor.role == "Company_Admin":
        pool = ["Guest", "User", "Premium_User", "Developer", "Admin", "Company_Admin"]
        return [r for r in pool if r != current_target_role]
    if actor.role == "Admin":
        if current_target_role == "Guest":
            return ["User", "Developer"]
        if current_target_role == "User":
            return ["Developer"]
        return []
    return []


def query_users_directory(
    db: Session,
    *,
    scoped_company_id: Optional[int] = None,
    filter_company_id: Optional[int] = None,
    search: Optional[str] = None,
    role_filter: Optional[str] = None,
    approval_filter: Optional[str] = None,
    active_filter: Optional[str] = None,
    sort_by: str = "created_at",
    sort_dir: str = "desc",
    page: int = 1,
    page_size: int = 15,
) -> dict:
    """Paginated, filtered, and sorted user directory shared cleanly by Admin and Company Admin."""
    q = db.query(User)
    if scoped_company_id is not None:
        q = q.filter(User.company_id == scoped_company_id)
    elif filter_company_id is not None:
        q = q.filter(User.company_id == filter_company_id)

    if role_filter and role_filter != "All":
        if role_filter == "ADMINS":
            q = q.filter(User.role.in_(["Admin", "Company_Admin"]))
        else:
            q = q.filter(User.role == role_filter)

    if approval_filter and approval_filter != "All":
        q = q.filter(User.approval_status == approval_filter)

    if active_filter == "Active":
        q = q.filter(User.is_active == True)
    elif active_filter == "Inactive":
        q = q.filter(User.is_active == False)

    if search and search.strip():
        s = search.strip()
        like = f"%{s}%"
        conds = [User.full_name.ilike(like), User.email.ilike(like), User.employee_code.ilike(like)]
        if s.isdigit():
            conds.append(User.id == int(s))
        q = q.filter(or_(*conds))

    total = q.count()

    sort_col_map = {
        "id": User.id,
        "full_name": User.full_name,
        "email": User.email,
        "role": User.role,
        "approval_status": User.approval_status,
        "created_at": User.created_at,
        "last_login_at": User.last_login_at,
    }
    sort_col = sort_col_map.get(sort_by, User.created_at)
    order_fn = asc if sort_dir.lower() == "asc" else desc
    q = q.order_by(order_fn(sort_col), desc(User.id))

    safe_page_size = max(1, min(100, int(page_size)))
    total_pages = max(1, (total + safe_page_size - 1) // safe_page_size)
    safe_page = max(1, min(int(page), total_pages))
    rows = q.offset((safe_page - 1) * safe_page_size).limit(safe_page_size).all()

    comp_ids = {r.company_id for r in rows if r.company_id}
    actor_ids = {
        aid
        for r in rows
        for aid in (getattr(r, "approved_by", None), getattr(r, "rejected_by", None))
        if aid
    }
    comp_map = {c.id: c.company_name for c in db.query(Company).filter(Company.id.in_(comp_ids)).all()} if comp_ids else {}
    actor_map = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(actor_ids)).all()} if actor_ids else {}

    items = [
        {
            "id": u.id,
            "employee_code": u.employee_code,
            "full_name": u.full_name,
            "email": u.email,
            "phone_number": u.phone_number,
            "company_id": u.company_id,
            "company_name": comp_map.get(u.company_id),
            "role": u.role,
            "account_type": u.account_type,
            "approval_status": u.approval_status,
            "account_status": getattr(u, "account_status", None) or derive_account_status(u.approval_status, bool(u.is_active)),
            "approved_at": u.approved_at.isoformat() if u.approved_at else None,
            "approved_by": getattr(u, "approved_by", None),
            "approved_by_name": actor_map.get(getattr(u, "approved_by", None)),
            "rejected_at": u.rejected_at.isoformat() if getattr(u, "rejected_at", None) else None,
            "rejected_by": getattr(u, "rejected_by", None),
            "rejected_by_name": actor_map.get(getattr(u, "rejected_by", None)),
            "rejection_reason": getattr(u, "rejection_reason", None),
            "is_active": bool(u.is_active),
            "employment_status": getattr(u, "employment_status", "Active") or "Active",
            "department": u.department,
            "designation": getattr(u, "designation", None),
            "face_enrolled": bool(u.face_enrolled),
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "last_login_at": u.last_login_at.isoformat() if getattr(u, "last_login_at", None) else None,
        }
        for u in rows
    ]
    return {
        "items": items,
        "total": int(total),
        "page": safe_page,
        "page_size": safe_page_size,
        "total_pages": total_pages,
    }


def get_user_detail_payload(
    db: Session,
    *,
    actor: User,
    target_user_id: int,
    scoped_company_id: Optional[int] = None,
    request: Optional[Request] = None,
) -> dict:
    """Return full profile, permissions summary, approval trail, and role conversion history."""
    target = db.query(User).filter(User.id == target_user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    if scoped_company_id is not None and target.company_id != scoped_company_id:
        log_audit(
            db,
            action="CROSS_COMPANY_ACCESS_DENIED",
            details=f"Denied view of user #{target_user_id} from company #{scoped_company_id}",
            actor_user_id=actor.id,
            company_id=scoped_company_id,
            target_user_id=target_user_id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Access denied: user does not belong to your company.")

    company_name = None
    if target.company_id:
        comp = db.query(Company).filter(Company.id == target.company_id).first()
        company_name = comp.company_name if comp else None

    actor_ids = {
        aid for aid in (getattr(target, "approved_by", None), getattr(target, "rejected_by", None)) if aid
    }
    conv_rows = (
        db.query(RoleConversionLog)
        .filter(RoleConversionLog.target_user_id == target.id)
        .order_by(RoleConversionLog.created_at.desc(), RoleConversionLog.id.desc())
        .limit(50)
        .all()
    )
    for cr in conv_rows:
        if cr.actor_user_id:
            actor_ids.add(cr.actor_user_id)
    actor_map = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(actor_ids)).all()} if actor_ids else {}

    att_count = db.query(func.count(AttendanceRecord.id)).filter(AttendanceRecord.user_id == target.id).scalar() or 0
    allowed_targets = permitted_target_roles_for_actor(actor, target.role)

    return {
        "user": {
            "id": target.id,
            "employee_code": target.employee_code,
            "full_name": target.full_name,
            "email": target.email,
            "phone_number": target.phone_number,
            "company_id": target.company_id,
            "company_name": company_name,
            "role": target.role,
            "permissions_summary": ROLE_PERMISSION_SUMMARY.get(target.role, ""),
            "account_type": target.account_type,
            "approval_status": target.approval_status,
            "account_status": getattr(target, "account_status", None) or derive_account_status(target.approval_status, bool(target.is_active)),
            "approved_at": target.approved_at.isoformat() if target.approved_at else None,
            "approved_by": getattr(target, "approved_by", None),
            "approved_by_name": actor_map.get(getattr(target, "approved_by", None)),
            "rejected_at": target.rejected_at.isoformat() if getattr(target, "rejected_at", None) else None,
            "rejected_by": getattr(target, "rejected_by", None),
            "rejected_by_name": actor_map.get(getattr(target, "rejected_by", None)),
            "rejection_reason": getattr(target, "rejection_reason", None),
            "is_active": bool(target.is_active),
            "employment_status": getattr(target, "employment_status", "Active") or "Active",
            "department": target.department,
            "designation": getattr(target, "designation", None),
            "face_enrolled": bool(target.face_enrolled),
            "attendance_count": int(att_count),
            "created_at": target.created_at.isoformat() if target.created_at else None,
            "last_login_at": target.last_login_at.isoformat() if getattr(target, "last_login_at", None) else None,
        },
        "allowed_target_roles": allowed_targets,
        "role_permissions": ROLE_PERMISSION_SUMMARY,
        "conversion_history": [
            {
                "id": cr.id,
                "previous_role": cr.previous_role,
                "new_role": cr.new_role,
                "reason": cr.reason,
                "actor_user_id": cr.actor_user_id,
                "actor_role": getattr(cr, "actor_role", None),
                "actor_name": actor_map.get(cr.actor_user_id, "Administrator"),
                "operation_status": getattr(cr, "operation_status", "SUCCESS") or "SUCCESS",
                "created_at": cr.created_at.isoformat() if cr.created_at else None,
            }
            for cr in conv_rows
        ],
    }


def process_user_approval_decision(
    db: Session,
    *,
    actor: User,
    target_user_id: int,
    decision: str,
    reason: Optional[str] = None,
    verification_confirmed: bool = True,
    scoped_company_id: Optional[int] = None,
    request: Optional[Request] = None,
) -> dict:
    """Atomically approve or reject a user registration request under row-level locking."""
    if actor.role not in ("Admin", "Company_Admin"):
        raise HTTPException(status_code=403, detail="Only Admin or Company Admin can approve or reject registrations.")
    if decision not in ("Approved", "Rejected"):
        raise HTTPException(status_code=400, detail="Decision must be 'Approved' or 'Rejected'.")

    target = db.query(User).filter(User.id == target_user_id).with_for_update().first()
    if not target:
        raise HTTPException(status_code=404, detail="Applicant account not found.")

    if scoped_company_id is not None and target.company_id != scoped_company_id:
        log_audit(
            db,
            action="UNAUTHORIZED_APPROVAL_ATTEMPT",
            details=f"Cross-company {decision} attempt for user #{target_user_id} from company #{scoped_company_id}",
            actor_user_id=actor.id,
            company_id=scoped_company_id,
            target_user_id=target_user_id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(
            status_code=403,
            detail="Access denied: cannot approve or reject users belonging to another company.",
        )

    if target.id == actor.id:
        raise HTTPException(status_code=400, detail="You cannot approve or reject your own account.")

    if target.approval_status == decision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Account is already {decision.lower()}.",
        )

    now = _utc_now()
    prev_status = target.approval_status
    clean_reason = (reason or "").strip()[:255] or None

    if decision == "Approved":
        if not verification_confirmed:
            raise HTTPException(
                status_code=400,
                detail="Administrator verification confirmation is required before approving this registration.",
            )
        if not target.terms_accepted:
            raise HTTPException(status_code=400, detail="Cannot approve account without accepted Terms & Conditions.")
        if target.company_id:
            comp_row = db.query(Company).filter(Company.id == target.company_id, Company.status == "Approved").first()
            if not comp_row:
                raise HTTPException(status_code=400, detail="Associated company is missing or not approved.")
        if target.face_enrolled:
            emb_cnt = (
                db.query(func.count(FaceEmbedding.id))
                .filter(FaceEmbedding.user_id == target.id, FaceEmbedding.status == "Active")
                .scalar()
                or 0
            )
            if emb_cnt < 1:
                raise HTTPException(
                    status_code=400,
                    detail="Applicant biometric template verification failed (no active face embedding found).",
                )
        target.approval_status = "Approved"
        target.account_status = "Active"
        target.approved_by = actor.id
        target.approved_at = now
        target.rejected_by = None
        target.rejected_at = None
        target.rejection_reason = None
        target.is_active = True
        if getattr(target, "employment_status", None) in (None, "Onboarding"):
            target.employment_status = "Active"
        action_name = "USER_REGISTRATION_APPROVED"
        sev = "INFO"
        notif_title = "Registration Approved"
        notif_msg = "Your account registration has been approved. You may now sign in and use permitted features."
    else:
        target.approval_status = "Rejected"
        target.account_status = "Rejected"
        target.is_active = False
        target.rejected_by = actor.id
        target.rejected_at = now
        target.rejection_reason = clean_reason or "Registration declined by administrator."
        revoke_all_user_sessions(db, target.id)
        action_name = "USER_REGISTRATION_REJECTED"
        sev = "SECURITY"
        notif_title = "Registration Rejected"
        notif_msg = f"Your registration request was declined. Reason: {target.rejection_reason}"

    log_audit(
        db,
        action=action_name,
        details=f"{target.email} ({prev_status} -> {decision}) | company_id={target.company_id} | reason={clean_reason or 'N/A'}",
        actor_user_id=actor.id,
        company_id=target.company_id,
        target_user_id=target.id,
        severity=sev,
        request=request,
    )
    create_notification(
        db,
        title=notif_title,
        message=notif_msg,
        notification_type="APPROVAL",
        user_id=target.id,
        company_id=target.company_id,
    )
    db.commit()
    if target.company_id:
        face_engine.invalidate_company_cache(target.company_id)
    return {
        "user_id": target.id,
        "approval_status": target.approval_status,
        "approved_by": target.approved_by,
        "approved_at": target.approved_at.isoformat() if target.approved_at else None,
        "rejected_by": target.rejected_by,
        "rejected_at": target.rejected_at.isoformat() if target.rejected_at else None,
        "rejection_reason": target.rejection_reason,
        "message": f"User '{target.full_name}' marked {decision}.",
    }


def convert_user_role(
    db: Session,
    *,
    actor: User,
    target_user_id: int,
    new_role: str,
    reason: str,
    scoped_company_id: Optional[int] = None,
    request: Optional[Request] = None,
    confirm_password: Optional[str] = None,
    mfa_code: Optional[str] = None,
) -> dict:
    """
    Atomically convert an existing user's role while preserving user ID, registration info,
    attendance records, and biometrics. Immediately revokes active sessions and logs conversion.
    """
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        raise HTTPException(status_code=400, detail="Please enter a reason (minimum 3 characters) for role conversion.")

    target = db.query(User).filter(User.id == target_user_id).with_for_update().first()
    if not target:
        raise HTTPException(status_code=404, detail="Target user not found.")

    if scoped_company_id is not None and target.company_id != scoped_company_id:
        log_audit(
            db,
            action="UNAUTHORIZED_ROLE_CONVERSION_ATTEMPT",
            details=f"Cross-company role conversion attempt ({target.role} -> {new_role}) for user #{target_user_id}",
            actor_user_id=actor.id,
            company_id=scoped_company_id,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Access denied: cannot convert roles outside your company.")

    if target.id == actor.id:
        raise HTTPException(status_code=400, detail="You cannot convert your own role.")

    prev_role = target.role
    if prev_role == new_role:
        raise HTTPException(status_code=400, detail=f"User already holds the '{new_role}' role.")

    allowed = permitted_target_roles_for_actor(actor, prev_role)
    if new_role not in allowed:
        db.add(
            RoleConversionLog(
                target_user_id=target.id,
                company_id=target.company_id,
                actor_user_id=actor.id,
                actor_role=actor.role,
                previous_role=prev_role,
                new_role=new_role,
                reason=clean_reason[:255],
                operation_status="DENIED",
            )
        )
        log_audit(
            db,
            action="UNAUTHORIZED_ROLE_CONVERSION_ATTEMPT",
            details=f"Actor ({actor.role}) denied conversion {prev_role} -> {new_role} for {target.email}",
            actor_user_id=actor.id,
            company_id=target.company_id,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(
            status_code=403,
            detail=f"Permission denied: role transition '{prev_role} -> {new_role}' is not permitted for {actor.role}.",
        )

    if prev_role == "Company_Admin" and new_role != "Company_Admin":
        other_admins = count_active_company_admins(db, target.company_id, exclude_user_id=target.id)
        if other_admins < 1:
            raise HTTPException(
                status_code=400,
                detail="Cannot demote the last active Company Admin without another approved Company Admin replacement.",
            )

    target.role = new_role
    if new_role == "Company_Admin":
        target.account_type = "Company"
    elif target.account_type == "Company" and new_role != "Company_Admin":
        target.account_type = "Individual"

    if target.company_id and new_role in MEMBERSHIP_ROLES:
        membership = (
            db.query(CompanyMembership)
            .filter(CompanyMembership.user_id == target.id, CompanyMembership.company_id == target.company_id)
            .first()
        )
        if membership:
            membership.membership_role = new_role
            membership.is_active = True
        else:
            db.add(
                CompanyMembership(
                    user_id=target.id,
                    company_id=target.company_id,
                    membership_role=new_role,
                    is_primary=True,
                    is_active=True,
                )
            )

    conv_row = RoleConversionLog(
        target_user_id=target.id,
        company_id=target.company_id,
        actor_user_id=actor.id,
        actor_role=actor.role,
        previous_role=prev_role,
        new_role=new_role,
        reason=clean_reason[:255],
        operation_status="SUCCESS",
    )
    db.add(conv_row)

    # Immediately invalidate existing sessions so new role permissions take effect on next call / sign-in
    revoked_sessions = revoke_all_user_sessions(db, target.id)

    log_audit(
        db,
        action="ROLE_CONVERTED",
        details=f"{target.email}: {prev_role} -> {new_role} | reason={clean_reason[:150]} | sessions_revoked={revoked_sessions}",
        actor_user_id=actor.id,
        company_id=target.company_id,
        target_user_id=target.id,
        severity="SECURITY",
        request=request,
    )
    create_notification(
        db,
        title="Account Role Updated",
        message=f"Your account role has been updated from {prev_role.replace('_', ' ')} to {new_role.replace('_', ' ')}. Reason: {clean_reason}",
        notification_type="SECURITY",
        user_id=target.id,
        company_id=target.company_id,
    )
    db.commit()
    if target.company_id:
        face_engine.invalidate_company_cache(target.company_id)

    return {
        "user_id": target.id,
        "previous_role": prev_role,
        "new_role": new_role,
        "permissions_summary": ROLE_PERMISSION_SUMMARY.get(new_role, ""),
        "sessions_revoked": revoked_sessions,
        "conversion_id": conv_row.id,
        "message": f"Converted {target.full_name} from {prev_role} to {new_role}.",
    }


def _load_lifecycle_target(
    db: Session,
    *,
    actor: User,
    target_user_id: int,
    scoped_company_id: Optional[int],
    request: Optional[Request],
) -> User:
    if actor.role not in ("Admin", "Company_Admin"):
        raise HTTPException(status_code=403, detail="Only Admin or Company Admin may manage account status.")
    target = db.query(User).filter(User.id == target_user_id).with_for_update().first()
    if not target:
        raise HTTPException(status_code=404, detail="Target user not found.")
    if scoped_company_id is not None and target.company_id != scoped_company_id:
        log_audit(
            db,
            action="CROSS_COMPANY_ACCESS_DENIED",
            details=f"Denied lifecycle action on user #{target_user_id} from company #{scoped_company_id}",
            actor_user_id=actor.id,
            company_id=scoped_company_id,
            target_user_id=target.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=403, detail="Access denied: cannot modify accounts outside your company.")
    if target.id == actor.id:
        raise HTTPException(status_code=400, detail="You cannot suspend or deactivate your own logged-in account.")
    if actor.role == "Admin" and target.role in ("Admin", "Company_Admin"):
        raise HTTPException(status_code=403, detail="Admin cannot change account status of Admin or Company Admin accounts.")
    return target


def suspend_user_account(
    db: Session,
    *,
    actor: User,
    target_user_id: int,
    reason: str,
    scoped_company_id: Optional[int] = None,
    request: Optional[Request] = None,
) -> dict:
    clean_reason = (reason or "").strip()[:255]
    if len(clean_reason) < 3:
        raise HTTPException(status_code=400, detail="Provide a valid reason (min 3 characters).")
    target = _load_lifecycle_target(db, actor=actor, target_user_id=target_user_id, scoped_company_id=scoped_company_id, request=request)
    if target.role == "Company_Admin":
        if count_active_company_admins(db, target.company_id, exclude_user_id=target.id) < 1:
            raise HTTPException(status_code=400, detail="Cannot suspend the last active Company Admin without another replacement.")
    target.approval_status = "Suspended"
    target.account_status = "Suspended"
    target.is_active = False
    revoked = revoke_all_user_sessions(db, target.id)
    log_audit(
        db,
        action="ACCOUNT_SUSPENDED",
        details=f"Suspended {target.email} (sessions_revoked={revoked}) | Reason: {clean_reason}",
        actor_user_id=actor.id,
        company_id=target.company_id,
        target_user_id=target.id,
        severity="SECURITY",
        request=request,
    )
    create_notification(
        db,
        title="Account Suspended",
        message=f"Your account has been suspended by an administrator. Reason: {clean_reason}",
        notification_type="SECURITY",
        user_id=target.id,
        company_id=target.company_id,
    )
    db.commit()
    if target.company_id:
        face_engine.invalidate_company_cache(target.company_id)
    return {
        "user_id": target.id,
        "account_status": target.account_status,
        "approval_status": target.approval_status,
        "is_active": False,
        "sessions_revoked": revoked,
        "message": f"{target.full_name} suspended and active sessions revoked.",
    }


def deactivate_user_account(
    db: Session,
    *,
    actor: User,
    target_user_id: int,
    reason: str,
    deactivation_category: Optional[str] = "Resigned",
    scoped_company_id: Optional[int] = None,
    request: Optional[Request] = None,
) -> dict:
    """Deactivate resigned/retired/completed intern account while preserving historical attendance records."""
    clean_reason = (reason or "").strip()[:255]
    if len(clean_reason) < 3:
        raise HTTPException(status_code=400, detail="Provide a valid deactivation reason (min 3 characters).")
    target = _load_lifecycle_target(db, actor=actor, target_user_id=target_user_id, scoped_company_id=scoped_company_id, request=request)
    if target.role == "Company_Admin":
        if count_active_company_admins(db, target.company_id, exclude_user_id=target.id) < 1:
            raise HTTPException(status_code=400, detail="Cannot deactivate the last active Company Admin without ownership transfer.")
    target.account_status = "Inactive"
    target.is_active = False
    target.employment_status = "Exited"
    target.exit_date = target.exit_date or _utc_now().date()
    target.exit_reason = f"[{deactivation_category or 'Other'}] {clean_reason}"[:255]
    revoked = revoke_all_user_sessions(db, target.id)
    log_audit(
        db,
        action="ACCOUNT_DEACTIVATED",
        details=f"Deactivated {target.email} ({deactivation_category}) | sessions_revoked={revoked} | Attendance preserved | Reason: {clean_reason}",
        actor_user_id=actor.id,
        company_id=target.company_id,
        target_user_id=target.id,
        severity="WARNING",
        request=request,
    )
    db.commit()
    if target.company_id:
        face_engine.invalidate_company_cache(target.company_id)
    return {
        "user_id": target.id,
        "account_status": target.account_status,
        "is_active": False,
        "sessions_revoked": revoked,
        "attendance_preserved": True,
        "message": f"{target.full_name} deactivated ({deactivation_category}); historical attendance preserved.",
    }


def reactivate_user_account(
    db: Session,
    *,
    actor: User,
    target_user_id: int,
    reason: str,
    scoped_company_id: Optional[int] = None,
    request: Optional[Request] = None,
) -> dict:
    clean_reason = (reason or "").strip()[:255]
    if len(clean_reason) < 3:
        raise HTTPException(status_code=400, detail="Provide a valid reactivation reason (min 3 characters).")
    target = _load_lifecycle_target(db, actor=actor, target_user_id=target_user_id, scoped_company_id=scoped_company_id, request=request)
    target.approval_status = "Approved"
    target.account_status = "Active"
    target.is_active = True
    target.employment_status = "Active"
    target.login_attempts = 0
    target.lockout_until = None
    log_audit(
        db,
        action="ACCOUNT_REACTIVATED",
        details=f"Reactivated {target.email} | Reason: {clean_reason}",
        actor_user_id=actor.id,
        company_id=target.company_id,
        target_user_id=target.id,
        severity="INFO",
        request=request,
    )
    create_notification(
        db,
        title="Account Reactivated",
        message=f"Your account has been reactivated by an administrator. Note: {clean_reason}",
        notification_type="APPROVAL",
        user_id=target.id,
        company_id=target.company_id,
    )
    db.commit()
    if target.company_id:
        face_engine.invalidate_company_cache(target.company_id)
    return {
        "user_id": target.id,
        "account_status": target.account_status,
        "approval_status": target.approval_status,
        "is_active": True,
        "message": f"{target.full_name} reactivated.",
    }
