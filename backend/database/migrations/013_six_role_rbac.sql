-- 013_six_role_rbac.sql
-- Safe idempotent migration to 6-role RBAC architecture:
-- ('Guest', 'User', 'Premium_User', 'Developer', 'Admin', 'Company_Admin')
-- Preserves all companies, users, attendance records, face embeddings, leave records, and audit logs.

-- 1. Safely map retired role names before narrowing ENUMs
UPDATE users SET role = 'Premium_User' WHERE role = 'Intern';
UPDATE users SET role = 'Company_Admin' WHERE role = 'Platform_Super_Admin';

UPDATE company_memberships SET membership_role = 'Premium_User' WHERE membership_role = 'Intern';

UPDATE user_sessions SET role = 'Premium_User' WHERE role = 'Intern';
UPDATE user_sessions SET role = 'Company_Admin' WHERE role = 'Platform_Super_Admin';

-- 2. Narrow ENUM definitions on users and company_memberships to the 6 canonical roles
ALTER TABLE users
    MODIFY COLUMN role ENUM('Guest','User','Premium_User','Developer','Admin','Company_Admin')
    COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'Guest';

ALTER TABLE company_memberships
    MODIFY COLUMN membership_role ENUM('Guest','User','Premium_User','Developer','Admin','Company_Admin')
    COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'User';

-- 3. Extend role_conversion_logs with actor_role and operation_status for full role-change audit compliance
DROP PROCEDURE IF EXISTS sp_apply_013_six_role_rbac;
DELIMITER $$
CREATE PROCEDURE sp_apply_013_six_role_rbac()
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'role_conversion_logs' AND COLUMN_NAME = 'actor_role'
    ) THEN
        ALTER TABLE role_conversion_logs ADD COLUMN actor_role VARCHAR(40) NULL AFTER actor_user_id;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'role_conversion_logs' AND COLUMN_NAME = 'operation_status'
    ) THEN
        ALTER TABLE role_conversion_logs ADD COLUMN operation_status VARCHAR(30) NOT NULL DEFAULT 'SUCCESS' AFTER reason;
    END IF;
END$$
DELIMITER ;

CALL sp_apply_013_six_role_rbac();
DROP PROCEDURE IF EXISTS sp_apply_013_six_role_rbac;
