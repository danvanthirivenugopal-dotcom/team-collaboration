-- ============================================================
-- Face AI Attendance System — Initial Normalized Schema
-- Target Database: sbsteqgf_faceai (MySQL 8.0+)
-- Idempotent: uses CREATE TABLE IF NOT EXISTS (never drops data)
-- ============================================================

CREATE TABLE IF NOT EXISTS companies (
    id BIGINT NOT NULL AUTO_INCREMENT,
    company_name VARCHAR(150) NOT NULL,
    company_code VARCHAR(40) NOT NULL,
    contact_person_name VARCHAR(150) NOT NULL,
    email VARCHAR(191) NOT NULL,
    phone_number VARCHAR(35) NOT NULL,
    status ENUM('Pending','Approved','Rejected','Suspended') NOT NULL DEFAULT 'Pending',
    timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata',
    address VARCHAR(255) DEFAULT NULL,
    scanner_enabled TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_companies_code (company_code),
    UNIQUE KEY uq_companies_email (email),
    KEY idx_companies_status (status),
    KEY idx_companies_name (company_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS shifts (
    id BIGINT NOT NULL AUTO_INCREMENT,
    company_id BIGINT NOT NULL,
    shift_name VARCHAR(100) NOT NULL,
    start_time TIME NOT NULL DEFAULT '09:00:00',
    end_time TIME NOT NULL DEFAULT '18:00:00',
    grace_period_minutes INT NOT NULL DEFAULT 15,
    early_departure_minutes INT NOT NULL DEFAULT 15,
    min_working_hours DECIMAL(5,2) NOT NULL DEFAULT 8.00,
    half_day_hours DECIMAL(5,2) NOT NULL DEFAULT 4.00,
    crosses_midnight TINYINT(1) NOT NULL DEFAULT 0,
    is_default TINYINT(1) NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_company_shift_name (company_id, shift_name),
    KEY idx_shifts_company (company_id),
    CONSTRAINT fk_shifts_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS users (
    id BIGINT NOT NULL AUTO_INCREMENT,
    employee_code VARCHAR(40) DEFAULT NULL,
    full_name VARCHAR(150) NOT NULL,
    email VARCHAR(191) NOT NULL,
    phone_number VARCHAR(35) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role ENUM(
        'Guest',
        'User',
        'Intern',
        'Premium_User',
        'Developer',
        'Admin',
        'Company_Admin',
        'Platform_Super_Admin'
    ) NOT NULL DEFAULT 'User',
    account_type ENUM('Individual','Company') NOT NULL DEFAULT 'Individual',
    company_id BIGINT DEFAULT NULL,
    shift_id BIGINT DEFAULT NULL,
    department VARCHAR(100) DEFAULT NULL,
    approval_status ENUM('Pending','Approved','Rejected','Suspended') NOT NULL DEFAULT 'Pending',
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    biometric_consent TINYINT(1) NOT NULL DEFAULT 0,
    biometric_consent_at DATETIME DEFAULT NULL,
    terms_accepted TINYINT(1) NOT NULL DEFAULT 0,
    face_enrolled TINYINT(1) NOT NULL DEFAULT 0,
    last_face_update DATETIME DEFAULT NULL,
    attendance_points DECIMAL(8,2) NOT NULL DEFAULT 0.00,
    login_attempts INT NOT NULL DEFAULT 0,
    lockout_until DATETIME DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_users_email (email),
    UNIQUE KEY uq_users_employee_code (employee_code),
    KEY idx_users_company (company_id),
    KEY idx_users_role (role),
    KEY idx_users_status (approval_status),
    KEY idx_users_shift (shift_id),
    CONSTRAINT fk_users_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE SET NULL,
    CONSTRAINT fk_users_shift FOREIGN KEY (shift_id) REFERENCES shifts (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Maps authorized Company_Admin/Admin accounts to one or more companies
CREATE TABLE IF NOT EXISTS company_memberships (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    company_id BIGINT NOT NULL,
    membership_role ENUM(
        'User',
        'Intern',
        'Premium_User',
        'Developer',
        'Admin',
        'Company_Admin'
    ) NOT NULL DEFAULT 'User',
    is_primary TINYINT(1) NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_membership_user_company (user_id, company_id),
    KEY idx_membership_company (company_id),
    CONSTRAINT fk_membership_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT fk_membership_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS attendance_rules (
    id BIGINT NOT NULL AUTO_INCREMENT,
    company_id BIGINT NOT NULL,
    rule_name VARCHAR(120) NOT NULL DEFAULT 'Standard Attendance Rule',
    shift_start_time TIME NOT NULL DEFAULT '09:00:00',
    shift_end_time TIME NOT NULL DEFAULT '18:00:00',
    grace_period_minutes INT NOT NULL DEFAULT 15,
    early_departure_minutes INT NOT NULL DEFAULT 15,
    min_working_hours DECIMAL(5,2) NOT NULL DEFAULT 8.00,
    crosses_midnight TINYINT(1) NOT NULL DEFAULT 0,
    allow_multiple_stays TINYINT(1) NOT NULL DEFAULT 1,
    leave_credit_points DECIMAL(5,2) NOT NULL DEFAULT 1.00,
    rule_description TEXT DEFAULT NULL,
    updated_by BIGINT DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_rules_company (company_id),
    CONSTRAINT fk_rules_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE,
    CONSTRAINT fk_rules_updated_by FOREIGN KEY (updated_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Encrypted 512-D normalized embeddings (no permanent raw enrollment photos)
CREATE TABLE IF NOT EXISTS face_embeddings (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    company_id BIGINT DEFAULT NULL,
    pose_label ENUM('front','left','right','up','down','aggregate') NOT NULL,
    embedding_dim INT NOT NULL DEFAULT 512,
    embedding_encrypted LONGBLOB NOT NULL,
    model_name VARCHAR(64) NOT NULL DEFAULT 'insightface_arcface',
    quality_score FLOAT DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME DEFAULT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_user_pose (user_id, pose_label),
    KEY idx_face_company (company_id),
    CONSTRAINT fk_face_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT fk_face_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS attendance_records (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    company_id BIGINT NOT NULL,
    shift_id BIGINT DEFAULT NULL,
    attendance_date DATE NOT NULL,
    check_in_time DATETIME NOT NULL,
    check_out_time DATETIME DEFAULT NULL,
    working_hours DECIMAL(6,2) DEFAULT NULL,
    status ENUM('Checked_In','Checked_Out','Present','Late','Half_Day','Early_Departure','Absent','On_Leave') NOT NULL DEFAULT 'Checked_In',
    is_late TINYINT(1) NOT NULL DEFAULT 0,
    is_early_departure TINYINT(1) NOT NULL DEFAULT 0,
    check_in_confidence FLOAT DEFAULT NULL,
    check_out_confidence FLOAT DEFAULT NULL,
    stay_count INT NOT NULL DEFAULT 0,
    notes VARCHAR(255) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_att_user_company_date (user_id, company_id, attendance_date),
    KEY idx_att_company_date (company_id, attendance_date),
    KEY idx_att_user_date (user_id, attendance_date),
    KEY idx_att_status (status),
    CONSTRAINT fk_att_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT fk_att_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE,
    CONSTRAINT fk_att_shift FOREIGN KEY (shift_id) REFERENCES shifts (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Logs every real recognition/scan event for accurate performance stats (no invented accuracy!)
CREATE TABLE IF NOT EXISTS attendance_scan_logs (
    id BIGINT NOT NULL AUTO_INCREMENT,
    company_id BIGINT DEFAULT NULL,
    matched_user_id BIGINT DEFAULT NULL,
    scanned_by_user_id BIGINT DEFAULT NULL,
    event_type ENUM('CHECK_IN','PROMPT_LEAVE_STAY','LEAVE_CONFIRMED','STAY_CONFIRMED','ALREADY_CHECKED_OUT','UNKNOWN_FACE','LOW_QUALITY','LIVENESS_FAILED','ERROR') NOT NULL,
    similarity_score FLOAT DEFAULT NULL,
    liveness_score FLOAT DEFAULT NULL,
    blur_score FLOAT DEFAULT NULL,
    brightness_score FLOAT DEFAULT NULL,
    message VARCHAR(255) DEFAULT NULL,
    ip_address VARCHAR(45) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_scan_company_time (company_id, created_at),
    KEY idx_scan_event (event_type),
    KEY idx_scan_user (matched_user_id),
    CONSTRAINT fk_scan_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE SET NULL,
    CONSTRAINT fk_scan_matched_user FOREIGN KEY (matched_user_id) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT fk_scan_actor FOREIGN KEY (scanned_by_user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS leave_requests (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    company_id BIGINT DEFAULT NULL,
    leave_type ENUM('Casual','Sick','Emergency','Academic','Permission','Other') NOT NULL DEFAULT 'Casual',
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    reason TEXT NOT NULL,
    status ENUM('Pending','Approved','Rejected') NOT NULL DEFAULT 'Pending',
    credit_points_awarded DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    reviewed_by BIGINT DEFAULT NULL,
    review_note VARCHAR(255) DEFAULT NULL,
    reviewed_at DATETIME DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_leave_company_status (company_id, status),
    KEY idx_leave_user (user_id),
    CONSTRAINT fk_leave_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT fk_leave_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE SET NULL,
    CONSTRAINT fk_leave_reviewer FOREIGN KEY (reviewed_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS feedback_comments (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT DEFAULT NULL,
    author_name VARCHAR(120) NOT NULL,
    author_email VARCHAR(191) DEFAULT NULL,
    rating INT NOT NULL DEFAULT 5,
    comment_text TEXT NOT NULL,
    status ENUM('Pending','Approved','Rejected') NOT NULL DEFAULT 'Pending',
    moderated_by BIGINT DEFAULT NULL,
    moderated_at DATETIME DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_feedback_status (status),
    KEY idx_feedback_user (user_id),
    CONSTRAINT fk_feedback_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT fk_feedback_moderator FOREIGN KEY (moderated_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS captcha_verifications (
    id BIGINT NOT NULL AUTO_INCREMENT,
    captcha_key VARCHAR(64) NOT NULL,
    captcha_answer_hash VARCHAR(64) NOT NULL,
    expires_at DATETIME NOT NULL,
    used TINYINT(1) NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_captcha_key (captcha_key),
    KEY idx_captcha_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    expires_at DATETIME NOT NULL,
    used TINYINT(1) NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_reset_token_hash (token_hash),
    KEY idx_reset_user (user_id),
    CONSTRAINT fk_reset_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS notifications (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id BIGINT DEFAULT NULL,
    company_id BIGINT DEFAULT NULL,
    title VARCHAR(150) NOT NULL,
    message TEXT NOT NULL,
    notification_type ENUM('INFO','APPROVAL','LEAVE','ATTENDANCE','SECURITY','SYSTEM') NOT NULL DEFAULT 'INFO',
    is_read TINYINT(1) NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_notif_user_read (user_id, is_read),
    KEY idx_notif_company (company_id),
    CONSTRAINT fk_notif_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT fk_notif_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS audit_logs (
    id BIGINT NOT NULL AUTO_INCREMENT,
    actor_user_id BIGINT DEFAULT NULL,
    company_id BIGINT DEFAULT NULL,
    target_user_id BIGINT DEFAULT NULL,
    action VARCHAR(120) NOT NULL,
    details VARCHAR(500) DEFAULT NULL,
    severity ENUM('INFO','WARNING','ERROR','SECURITY') NOT NULL DEFAULT 'INFO',
    ip_address VARCHAR(45) DEFAULT NULL,
    user_agent VARCHAR(255) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_audit_company_time (company_id, created_at),
    KEY idx_audit_actor (actor_user_id),
    KEY idx_audit_severity (severity),
    KEY idx_audit_action (action),
    CONSTRAINT fk_audit_actor FOREIGN KEY (actor_user_id) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT fk_audit_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE SET NULL,
    CONSTRAINT fk_audit_target FOREIGN KEY (target_user_id) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS system_settings (
    setting_key VARCHAR(100) NOT NULL,
    setting_value TEXT NOT NULL,
    category VARCHAR(50) NOT NULL DEFAULT 'general',
    description VARCHAR(255) DEFAULT NULL,
    updated_by BIGINT DEFAULT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (setting_key),
    CONSTRAINT fk_sys_settings_user FOREIGN KEY (updated_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT IGNORE INTO system_settings (setting_key, setting_value, category, description) VALUES
('public_attendance_rule', 'Employees must scan their face at the authorized company scanner on arrival (Check-In) and confirm Leave or Stay on their subsequent scan (Check-Out). Unknown faces are never marked.', 'attendance', 'Displayed on the public Home Page Attendance Rule card'),
('auto_approve_individual', 'false', 'security', 'Whether newly registered individual accounts require manual approval'),
('auto_approve_company', 'false', 'security', 'Whether newly registered companies require Platform Super Admin approval'),
('enable_intern_category', 'true', 'roles', 'Enable Intern role/category in Participation dashboard'),
('face_match_threshold', '0.45', 'recognition', 'Cosine similarity threshold for ArcFace 512-D recognition'),
('liveness_min_score', '0.35', 'recognition', 'Minimum passive liveness score required to accept a scan'),
('biometric_retention_days', '365', 'privacy', 'Number of days encrypted biometric templates are retained'),
('smtp_notifications_enabled', 'false', 'notifications', 'Send email notifications when SMTP credentials are configured');
