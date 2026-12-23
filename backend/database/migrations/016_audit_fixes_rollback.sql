-- Rollback for Migration 016: Technical Audit Fixes
UPDATE attendance_scan_logs
SET event_type = 'ERROR'
WHERE event_type IN ('GUEST_ATTENDANCE_BLOCKED', 'PREMIUM_ATTENDANCE_BLOCKED');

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
        'ERROR'
    ) NOT NULL;
