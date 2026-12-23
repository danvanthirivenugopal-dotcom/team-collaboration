-- Rollback Migration 015

ALTER TABLE users DROP COLUMN IF EXISTS registration_type;
ALTER TABLE companies
    DROP COLUMN IF EXISTS activated_at,
    DROP COLUMN IF EXISTS verified_at,
    DROP COLUMN IF EXISTS verification_expires_at,
    DROP COLUMN IF EXISTS verification_token_hash,
    DROP COLUMN IF EXISTS verification_status,
    DROP COLUMN IF EXISTS official_email;
