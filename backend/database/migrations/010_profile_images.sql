-- ============================================================
-- Migration 010: Separate Profile Image Storage & Cache Versioning
-- Preserves all existing users, biometrics, and attendance records.
-- Biometric templates remain encrypted in face_embeddings; profile_image_path
-- stores only the internal non-public image key for profile/ID card/Team display.
-- ============================================================

SET @dbname = DATABASE();

SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='profile_image_path');
SET @s1 = IF(@c1=0, 'ALTER TABLE users ADD COLUMN profile_image_path VARCHAR(255) DEFAULT NULL AFTER last_face_update', 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='profile_image_version');
SET @s2 = IF(@c2=0, 'ALTER TABLE users ADD COLUMN profile_image_version INT NOT NULL DEFAULT 1 AFTER profile_image_path', 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

SET @c3 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='profile_image_updated_at');
SET @s3 = IF(@c3=0, 'ALTER TABLE users ADD COLUMN profile_image_updated_at DATETIME DEFAULT NULL AFTER profile_image_version', 'SELECT 1');
PREPARE st3 FROM @s3; EXECUTE st3; DEALLOCATE PREPARE st3;
