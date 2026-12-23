-- Migration 016: Technical Audit Fixes
-- 1. Extend attendance_scan_logs.event_type ENUM to include GUEST_ATTENDANCE_BLOCKED and PREMIUM_ATTENDANCE_BLOCKED
--    (fixes MySQL truncation / 503 errors when Guest or Premium_User accounts scan at the attendance scanner).
-- 2. Clean up expired CAPTCHA verification records.

ALTER TABLE attendance_scan_logs
    MODIFY COLUMN event_type ENUM(
        'CHECK_IN',
        'PROMPT_LEAVE_STAY',
        'LEAVE_CONFIRMED',
        'STAY_CONFIRMED',
        'ALREADY_CHECKED_OUT',
        'UNKNOWN_FACE',
        'LOW_QUALITY',
        'LIVENESS_FAILED',
        'POSSIBLE_PRESENTATION_ATTACK',
        'MULTIPLE_FACES',
        'VERIFICATION_UNCERTAIN',
        'GUEST_ATTENDANCE_BLOCKED',
        'PREMIUM_ATTENDANCE_BLOCKED',
        'ERROR'
    ) NOT NULL;

DELETE FROM captcha_verifications
WHERE expires_at < UTC_TIMESTAMP();
