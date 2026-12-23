-- ============================================================
-- Migration 004: Session Inactivity Tracking & Tamper-Evident Audit Chain
-- Idempotent: preserves all existing records
-- ============================================================

SET @dbname = DATABASE();

SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='user_sessions' AND COLUMN_NAME='last_active_at');
SET @s1 = IF(@c1=0, "ALTER TABLE user_sessions ADD COLUMN last_active_at DATETIME DEFAULT NULL AFTER user_agent", 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='audit_logs' AND COLUMN_NAME='prev_hash');
SET @s2 = IF(@c2=0, "ALTER TABLE audit_logs ADD COLUMN prev_hash VARCHAR(64) DEFAULT NULL AFTER user_agent", 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

SET @c3 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='audit_logs' AND COLUMN_NAME='entry_hash');
SET @s3 = IF(@c3=0, "ALTER TABLE audit_logs ADD COLUMN entry_hash VARCHAR(64) DEFAULT NULL AFTER prev_hash", 'SELECT 1');
PREPARE st3 FROM @s3; EXECUTE st3; DEALLOCATE PREPARE st3;
