-- ============================================================
-- Migration 011: Twin / Similar-Face Additional Identity Verification
-- Preserves all existing users, biometrics, and attendance records.
-- Stores Argon2id-hashed personal PINs and lockout state; never plaintext PINs.
-- ============================================================

SET @dbname = DATABASE();

SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='require_secondary_verification');
SET @s1 = IF(@c1=0, 'ALTER TABLE users ADD COLUMN require_secondary_verification TINYINT(1) NOT NULL DEFAULT 0 AFTER profile_image_updated_at', 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='secondary_pin_hash');
SET @s2 = IF(@c2=0, 'ALTER TABLE users ADD COLUMN secondary_pin_hash VARCHAR(255) DEFAULT NULL AFTER require_secondary_verification', 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

SET @c3 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='secondary_pin_attempts');
SET @s3 = IF(@c3=0, 'ALTER TABLE users ADD COLUMN secondary_pin_attempts INT NOT NULL DEFAULT 0 AFTER secondary_pin_hash', 'SELECT 1');
PREPARE st3 FROM @s3; EXECUTE st3; DEALLOCATE PREPARE st3;

SET @c4 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='secondary_pin_lockout_until');
SET @s4 = IF(@c4=0, 'ALTER TABLE users ADD COLUMN secondary_pin_lockout_until DATETIME DEFAULT NULL AFTER secondary_pin_attempts', 'SELECT 1');
PREPARE st4 FROM @s4; EXECUTE st4; DEALLOCATE PREPARE st4;

SET @c5 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='secondary_pin_updated_at');
SET @s5 = IF(@c5=0, 'ALTER TABLE users ADD COLUMN secondary_pin_updated_at DATETIME DEFAULT NULL AFTER secondary_pin_lockout_until', 'SELECT 1');
PREPARE st5 FROM @s5; EXECUTE st5; DEALLOCATE PREPARE st5;
