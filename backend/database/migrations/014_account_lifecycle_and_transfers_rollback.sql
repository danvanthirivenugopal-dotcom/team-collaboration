-- Rollback Migration 014: Remove account_status column and company_transfer_requests table

DROP TABLE IF EXISTS company_transfer_requests;
ALTER TABLE users DROP COLUMN IF EXISTS account_status;
