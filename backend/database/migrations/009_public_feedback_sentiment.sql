-- ============================================================
-- Migration 009: Public Feedback & Automatic Sentiment Classification
-- Idempotent: preserves all existing feedback_comments rows and converts legacy
-- Pending/Approved feedback cleanly into publicly visible feedback.
-- ============================================================

SET @dbname = DATABASE();

SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND COLUMN_NAME='sentiment_category');
SET @s1 = IF(@c1=0, "ALTER TABLE feedback_comments ADD COLUMN sentiment_category ENUM('POSITIVE','NEGATIVE','NEUTRAL_SUGGESTION','MIXED','NEEDS_REVIEW') NOT NULL DEFAULT 'NEUTRAL_SUGGESTION' AFTER status", 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND COLUMN_NAME='classification_confidence');
SET @s2 = IF(@c2=0, "ALTER TABLE feedback_comments ADD COLUMN classification_confidence FLOAT DEFAULT NULL AFTER sentiment_category", 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

SET @c3 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND COLUMN_NAME='visibility_status');
SET @s3 = IF(@c3=0, "ALTER TABLE feedback_comments ADD COLUMN visibility_status ENUM('PUBLIC','HIDDEN') NOT NULL DEFAULT 'PUBLIC' AFTER classification_confidence", 'SELECT 1');
PREPARE st3 FROM @s3; EXECUTE st3; DEALLOCATE PREPARE st3;

SET @c4 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND COLUMN_NAME='moderation_status');
SET @s4 = IF(@c4=0, "ALTER TABLE feedback_comments ADD COLUMN moderation_status ENUM('AUTO_PUBLISHED','APPROVED','FLAGGED','HIDDEN_BY_ADMIN','RESTORED') NOT NULL DEFAULT 'AUTO_PUBLISHED' AFTER visibility_status", 'SELECT 1');
PREPARE st4 FROM @s4; EXECUTE st4; DEALLOCATE PREPARE st4;

SET @c5 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND COLUMN_NAME='content_hash');
SET @s5 = IF(@c5=0, "ALTER TABLE feedback_comments ADD COLUMN content_hash VARCHAR(64) DEFAULT NULL AFTER moderation_status", 'SELECT 1');
PREPARE st5 FROM @s5; EXECUTE st5; DEALLOCATE PREPARE st5;

SET @c6 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND COLUMN_NAME='updated_at');
SET @s6 = IF(@c6=0, "ALTER TABLE feedback_comments ADD COLUMN updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP AFTER created_at", 'SELECT 1');
PREPARE st6 FROM @s6; EXECUTE st6; DEALLOCATE PREPARE st6;

-- Indexes for fast category, visibility & newest-first queries
SET @ix1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND INDEX_NAME='idx_fc_vis_sent_created');
SET @six1 = IF(@ix1=0, "CREATE INDEX idx_fc_vis_sent_created ON feedback_comments (visibility_status, sentiment_category, created_at)", 'SELECT 1');
PREPARE stix1 FROM @six1; EXECUTE stix1; DEALLOCATE PREPARE stix1;

SET @ix2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.STATISTICS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='feedback_comments' AND INDEX_NAME='idx_fc_hash');
SET @six2 = IF(@ix2=0, "CREATE INDEX idx_fc_hash ON feedback_comments (content_hash)", 'SELECT 1');
PREPARE stix2 FROM @six2; EXECUTE stix2; DEALLOCATE PREPARE stix2;

-- Migrate legacy Pending/Approved records to publicly visible without deleting any row
UPDATE feedback_comments
SET visibility_status = CASE WHEN status = 'Rejected' THEN 'HIDDEN' ELSE 'PUBLIC' END,
    moderation_status = CASE WHEN status = 'Approved' THEN 'APPROVED' WHEN status = 'Rejected' THEN 'HIDDEN_BY_ADMIN' ELSE 'AUTO_PUBLISHED' END,
    status = CASE WHEN status = 'Pending' THEN 'Approved' ELSE status END,
    sentiment_category = CASE WHEN rating >= 4 THEN 'POSITIVE' WHEN rating <= 2 THEN 'NEGATIVE' ELSE 'NEUTRAL_SUGGESTION' END;
