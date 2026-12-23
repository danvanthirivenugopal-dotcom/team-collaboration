-- ============================================================
-- Migration 005: Anti-Spoofing & Malpractice Security Events
-- Idempotent: preserves all existing records & tables
-- ============================================================

CREATE TABLE IF NOT EXISTS security_events (
    id BIGINT NOT NULL AUTO_INCREMENT,
    company_id BIGINT NULL,
    scanner_id BIGINT NULL,
    matched_user_id BIGINT NULL,
    detection_category VARCHAR(64) NOT NULL,
    verification_result ENUM(
        'LIVE_AND_MATCHED',
        'POSSIBLE_PRESENTATION_ATTACK',
        'LIVENESS_FAILED',
        'UNKNOWN_FACE',
        'MULTIPLE_FACES',
        'POOR_QUALITY',
        'VERIFICATION_UNCERTAIN'
    ) NOT NULL,
    risk_level ENUM('Low', 'Medium', 'High', 'Critical') NOT NULL DEFAULT 'Low',
    review_status ENUM('Pending_Review', 'Reviewed_False_Positive', 'Confirmed_Incident', 'Dismissed') NOT NULL DEFAULT 'Pending_Review',
    technical_metadata TEXT NULL,
    ip_address VARCHAR(45) NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_sec_events_company_created (company_id, created_at),
    KEY idx_sec_events_result_risk (verification_result, risk_level),
    CONSTRAINT fk_sec_events_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE SET NULL,
    CONSTRAINT fk_sec_events_scanner FOREIGN KEY (scanner_id) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT fk_sec_events_matched_user FOREIGN KEY (matched_user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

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
