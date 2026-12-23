"""Authentication, CAPTCHA, 3-step registration with 5-pose enrollment, and profile management."""
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Optional
import jwt
import numpy as np
from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.db import get_db
from backend.database.models import (
    AttendanceRule,
    Company,
    CompanyMembership,
    FaceEmbedding,
    Notification,
    PasswordResetToken,
    RoleConversionLog,
    Shift,
    SystemSetting,
    User,
    UserSession,
    derive_account_status,
)
from backend.schemas.schemas import (
    ChangePasswordRequest,
    CompanyLookupRequest,
    CompanyRegisterRequest,
    CompanyResendVerifyRequest,
    CompanyVerifyActivateRequest,
    EnrollmentFrameRequest,
    ForgotPasswordRequest,
    IndividualRegisterRequest,
    LoginRequest,
    MfaEnableRequest,
    ProfileUpdateRequest,
    ReEnrollRequest,
    RecoveryAssistRequest,
    RecoveryChallengeRequest,
    RecoveryInitRequest,
    RecoveryResetPasswordRequest,
    RecoveryVerifyFaceRequest,
    RefreshRequest,
    ResetPasswordRequest,
    SecondaryPinUpdateRequest,
    VerifyEmailRequest,
)
from backend.security.auth import (
    create_session_tokens,
    generate_mfa_secret,
    get_active_company_id,
    get_client_ip,
    get_current_user,
    get_mfa_provisioning_uri,
    hash_password,
    hash_token,
    password_needs_rehash,
    revoke_all_user_sessions,
    revoke_dashboard_auth_token,
    revoke_session_by_jti,
    rotate_refresh_session,
    validate_password_strength,
    verify_mfa_code,
    verify_password,
)
from backend.security.crypto import (
    decrypt_embedding,
    decrypt_secret,
    encrypt_embedding,
    encrypt_secret,
)
from backend.security.rate_limit import limit_auth_requests, limit_enrollment_frame_requests, rate_limiter
from backend.services.audit_service import log_audit
from backend.services.captcha_service import create_captcha, verify_and_consume_captcha
from backend.services.common_face_scanner import get_scanner_engine_status, scan_enrollment_pose
from backend.services.enrollment_session import (
    POSE_GUIDANCE,
    POSE_SEQUENCE,
    enrollment_store,
)
from backend.services.face_engine import (
    FaceEngineUnavailableError,
    FaceQualityError,
    face_engine,
)
from backend.services.notification_service import create_notification, send_email
from backend.services.profile_image_service import (
    delete_user_profile_image,
    prepare_front_scan_profile_image,
    read_user_profile_image_bytes,
    save_user_profile_image,
    user_profile_image_meta,
)
from backend.services.twin_verification_service import hash_secondary_pin

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _get_bool_setting(db: Session, key: str, default: bool = False) -> bool:
    row = db.query(SystemSetting).filter(SystemSetting.setting_key == key).first()
    if not row:
        return default
    return row.setting_value.strip().lower() in ("true", "1", "yes")


def _generate_company_code(company_name: str, db: Session) -> str:
    prefix = "".join(ch for ch in company_name.upper() if ch.isalnum())[:4] or "CMP"
    for _ in range(10):
        code = f"{prefix}-{secrets.token_hex(3).upper()}"
        if not db.query(Company).filter(Company.company_code == code).first():
            return code
    return f"CMP-{secrets.token_hex(4).upper()}"


def _generate_employee_code(company_id: Optional[int], db: Session) -> str:
    tag = f"C{company_id}" if company_id else "IND"
    for _ in range(10):
        code = f"{tag}-{secrets.token_hex(3).upper()}"
        if not db.query(User).filter(User.employee_code == code).first():
            return code
    return f"EMP-{secrets.token_hex(4).upper()}"


def _check_duplicate_face(db: Session, new_embedding: np.ndarray, exclude_user_id: Optional[int] = None) -> Optional[int]:
    q = db.query(FaceEmbedding).filter(
        FaceEmbedding.pose_label == "aggregate",
        FaceEmbedding.status == "Active",
    )
    if exclude_user_id is not None:
        q = q.filter(FaceEmbedding.user_id != exclude_user_id)
    for row in q.all():
        try:
            existing_vec = decrypt_embedding(row.embedding_encrypted, row.embedding_dim)
            sim = face_engine.cosine_similarity(new_embedding, existing_vec)
            if sim >= settings.FACE_DUPLICATE_THRESHOLD:
                return row.user_id
        except Exception:
            continue
    return None


def _save_embeddings(
    db: Session,
    user_id: int,
    company_id: Optional[int],
    pose_results: dict[str, dict],
    aggregate: np.ndarray,
) -> None:
    expires = _utc_now() + timedelta(days=settings.BIOMETRIC_RETENTION_DAYS)
    model_name = next(iter(pose_results.values()))["model_name"]
    for pose, info in pose_results.items():
        db.add(
            FaceEmbedding(
                user_id=user_id,
                company_id=company_id,
                pose_label=pose,
                embedding_dim=info["dim"],
                embedding_encrypted=encrypt_embedding(info["embedding"]),
                model_name=info["model_name"],
                quality_score=float(info["blur_score"]),
                status="Active",
                expires_at=expires,
            )
        )
    db.add(
        FaceEmbedding(
            user_id=user_id,
            company_id=company_id,
            pose_label="aggregate",
            embedding_dim=int(aggregate.size),
            embedding_encrypted=encrypt_embedding(aggregate),
            model_name=model_name,
            quality_score=None,
            status="Active",
            expires_at=expires,
        )
    )
    if company_id is not None:
        face_engine.invalidate_company_cache(company_id)


@router.get("/captcha")
def get_captcha(request: Request, db: Session = Depends(get_db)):
    limit_auth_requests(request)
    return create_captcha(db)


@router.post("/enrollment/init")
def init_live_enrollment(request: Request):
    """Initialize a server-side 5-pose live face enrollment session."""
    limit_auth_requests(request)
    cv_status = get_scanner_engine_status()
    if not cv_status.get("recognition_ready"):
        detail = (cv_status.get("insightface_arcface") or {}).get("detail", "InsightFace/ArcFace not loaded.")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)
    sess = enrollment_store.create()
    return {
        "enrollment_token": sess.token,
        "poses": list(POSE_SEQUENCE),
        "guidance": POSE_GUIDANCE,
        "current_pose": POSE_SEQUENCE[0],
        "current_guidance": POSE_GUIDANCE[POSE_SEQUENCE[0]],
    }


@router.post("/enrollment/frame")
def process_live_enrollment_frame(
    payload: EnrollmentFrameRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Process a single live browser camera frame in memory:
    - Detect single face & visibility
    - Assess blur & lighting
    - Verify guided head pose (MediaPipe)
    - Verify passive liveness
    - Generate normalized 512-D ArcFace embedding
    - Check duplicate face against active enrolled templates
    - Never returns embeddings or saves raw photos
    """
    limit_enrollment_frame_requests(request)
    try:
        return scan_enrollment_pose(
            db,
            enrollment_token=payload.enrollment_token,
            pose_label=payload.pose_label,
            image_base64=payload.image_base64,
            duplicate_checker=_check_duplicate_face,
        )
    except FaceEngineUnavailableError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    except FaceQualityError as exc:
        if settings.APP_ENV != "production" and exc.metadata.get("diagnostics"):
            from fastapi.responses import JSONResponse
            return JSONResponse(
                status_code=400,
                content={
                    "detail": str(exc),
                    "decision": exc.decision,
                    "category": exc.category,
                    "face_box": exc.metadata.get("face_box"),
                    "diagnostics": exc.metadata.get("diagnostics"),
                },
            )
        raise HTTPException(status_code=400, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        if str(exc) == "DUPLICATE_FACE":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Duplicate face detected: this face is already enrolled with another account.",
            )
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/enrollment/status")
def get_my_enrollment_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return authenticated user's biometric enrollment metadata (never raw vectors)."""
    rows = (
        db.query(FaceEmbedding)
        .filter(FaceEmbedding.user_id == current_user.id)
        .order_by(FaceEmbedding.created_at.asc())
        .all()
    )
    return {
        "user_id": current_user.id,
        "face_enrolled": bool(current_user.face_enrolled),
        "biometric_consent": bool(current_user.biometric_consent),
        "last_face_update": current_user.last_face_update.isoformat() if current_user.last_face_update else None,
        "templates": [
            {
                "id": r.id,
                "pose_label": r.pose_label,
                "embedding_dim": r.embedding_dim,
                "model_name": r.model_name,
                "quality_score": r.quality_score,
                "status": r.status,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            }
            for r in rows
        ],
    }


@router.delete("/enrollment")
def withdraw_my_biometric_enrollment(
    request: Request,
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Allow authenticated user to permanently delete their stored biometric templates after password confirmation."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Confirm your current password via X-Confirm-Password to delete biometric templates.",
        )
    deleted = db.query(FaceEmbedding).filter(FaceEmbedding.user_id == current_user.id).delete(synchronize_session=False)
    current_user.face_enrolled = False
    current_user.biometric_consent = False
    current_user.last_face_update = None
    log_audit(
        db,
        action="BIOMETRIC_DELETED",
        details=f"User withdrew consent and deleted {deleted} biometric templates",
        actor_user_id=current_user.id,
        company_id=current_user.company_id,
        target_user_id=current_user.id,
        severity="SECURITY",
        request=request,
    )
    db.commit()
    if current_user.company_id:
        face_engine.invalidate_company_cache(current_user.company_id)
    return {"message": "Your biometric templates have been permanently deleted.", "deleted_count": int(deleted)}


@router.post("/enrollment/re-enroll")
def re_enroll_biometrics(
    payload: ReEnrollRequest,
    request: Request,
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Securely re-enroll 5-pose biometric embeddings after password confirmation."""
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Confirm your current password via X-Confirm-Password before re-enrolling biometrics.",
        )
    if not payload.biometric_consent:
        raise HTTPException(status_code=400, detail="Explicit biometric processing consent is required.")

    try:
        pose_results, agg, front_photo_bytes = enrollment_store.consume_with_photo(payload.enrollment_token)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    dup_uid = _check_duplicate_face(db, agg, exclude_user_id=current_user.id)
    if dup_uid is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate face detected: matching biometric template belongs to another account.",
        )

    # Remove old biometric templates before writing fresh encrypted embeddings
    db.query(FaceEmbedding).filter(FaceEmbedding.user_id == current_user.id).delete(synchronize_session=False)
    db.flush()
    _save_embeddings(db, current_user.id, current_user.company_id, pose_results, agg)
    current_user.face_enrolled = True
    current_user.biometric_consent = True
    current_user.biometric_consent_at = _utc_now()
    current_user.last_face_update = _utc_now()
    if getattr(payload, "profile_photo_consent", False) and front_photo_bytes:
        save_user_profile_image(db, current_user, front_photo_bytes, is_initial_scan=True, actor=current_user, request=request)
    front_photo_bytes = None
    log_audit(
        db,
        action="BIOMETRIC_REENROLLED",
        details="User completed 5-pose biometric re-enrollment",
        actor_user_id=current_user.id,
        company_id=current_user.company_id,
        target_user_id=current_user.id,
        severity="SECURITY",
        request=request,
    )
    db.commit()
    return {"message": "Biometric re-enrollment completed successfully."}


@router.post("/companies-for-email")
def get_companies_for_email(
    payload: CompanyLookupRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Returns companies associated with an authorized Company account email
    for the Company Login dropdown (never dumps all companies arbitrarily).
    """
    limit_auth_requests(request)
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if not user or user.role != "Company_Admin":
        return {"companies": []}

    memberships = (
        db.query(CompanyMembership, Company)
        .join(Company, Company.id == CompanyMembership.company_id)
        .filter(
            CompanyMembership.user_id == user.id,
            CompanyMembership.is_active == True,
            CompanyMembership.membership_role == "Company_Admin",
            Company.status == "Approved",
        )
        .all()
    )
    results = [{"id": c.id, "company_name": c.company_name} for _, c in memberships]
    if user.company_id:
        c = db.query(Company).filter(
            Company.id == user.company_id,
            Company.status == "Approved",
            Company.verification_status == "Verified",
        ).first()
        if c and not any(r["id"] == c.id for r in results):
            results.append({"id": c.id, "company_name": c.company_name})
    return {"companies": results}


@router.post("/register/guest", status_code=status.HTTP_201_CREATED)
@router.post("/register/individual", status_code=status.HTTP_201_CREATED)
def register_individual(
    payload: IndividualRegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    limit_auth_requests(request)
    if not payload.terms_accepted:
        raise HTTPException(status_code=400, detail="You must accept the Terms & Conditions.")
    if not payload.biometric_consent:
        raise HTTPException(status_code=400, detail="Explicit consent for biometric processing is required.")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Password and Confirm Password do not match.")
    ok, _, issues = validate_password_strength(payload.password, min_length=12)
    if not ok:
        raise HTTPException(status_code=400, detail="Password requires 12+ chars: " + " ".join(issues))

    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    company = db.query(Company).filter(
        Company.id == payload.company_id,
        Company.status == "Approved",
        Company.verification_status == "Verified",
    ).first()
    if not company:
        raise HTTPException(status_code=400, detail="Selected company is not verified/active or was not found.")

    try:
        pose_results, agg, front_photo_bytes = enrollment_store.consume_with_photo(payload.enrollment_token)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    dup_uid = _check_duplicate_face(db, agg)
    if dup_uid is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A face matching these biometric features is already registered in the system.",
        )

    # Pending Registration state: approval_status="Pending", is_active=False, role="Guest"
    # Approval activates the Guest account (is_active=True, role="Guest") until Admin promotes to User/Developer.
    approval_status = "Pending"

    full_phone = f"{payload.country_code.strip()} {payload.phone_number.strip()}".strip()
    verify_tok = secrets.token_urlsafe(32)
    user = User(
        employee_code=_generate_employee_code(company.id if company else None, db),
        full_name=payload.full_name.strip(),
        email=email,
        phone_number=full_phone,
        password_hash=hash_password(payload.password),
        role="Guest",  # NEVER allow self-selecting privileged or employee roles
        account_type="Individual",
        registration_type="User",
        company_id=company.id,
        employment_status="Onboarding",
        approval_status=approval_status,
        account_status="Pending",
        email_verified=False,
        email_verification_token_hash=hash_token(verify_tok),
        email_verification_expires_at=_utc_now() + timedelta(hours=24),
        is_active=False,
        biometric_consent=True,
        biometric_consent_at=_utc_now(),
        terms_accepted=True,
        face_enrolled=True,
        last_face_update=_utc_now(),
    )
    db.add(user)
    db.flush()

    if company:
        db.add(
            CompanyMembership(
                user_id=user.id,
                company_id=company.id,
                membership_role="Guest",
                is_primary=True,
                is_active=True,
            )
        )

    _save_embeddings(db, user.id, company.id if company else None, pose_results, agg)
    if payload.profile_photo_consent and front_photo_bytes:
        save_user_profile_image(db, user, front_photo_bytes, is_initial_scan=True, actor=user, request=request)
    front_photo_bytes = None
    log_audit(
        db,
        action="GUEST_REGISTERED",
        details=f"Guest registered ({email}, source={payload.registration_source}), status={approval_status}",
        actor_user_id=user.id,
        company_id=company.id if company else None,
        target_user_id=user.id,
        request=request,
    )
    if company:
        create_notification(
            db,
            title="New Guest Registration",
            message=f"{user.full_name} ({user.email}) registered as Guest and awaits Admin or Company Admin role assignment.",
            notification_type="APPROVAL",
            company_id=company.id,
        )
    db.commit()

    send_email(
        email,
        "Face AI Attendance System — Guest Registration Received",
        f"Hello {user.full_name},\n\nYour Guest account has been created with status: {approval_status}.\n"
        f"Employee Code: {user.employee_code}\n"
        f"Email verification token (valid 24h): {verify_tok}\n\n"
        "An Admin or Company Admin will review and assign your role shortly.",
    )
    return {
        "user_id": user.id,
        "employee_code": user.employee_code,
        "role": "Guest",
        "approval_status": approval_status,
        "company_id": company.id if company else None,
        "message": "Guest registration completed! Your account is pending Admin or Company Admin approval and role assignment.",
    }


@router.post("/register/company", status_code=status.HTTP_201_CREATED)
def register_company(
    payload: CompanyRegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    limit_auth_requests(request)
    if not payload.terms_accepted:
        raise HTTPException(status_code=400, detail="You must accept the Terms & Conditions.")
    if not payload.biometric_consent:
        raise HTTPException(status_code=400, detail="Explicit consent for biometric processing is required.")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Password and Confirm Password do not match.")
    ok, _, issues = validate_password_strength(payload.password, min_length=12)
    if not ok:
        raise HTTPException(status_code=400, detail="Password requires 12+ chars: " + " ".join(issues))

    admin_email = payload.email.strip().lower()
    official_email = (payload.company_email or payload.email).strip().lower()
    company_name = payload.company_name.strip()
    company_address = payload.company_address.strip()
    company_phone_raw = (payload.company_phone or payload.phone_number).strip()
    if len(company_phone_raw) < 6:
        raise HTTPException(status_code=400, detail="Please provide a valid company contact number.")

    if db.query(User).filter(User.email == admin_email).first():
        raise HTTPException(status_code=409, detail="An account with this personal email already exists.")
    if db.query(Company).filter(
        (Company.email == official_email) | (Company.official_email == official_email)
    ).first():
        raise HTTPException(status_code=409, detail="A company with this official email is already registered.")
    if db.query(Company).filter(func.lower(Company.company_name) == company_name.lower()).first():
        raise HTTPException(status_code=409, detail="A company with this name is already registered.")

    try:
        pose_results, agg, front_photo_bytes = enrollment_store.consume_with_photo(payload.enrollment_token)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    dup_uid = _check_duplicate_face(db, agg)
    if dup_uid is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A face matching these biometric features is already registered in the system.",
        )

    # New company registrations start in Pending Verification until authorized verification & activation.
    # Neither Company_Admin permissions nor scanner access are granted until verification completes.
    now_ts = _utc_now()
    full_phone = f"{payload.country_code.strip()} {payload.phone_number.strip()}".strip()
    full_comp_phone = (
        company_phone_raw
        if company_phone_raw.startswith("+")
        else f"{payload.country_code.strip()} {company_phone_raw}".strip()
    )
    verify_tok = secrets.token_urlsafe(24)

    company = Company(
        company_name=company_name,
        company_code=_generate_company_code(company_name, db),
        contact_person_name=payload.contact_person_name.strip(),
        email=official_email,
        official_email=official_email,
        phone_number=full_comp_phone,
        address=company_address,
        status="Pending",
        verification_status="Pending",
        verification_token_hash=hash_token(verify_tok),
        verification_expires_at=now_ts + timedelta(hours=24),
        timezone=settings.TIMEZONE,
        scanner_enabled=False,
    )
    db.add(company)
    db.flush()

    sh, sm = [int(x) for x in settings.DEFAULT_SHIFT_START.split(":")]
    eh, em = [int(x) for x in settings.DEFAULT_SHIFT_END.split(":")]
    from datetime import time as dt_time
    default_shift = Shift(
        company_id=company.id,
        shift_name="General Shift",
        start_time=dt_time(sh, sm),
        end_time=dt_time(eh, em),
        grace_period_minutes=settings.DEFAULT_GRACE_MINUTES,
        early_departure_minutes=settings.DEFAULT_GRACE_MINUTES,
        min_working_hours=8.0,
        half_day_hours=4.0,
        crosses_midnight=False,
        is_default=True,
        is_active=True,
    )
    db.add(default_shift)
    db.flush()

    db.add(
        AttendanceRule(
            company_id=company.id,
            rule_name=f"{company.company_name} Standard Rule",
            shift_start_time=dt_time(sh, sm),
            shift_end_time=dt_time(eh, em),
            grace_period_minutes=settings.DEFAULT_GRACE_MINUTES,
            early_departure_minutes=settings.DEFAULT_GRACE_MINUTES,
            min_working_hours=8.0,
            crosses_midnight=False,
            allow_multiple_stays=True,
            leave_credit_points=settings.DEFAULT_LEAVE_CREDIT_POINTS,
            rule_description="First scan marks Check-In. Subsequent scan prompts LEAVE or STAY confirmation.",
        )
    )

    owner = User(
        employee_code=_generate_employee_code(company.id, db),
        full_name=payload.contact_person_name.strip(),
        email=admin_email,
        phone_number=full_phone,
        password_hash=hash_password(payload.password),
        role="Guest",  # Elevated to Company_Admin ONLY after company verification & activation
        account_type="Individual",
        registration_type="Company",
        company_id=company.id,
        shift_id=default_shift.id,
        department="Administration",
        employment_status="Onboarding",
        approval_status="Pending",
        account_status="Pending",
        email_verified=False,
        email_verification_token_hash=hash_token(verify_tok),
        email_verification_expires_at=now_ts + timedelta(hours=24),
        is_active=False,
        biometric_consent=True,
        biometric_consent_at=now_ts,
        terms_accepted=True,
        face_enrolled=True,
        last_face_update=now_ts,
    )
    db.add(owner)
    db.flush()

    db.add(
        CompanyMembership(
            user_id=owner.id,
            company_id=company.id,
            membership_role="Guest",
            is_primary=True,
            is_active=False,
        )
    )
    _save_embeddings(db, owner.id, company.id, pose_results, agg)
    if payload.profile_photo_consent and front_photo_bytes:
        save_user_profile_image(db, owner, front_photo_bytes, is_initial_scan=True, actor=owner, request=request)
    front_photo_bytes = None
    log_audit(
        db,
        action="COMPANY_REGISTRATION_PENDING",
        details=f"Pending company '{company.company_name}' ({company.company_code}) registered with applicant {admin_email}",
        actor_user_id=owner.id,
        company_id=company.id,
        target_user_id=owner.id,
        request=request,
    )
    db.commit()

    send_email(
        official_email,
        "Face AI Attendance System — Company Verification Token",
        f"Hello {owner.full_name},\n\nCompany '{company.company_name}' ({company.company_code}) is Pending Verification.\n"
        f"Verification Token (valid 24h): {verify_tok}\n",
    )
    if admin_email != official_email:
        send_email(
            admin_email,
            "Face AI Attendance System — Company Admin Verification Token",
            f"Hello {owner.full_name},\n\nComplete company verification for '{company.company_name}' using token:\n{verify_tok}\n",
        )

    resp = {
        "company_id": company.id,
        "company_code": company.company_code,
        "user_id": owner.id,
        "registration_type": "Company",
        "company_status": "Pending",
        "verification_status": "Pending",
        "approval_status": "Pending",
        "account_status": "Pending",
        "registered_at": now_ts.isoformat(),
        "message": "Company registration submitted as Pending Verification. Complete verification to activate your company and Company Admin account.",
    }
    if settings.APP_ENV in ("development", "test") and not settings.smtp_configured:
        resp["verification_token"] = verify_tok
    return resp


@router.post("/company-registration/verify-activate")
def verify_and_activate_company(
    payload: CompanyVerifyActivateRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Atomically verify a pending company registration and activate the company + first Company Admin.
    Assigns Company_Admin role ONLY to the verified initial Company registration applicant.
    """
    limit_auth_requests(request)
    now_ts = _utc_now()
    company = db.query(Company).filter(Company.id == payload.company_id).with_for_update().first()
    if not company:
        raise HTTPException(status_code=404, detail="Company registration not found.")
    if company.status in ("Suspended", "Rejected"):
        raise HTTPException(status_code=403, detail=f"Company registration is {company.status.lower()} and cannot be activated.")
    if company.status == "Approved" and company.verification_status == "Verified":
        raise HTTPException(status_code=409, detail="Company is already verified and active.")

    admin_email = payload.email.strip().lower()
    applicant = (
        db.query(User)
        .filter(
            User.company_id == company.id,
            User.email == admin_email,
            User.registration_type == "Company",
        )
        .with_for_update()
        .first()
    )
    if not applicant:
        raise HTTPException(status_code=403, detail="Only the verified initial Company registration applicant may activate this company.")

    tok_hash = hash_token(payload.verification_token.strip())
    if (
        not company.verification_token_hash
        or not secrets.compare_digest(company.verification_token_hash, tok_hash)
        or not company.verification_expires_at
        or company.verification_expires_at < now_ts
    ):
        log_audit(
            db,
            action="COMPANY_VERIFICATION_FAILED",
            details="Invalid or expired company verification token",
            actor_user_id=applicant.id,
            company_id=company.id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=400, detail="Invalid or expired company verification token.")

    if payload.password is not None and not verify_password(payload.password, applicant.password_hash):
        raise HTTPException(status_code=401, detail="Applicant personal password verification failed.")

    emb_cnt = (
        db.query(func.count(FaceEmbedding.id))
        .filter(FaceEmbedding.user_id == applicant.id, FaceEmbedding.status == "Active")
        .scalar()
        or 0
    )
    if not applicant.face_enrolled or emb_cnt < 1:
        raise HTTPException(status_code=400, detail="Biometric face enrollment verification missing for initial Company Admin.")

    # Atomic activation of both Company and initial Company_Admin
    prev_role = applicant.role
    company.status = "Approved"
    company.verification_status = "Verified"
    company.verified_at = now_ts
    company.activated_at = now_ts
    company.approved_at = now_ts
    company.scanner_enabled = True
    company.verification_token_hash = None
    company.verification_expires_at = None

    applicant.role = "Company_Admin"
    applicant.account_type = "Company"
    applicant.approval_status = "Approved"
    applicant.account_status = "Active"
    applicant.is_active = True
    applicant.email_verified = True
    applicant.email_verification_token_hash = None
    applicant.email_verification_expires_at = None
    applicant.approved_at = now_ts
    applicant.approved_by = applicant.id
    applicant.employment_status = "Active"

    mem = (
        db.query(CompanyMembership)
        .filter(CompanyMembership.user_id == applicant.id, CompanyMembership.company_id == company.id)
        .first()
    )
    if mem:
        mem.membership_role = "Company_Admin"
        mem.is_primary = True
        mem.is_active = True
    else:
        db.add(CompanyMembership(user_id=applicant.id, company_id=company.id, membership_role="Company_Admin", is_primary=True, is_active=True))

    db.add(
        RoleConversionLog(
            target_user_id=applicant.id,
            company_id=company.id,
            actor_user_id=applicant.id,
            actor_role="System",
            previous_role=prev_role,
            new_role="Company_Admin",
            reason="Company registration verified & initial Company Admin activated",
            operation_status="SUCCESS",
        )
    )
    log_audit(
        db,
        action="COMPANY_VERIFIED_AND_ACTIVATED",
        details=f"Company '{company.company_name}' ({company.company_code}) verified & activated; Company_Admin assigned to {applicant.email}",
        actor_user_id=applicant.id,
        company_id=company.id,
        target_user_id=applicant.id,
        severity="SECURITY",
        request=request,
    )
    db.commit()
    face_engine.invalidate_company_cache(company.id)

    return {
        "company_id": company.id,
        "company_code": company.company_code,
        "company_name": company.company_name,
        "company_status": company.status,
        "verification_status": company.verification_status,
        "user_id": applicant.id,
        "email": applicant.email,
        "role": applicant.role,
        "account_status": applicant.account_status,
        "activated_at": now_ts.isoformat(),
        "message": "Company verified and activated! You are now assigned Company Admin. Sign in via Company Login.",
    }


@router.post("/company-registration/resend-token")
def resend_company_verification_token(
    payload: CompanyResendVerifyRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    limit_auth_requests(request)
    company = db.query(Company).filter(Company.id == payload.company_id, Company.status == "Pending").first()
    if not company:
        return {"message": "If a pending company registration matches, a verification token has been issued."}
    applicant = (
        db.query(User)
        .filter(User.company_id == company.id, User.email == payload.email.strip().lower(), User.registration_type == "Company")
        .first()
    )
    if applicant:
        tok = secrets.token_urlsafe(24)
        company.verification_token_hash = hash_token(tok)
        company.verification_expires_at = _utc_now() + timedelta(hours=24)
        db.commit()
        send_email(
            company.official_email or company.email,
            "Face AI Attendance System — Company Verification Token",
            f"Verification Token: {tok}",
        )
        if settings.APP_ENV in ("development", "test") and not settings.smtp_configured:
            return {"message": "Verification token re-issued.", "verification_token": tok}
    return {"message": "If a pending company registration matches, a verification token has been issued."}


def _set_auth_cookies(response: Response, refresh_token: str, csrf_token: str) -> None:
    max_age = settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400
    response.set_cookie(
        key="fa_refresh",
        value=refresh_token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        path="/auth",
    )
    response.set_cookie(
        key="fa_csrf",
        value=csrf_token,
        max_age=max_age,
        httponly=False,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie("fa_refresh", path="/auth")
    response.delete_cookie("fa_csrf", path="/")


@router.post("/login")
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    limit_auth_requests(request)
    if not verify_and_consume_captcha(db, payload.captcha_key, payload.captcha_answer):
        raise HTTPException(status_code=400, detail="Invalid or expired CAPTCHA answer. Please try again.")

    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    if not user:
        log_audit(db, action="LOGIN_FAILED", details=f"Unknown email attempted: {email}", severity="SECURITY", request=request)
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    now = _utc_now()
    if user.lockout_until and user.lockout_until > now:
        mins = max(1, int((user.lockout_until - now).total_seconds() // 60) + 1)
        raise HTTPException(status_code=423, detail=f"Account temporarily locked due to repeated failures. Retry in {mins} min.")

    if not verify_password(payload.password, user.password_hash):
        user.login_attempts = (user.login_attempts or 0) + 1
        ip = get_client_ip(request)
        if user.login_attempts >= settings.MAX_LOGIN_ATTEMPTS:
            user.lockout_until = now + timedelta(minutes=settings.LOCKOUT_MINUTES)
            log_audit(db, action="ACCOUNT_LOCKED", details=f"Locked {email} after failed attempts", actor_user_id=user.id, company_id=user.company_id, severity="SECURITY", request=request)
            create_notification(
                db,
                title="Security Alert: Account Temporarily Locked",
                message=f"Multiple failed sign-in attempts from IP {ip} locked your account for {settings.LOCKOUT_MINUTES} minutes.",
                notification_type="SECURITY",
                user_id=user.id,
                company_id=user.company_id,
            )
            send_email(email, "Security Alert — Account Locked", f"Multiple failed logins from IP {ip} locked your account.")
        else:
            log_audit(db, action="LOGIN_FAILED", details=f"Wrong password for {email}", actor_user_id=user.id, company_id=user.company_id, severity="WARNING", request=request)
            if user.login_attempts >= 3:
                create_notification(
                    db,
                    title="Suspicious Login Activity",
                    message=f"{user.login_attempts} failed sign-in attempts were detected from IP {ip}.",
                    notification_type="SECURITY",
                    user_id=user.id,
                    company_id=user.company_id,
                )
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    # Transparently upgrade legacy bcrypt hashes to Argon2id on valid login
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)

    eff_acct_status = getattr(user, "account_status", None)
    if user.approval_status == "Pending" or eff_acct_status == "Pending":
        raise HTTPException(status_code=403, detail="Your account is pending administrator approval.")
    if user.approval_status in ("Rejected", "Suspended") or eff_acct_status in ("Rejected", "Suspended"):
        st_lbl = eff_acct_status if eff_acct_status in ("Rejected", "Suspended") else user.approval_status
        raise HTTPException(status_code=403, detail=f"Your account status is '{st_lbl}'. Contact support.")
    if not user.is_active or eff_acct_status == "Inactive":
        raise HTTPException(status_code=403, detail="This account has been deactivated.")
    if settings.REQUIRE_EMAIL_VERIFICATION and not user.email_verified:
        raise HTTPException(status_code=403, detail="Please verify your email address before signing in.")

    # Optional MFA for MFA-enabled accounts
    if user.mfa_enabled and user.mfa_secret_encrypted:
        if not payload.mfa_code:
            raise HTTPException(status_code=401, detail="MFA_REQUIRED")
        secret = decrypt_secret(user.mfa_secret_encrypted)
        if not verify_mfa_code(secret, payload.mfa_code):
            user.login_attempts = (user.login_attempts or 0) + 1
            if user.login_attempts >= settings.MAX_LOGIN_ATTEMPTS:
                user.lockout_until = _utc_now() + timedelta(minutes=settings.LOCKOUT_MINUTES)
            ip = get_client_ip(request)
            log_audit(db, action="MFA_FAILED", details=f"Invalid MFA code for {email}", actor_user_id=user.id, company_id=user.company_id, severity="SECURITY", request=request)
            create_notification(
                db,
                title="Security Alert: Failed MFA Attempt",
                message=f"An invalid authenticator MFA code was entered from IP {ip}.",
                notification_type="SECURITY",
                user_id=user.id,
                company_id=user.company_id,
            )
            db.commit()
            raise HTTPException(status_code=401, detail="Invalid authenticator MFA code.")

    active_company_id: Optional[int] = user.company_id
    company_name: Optional[str] = None

    if payload.account_type == "Company":
        # STRICT SEPARATION: Company Login ONLY authenticates Company_Admin
        if user.role != "Company_Admin":
            log_audit(
                db,
                action="COMPANY_LOGIN_DENIED",
                details=f"Non-Company_Admin ({user.role}) attempted Company Login",
                actor_user_id=user.id,
                severity="SECURITY",
                request=request,
            )
            db.commit()
            raise HTTPException(
                status_code=403,
                detail="Only authorized Company Admin accounts may sign in via Company Login.",
            )
        # Never accept frontend-supplied company_id as authorization: retrieve user's DB company_id!
        if not user.company_id:
            raise HTTPException(status_code=403, detail="No company workspace is assigned to this Company Admin account.")
        if payload.company_id is not None and int(payload.company_id) != int(user.company_id):
            log_audit(
                db,
                action="CROSS_COMPANY_LOGIN_DENIED",
                details=f"Rejected mismatched client company_id={payload.company_id} for user company_id={user.company_id}",
                actor_user_id=user.id,
                company_id=user.company_id,
                severity="SECURITY",
                request=request,
            )
            db.commit()
            raise HTTPException(status_code=403, detail="You are not authorized for the selected company.")
        target_cid = int(user.company_id)
        membership = (
            db.query(CompanyMembership)
            .filter(
                CompanyMembership.user_id == user.id,
                CompanyMembership.company_id == target_cid,
                CompanyMembership.is_active == True,
                CompanyMembership.membership_role == "Company_Admin",
            )
            .first()
        )
        if not membership:
            raise HTTPException(status_code=403, detail="You are not authorized for this company.")
        company = db.query(Company).filter(Company.id == target_cid).first()
        if not company:
            raise HTTPException(status_code=403, detail="Assigned company was not found.")
        if company.status in ("Suspended", "Rejected"):
            raise HTTPException(
                status_code=403,
                detail=f"Company is {company.status.lower()}. Contact support.",
            )
        if company.status != "Approved" or getattr(company, "verification_status", "Verified") != "Verified":
            raise HTTPException(status_code=403, detail="Company verification is pending or inactive.")
        active_company_id = company.id
        company_name = company.company_name
    else:
        # Individual login (Guest, User, Premium_User, Developer, Admin)
        if user.role == "Company_Admin":
            raise HTTPException(status_code=403, detail="Company Admin accounts must sign in using Company Login.")
        if user.role == "Guest":
            raise HTTPException(
                status_code=403,
                detail="Your Guest account has not been assigned an active role yet. Contact your Admin or Company Admin.",
            )
        if user.company_id:
            company = db.query(Company).filter(Company.id == user.company_id).first()
            if company and company.status in ("Suspended", "Rejected"):
                raise HTTPException(
                    status_code=403,
                    detail=f"Your company is {company.status.lower()}. Contact your administrator.",
                )
            if company and (company.status != "Approved" or getattr(company, "verification_status", "Verified") != "Verified"):
                raise HTTPException(status_code=403, detail="Company verification is pending or inactive.")
            company_name = company.company_name if company else None

    ip_now = get_client_ip(request)
    ua_now = (request.headers.get("user-agent") or "")[:255]
    had_prior_sessions = db.query(UserSession.id).filter(UserSession.user_id == user.id).first() is not None
    seen_same_device = (
        db.query(UserSession.id)
        .filter(
            UserSession.user_id == user.id,
            UserSession.ip_address == ip_now,
            UserSession.user_agent == ua_now,
        )
        .first()
        is not None
    )

    user.login_attempts = 0
    user.lockout_until = None
    user.last_login_at = now
    tokens = create_session_tokens(
        db=db,
        user=user,
        account_type=payload.account_type,
        company_id=active_company_id,
        request=request,
    )
    if had_prior_sessions and not seen_same_device:
        create_notification(
            db,
            title="New Device Login Detected",
            message=f"Your account was signed into from a new device/IP ({ip_now}). If this wasn't you, revoke the session immediately.",
            notification_type="SECURITY",
            user_id=user.id,
            company_id=active_company_id,
        )
        log_audit(
            db,
            action="NEW_DEVICE_LOGIN",
            details=f"New device/IP login: {ip_now}",
            actor_user_id=user.id,
            company_id=active_company_id,
            target_user_id=user.id,
            severity="SECURITY",
            request=request,
        )
        send_email(
            user.email,
            "Face AI Attendance — New Device Login Alert",
            f"Hello {user.full_name},\n\nA sign-in occurred from a new device or IP ({ip_now}). "
            "If this was not you, revoke your active sessions immediately from Account Settings.",
        )

    log_audit(
        db,
        action="LOGIN_SUCCESS",
        details=f"{payload.account_type} login ({user.role})",
        actor_user_id=user.id,
        company_id=active_company_id,
        target_user_id=user.id,
        request=request,
    )
    db.commit()

    _set_auth_cookies(response, tokens["refresh_token"], tokens["csrf_token"])
    return {
        "access_token": tokens["access_token"],
        "refresh_token": tokens["refresh_token"],
        "csrf_token": tokens["csrf_token"],
        "token_type": "bearer",
        "expires_in_minutes": tokens["expires_in_minutes"],
        "redirect_to": "Dashboard" if user.role in ("Company_Admin", "Admin") else "UserDashboard",
        "user": {
            "id": user.id,
            "employee_code": user.employee_code,
            "full_name": user.full_name,
            "email": user.email,
            "phone_number": user.phone_number,
            "role": user.role,
            "account_type": payload.account_type,
            "company_id": active_company_id,
            "company_name": company_name,
            "department": user.department,
            "designation": getattr(user, "designation", None),
            "employment_status": getattr(user, "employment_status", "Active") or "Active",
            "account_status": derive_account_status(user.approval_status, bool(user.is_active)),
            "approval_status": user.approval_status,
            "face_enrolled": user.face_enrolled,
            "email_verified": bool(user.email_verified),
            "mfa_enabled": bool(user.mfa_enabled),
            "attendance_points": float(user.attendance_points or 0),
            "require_secondary_verification": bool(getattr(user, "require_secondary_verification", False)),
            "has_secondary_pin": bool(getattr(user, "secondary_pin_hash", None)),
            **user_profile_image_meta(user, use_self_url=True),
        },
    }


@router.post("/refresh")
def refresh_session(
    request: Request,
    response: Response,
    payload: Optional[RefreshRequest] = None,
    db: Session = Depends(get_db),
):
    """Rotate refresh token; enforces double-submit CSRF check when cookie-based refresh is used."""
    limit_auth_requests(request)
    raw_refresh = payload.refresh_token if (payload and payload.refresh_token) else None
    if not raw_refresh:
        raw_refresh = request.cookies.get("fa_refresh")
        csrf_cookie = request.cookies.get("fa_csrf")
        csrf_header = request.headers.get("x-csrf-token")
        if not raw_refresh:
            raise HTTPException(status_code=401, detail="Refresh token missing.")
        if not csrf_cookie or not csrf_header or not secrets.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(status_code=403, detail="CSRF verification failed.")

    user, tokens = rotate_refresh_session(db, raw_refresh, request=request)
    log_audit(db, action="TOKEN_REFRESHED", actor_user_id=user.id, company_id=user.company_id, request=request)
    db.commit()
    _set_auth_cookies(response, tokens["refresh_token"], tokens["csrf_token"])
    return {
        "access_token": tokens["access_token"],
        "refresh_token": tokens["refresh_token"],
        "csrf_token": tokens["csrf_token"],
        "token_type": "bearer",
        "expires_in_minutes": tokens["expires_in_minutes"],
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    jti = getattr(current_user, "_token_jti", None)
    revoke_session_by_jti(db, jti)
    revoke_dashboard_auth_token(request.headers.get("x-dashboard-auth"))
    log_audit(
        db,
        action="LOGOUT",
        actor_user_id=current_user.id,
        company_id=get_active_company_id(current_user),
        request=request,
    )
    db.commit()
    _clear_auth_cookies(response)
    return {"message": "Signed out and session revoked."}


@router.post("/logout-all")
def logout_all_sessions(
    request: Request,
    response: Response,
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Confirm your current password via X-Confirm-Password to sign out all devices.",
        )
    count = revoke_all_user_sessions(db, current_user.id)
    log_audit(
        db,
        action="LOGOUT_ALL_SESSIONS",
        details=f"Revoked {count} active sessions",
        actor_user_id=current_user.id,
        company_id=get_active_company_id(current_user),
        severity="SECURITY",
        request=request,
    )
    db.commit()
    _clear_auth_cookies(response)
    return {"message": f"Revoked {count} active session(s).", "revoked_count": count}


@router.get("/sessions")
def list_my_active_sessions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List non-revoked active sessions for device/session management (never exposes tokens)."""
    now = _utc_now()
    current_jti = getattr(current_user, "_token_jti", None)
    rows = (
        db.query(UserSession)
        .filter(
            UserSession.user_id == current_user.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .order_by(UserSession.created_at.desc())
        .all()
    )
    return [
        {
            "id": s.id,
            "account_type": s.account_type,
            "ip_address": s.ip_address,
            "user_agent": s.user_agent,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "last_active_at": s.last_active_at.isoformat() if s.last_active_at else None,
            "expires_at": s.expires_at.isoformat() if s.expires_at else None,
            "is_current": bool(current_jti and s.jti == current_jti),
        }
        for s in rows
    ]


@router.delete("/sessions/{session_id}")
def revoke_my_session(
    session_id: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Revoke a specific device session owned by the authenticated user."""
    sess = (
        db.query(UserSession)
        .filter(UserSession.id == session_id, UserSession.user_id == current_user.id)
        .first()
    )
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found.")
    if sess.revoked_at is None:
        sess.revoked_at = _utc_now()
        log_audit(
            db,
            action="SESSION_REVOKED",
            details=f"User revoked session #{sess.id} (IP: {sess.ip_address})",
            actor_user_id=current_user.id,
            company_id=get_active_company_id(current_user),
            severity="SECURITY",
            request=request,
        )
        db.commit()
    return {"message": "Session revoked successfully."}


@router.get("/notifications")
def list_my_notifications(
    unread_only: bool = Query(default=False),
    category: Optional[str] = Query(default=None),
    limit: int = Query(default=60, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from sqlalchemy import and_, or_

    q = db.query(Notification)
    if current_user.company_id:
        q = q.filter(
            or_(
                Notification.user_id == current_user.id,
                and_(
                    Notification.company_id == current_user.company_id,
                    Notification.user_id.is_(None),
                    Notification.notification_type == "INFO",
                ),
            )
        )
    else:
        q = q.filter(Notification.user_id == current_user.id)
    if unread_only:
        q = q.filter(Notification.is_read == False)
    if category and category.upper() != "ALL":
        q = q.filter(Notification.notification_type == category.upper())
    rows = q.order_by(Notification.created_at.desc()).limit(limit).all()
    return [
        {
            "id": n.id,
            "title": n.title,
            "message": n.message,
            "notification_type": n.notification_type,
            "is_read": bool(n.is_read),
            "created_at": n.created_at.isoformat() if n.created_at else None,
        }
        for n in rows
    ]


@router.post("/notifications/{notification_id}/read")
def mark_single_notification_read(
    notification_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    notif = db.query(Notification).filter(Notification.id == notification_id).first()
    if not notif or (
        notif.user_id != current_user.id
        and not (notif.user_id is None and current_user.company_id and notif.company_id == current_user.company_id)
    ):
        raise HTTPException(status_code=404, detail="Notification not found.")
    if notif.user_id == current_user.id:
        notif.is_read = True
        db.commit()
    return {"id": notif.id, "is_read": True, "message": "Notification marked as read."}


@router.post("/notifications/read-all")
def mark_my_notifications_read(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    db.query(Notification).filter(Notification.user_id == current_user.id, Notification.is_read == False).update(
        {"is_read": True}, synchronize_session=False
    )
    db.commit()
    return {"message": "All notifications marked as read."}


@router.post("/verify-email")
def verify_email(payload: VerifyEmailRequest, request: Request, db: Session = Depends(get_db)):
    limit_auth_requests(request)
    tok_hash = hash_token(payload.token.strip())
    now = _utc_now()
    user = db.query(User).filter(User.email_verification_token_hash == tok_hash).first()
    if not user or not user.email_verification_expires_at or user.email_verification_expires_at < now:
        raise HTTPException(status_code=400, detail="Invalid or expired email verification token.")
    user.email_verified = True
    user.email_verification_token_hash = None
    user.email_verification_expires_at = None
    log_audit(db, action="EMAIL_VERIFIED", actor_user_id=user.id, company_id=user.company_id, request=request)
    db.commit()
    return {"message": "Email address verified successfully."}


@router.post("/resend-verification")
def resend_verification(payload: ForgotPasswordRequest, request: Request, db: Session = Depends(get_db)):
    limit_auth_requests(request)
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if user and not user.email_verified:
        tok = secrets.token_urlsafe(32)
        user.email_verification_token_hash = hash_token(tok)
        user.email_verification_expires_at = _utc_now() + timedelta(hours=24)
        db.commit()
        send_email(email, "Face AI Attendance — Email Verification", f"Your verification token: {tok}")
    return {"message": "If an unverified account matches that email, a verification link/token has been sent."}


@router.post("/mfa/setup")
def mfa_setup(
    x_confirm_password: Optional[str] = Header(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not x_confirm_password or not verify_password(x_confirm_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Confirm your current password via X-Confirm-Password before setting up 2FA.",
        )
    secret = generate_mfa_secret()
    current_user.mfa_secret_encrypted = encrypt_secret(secret)
    db.commit()
    return {
        "secret": secret,
        "otpauth_uri": get_mfa_provisioning_uri(secret, current_user.email),
    }


@router.post("/mfa/enable")
def mfa_enable(
    payload: MfaEnableRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user.mfa_secret_encrypted:
        raise HTTPException(status_code=400, detail="Run MFA setup first.")
    secret = decrypt_secret(current_user.mfa_secret_encrypted)
    if not verify_mfa_code(secret, payload.code):
        raise HTTPException(status_code=400, detail="Invalid authenticator verification code.")
    current_user.mfa_enabled = True
    log_audit(db, action="MFA_ENABLED", actor_user_id=current_user.id, company_id=current_user.company_id, severity="SECURITY", request=request)
    db.commit()
    return {"message": "Two-factor authentication (TOTP) enabled."}


@router.get("/me")
def get_me(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cid = get_active_company_id(current_user)
    comp = db.query(Company).filter(Company.id == cid).first() if cid else None
    return {
        "id": current_user.id,
        "employee_code": current_user.employee_code,
        "full_name": current_user.full_name,
        "email": current_user.email,
        "phone_number": current_user.phone_number,
        "role": current_user.role,
        "account_type": current_user.account_type,
        "company_id": cid,
        "company_name": comp.company_name if comp else None,
        "department": current_user.department,
        "designation": getattr(current_user, "designation", None),
        "employment_status": getattr(current_user, "employment_status", "Active") or "Active",
        "account_status": derive_account_status(current_user.approval_status, bool(current_user.is_active)),
        "approval_status": current_user.approval_status,
        "face_enrolled": current_user.face_enrolled,
        "attendance_points": float(current_user.attendance_points or 0),
        "require_secondary_verification": bool(getattr(current_user, "require_secondary_verification", False)),
        "has_secondary_pin": bool(getattr(current_user, "secondary_pin_hash", None)),
        **user_profile_image_meta(current_user, use_self_url=True),
        "created_at": current_user.created_at.isoformat() if current_user.created_at else None,
    }


@router.put("/me/secondary-pin")
def update_my_secondary_pin(
    payload: SecondaryPinUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=403, detail="Current password is incorrect.")
    if payload.new_pin != payload.confirm_pin:
        raise HTTPException(status_code=400, detail="Personal PIN and confirmation PIN do not match.")
    current_user.secondary_pin_hash = hash_secondary_pin(payload.new_pin)
    current_user.secondary_pin_attempts = 0
    current_user.secondary_pin_lockout_until = None
    current_user.secondary_pin_updated_at = _utc_now()
    log_audit(
        db,
        action="SECONDARY_PIN_UPDATED",
        details="Employee updated personal secondary verification PIN",
        actor_user_id=current_user.id,
        company_id=current_user.company_id,
        target_user_id=current_user.id,
        severity="SECURITY",
        request=request,
    )
    db.commit()
    return {"message": "Personal verification PIN updated successfully.", "has_secondary_pin": True}


@router.get("/me/profile-image")
def get_my_profile_image(current_user: User = Depends(get_current_user)):
    img_bytes = read_user_profile_image_bytes(current_user)
    if not img_bytes:
        raise HTTPException(status_code=404, detail="No profile photo configured.")
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-cache"},
    )


@router.put("/me/profile-image")
async def update_my_profile_image(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    max_bytes = int(getattr(settings, "PROFILE_IMAGE_MAX_BYTES", 2 * 1024 * 1024))
    raw_bytes = await file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise HTTPException(status_code=400, detail="Profile image exceeds maximum allowed size of 2.0 MB.")
    save_user_profile_image(db, current_user, raw_bytes, actor=current_user, request=request)
    db.commit()
    db.refresh(current_user)
    return {
        "message": "Profile photo updated successfully.",
        **user_profile_image_meta(current_user, use_self_url=True),
    }


@router.delete("/me/profile-image")
def remove_my_profile_image(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    delete_user_profile_image(db, current_user, actor=current_user, request=request)
    db.commit()
    db.refresh(current_user)
    return {
        "message": "Profile photo removed.",
        **user_profile_image_meta(current_user, use_self_url=True),
    }


@router.put("/me")
def update_profile(
    payload: ProfileUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if payload.full_name is not None:
        current_user.full_name = payload.full_name.strip()
    if payload.phone_number is not None:
        current_user.phone_number = payload.phone_number.strip()
    if payload.department is not None:
        current_user.department = payload.department.strip()
    log_audit(db, action="PROFILE_UPDATED", actor_user_id=current_user.id, company_id=current_user.company_id, target_user_id=current_user.id, request=request)
    db.commit()
    return {"message": "Profile updated successfully."}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="New passwords do not match.")
    min_len = 12 if current_user.role == "Company_Admin" else 8
    ok, _, issues = validate_password_strength(payload.new_password, min_length=min_len)
    if not ok:
        raise HTTPException(status_code=400, detail="Weak password: " + " ".join(issues))
    current_user.password_hash = hash_password(payload.new_password)
    revoke_all_user_sessions(db, current_user.id)
    log_audit(db, action="PASSWORD_CHANGED", actor_user_id=current_user.id, company_id=current_user.company_id, target_user_id=current_user.id, severity="SECURITY", request=request)
    db.commit()
    return {"message": "Password changed successfully. All prior sessions have been revoked."}


@router.post("/forgot-password")
def forgot_password(payload: ForgotPasswordRequest, request: Request, db: Session = Depends(get_db)):
    limit_auth_requests(request)
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if user:
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        db.add(
            PasswordResetToken(
                user_id=user.id,
                token_hash=token_hash,
                expires_at=_utc_now() + timedelta(minutes=30),
                used=False,
            )
        )
        log_audit(db, action="PASSWORD_RESET_REQUESTED", actor_user_id=user.id, company_id=user.company_id, severity="SECURITY", request=request)
        db.commit()
        send_email(
            email,
            "Face AI Attendance — Password Reset Token",
            f"Hello {user.full_name},\n\nUse this one-time password reset token within 30 minutes:\n\n{raw_token}\n",
        )
    # Generic message avoids email enumeration
    return {"message": "If an active account matches that email, password reset instructions have been sent."}


@router.post("/reset-password")
def reset_password(payload: ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    limit_auth_requests(request)
    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")
    ok, _, issues = validate_password_strength(payload.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail="Weak password: " + " ".join(issues))

    token_hash = hashlib.sha256(payload.token.strip().encode("utf-8")).hexdigest()
    now = _utc_now()
    row = (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.token_hash == token_hash)
        .with_for_update()
        .first()
    )
    if not row or row.used or row.expires_at < now:
        raise HTTPException(status_code=400, detail="Invalid or expired reset token.")
    user = db.query(User).filter(User.id == row.user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found.")

    user.password_hash = hash_password(payload.new_password)
    user.login_attempts = 0
    user.lockout_until = None
    row.used = True
    revoke_all_user_sessions(db, user.id)
    log_audit(db, action="PASSWORD_RESET_COMPLETED", actor_user_id=user.id, company_id=user.company_id, severity="SECURITY", request=request)
    db.commit()
    return {"message": "Password reset successfully. All active sessions have been revoked."}


# ==================== FACE-VERIFIED PASSWORD RECOVERY ====================

@router.post("/recovery/init")
def init_face_password_recovery(payload: RecoveryInitRequest, request: Request, db: Session = Depends(get_db)):
    """
    Step 1: Verify email format, rate-limit, and bind user/company server-side
    inside an opaque recovery session without revealing whether the email exists.
    """
    from backend.services.liveness_challenge import challenge_store
    from backend.services.recovery_service import RECOVERY_TTL_SECONDS, recovery_store

    ip = get_client_ip(request)
    email = payload.email.strip().lower()
    email_hash = hashlib.sha256(email.encode("utf-8")).hexdigest()[:24]
    rate_limiter.check(f"rec_init_ip:{ip}", 15, 60)
    rate_limiter.check(f"rec_init_email:{email_hash}", 6, 300)

    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    has_bio = False
    if user:
        emb = (
            db.query(FaceEmbedding.id)
            .filter(
                FaceEmbedding.user_id == user.id,
                FaceEmbedding.pose_label == "aggregate",
                FaceEmbedding.status == "Active",
            )
            .first()
        )
        has_bio = emb is not None
        log_audit(
            db,
            action="RECOVERY_INITIATED",
            details="Face-verified password recovery Step 1 initiated",
            actor_user_id=user.id,
            company_id=user.company_id,
            severity="INFO",
            request=request,
        )
        db.commit()

    rec_sess = recovery_store.create(
        user_id=user.id if user else None,
        company_id=user.company_id if user else None,
        has_biometrics=has_bio,
    )
    ch = challenge_store.create(company_id=0, scanner_user_id=0)
    return {
        "recovery_session_id": rec_sess.recovery_session_id,
        "challenge_id": ch.challenge_id,
        "challenge_type": ch.challenge_type,
        "axis": ch.axis,
        "instruction": ch.instruction,
        "required_frames": max(4, settings.LIVENESS_MIN_CHALLENGE_FRAMES),
        "expires_in_seconds": RECOVERY_TTL_SECONDS,
        "message": "If an active account matches that email, complete live face verification to continue.",
    }


@router.post("/recovery/challenge")
def refresh_recovery_challenge(payload: RecoveryChallengeRequest, request: Request):
    """Issue a fresh randomized liveness challenge for an active recovery session."""
    from backend.services.liveness_challenge import challenge_store
    from backend.services.recovery_service import recovery_store

    ip = get_client_ip(request)
    rate_limiter.check(f"rec_chal:{ip}", 30, 60)
    rec_sess = recovery_store.get(payload.recovery_session_id)
    if not rec_sess:
        raise HTTPException(status_code=400, detail="Recovery session expired. Please restart from Step 1.")
    ch = challenge_store.create(company_id=0, scanner_user_id=0)
    return {
        "challenge_id": ch.challenge_id,
        "challenge_type": ch.challenge_type,
        "axis": ch.axis,
        "instruction": ch.instruction,
        "required_frames": max(4, settings.LIVENESS_MIN_CHALLENGE_FRAMES),
        "expires_in_seconds": settings.LIVENESS_CHALLENGE_TTL_SECONDS,
    }


@router.post("/recovery/verify-face")
def verify_recovery_face(payload: RecoveryVerifyFaceRequest, request: Request, db: Session = Depends(get_db)):
    """Step 2: Independent backend PAD + active liveness + 1:1 ArcFace verification."""
    from fastapi.responses import JSONResponse
    from backend.services.recovery_service import evaluate_recovery_face_sequence, recovery_store

    ip = get_client_ip(request)
    rate_limiter.check(f"rec_face:{ip}", 25, 60)

    eng = face_engine.get_status()
    if not eng.get("recognition_ready"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(eng.get("insightface_arcface") or {}).get("detail", "Face recognition model is unavailable."),
        )

    ok_attempt, rec_sess = recovery_store.increment_attempt(payload.recovery_session_id)
    if not ok_attempt or not rec_sess:
        raise HTTPException(
            status_code=400,
            detail="Recovery session expired or maximum verification attempts exceeded. Please restart from Step 1.",
        )

    res = evaluate_recovery_face_sequence(
        db=db,
        rec_sess=rec_sess,
        challenge_id=payload.challenge_id,
        frames_b64=payload.frames,
        ip_address=ip,
    )
    if res.get("ok"):
        return res

    return JSONResponse(
        status_code=400,
        content={
            "detail": res["message"],
            "decision": res["decision"],
            "detection_category": res["detection_category"],
            "event_id": res.get("event_id"),
        },
    )


@router.post("/recovery/reset-password")
def complete_face_recovery_reset(
    payload: RecoveryResetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Step 3: Reset password with Argon2id, consume single-use token, and revoke all existing sessions."""
    from backend.services.recovery_service import recovery_store, verify_recovery_jwt

    ip = get_client_ip(request)
    rate_limiter.check(f"rec_reset:{ip}", 10, 60)

    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="New Password and Confirm New Password do not match.")

    try:
        tok_data = verify_recovery_jwt(payload.recovery_token.strip())
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=400, detail="Recovery token has expired. Please restart recovery.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=400, detail="Invalid recovery authorization token.")

    if tok_data.get("recovery_session_id") != payload.recovery_session_id:
        raise HTTPException(status_code=403, detail="Recovery token is not bound to this recovery session.")

    user_id = int(tok_data.get("sub", 0))
    jti = tok_data.get("jti", "")
    user = db.query(User).filter(User.id == user_id, User.is_active == True).first()
    if not user:
        raise HTTPException(status_code=400, detail="Invalid or expired recovery session.")

    forbidden = [user.email.split("@")[0], *(user.full_name or "").split()]
    ok_pw, _, issues = validate_password_strength(payload.new_password, forbidden_terms=forbidden)
    if not ok_pw:
        raise HTTPException(status_code=400, detail="Weak password: " + " ".join(issues))

    token_hash = hashlib.sha256(payload.recovery_token.strip().encode("utf-8")).hexdigest()
    now = _utc_now()
    row = (
        db.query(PasswordResetToken)
        .filter(PasswordResetToken.token_hash == token_hash, PasswordResetToken.user_id == user.id)
        .with_for_update()
        .first()
    )
    if not row or row.used or row.expires_at < now:
        raise HTTPException(status_code=400, detail="Recovery token has already been used or has expired.")

    consumed_sess = recovery_store.consume_verified(payload.recovery_session_id, jti)
    if not consumed_sess or consumed_sess.user_id != user.id:
        raise HTTPException(status_code=400, detail="Recovery session already consumed or expired.")

    user.password_hash = hash_password(payload.new_password)
    user.login_attempts = 0
    user.lockout_until = None
    row.used = True
    revoked_count = revoke_all_user_sessions(db, user.id)

    create_notification(
        db,
        title="Password Reset Completed",
        message=f"Your password was reset via live face verification ({revoked_count} active session(s) signed out).",
        notification_type="SECURITY",
        user_id=user.id,
        company_id=user.company_id,
    )
    log_audit(
        db,
        action="PASSWORD_RESET_FACE_VERIFIED",
        details=f"Password reset after live face verification; revoked {revoked_count} session(s)",
        actor_user_id=user.id,
        company_id=user.company_id,
        target_user_id=user.id,
        severity="SECURITY",
        request=request,
    )
    db.commit()

    send_email(
        user.email,
        "Face AI Attendance — Password Reset Confirmation",
        f"Hello {user.full_name},\n\nYour password was reset after live biometric verification. "
        "All previous active sessions have been signed out.\nIf this was not you, contact your administrator immediately.",
    )
    return {"message": "Your password has been reset successfully."}


@router.post("/recovery/request-assist")
def request_assisted_recovery(
    payload: RecoveryAssistRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Alternative secure recovery path when camera is unavailable or appearance changed.
    Does not weaken biometric verification or auto-reset passwords in the browser.
    """
    ip = get_client_ip(request)
    email = payload.email.strip().lower()
    rate_limiter.check(f"rec_assist:{ip}", 8, 300)

    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if user:
        create_notification(
            db,
            title="Account Recovery Assistance Requested",
            message=(
                f"{user.full_name} ({user.email}) requested assisted password recovery "
                f"(Reason: {payload.reason}). Verify identity in person before resetting credentials or biometrics."
            ),
            notification_type="SECURITY",
            company_id=user.company_id,
        )
        log_audit(
            db,
            action="RECOVERY_ASSIST_REQUESTED",
            details=f"Assisted recovery requested ({payload.reason})",
            actor_user_id=user.id,
            company_id=user.company_id,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        send_email(
            email,
            "Face AI Attendance — Assisted Account Recovery Logged",
            f"Hello {user.full_name},\n\nYour assisted recovery request ({payload.reason}) has been logged for administrator verification.",
        )

    return {
        "message": (
            "If an active account matches that email, an administrator-assisted recovery alert has been logged. "
            "Contact your Company Admin or Admin to complete identity verification."
        )
    }
