-- ============================================================
-- Migration 003: Auth Security, MFA, Email Verification, Sessions
-- Idempotent: preserves all existing users and records
-- ============================================================

SET @dbname = DATABASE();

SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='email_verified');
SET @s1 = IF(@c1=0, "ALTER TABLE users ADD COLUMN email_verified TINYINT(1) NOT NULL DEFAULT 0 AFTER approval_status", 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='email_verification_token_hash');
SET @s2 = IF(@c2=0, "ALTER TABLE users ADD COLUMN email_verification_token_hash VARCHAR(64) DEFAULT NULL AFTER email_verified", 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

SET @c3 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='email_verification_expires_at');
SET @s3 = IF(@c3=0, "ALTER TABLE users ADD COLUMN email_verification_expires_at DATETIME DEFAULT NULL AFTER email_verification_token_hash", 'SELECT 1');
PREPARE st3 FROM @s3; EXECUTE st3; DEALLOCATE PREPARE st3;

SET @c4 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='mfa_enabled');
SET @s4 = IF(@c4=0, "ALTER TABLE users ADD COLUMN mfa_enabled TINYINT(1) NOT NULL DEFAULT 0 AFTER lockout_until", 'SELECT 1');
PREPARE st4 FROM @s4; EXECUTE st4; DEALLOCATE PREPARE st4;

SET @c5 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='mfa_secret_encrypted');
SET @s5 = IF(@c5=0, "ALTER TABLE users ADD COLUMN mfa_secret_encrypted LONGBLOB DEFAULT NULL AFTER mfa_enabled", 'SELECT 1');
PREPARE st5 FROM @s5; EXECUTE st5; DEALLOCATE PREPARE st5;

CREATE TABLE IF NOT EXISTS user_sessions (
    id BIGINT NOT NULL AUTO_INCREMENT,
    jti VARCHAR(64) NOT NULL,
    user_id BIGINT NOT NULL,
    role VARCHAR(40) NOT NULL,
    account_type ENUM('Individual','Company') NOT NULL,
    company_id BIGINT DEFAULT NULL,
    refresh_token_hash VARCHAR(64) NOT NULL,
    family_id VARCHAR(64) NOT NULL,
    expires_at DATETIME NOT NULL,
    revoked_at DATETIME DEFAULT NULL,
    ip_address VARCHAR(45) DEFAULT NULL,
    user_agent VARCHAR(255) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_session_jti (jti),
    UNIQUE KEY uq_session_refresh_hash (refresh_token_hash),
    KEY idx_session_user (user_id),
    KEY idx_session_family (family_id),
    CONSTRAINT fk_session_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
