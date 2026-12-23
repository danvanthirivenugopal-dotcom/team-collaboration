-- Migration 014: Explicit Account Lifecycle Statuses & Two-Company Authorized Employee Transfers
-- Preserves all existing companies, users, attendance records, and biometric templates.

ALTER TABLE users
    ADD COLUMN account_status ENUM('Pending', 'Active', 'Suspended', 'Inactive', 'Rejected') NOT NULL DEFAULT 'Pending' AFTER approval_status;

UPDATE users
SET account_status = CASE
    WHEN approval_status = 'Rejected' THEN 'Rejected'
    WHEN approval_status = 'Suspended' THEN 'Suspended'
    WHEN approval_status = 'Pending' THEN 'Pending'
    WHEN approval_status = 'Approved' AND is_active = 1 THEN 'Active'
    ELSE 'Inactive'
END;

CREATE TABLE IF NOT EXISTS company_transfer_requests (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    from_company_id BIGINT NOT NULL,
    to_company_id BIGINT NOT NULL,
    initiated_by BIGINT NOT NULL,
    approved_by BIGINT NULL,
    status ENUM('Pending_Destination', 'Approved', 'Rejected', 'Cancelled') NOT NULL DEFAULT 'Pending_Destination',
    reason VARCHAR(255) NOT NULL,
    preserve_attendance TINYINT(1) NOT NULL DEFAULT 1,
    decided_at DATETIME NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_ctr_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_ctr_from_comp FOREIGN KEY (from_company_id) REFERENCES companies(id) ON DELETE CASCADE,
    CONSTRAINT fk_ctr_to_comp FOREIGN KEY (to_company_id) REFERENCES companies(id) ON DELETE CASCADE,
    INDEX idx_ctr_from (from_company_id, status),
    INDEX idx_ctr_to (to_company_id, status),
    INDEX idx_ctr_user (user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
