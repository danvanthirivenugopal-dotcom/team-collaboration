-- ============================================================
-- Migration 008: User Approval Tracking & Role Conversion History
-- Idempotent & reversible: preserves all existing users, roles, biometrics, and attendance.
-- ============================================================

SET @dbname = DATABASE();

-- 1. Approval, rejection, and last_login tracking columns on users
SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='approved_by');
SET @s1 = IF(@c1=0, "ALTER TABLE users ADD COLUMN approved_by BIGINT DEFAULT NULL AFTER approved_at", 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='rejected_by');
SET @s2 = IF(@c2=0, "ALTER TABLE users ADD COLUMN rejected_by BIGINT DEFAULT NULL AFTER approved_by", 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

SET @c3 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='rejected_at');
SET @s3 = IF(@c3=0, "ALTER TABLE users ADD COLUMN rejected_at DATETIME DEFAULT NULL AFTER rejected_by", 'SELECT 1');
PREPARE st3 FROM @s3; EXECUTE st3; DEALLOCATE PREPARE st3;

SET @c4 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='rejection_reason');
SET @s4 = IF(@c4=0, "ALTER TABLE users ADD COLUMN rejection_reason VARCHAR(255) DEFAULT NULL AFTER rejected_at", 'SELECT 1');
PREPARE st4 FROM @s4; EXECUTE st4; DEALLOCATE PREPARE st4;

SET @c5 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='last_login_at');
SET @s5 = IF(@c5=0, "ALTER TABLE users ADD COLUMN last_login_at DATETIME DEFAULT NULL AFTER lockout_until", 'SELECT 1');
PREPARE st5 FROM @s5; EXECUTE st5; DEALLOCATE PREPARE st5;

-- 2. Structured Role Conversion History table
CREATE TABLE IF NOT EXISTS role_conversion_logs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    target_user_id BIGINT NOT NULL,
    company_id BIGINT NULL,
    actor_user_id BIGINT NULL,
    previous_role VARCHAR(40) NOT NULL,
    new_role VARCHAR(40) NOT NULL,
    reason VARCHAR(255) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_role_conv_target FOREIGN KEY (target_user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_role_conv_company FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE SET NULL,
    CONSTRAINT fk_role_conv_actor FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL,
    INDEX idx_role_conv_target (target_user_id, created_at),
    INDEX idx_role_conv_company (company_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
