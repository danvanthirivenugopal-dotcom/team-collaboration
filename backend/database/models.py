"""SQLAlchemy ORM models matching 001_initial_schema.sql."""
from datetime import datetime, date, time
from decimal import Decimal
from sqlalchemy import (
    BigInteger, Boolean, Column, Date, DateTime, Enum, Float, ForeignKey,
    Integer, LargeBinary, Numeric, String, Text, Time, TIMESTAMP, UniqueConstraint, func,
)
from sqlalchemy.orm import relationship

from backend.database.db import Base


USER_ROLES = (
    "Guest",
    "User",
    "Premium_User",
    "Developer",
    "Admin",
    "Company_Admin",
)

MEMBERSHIP_ROLES = (
    "Guest",
    "User",
    "Premium_User",
    "Developer",
    "Admin",
    "Company_Admin",
)

ACCOUNT_STATUSES = (
    "Pending",
    "Active",
    "Suspended",
    "Inactive",
    "Rejected",
)


def derive_account_status(approval_status: str, is_active: bool) -> str:
    """Derive consistent account_status from approval_status and is_active."""
    if approval_status == "Rejected":
        return "Rejected"
    if approval_status == "Suspended":
        return "Suspended"
    if approval_status == "Pending":
        return "Pending"
    return "Active" if is_active else "Inactive"


def _default_account_status(context) -> str:
    params = context.get_current_parameters() if context else {}
    return derive_account_status(
        str(params.get("approval_status") or "Pending"),
        bool(params.get("is_active") if params.get("is_active") is not None else True),
    )


def _default_company_verification_status(context) -> str:
    params = context.get_current_parameters() if context else {}
    st = str(params.get("status") or "Pending")
    if st == "Approved":
        return "Verified"
    if st == "Rejected":
        return "Rejected"
    return "Pending"


class Company(Base):
    __tablename__ = "companies"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_name = Column(String(150), nullable=False)
    company_code = Column(String(40), nullable=False, unique=True)
    contact_person_name = Column(String(150), nullable=False)
    email = Column(String(191), nullable=False, unique=True)
    official_email = Column(String(191), nullable=True)
    phone_number = Column(String(35), nullable=False)
    status = Column(Enum("Pending", "Approved", "Rejected", "Suspended"), nullable=False, default="Pending")
    verification_status = Column(Enum("Pending", "Verified", "Rejected"), nullable=False, default=_default_company_verification_status)
    approved_at = Column(DateTime, nullable=True)
    verification_token_hash = Column(String(64), nullable=True)
    verification_expires_at = Column(DateTime, nullable=True)
    verified_at = Column(DateTime, nullable=True)
    activated_at = Column(DateTime, nullable=True)
    timezone = Column(String(64), nullable=False, default="Asia/Kolkata")
    address = Column(String(255), nullable=True)
    scanner_enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)

    users = relationship("User", back_populates="company")
    shifts = relationship("Shift", back_populates="company", cascade="all, delete-orphan")
    attendance_rule = relationship("AttendanceRule", back_populates="company", uselist=False, cascade="all, delete-orphan")


class Shift(Base):
    __tablename__ = "shifts"
    __table_args__ = (UniqueConstraint("company_id", "shift_name", name="uq_company_shift_name"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    shift_name = Column(String(100), nullable=False)
    shift_category = Column(String(32), nullable=False, default="Morning")
    start_time = Column(Time, nullable=False, default=time(9, 0, 0))
    end_time = Column(Time, nullable=False, default=time(18, 0, 0))
    grace_period_minutes = Column(Integer, nullable=False, default=15)
    early_departure_minutes = Column(Integer, nullable=False, default=15)
    min_working_hours = Column(Numeric(5, 2), nullable=False, default=Decimal("8.00"))
    half_day_hours = Column(Numeric(5, 2), nullable=False, default=Decimal("4.00"))
    crosses_midnight = Column(Boolean, nullable=False, default=False)
    weekly_off_days = Column(String(64), nullable=False, default="Sun")
    is_default = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)

    company = relationship("Company", back_populates="shifts")


class User(Base):
    __tablename__ = "users"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    employee_code = Column(String(40), nullable=True, unique=True)
    full_name = Column(String(150), nullable=False)
    email = Column(String(191), nullable=False, unique=True)
    phone_number = Column(String(35), nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(Enum(*USER_ROLES), nullable=False, default="Guest")
    account_type = Column(Enum("Individual", "Company"), nullable=False, default="Individual")
    registration_type = Column(Enum("User", "Company"), nullable=False, default="User")
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    shift_id = Column(BigInteger, ForeignKey("shifts.id", ondelete="SET NULL"), nullable=True)
    department = Column(String(100), nullable=True)
    designation = Column(String(100), nullable=True)
    employment_status = Column(
        Enum("Onboarding", "Active", "On_Leave", "Notice_Period", "Exited"),
        nullable=False,
        default="Active",
    )
    exit_date = Column(Date, nullable=True)
    exit_reason = Column(String(255), nullable=True)
    joining_date = Column(Date, nullable=True)
    resignation_date = Column(Date, nullable=True)
    approval_status = Column(Enum("Pending", "Approved", "Rejected", "Suspended"), nullable=False, default="Pending")
    account_status = Column(Enum(*ACCOUNT_STATUSES), nullable=False, default=_default_account_status)
    approved_at = Column(DateTime, nullable=True)
    approved_by = Column(BigInteger, nullable=True)
    rejected_by = Column(BigInteger, nullable=True)
    rejected_at = Column(DateTime, nullable=True)
    rejection_reason = Column(String(255), nullable=True)
    email_verified = Column(Boolean, nullable=False, default=False)
    email_verification_token_hash = Column(String(64), nullable=True)
    email_verification_expires_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    biometric_consent = Column(Boolean, nullable=False, default=False)
    biometric_consent_at = Column(DateTime, nullable=True)
    terms_accepted = Column(Boolean, nullable=False, default=False)
    face_enrolled = Column(Boolean, nullable=False, default=False)
    last_face_update = Column(DateTime, nullable=True)
    profile_image_path = Column(String(255), nullable=True)
    profile_image_version = Column(Integer, nullable=False, default=1)
    profile_image_updated_at = Column(DateTime, nullable=True)
    require_secondary_verification = Column(Boolean, nullable=False, default=False)
    secondary_pin_hash = Column(String(255), nullable=True)
    secondary_pin_attempts = Column(Integer, nullable=False, default=0)
    secondary_pin_lockout_until = Column(DateTime, nullable=True)
    secondary_pin_updated_at = Column(DateTime, nullable=True)
    attendance_points = Column(Numeric(8, 2), nullable=False, default=Decimal("0.00"))
    login_attempts = Column(Integer, nullable=False, default=0)
    lockout_until = Column(DateTime, nullable=True)
    last_login_at = Column(DateTime, nullable=True)
    mfa_enabled = Column(Boolean, nullable=False, default=False)
    mfa_secret_encrypted = Column(LargeBinary, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)

    company = relationship("Company", back_populates="users")
    shift = relationship("Shift")
    memberships = relationship("CompanyMembership", back_populates="user", cascade="all, delete-orphan")


class UserSession(Base):
    __tablename__ = "user_sessions"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    jti = Column(String(64), nullable=False, unique=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role = Column(String(40), nullable=False)
    account_type = Column(Enum("Individual", "Company"), nullable=False)
    company_id = Column(BigInteger, nullable=True)
    refresh_token_hash = Column(String(64), nullable=False, unique=True)
    family_id = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(String(255), nullable=True)
    last_active_at = Column(DateTime, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class CompanyMembership(Base):
    __tablename__ = "company_memberships"
    __table_args__ = (UniqueConstraint("user_id", "company_id", name="uq_membership_user_company"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    membership_role = Column(Enum(*MEMBERSHIP_ROLES), nullable=False, default="User")
    is_primary = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)

    user = relationship("User", back_populates="memberships")
    company = relationship("Company")


class AttendanceRule(Base):
    __tablename__ = "attendance_rules"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, unique=True)
    rule_name = Column(String(120), nullable=False, default="Standard Attendance Rule")
    shift_start_time = Column(Time, nullable=False, default=time(9, 0, 0))
    shift_end_time = Column(Time, nullable=False, default=time(18, 0, 0))
    grace_period_minutes = Column(Integer, nullable=False, default=15)
    early_departure_minutes = Column(Integer, nullable=False, default=15)
    min_working_hours = Column(Numeric(5, 2), nullable=False, default=Decimal("8.00"))
    crosses_midnight = Column(Boolean, nullable=False, default=False)
    weekly_off_days = Column(String(64), nullable=False, default="Sun")
    allow_multiple_stays = Column(Boolean, nullable=False, default=True)
    leave_credit_points = Column(Numeric(5, 2), nullable=False, default=Decimal("1.00"))
    rule_description = Column(Text, nullable=True)
    updated_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)

    company = relationship("Company", back_populates="attendance_rule")


class FaceEmbedding(Base):
    __tablename__ = "face_embeddings"
    __table_args__ = (UniqueConstraint("user_id", "pose_label", name="uq_user_pose"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    pose_label = Column(Enum("front", "left", "right", "up", "down", "aggregate"), nullable=False)
    embedding_dim = Column(Integer, nullable=False, default=512)
    embedding_encrypted = Column(LargeBinary, nullable=False)
    model_name = Column(String(64), nullable=False, default="insightface_arcface")
    quality_score = Column(Float, nullable=True)
    status = Column(Enum("Active", "Revoked", "Expired"), nullable=False, default="Active")
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)
    expires_at = Column(DateTime, nullable=True)


class AttendanceRecord(Base):
    __tablename__ = "attendance_records"
    __table_args__ = (UniqueConstraint("user_id", "company_id", "attendance_date", name="uq_att_user_company_date"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    shift_id = Column(BigInteger, ForeignKey("shifts.id", ondelete="SET NULL"), nullable=True)
    attendance_date = Column(Date, nullable=False)
    check_in_time = Column(DateTime, nullable=False)
    check_out_time = Column(DateTime, nullable=True)
    working_hours = Column(Numeric(6, 2), nullable=True)
    status = Column(
        Enum("Checked_In", "Checked_Out", "Present", "Late", "Half_Day", "Early_Departure", "Absent", "On_Leave"),
        nullable=False,
        default="Checked_In",
    )
    is_late = Column(Boolean, nullable=False, default=False)
    is_early_departure = Column(Boolean, nullable=False, default=False)
    check_in_confidence = Column(Float, nullable=True)
    check_out_confidence = Column(Float, nullable=True)
    stay_count = Column(Integer, nullable=False, default=0)
    notes = Column(String(255), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)

    user = relationship("User")
    company = relationship("Company")
    shift = relationship("Shift")


class AttendanceScanLog(Base):
    __tablename__ = "attendance_scan_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    matched_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    scanned_by_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    scanner_device_id = Column(BigInteger, nullable=True)
    event_type = Column(
        Enum(
            "CHECK_IN",
            "PROMPT_LEAVE_STAY",
            "LEAVE_CONFIRMED",
            "STAY_CONFIRMED",
            "ALREADY_CHECKED_OUT",
            "UNKNOWN_FACE",
            "LOW_QUALITY",
            "LIVENESS_FAILED",
            "POSSIBLE_PRESENTATION_ATTACK",
            "MULTIPLE_FACES",
            "VERIFICATION_UNCERTAIN",
            "GUEST_ATTENDANCE_BLOCKED",
            "PREMIUM_ATTENDANCE_BLOCKED",
            "ERROR",
        ),
        nullable=False,
    )
    similarity_score = Column(Float, nullable=True)
    liveness_score = Column(Float, nullable=True)
    blur_score = Column(Float, nullable=True)
    brightness_score = Column(Float, nullable=True)
    message = Column(String(255), nullable=True)
    ip_address = Column(String(45), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class LeaveRequest(Base):
    __tablename__ = "leave_requests"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    leave_type = Column(Enum("Casual", "Sick", "Emergency", "Academic", "Permission", "Other"), nullable=False, default="Casual")
    custom_leave_type = Column(String(64), nullable=True)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    reason = Column(Text, nullable=False)
    status = Column(Enum("Pending", "Approved", "Rejected"), nullable=False, default="Pending")
    credit_points_awarded = Column(Numeric(5, 2), nullable=False, default=Decimal("0.00"))
    reviewed_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    review_note = Column(String(255), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)

    user = relationship("User", foreign_keys=[user_id])


class FeedbackComment(Base):
    __tablename__ = "feedback_comments"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    author_name = Column(String(120), nullable=False)
    author_email = Column(String(191), nullable=True)
    rating = Column(Integer, nullable=False, default=5)
    comment_text = Column(Text, nullable=False)
    status = Column(Enum("Pending", "Approved", "Rejected"), nullable=False, default="Approved")
    sentiment_category = Column(
        Enum("POSITIVE", "NEGATIVE", "NEUTRAL_SUGGESTION", "MIXED", "NEEDS_REVIEW"),
        nullable=False,
        default="NEUTRAL_SUGGESTION",
    )
    classification_confidence = Column(Float, nullable=True)
    visibility_status = Column(Enum("PUBLIC", "HIDDEN"), nullable=False, default="PUBLIC")
    moderation_status = Column(
        Enum("AUTO_PUBLISHED", "APPROVED", "FLAGGED", "HIDDEN_BY_ADMIN", "RESTORED"),
        nullable=False,
        default="AUTO_PUBLISHED",
    )
    content_hash = Column(String(64), nullable=True)
    moderated_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    moderated_at = Column(DateTime, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)


class CaptchaVerification(Base):
    __tablename__ = "captcha_verifications"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    captcha_key = Column(String(64), nullable=False, unique=True)
    captcha_answer_hash = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, nullable=False, default=False)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, nullable=False, default=False)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class Notification(Base):
    __tablename__ = "notifications"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=True)
    title = Column(String(150), nullable=False)
    message = Column(Text, nullable=False)
    notification_type = Column(Enum("INFO", "APPROVAL", "LEAVE", "ATTENDANCE", "SECURITY", "SYSTEM"), nullable=False, default="INFO")
    is_read = Column(Boolean, nullable=False, default=False)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    actor_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    target_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action = Column(String(120), nullable=False)
    details = Column(String(500), nullable=True)
    severity = Column(Enum("INFO", "WARNING", "ERROR", "SECURITY"), nullable=False, default="INFO")
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(String(255), nullable=True)
    prev_hash = Column(String(64), nullable=True)
    entry_hash = Column(String(64), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class SystemSetting(Base):
    __tablename__ = "system_settings"

    setting_key = Column(String(100), primary_key=True)
    setting_value = Column(Text, nullable=False)
    category = Column(String(50), nullable=False, default="general")
    description = Column(String(255), nullable=True)
    updated_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)


class SecurityEvent(Base):
    __tablename__ = "security_events"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    scanner_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    matched_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    detection_category = Column(String(64), nullable=False)
    verification_result = Column(
        Enum(
            "LIVE_AND_MATCHED",
            "POSSIBLE_PRESENTATION_ATTACK",
            "LIVENESS_FAILED",
            "UNKNOWN_FACE",
            "MULTIPLE_FACES",
            "POOR_QUALITY",
            "VERIFICATION_UNCERTAIN",
        ),
        nullable=False,
    )
    risk_level = Column(Enum("Low", "Medium", "High", "Critical"), nullable=False, default="Low")
    review_status = Column(
        Enum("Pending_Review", "Reviewed_False_Positive", "Confirmed_Incident", "Dismissed"),
        nullable=False,
        default="Pending_Review",
    )
    technical_metadata = Column(Text, nullable=True)
    ip_address = Column(String(45), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class CompanyLeavePolicy(Base):
    __tablename__ = "company_leave_policies"
    __table_args__ = (UniqueConstraint("company_id", "leave_type_name", name="uq_company_leave_policy"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    leave_type_name = Column(String(64), nullable=False)
    mapped_category = Column(Enum("Casual", "Sick", "Emergency", "Academic", "Permission", "Other"), nullable=False, default="Other")
    annual_allowance = Column(Numeric(5, 2), nullable=False, default=Decimal("12.00"))
    requires_approval = Column(Boolean, nullable=False, default=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)


class CompanyScanner(Base):
    __tablename__ = "company_scanners"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False)
    scanner_code = Column(String(64), nullable=False, unique=True)
    scanner_name = Column(String(120), nullable=False)
    location = Column(String(150), nullable=True)
    auth_secret_hash = Column(String(64), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    last_heartbeat_at = Column(DateTime, nullable=True)
    last_scan_at = Column(DateTime, nullable=True)
    last_scan_status = Column(String(64), nullable=True)
    last_error = Column(String(255), nullable=True)
    created_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)


class RoleConversionLog(Base):
    __tablename__ = "role_conversion_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    target_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True)
    actor_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_role = Column(String(40), nullable=True)
    previous_role = Column(String(40), nullable=False)
    new_role = Column(String(40), nullable=False)
    reason = Column(String(255), nullable=False)
    operation_status = Column(String(30), nullable=False, default="SUCCESS")
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class CompanyHoliday(Base):
    __tablename__ = "company_holidays"
    __table_args__ = (UniqueConstraint("company_id", "holiday_date", name="uq_company_holiday_date"),)

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    holiday_date = Column(Date, nullable=False, index=True)
    holiday_name = Column(String(150), nullable=False)
    is_optional = Column(Boolean, default=False, nullable=False)
    created_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class AttendanceCorrectionRequest(Base):
    __tablename__ = "attendance_correction_requests"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    attendance_id = Column(BigInteger, ForeignKey("attendance_records.id", ondelete="SET NULL"), nullable=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    requested_by = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    attendance_date = Column(Date, nullable=False)
    original_status = Column(String(40), nullable=True)
    original_check_in = Column(DateTime, nullable=True)
    original_check_out = Column(DateTime, nullable=True)
    requested_status = Column(String(40), nullable=False)
    requested_check_in = Column(DateTime, nullable=True)
    requested_check_out = Column(DateTime, nullable=True)
    reason = Column(String(500), nullable=False)
    status = Column(Enum("Pending", "Approved", "Rejected"), default="Pending", nullable=False, index=True)
    reviewed_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    review_note = Column(String(500), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class CompanyAnnouncement(Base):
    __tablename__ = "company_announcements"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(180), nullable=False)
    message = Column(Text, nullable=False)
    target_department = Column(String(120), nullable=True)
    target_role = Column(String(40), nullable=True)
    published_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_by = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
    updated_at = Column(TIMESTAMP, server_default=func.current_timestamp(), onupdate=func.current_timestamp(), nullable=False)


class DepartmentTransferLog(Base):
    __tablename__ = "department_transfer_logs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_user_id = Column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    previous_department = Column(String(120), nullable=True)
    new_department = Column(String(120), nullable=True)
    previous_designation = Column(String(120), nullable=True)
    new_designation = Column(String(120), nullable=True)
    effective_date = Column(Date, nullable=True)
    reason = Column(String(255), nullable=False)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)


class CompanyTransferRequest(Base):
    __tablename__ = "company_transfer_requests"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    from_company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    to_company_id = Column(BigInteger, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    initiated_by = Column(BigInteger, nullable=False)
    approved_by = Column(BigInteger, nullable=True)
    status = Column(
        Enum("Pending_Destination", "Approved", "Rejected", "Cancelled"),
        default="Pending_Destination",
        nullable=False,
        index=True,
    )
    reason = Column(String(255), nullable=False)
    preserve_attendance = Column(Boolean, default=True, nullable=False)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(TIMESTAMP, server_default=func.current_timestamp(), nullable=False)
