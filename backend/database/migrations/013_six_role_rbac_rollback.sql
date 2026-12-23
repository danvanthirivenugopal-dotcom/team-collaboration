-- 013_six_role_rbac_rollback.sql
-- Non-destructive rollback script restoring legacy role ENUM options if ever required.

ALTER TABLE users
    MODIFY COLUMN role ENUM('Guest','User','Intern','Premium_User','Developer','Admin','Company_Admin','Platform_Super_Admin')
    COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'User';

ALTER TABLE company_memberships
    MODIFY COLUMN membership_role ENUM('User','Intern','Premium_User','Developer','Admin','Company_Admin')
    COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'User';
