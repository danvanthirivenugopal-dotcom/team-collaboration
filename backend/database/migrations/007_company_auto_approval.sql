-- ============================================================
-- Migration 007: Automatic Company Registration Approval & Timestamps
-- Idempotent: preserves existing Suspended/Rejected companies and all records
-- ============================================================

SET @dbname = DATABASE();

-- 1. Add approved_at timestamp to companies and users
SET @c1 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='companies' AND COLUMN_NAME='approved_at');
SET @s1 = IF(@c1=0, "ALTER TABLE companies ADD COLUMN approved_at DATETIME DEFAULT NULL AFTER status", 'SELECT 1');
PREPARE st1 FROM @s1; EXECUTE st1; DEALLOCATE PREPARE st1;

SET @c2 = (SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA=@dbname AND TABLE_NAME='users' AND COLUMN_NAME='approved_at');
SET @s2 = IF(@c2=0, "ALTER TABLE users ADD COLUMN approved_at DATETIME DEFAULT NULL AFTER approval_status", 'SELECT 1');
PREPARE st2 FROM @s2; EXECUTE st2; DEALLOCATE PREPARE st2;

-- 2. Safely activate eligible Pending companies ONLY (never touch Suspended or Rejected companies)
UPDATE companies
SET status = 'Approved',
    approved_at = COALESCE(approved_at, CURRENT_TIMESTAMP)
WHERE status = 'Pending';

-- Backfill approved_at for previously approved companies missing timestamp
UPDATE companies
SET approved_at = COALESCE(approved_at, created_at, CURRENT_TIMESTAMP)
WHERE status = 'Approved' AND approved_at IS NULL;

-- 3. Activate Company_Admin owners belonging to eligible Approved companies (never Pending-blocked/Suspended/Rejected)
UPDATE users u
INNER JOIN companies c ON u.company_id = c.id
SET u.approval_status = 'Approved',
    u.is_active = 1,
    u.approved_at = COALESCE(u.approved_at, CURRENT_TIMESTAMP)
WHERE u.role = 'Company_Admin'
  AND u.approval_status = 'Pending'
  AND c.status = 'Approved';

-- 4. Update system_settings policy flag to reflect immediate company approval
INSERT INTO system_settings (setting_key, setting_value, category, description)
VALUES ('auto_approve_company', 'true', 'security', 'Newly registered companies receive Approved and Active status automatically')
ON DUPLICATE KEY UPDATE
    setting_value = 'true',
    description = 'Newly registered companies receive Approved and Active status automatically';
