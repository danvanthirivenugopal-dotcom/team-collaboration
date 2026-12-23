-- ============================================================
-- Migration 006: Enterprise Attendance, Leave Policies, Shifts, Scanners & Lifecycle
-- Idempotent: preserves all existing records & tables
-- ============================================================

SET @dbname = DATABASE();

-- 1. Shifts: category + weekly off-days
SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='shifts' AND COLUMN_NAME='shift_category');
SET @s1 = IF(@c1=0, "ALTER TABLE shifts ADD COLUMN shift_category VARCHAR(32) NOT NULL DEFAULT 'Morning' AFTER shift_name", 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='shifts' AND COLUMN_NAME='weekly_off_days');
SET @s2 = IF(@c2=0, "ALTER TABLE shifts ADD COLUMN weekly_off_days VARCHAR(64) NOT NULL DEFAULT 'Sun' AFTER crosses_midnight", 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

-- 2. Attendance Rules: weekly off-days
SET @c3 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='attendance_rules' AND COLUMN_NAME='weekly_off_days');
SET @s3 = IF(@c3=0, "ALTER TABLE attendance_rules ADD COLUMN weekly_off_days VARCHAR(64) NOT NULL DEFAULT 'Sun' AFTER crosses_midnight", 'SELECT 1');
PREPARE st3 FROM @s3; EXECUTE st3; DEALLOCATE PREPARE st3;

-- 3. Users: designation & employee lifecycle tracking
SET @c4 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='designation');
SET @s4 = IF(@c4=0, "ALTER TABLE users ADD COLUMN designation VARCHAR(100) DEFAULT NULL AFTER department", 'SELECT 1');
PREPARE st4 FROM @s4; EXECUTE st4; DEALLOCATE PREPARE st4;

SET @c5 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='employment_status');
SET @s5 = IF(@c5=0, "ALTER TABLE users ADD COLUMN employment_status ENUM('Onboarding','Active','On_Leave','Notice_Period','Exited') NOT NULL DEFAULT 'Active' AFTER designation", 'SELECT 1');
PREPARE st5 FROM @s5; EXECUTE st5; DEALLOCATE PREPARE st5;

SET @c6 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='exit_date');
SET @s6 = IF(@c6=0, "ALTER TABLE users ADD COLUMN exit_date DATE DEFAULT NULL AFTER employment_status", 'SELECT 1');
PREPARE st6 FROM @s6; EXECUTE st6; DEALLOCATE PREPARE st6;

SET @c7 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='exit_reason');
SET @s7 = IF(@c7=0, "ALTER TABLE users ADD COLUMN exit_reason VARCHAR(255) DEFAULT NULL AFTER exit_date", 'SELECT 1');
PREPARE st7 FROM @s7; EXECUTE st7; DEALLOCATE PREPARE st7;

-- 4. Leave Requests: custom company leave type label
SET @c8 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='leave_requests' AND COLUMN_NAME='custom_leave_type');
SET @s8 = IF(@c8=0, "ALTER TABLE leave_requests ADD COLUMN custom_leave_type VARCHAR(64) DEFAULT NULL AFTER leave_type", 'SELECT 1');
PREPARE st8 FROM @s8; EXECUTE st8; DEALLOCATE PREPARE st8;

-- 5. Attendance Scan Logs: scanner device id
SET @c9 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='attendance_scan_logs' AND COLUMN_NAME='scanner_device_id');
SET @s9 = IF(@c9=0, "ALTER TABLE attendance_scan_logs ADD COLUMN scanner_device_id BIGINT DEFAULT NULL AFTER scanned_by_user_id", 'SELECT 1');
PREPARE st9 FROM @s9; EXECUTE st9; DEALLOCATE PREPARE st9;

-- 6. Company Leave Policies (configurable leave types & annual balances per company)
CREATE TABLE IF NOT EXISTS company_leave_policies (
    id BIGINT NOT NULL AUTO_INCREMENT,
    company_id BIGINT NOT NULL,
    leave_type_name VARCHAR(64) NOT NULL,
    mapped_category ENUM('Casual','Sick','Emergency','Academic','Permission','Other') NOT NULL DEFAULT 'Other',
    annual_allowance DECIMAL(5,2) NOT NULL DEFAULT 12.00,
    requires_approval TINYINT(1) NOT NULL DEFAULT 1,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_company_leave_policy (company_id, leave_type_name),
    CONSTRAINT fk_leave_policy_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 7. Authorized Company Scanners (multiple scanners per company + connectivity & errors)
CREATE TABLE IF NOT EXISTS company_scanners (
    id BIGINT NOT NULL AUTO_INCREMENT,
    company_id BIGINT NOT NULL,
    scanner_code VARCHAR(64) NOT NULL,
    scanner_name VARCHAR(120) NOT NULL,
    location VARCHAR(150) DEFAULT NULL,
    auth_secret_hash VARCHAR(64) NOT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    last_heartbeat_at DATETIME DEFAULT NULL,
    last_scan_at DATETIME DEFAULT NULL,
    last_scan_status VARCHAR(64) DEFAULT NULL,
    last_error VARCHAR(255) DEFAULT NULL,
    created_by BIGINT DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_scanner_code (scanner_code),
    KEY idx_scanner_company (company_id, is_active),
    CONSTRAINT fk_scanner_company FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE,
    CONSTRAINT fk_scanner_creator FOREIGN KEY (created_by) REFERENCES users (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
