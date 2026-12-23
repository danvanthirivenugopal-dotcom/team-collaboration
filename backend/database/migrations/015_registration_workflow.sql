-- Migration 015: Company Pending Verification Workflow & User Registration Type Separation
-- Preserves all existing companies, users, attendance records, and biometric templates.

ALTER TABLE companies
    ADD COLUMN official_email VARCHAR(191) NULL AFTER email,
    ADD COLUMN verification_status ENUM('Pending', 'Verified', 'Rejected') NOT NULL DEFAULT 'Pending' AFTER status,
    ADD COLUMN verification_token_hash VARCHAR(64) NULL AFTER approved_at,
    ADD COLUMN verification_expires_at DATETIME NULL AFTER verification_token_hash,
    ADD COLUMN verified_at DATETIME NULL AFTER verification_expires_at,
    ADD COLUMN activated_at DATETIME NULL AFTER verified_at;

UPDATE companies
SET
    official_email = COALESCE(official_email, email),
    verification_status = CASE
        WHEN status = 'Approved' THEN 'Verified'
        WHEN status = 'Rejected' THEN 'Rejected'
        ELSE 'Pending'
    END,
    verified_at = CASE WHEN status = 'Approved' THEN COALESCE(approved_at, created_at) ELSE NULL END,
    activated_at = CASE WHEN status = 'Approved' THEN COALESCE(approved_at, created_at) ELSE NULL END;

ALTER TABLE users
    ADD COLUMN registration_type ENUM('User', 'Company') NOT NULL DEFAULT 'User' AFTER account_type;

UPDATE users
SET registration_type = CASE
    WHEN role = 'Company_Admin' OR account_type = 'Company' THEN 'Company'
    ELSE 'User'
END;
