-- 012_master_upgrade.sql
-- Idempotent MySQL 8.4 migration for Modules 2, 3, 5, 6, 7
-- Preserves all existing tables, users, companies, attendance records, and biometric templates.

CREATE TABLE IF NOT EXISTS company_holidays (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    company_id BIGINT NOT NULL,
    holiday_date DATE NOT NULL,
    holiday_name VARCHAR(150) NOT NULL,
    is_optional BOOLEAN NOT NULL DEFAULT FALSE,
    created_by BIGINT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_company_holiday_date (company_id, holiday_date),
    KEY idx_company_holiday_lookup (company_id, holiday_date),
    CONSTRAINT fk_ch_company FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE,
    CONSTRAINT fk_ch_creator FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS attendance_correction_requests (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    company_id BIGINT NOT NULL,
    attendance_id BIGINT NULL,
    user_id BIGINT NOT NULL,
    requested_by BIGINT NOT NULL,
    attendance_date DATE NOT NULL,
    original_status VARCHAR(40) NULL,
    original_check_in DATETIME NULL,
    original_check_out DATETIME NULL,
    requested_status VARCHAR(40) NOT NULL,
    requested_check_in DATETIME NULL,
    requested_check_out DATETIME NULL,
    reason VARCHAR(500) NOT NULL,
    status ENUM('Pending', 'Approved', 'Rejected') NOT NULL DEFAULT 'Pending',
    reviewed_by BIGINT NULL,
    review_note VARCHAR(500) NULL,
    reviewed_at DATETIME NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY idx_acr_company_status (company_id, status, created_at),
    KEY idx_acr_user (user_id, created_at),
    CONSTRAINT fk_acr_company FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE,
    CONSTRAINT fk_acr_attendance FOREIGN KEY (attendance_id) REFERENCES attendance_records(id) ON DELETE SET NULL,
    CONSTRAINT fk_acr_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_acr_requester FOREIGN KEY (requested_by) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_acr_reviewer FOREIGN KEY (reviewed_by) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS company_announcements (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    company_id BIGINT NOT NULL,
    title VARCHAR(180) NOT NULL,
    message TEXT NOT NULL,
    target_department VARCHAR(120) NULL,
    target_role VARCHAR(40) NULL,
    published_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by BIGINT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    KEY idx_ca_company_active (company_id, is_active, published_at),
    CONSTRAINT fk_ca_company FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE,
    CONSTRAINT fk_ca_creator FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS department_transfer_logs (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    company_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    actor_user_id BIGINT NULL,
    previous_department VARCHAR(120) NULL,
    new_department VARCHAR(120) NULL,
    previous_designation VARCHAR(120) NULL,
    new_designation VARCHAR(120) NULL,
    effective_date DATE NULL,
    reason VARCHAR(255) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY idx_dtl_company_user (company_id, user_id, created_at),
    CONSTRAINT fk_dtl_company FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE,
    CONSTRAINT fk_dtl_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_dtl_actor FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

DROP PROCEDURE IF EXISTS sp_apply_012_master_upgrade;
DELIMITER $$
CREATE PROCEDURE sp_apply_012_master_upgrade()
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users' AND COLUMN_NAME = 'joining_date'
    ) THEN
        ALTER TABLE users ADD COLUMN joining_date DATE NULL AFTER exit_reason;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users' AND COLUMN_NAME = 'resignation_date'
    ) THEN
        ALTER TABLE users ADD COLUMN resignation_date DATE NULL AFTER joining_date;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'attendance_records' AND INDEX_NAME = 'idx_att_comp_late'
    ) THEN
        CREATE INDEX idx_att_comp_late ON attendance_records (company_id, is_late, attendance_date);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'notifications' AND INDEX_NAME = 'idx_notif_user_read'
    ) THEN
        CREATE INDEX idx_notif_user_read ON notifications (user_id, is_read, created_at);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'audit_logs' AND INDEX_NAME = 'idx_audit_comp_action'
    ) THEN
        CREATE INDEX idx_audit_comp_action ON audit_logs (company_id, action, created_at);
    END IF;
END$$
DELIMITER ;

CALL sp_apply_012_master_upgrade();
DROP PROCEDURE IF EXISTS sp_apply_012_master_upgrade;
