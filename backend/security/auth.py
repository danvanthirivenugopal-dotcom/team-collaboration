"""Argon2id password hashing, TOTP MFA, JWT + revocable rotating refresh sessions, and strict RBAC."""
from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
import threading
from typing import Iterable, Optional
from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError, VerificationError
import bcrypt
import jwt
import pyotp
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.db import get_db
from backend.database.models import Company, User, UserSession

bearer_scheme = HTTPBearer(auto_error=False)

# Argon2id password hasher (memory-hard, GPU/ASIC resistant)
_argon2 = PasswordHasher(
    time_cost=2,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Role privilege ranks (6-role company-based RBAC architecture)
ROLE_HIERARCHY = {
    "Guest": 0,
    "User": 10,
    "Premium_User": 15,
    "Developer": 20,
    "Admin": 40,               # Operational Admin — manages employees, attendance, corrections, scanner, Guest->User/Dev
    "Company_Admin": 60,       # Highest authority within own company ONLY
}


def hash_password(plain_password: str) -> str:
    return _argon2.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        if hashed_password.startswith("$argon2"):
            return _argon2.verify(hashed_password, plain_password)
        if hashed_password.startswith("$2"):
            return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
        return False
    except (VerifyMismatchError, VerificationError, Exception):
        return False


def password_needs_rehash(hashed_password: str) -> bool:
    if not hashed_password.startswith("$argon2"):
        return True
    try:
        return _argon2.check_needs_rehash(hashed_password)
    except Exception:
        return True


COMMON_WEAK_PASSWORDS = frozenset({
    "password", "password1", "password123", "pass@123", "passw0rd", "passw0rd!",
    "p@ssword1", "p@ssw0rd", "admin123", "admin@123", "administrator", "welcome1",
    "welcome@1", "welcome123", "qwerty123", "qwerty@123", "letmein1!", "changeme1!",
    "12345678", "123456789", "1234567890", "faceai123", "attendance1", "test@123",
    "iloveyou", "abc12345", "qwertyuiop", "monkey123", "dragon123",
})


def validate_password_strength(
    password: str,
    min_length: int = 8,
    forbidden_terms: Optional[Iterable[str]] = None,
) -> tuple[bool, int, list[str]]:
    """Return (is_valid, score_0_to_100, error_messages) rejecting weak or compromised patterns."""
    issues: list[str] = []
    score = 0
    if len(password) >= min_length:
        score += 25
    else:
        issues.append(f"At least {min_length} characters required.")
    if re.search(r"[A-Z]", password):
        score += 20
    else:
        issues.append("Include at least one uppercase letter.")
    if re.search(r"[a-z]", password):
        score += 15
    else:
        issues.append("Include at least one lowercase letter.")
    if re.search(r"\d", password):
        score += 20
    else:
        issues.append("Include at least one digit.")
    if re.search(r"[^A-Za-z0-9]", password):
        score += 20
    else:
        issues.append("Include at least one special character.")

    low = password.lower()
    stripped_alpha = re.sub(r"[^a-z0-9]", "", low)
    if low in COMMON_WEAK_PASSWORDS or stripped_alpha in COMMON_WEAK_PASSWORDS:
        issues.append("Avoid commonly compromised passwords.")
        score = min(score, 35)
    if re.search(r"(.)\1{3,}", low):
        issues.append("Avoid 4 or more repeated identical characters.")
        score = min(score, 45)
    for seq in ("012345", "123456", "234567", "345678", "456789", "abcdef", "qwerty", "asdfgh"):
        if seq in low:
            issues.append("Avoid sequential keyboard or numeric patterns.")
            score = min(score, 45)
            break
    if forbidden_terms:
        for term in forbidden_terms:
            clean = (term or "").strip().lower()
            if len(clean) >= 3 and clean in low:
                issues.append("Password must not contain your email or name.")
                score = min(score, 40)
                break

    return (len(issues) == 0, score, issues)


def generate_mfa_secret() -> str:
    return pyotp.random_base32()


def get_mfa_provisioning_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Face AI Attendance System")


def verify_mfa_code(secret: str, code: Optional[str]) -> bool:
    if not code or not code.strip():
        return False
    cleaned = re.sub(r"\s+", "", code.strip())
    return bool(pyotp.TOTP(secret).verify(cleaned, valid_window=1))


def _jwt_secret() -> str:
    if not settings.JWT_SECRET_KEY or settings.JWT_SECRET_KEY.startswith("REPLACE_"):
        raise RuntimeError(
            "JWT_SECRET_KEY is not configured in environment/.env. "
            "Set a strong random secret before starting the API."
        )
    return settings.JWT_SECRET_KEY


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_access_token(
    user_id: int,
    role: str,
    account_type: str,
    company_id: Optional[int] = None,
    jti: Optional[str] = None,
    expires_minutes: Optional[int] = None,
) -> str:
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=expires_minutes or settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {
        "sub": str(user_id),
        "role": role,
        "account_type": account_type,
        "company_id": company_id,
        "jti": jti or secrets.token_hex(16),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=settings.JWT_ALGORITHM)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_session_tokens(
    db: Session,
    user: User,
    account_type: str,
    company_id: Optional[int],
    request: Optional[Request] = None,
    family_id: Optional[str] = None,
) -> dict:
    """Create short-lived access token + revocable rotating refresh token persisted in MySQL."""
    jti = secrets.token_hex(16)
    fam = family_id or secrets.token_hex(16)
    raw_refresh = secrets.token_urlsafe(48)
    csrf_token = secrets.token_urlsafe(24)
    expires_at = _utc_now() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

    ip = get_client_ip(request) if request else None
    ua = (request.headers.get("user-agent") or "")[:255] if request else None

    now = _utc_now()
    sess = UserSession(
        jti=jti,
        user_id=user.id,
        role=user.role,
        account_type=account_type,
        company_id=company_id,
        refresh_token_hash=hash_token(raw_refresh),
        family_id=fam,
        expires_at=expires_at,
        ip_address=ip,
        user_agent=ua,
        last_active_at=now,
    )
    db.add(sess)
    db.flush()

    access_token = create_access_token(
        user_id=user.id,
        role=user.role,
        account_type=account_type,
        company_id=company_id,
        jti=jti,
    )
    return {
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "csrf_token": csrf_token,
        "jti": jti,
        "expires_in_minutes": settings.ACCESS_TOKEN_EXPIRE_MINUTES,
    }


def rotate_refresh_session(db: Session, raw_refresh: str, request: Optional[Request] = None) -> tuple[User, dict]:
    """Rotate refresh token atomically; detect token replay and revoke token family."""
    tok_hash = hash_token(raw_refresh.strip())
    now = _utc_now()
    sess = (
        db.query(UserSession)
        .filter(UserSession.refresh_token_hash == tok_hash)
        .with_for_update()
        .first()
    )
    if not sess:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token.")

    if sess.revoked_at is not None:
        # Refresh token reuse detected -> revoke entire token family!
        db.query(UserSession).filter(
            UserSession.family_id == sess.family_id,
            UserSession.revoked_at.is_(None),
        ).update({"revoked_at": now}, synchronize_session=False)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session reuse detected. All related sessions have been revoked.",
        )

    if sess.expires_at < now:
        sess.revoked_at = now
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token expired. Please sign in again.")

    user = db.query(User).filter(User.id == sess.user_id).first()
    if not user or not user.is_active or user.approval_status != "Approved":
        sess.revoked_at = now
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is not active or not approved.")

    # Mark old token revoked before issuing rotated pair
    sess.revoked_at = now
    new_tokens = create_session_tokens(
        db=db,
        user=user,
        account_type=sess.account_type,
        company_id=sess.company_id,
        request=request,
        family_id=sess.family_id,
    )
    return user, new_tokens


def revoke_session_by_jti(db: Session, jti: Optional[str]) -> None:
    if not jti:
        return
    now = _utc_now()
    db.query(UserSession).filter(
        UserSession.jti == jti,
        UserSession.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)


def revoke_all_user_sessions(db: Session, user_id: int) -> int:
    now = _utc_now()
    count = db.query(UserSession).filter(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)
    return int(count or 0)


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, _jwt_secret(), algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired. Please sign in again.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication token.")


_DASHBOARD_REVOKED_LOCK = threading.Lock()
_DASHBOARD_REVOKED_TOKENS: dict[str, float] = {}


def create_dashboard_auth_token(
    user_id: int,
    company_id: int,
    jti: Optional[str],
    expires_minutes: Optional[int] = None,
    family_id: Optional[str] = None,
) -> str:
    """Issue short-lived, single-purpose authorization token bound to admin, company, and active login session."""
    now = datetime.now(timezone.utc)
    ttl_mins = expires_minutes or settings.DASHBOARD_AUTH_EXPIRE_MINUTES
    exp = now + timedelta(minutes=ttl_mins)
    payload = {
        "purpose": "company_dashboard_face_auth",
        "sub": str(user_id),
        "company_id": int(company_id),
        "jti": jti or "",
        "family_id": family_id or "",
        "role": "Company_Admin",
        "tid": secrets.token_hex(12),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=settings.JWT_ALGORITHM)


def revoke_dashboard_auth_token(raw_token: Optional[str]) -> None:
    if not raw_token:
        return
    tok_h = hash_token(raw_token.strip())
    now_ts = datetime.now(timezone.utc).timestamp()
    with _DASHBOARD_REVOKED_LOCK:
        stale = [k for k, exp_ts in _DASHBOARD_REVOKED_TOKENS.items() if exp_ts < now_ts]
        for k in stale:
            _DASHBOARD_REVOKED_TOKENS.pop(k, None)
        _DASHBOARD_REVOKED_TOKENS[tok_h] = now_ts + (settings.DASHBOARD_AUTH_EXPIRE_MINUTES * 60 + 120)


def verify_dashboard_auth_token(raw_token: Optional[str], user: User, db: Session) -> dict:
    """Validate short-lived dashboard face-verification token against authenticated admin, company, and active session."""
    if not raw_token or not raw_token.strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator face verification required to access Company Dashboard.",
        )
    tok = raw_token.strip()
    tok_h = hash_token(tok)
    now_ts = datetime.now(timezone.utc).timestamp()
    with _DASHBOARD_REVOKED_LOCK:
        if tok_h in _DASHBOARD_REVOKED_TOKENS and _DASHBOARD_REVOKED_TOKENS[tok_h] >= now_ts:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Dashboard face verification has been revoked. Verify again.",
            )
    try:
        payload = jwt.decode(tok, _jwt_secret(), algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dashboard face verification expired. Please verify your face again.",
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid dashboard verification authorization.",
        )

    if payload.get("purpose") != "company_dashboard_face_auth" or payload.get("role") != "Company_Admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid dashboard authorization scope.")

    active_cid = get_active_company_id(user)
    if str(user.id) != str(payload.get("sub")) or int(active_cid or -1) != int(payload.get("company_id", -2)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dashboard verification does not match the current administrator or company.",
        )

    session_jti = getattr(user, "_token_jti", None)
    session_family_id = getattr(user, "_session_family_id", None)
    tok_family_id = payload.get("family_id")
    if tok_family_id and session_family_id:
        if tok_family_id != session_family_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Login session changed. Please re-verify administrator face.",
            )
    elif session_jti and payload.get("jti") != session_jti:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Login session changed. Please re-verify administrator face.",
        )

    if session_jti:
        now_dt = _utc_now()
        sess = db.query(UserSession).filter(UserSession.jti == session_jti).first()
        if not sess or sess.revoked_at is not None or sess.expires_at < now_dt:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session revoked or expired. Please sign in again.",
            )
    return payload


def require_verified_company_dashboard(allowed_roles: Iterable[str]):
    """Enforce role RBAC AND require valid X-Dashboard-Auth face verification for Company_Admin callers."""
    allowed = set(allowed_roles)

    def dependency(
        user: User = Depends(get_current_user),
        x_dashboard_auth: Optional[str] = Header(default=None),
        db: Session = Depends(get_db),
    ) -> User:
        if user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )
        if user.role == "Company_Admin":
            verify_dashboard_auth_token(x_dashboard_auth, user, db)
        return user

    return dependency


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or not credentials.credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    payload = decode_access_token(credentials.credentials)
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload.")

    # Verify active non-revoked server-side session & inactivity timeout
    jti = payload.get("jti")
    session_family_id = None
    if jti:
        now = _utc_now()
        sess = db.query(UserSession).filter(UserSession.jti == jti).first()
        if not sess or sess.revoked_at is not None or sess.expires_at < now:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session has been revoked or expired.")
        last_seen = sess.last_active_at or sess.created_at
        if last_seen and (now - last_seen) > timedelta(minutes=settings.SESSION_INACTIVITY_MINUTES):
            sess.revoked_at = now
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired due to inactivity. Please sign in again.",
            )
        if not last_seen or (now - last_seen) >= timedelta(seconds=60):
            sess.last_active_at = now
            db.commit()
        session_family_id = sess.family_id

    user = db.query(User).filter(User.id == int(user_id)).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account is inactive or not found.")
    if user.approval_status == "Suspended":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your account has been suspended.")
    if payload.get("role") != user.role:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Role changed. Please sign in again.")

    token_company_id = payload.get("company_id")
    setattr(user, "_active_company_id", token_company_id if token_company_id is not None else user.company_id)
    setattr(user, "_token_jti", jti)
    setattr(user, "_session_family_id", session_family_id)
    setattr(user, "_token_account_type", payload.get("account_type", user.account_type))
    return user


def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Optional[User]:
    if credentials is None or not credentials.credentials:
        return None
    try:
        return get_current_user(credentials=credentials, db=db)
    except HTTPException:
        return None


def require_roles(allowed_roles: Iterable[str]):
    allowed = set(allowed_roles)

    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )
        return user

    return dependency


def get_active_company_id(user: User) -> Optional[int]:
    return getattr(user, "_active_company_id", user.company_id)


def assert_company_access(user: User, target_company_id: int, db: Session) -> None:
    """Enforce strict company-level data isolation."""
    active_cid = get_active_company_id(user)
    if active_cid != target_company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-company access denied.",
        )
    company = db.query(Company).filter(Company.id == target_company_id).first()
    if not company:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Company not found.")


def verify_user_account_access(
    current_user: User,
    target_user_id: int,
    db: Session,
    request: Optional[Request] = None,
    resource_type: str = "personal_account",
) -> None:
    """Enforce strict account-level isolation: a user may only access their own personal resource."""
    if int(current_user.id) != int(target_user_id):
        from backend.services.audit_service import log_audit
        log_audit(
            db,
            action="UNAUTHORIZED_ACCOUNT_ACCESS",
            details=f"User #{current_user.id} ({current_user.role}) attempted to access {resource_type} owned by user #{target_user_id}",
            actor_user_id=current_user.id,
            company_id=get_active_company_id(current_user),
            target_user_id=int(target_user_id),
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you may only access your own personal account and settings.",
        )


def verify_company_access(
    current_user: User,
    target_company_id: Optional[int],
    db: Session,
    request: Optional[Request] = None,
) -> int:
    """Resolve and verify authenticated user's company tenant boundary, logging cross-company attempts."""
    active_cid = get_active_company_id(current_user)
    if not active_cid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No company context associated with this account.")
    if target_company_id is not None and int(target_company_id) != int(active_cid):
        from backend.services.audit_service import log_audit
        log_audit(
            db,
            action="CROSS_COMPANY_ACCESS_DENIED",
            details=f"Attempted access to company_id={target_company_id} from company_id={active_cid}",
            actor_user_id=current_user.id,
            company_id=active_cid,
            severity="SECURITY",
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-company access denied.")
    return int(active_cid)


def verify_resource_ownership(
    current_user: User,
    owner_user_id: int,
    resource_company_id: Optional[int],
    db: Session,
    request: Optional[Request] = None,
    allow_company_roles: Iterable[str] = (),
    resource_type: str = "resource",
    resource_id: Optional[int] = None,
) -> None:
    """Verify either direct ownership or authorized role within the exact same company."""
    if int(current_user.id) == int(owner_user_id):
        return
    if resource_company_id is not None:
        active_cid = verify_company_access(current_user, int(resource_company_id), db, request=request)
        if current_user.role in set(allow_company_roles) and int(active_cid) == int(resource_company_id):
            return
    from backend.services.audit_service import log_audit
    log_audit(
        db,
        action="UNAUTHORIZED_RESOURCE_ACCESS",
        details=f"Denied {resource_type}#{resource_id or '?'} owned by user #{owner_user_id} (company #{resource_company_id})",
        actor_user_id=current_user.id,
        company_id=get_active_company_id(current_user),
        target_user_id=int(owner_user_id),
        severity="SECURITY",
        request=request,
    )
    db.commit()
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have permission to access this resource.",
    )


def require_company_permission(allowed_roles: Iterable[str]):
    """Centralized dependency enforcing role RBAC + company dashboard verification where required."""
    return require_verified_company_dashboard(allowed_roles)


def can_edit_shift_timing(user: User) -> bool:
    """Company Admin is the highest authority inside their own company."""
    return user.role == "Company_Admin"


def require_employee_attendance_role():
    """Only regular employees (User, Developer) and operational admins may view attendance/leave endpoints."""
    return require_roles(("User", "Developer", "Admin", "Company_Admin"))


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:45]
    return (request.client.host if request.client else "unknown")[:45]
