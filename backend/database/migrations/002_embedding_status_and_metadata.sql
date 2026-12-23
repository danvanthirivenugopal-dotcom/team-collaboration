-- ============================================================
-- Migration 002: Add status and updated_at to face_embeddings
-- Safe & idempotent: preserves all existing user/biometric rows
-- ============================================================

SET @dbname = DATABASE();

SET @col_exists = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = @dbname AND TABLE_NAME = 'face_embeddings' AND COLUMN_NAME = 'status'
);
SET @sql_stmt = IF(
    @col_exists = 0,
    "ALTER TABLE face_embeddings ADD COLUMN status ENUM('Active','Revoked','Expired') NOT NULL DEFAULT 'Active' AFTER quality_score",
    'SELECT 1'
);
PREPARE stmt FROM @sql_stmt;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @col_upd = (
    SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_SCHEMA = @dbname AND TABLE_NAME = 'face_embeddings' AND COLUMN_NAME = 'updated_at'
);
SET @sql_upd = IF(
    @col_upd = 0,
    "ALTER TABLE face_embeddings ADD COLUMN updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP AFTER created_at",
    'SELECT 1'
);
PREPARE stmt2 FROM @sql_upd;
EXECUTE stmt2;
DEALLOCATE PREPARE stmt2;
