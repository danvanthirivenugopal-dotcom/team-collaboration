"""Pydantic v2 request and response validation schemas."""
from datetime import date, datetime, time
from typing import Literal, Optional
from pydantic import BaseModel, EmailStr, Field


PoseLabel = Literal["front", "left", "right", "up", "down"]
AccountType = Literal["Individual", "Company"]
AssignableRole = Literal["Guest", "User", "Premium_User", "Developer", "Admin", "Company_Admin"]
AllRole = Literal["Guest", "User", "Premium_User", "Developer", "Admin", "Company_Admin"]
ApprovalStatus = Literal["Pending", "Approved", "Rejected", "Suspended"]
LeaveType = Literal["Casual", "Sick", "Emergency", "Academic", "Permission", "Other"]


class LoginRequest(BaseModel):
    account_type: AccountType
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    company_id: Optional[int] = None
    captcha_key: str = Field(min_length=8, max_length=64)
    captcha_answer: str = Field(min_length=1, max_length=16)
    mfa_code: Optional[str] = Field(default=None, max_length=12)


class RefreshRequest(BaseModel):
    refresh_token: Optional[str] = Field(default=None, min_length=16, max_length=256)


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=16, max_length=256)


class MfaEnableRequest(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class CompanyLookupRequest(BaseModel):
    email: EmailStr


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class RecoveryInitRequest(BaseModel):
    email: EmailStr


class RecoveryChallengeRequest(BaseModel):
    recovery_session_id: str = Field(min_length=12, max_length=128)


class RecoveryVerifyFaceRequest(BaseModel):
    recovery_session_id: str = Field(min_length=12, max_length=128)
    challenge_id: str = Field(min_length=12, max_length=128)
    frames: list[str] = Field(min_length=1, max_length=6)


class RecoveryResetPasswordRequest(BaseModel):
    recovery_session_id: str = Field(min_length=12, max_length=128)
    recovery_token: str = Field(min_length=16, max_length=512)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)


class RecoveryAssistRequest(BaseModel):
    email: EmailStr
    reason: Literal["Camera unavailable", "Changed appearance", "Hardware / permission issue"] = "Camera unavailable"


class ResetPasswordRequest(BaseModel):
    token: str = Field(min_length=16, max_length=256)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)


class EnrollmentFrameRequest(BaseModel):
    enrollment_token: str = Field(min_length=16, max_length=128)
    pose_label: PoseLabel
    image_base64: str = Field(min_length=100)


class ReEnrollRequest(BaseModel):
    enrollment_token: str = Field(min_length=16, max_length=128)
    biometric_consent: bool


class IndividualRegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    country_code: str = Field(default="+91", max_length=8)
    phone_number: str = Field(min_length=6, max_length=20)
    company_id: int = Field(gt=0)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)
    terms_accepted: bool
    biometric_consent: bool
    profile_photo_consent: bool = False
    enrollment_token: str = Field(min_length=16, max_length=128)
    registration_source: Literal["self", "scanner_guest"] = "self"


class CompanyRegisterRequest(BaseModel):
    contact_person_name: str = Field(min_length=2, max_length=150)
    company_name: str = Field(min_length=2, max_length=150)
    company_address: str = Field(default="Headquarters", min_length=3, max_length=255)
    company_email: Optional[EmailStr] = None
    company_phone: Optional[str] = Field(default=None, min_length=6, max_length=25)
    country_code: str = Field(default="+91", max_length=8)
    phone_number: str = Field(min_length=6, max_length=20)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)
    terms_accepted: bool
    biometric_consent: bool
    profile_photo_consent: bool = False
    enrollment_token: str = Field(min_length=16, max_length=128)
    registration_source: Literal["self", "scanner_guest"] = "self"


class CompanyVerifyActivateRequest(BaseModel):
    company_id: int = Field(gt=0)
    email: EmailStr
    verification_token: str = Field(min_length=12, max_length=256)
    password: Optional[str] = Field(default=None, max_length=128)


class CompanyResendVerifyRequest(BaseModel):
    company_id: int = Field(gt=0)
    email: EmailStr


class ScannerAnalyzeRequest(BaseModel):
    challenge_id: Optional[str] = Field(default=None, min_length=12, max_length=128)
    frames: Optional[list[str]] = Field(default=None, max_length=6)
    image_base64: Optional[str] = Field(default=None, min_length=50)
    scanner_code: Optional[str] = Field(default=None, max_length=64)
    scanner_session_id: Optional[str] = Field(default=None, max_length=128)


class ScannerMultiAnalyzeRequest(BaseModel):
    session_id: Optional[str] = Field(default=None, min_length=4, max_length=128)
    image_base64: Optional[str] = Field(default=None, min_length=50)
    frames: Optional[list[str]] = Field(default=None, max_length=6)
    scanner_code: Optional[str] = Field(default=None, max_length=64)
    scanner_session_id: Optional[str] = Field(default=None, max_length=128)
    reset_tracks: bool = False


class ScannerSessionStartRequest(BaseModel):
    scanner_code: Optional[str] = Field(default=None, max_length=64)


class ScannerSessionStopRequest(BaseModel):
    scanner_session_id: str = Field(min_length=8, max_length=128)
    reason: Literal["manual_stop", "camera_disconnected", "timeout"] = "manual_stop"


class DashboardFaceDetectRequest(BaseModel):
    image_base64: str = Field(min_length=50)


class DashboardFaceVerifyRequest(BaseModel):
    challenge_id: str = Field(min_length=12, max_length=128)
    frames: list[str] = Field(min_length=1, max_length=6)


class ScannerRegisterRequest(BaseModel):
    scanner_name: str = Field(min_length=2, max_length=120)
    location: Optional[str] = Field(default=None, max_length=150)


class ScannerUpdateRequest(BaseModel):
    scanner_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    location: Optional[str] = Field(default=None, max_length=150)
    is_active: Optional[bool] = None


class ScannerHeartbeatRequest(BaseModel):
    scanner_code: str = Field(min_length=4, max_length=64)
    last_error: Optional[str] = Field(default=None, max_length=255)


class LeavePolicyUpsertRequest(BaseModel):
    leave_type_name: str = Field(min_length=2, max_length=64)
    mapped_category: LeaveType = "Other"
    annual_allowance: float = Field(ge=0.0, le=365.0, default=12.0)
    requires_approval: bool = True
    is_active: bool = True


class EmployeeTransferRequest(BaseModel):
    new_department: str = Field(min_length=2, max_length=100)
    new_designation: Optional[str] = Field(default=None, max_length=100)
    new_shift_id: Optional[int] = None
    effective_date: Optional[date] = None
    reason: str = Field(min_length=3, max_length=255)


class EmployeeExitRequest(BaseModel):
    exit_date: Optional[date] = None
    exit_reason: str = Field(min_length=3, max_length=255)
    delete_biometrics: bool = True


class AnnouncementCreateRequest(BaseModel):
    title: str = Field(min_length=3, max_length=180)
    message: str = Field(min_length=5, max_length=2500)
    target_department: Optional[str] = Field(default=None, max_length=120)
    target_role: Optional[str] = Field(default=None, max_length=40)
    expires_at: Optional[datetime] = None
    is_active: bool = True


class AnnouncementUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=3, max_length=180)
    message: Optional[str] = Field(default=None, min_length=5, max_length=2500)
    target_department: Optional[str] = Field(default=None, max_length=120)
    target_role: Optional[str] = Field(default=None, max_length=40)
    expires_at: Optional[datetime] = None
    is_active: Optional[bool] = None


class SecurityEventReviewRequest(BaseModel):
    review_status: Literal["Pending_Review", "Reviewed_False_Positive", "Confirmed_Incident", "Dismissed"]


class ScannerDecisionRequest(BaseModel):
    attendance_id: int
    decision: Literal["LEAVE", "STAY"]
    decision_token: str = Field(min_length=16, max_length=512)


class ScannerSecondaryVerifyRequest(BaseModel):
    verification_token: str = Field(min_length=16, max_length=2048)
    employee_code: str = Field(min_length=2, max_length=40)
    pin: str = Field(min_length=4, max_length=20)
    scanner_code: Optional[str] = Field(default=None, max_length=64)


class SecondaryPinUpdateRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_pin: str = Field(min_length=4, max_length=20)
    confirm_pin: str = Field(min_length=4, max_length=20)


class CommentCreateRequest(BaseModel):
    author_name: Optional[str] = Field(default=None, max_length=120)
    author_email: Optional[EmailStr] = None
    rating: int = Field(ge=1, le=5)
    comment_text: str = Field(min_length=5, max_length=1500)


class AdminCommentUpdateRequest(BaseModel):
    sentiment_category: Optional[Literal["POSITIVE", "NEGATIVE", "NEUTRAL_SUGGESTION", "MIXED", "NEEDS_REVIEW"]] = None
    visibility_status: Optional[Literal["PUBLIC", "HIDDEN"]] = None


class LeaveRequestCreate(BaseModel):
    leave_type: LeaveType = "Casual"
    custom_leave_type: Optional[str] = Field(default=None, max_length=64)
    start_date: date
    end_date: date
    reason: str = Field(min_length=5, max_length=1000)


class LeaveReviewRequest(BaseModel):
    status: Literal["Approved", "Rejected"]
    review_note: Optional[str] = Field(default=None, max_length=255)
    award_credit_points: bool = True


class EmployeeCreateRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: EmailStr
    phone_number: str = Field(min_length=6, max_length=35)
    department: Optional[str] = Field(default=None, max_length=100)
    designation: Optional[str] = Field(default=None, max_length=100)
    role: AssignableRole = "User"
    shift_id: Optional[int] = None
    password: str = Field(min_length=8, max_length=128)
    approval_status: Literal["Pending", "Approved"] = "Approved"
    joining_date: Optional[date] = None
    require_secondary_verification: bool = False
    secondary_pin: Optional[str] = Field(default=None, max_length=20)


class EmployeeUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    phone_number: Optional[str] = Field(default=None, min_length=6, max_length=35)
    department: Optional[str] = Field(default=None, max_length=100)
    designation: Optional[str] = Field(default=None, max_length=100)
    employment_status: Optional[Literal["Onboarding", "Active", "On_Leave", "Notice_Period", "Exited"]] = None
    role: Optional[AssignableRole] = None
    shift_id: Optional[int] = None
    approval_status: Optional[ApprovalStatus] = None
    account_status: Optional[Literal["Pending", "Active", "Suspended", "Inactive", "Rejected"]] = None
    is_active: Optional[bool] = None
    joining_date: Optional[date] = None
    resignation_date: Optional[date] = None
    require_secondary_verification: Optional[bool] = None
    secondary_pin: Optional[str] = Field(default=None, max_length=20)


class ShiftCreateRequest(BaseModel):
    shift_name: str = Field(min_length=2, max_length=100)
    shift_category: Literal["Morning", "Evening", "Night", "General", "Custom"] = "Morning"
    start_time: time
    end_time: time
    grace_period_minutes: int = Field(ge=0, le=180, default=15)
    early_departure_minutes: int = Field(ge=0, le=180, default=15)
    min_working_hours: float = Field(ge=1.0, le=24.0, default=8.0)
    half_day_hours: float = Field(ge=0.5, le=12.0, default=4.0)
    crosses_midnight: bool = False
    weekly_off_days: str = Field(default="Sun", max_length=64)
    is_default: bool = False


class AttendanceRuleUpdateRequest(BaseModel):
    rule_name: str = Field(min_length=2, max_length=120)
    shift_start_time: time
    shift_end_time: time
    grace_period_minutes: int = Field(ge=0, le=180)
    early_departure_minutes: int = Field(ge=0, le=180)
    min_working_hours: float = Field(ge=1.0, le=24.0)
    crosses_midnight: bool = False
    weekly_off_days: str = Field(default="Sun", max_length=64)
    allow_multiple_stays: bool = True
    leave_credit_points: float = Field(ge=0.0, le=10.0)
    rule_description: Optional[str] = Field(default=None, max_length=1000)


class CompanySettingsUpdateRequest(BaseModel):
    company_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    contact_person_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    phone_number: Optional[str] = Field(default=None, min_length=6, max_length=35)
    address: Optional[str] = Field(default=None, max_length=255)
    timezone: Optional[str] = Field(default=None, max_length=64)
    scanner_enabled: Optional[bool] = None


class AdminCompanyStatusRequest(BaseModel):
    status: Literal["Pending", "Approved", "Rejected", "Suspended"]


class AdminUserUpdateRequest(BaseModel):
    role: Optional[AllRole] = None
    approval_status: Optional[ApprovalStatus] = None
    is_active: Optional[bool] = None


class UserApprovalDecisionRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=255)
    verification_confirmed: bool = True


class RoleConversionRequest(BaseModel):
    new_role: AllRole
    reason: str = Field(min_length=3, max_length=255)


class AccountLifecycleActionRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=255)
    deactivation_category: Optional[Literal["Resigned", "Retired", "Completed_Intern", "Other"]] = "Resigned"


class CompanyTransferInitiateRequest(BaseModel):
    user_id: int
    to_company_id: int
    reason: str = Field(min_length=3, max_length=255)


class CompanyTransferDecisionRequest(BaseModel):
    decision: Literal["Approved", "Rejected"]
    reason: Optional[str] = Field(default=None, max_length=255)


class OwnershipTransferRequest(BaseModel):
    target_user_id: int
    step_down_to_role: Optional[Literal["Admin", "User"]] = "Admin"
    reason: str = Field(min_length=3, max_length=255)


class SystemSettingUpdateRequest(BaseModel):
    setting_value: str = Field(max_length=2000)


class AttendanceModifyRequest(BaseModel):
    status: Literal["Checked_In", "Checked_Out", "Present", "Late", "Half_Day", "Early_Departure", "Absent", "On_Leave"]
    notes: str = Field(min_length=3, max_length=255)


class ProfileUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    phone_number: Optional[str] = Field(default=None, min_length=6, max_length=35)
    department: Optional[str] = Field(default=None, max_length=100)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)


class CompanyHolidayCreateRequest(BaseModel):
    holiday_date: date
    holiday_name: str = Field(min_length=2, max_length=150)
    is_optional: bool = False


class AttendanceCorrectionSubmitRequest(BaseModel):
    attendance_id: Optional[int] = None
    attendance_date: date
    requested_status: Literal["Checked_In", "Checked_Out", "Late", "Early_Departure", "Half_Day", "On_Leave"]
    requested_check_in: Optional[datetime] = None
    requested_check_out: Optional[datetime] = None
    reason: str = Field(min_length=4, max_length=500)


class AttendanceCorrectionReviewRequest(BaseModel):
    decision: Literal["Approved", "Rejected"]
    review_note: Optional[str] = Field(default=None, max_length=500)
