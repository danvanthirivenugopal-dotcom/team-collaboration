"""Tamper-evident audit logging service with HMAC-SHA256 hash chaining."""
import hashlib
import hmac
from typing import Optional
from fastapi import Request
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.models import AuditLog
from backend.security.auth import get_client_ip


def _audit_key() -> bytes:
    key = settings.AUDIT_HMAC_KEY or settings.JWT_SECRET_KEY
    if not key or key.startswith("REPLACE_"):
        raise RuntimeError("AUDIT_HMAC_KEY or JWT_SECRET_KEY must be configured.")
    return key.encode("utf-8")


def _compute_entry_hash(
    prev_hash: str,
    actor_user_id: Optional[int],
    company_id: Optional[int],
    target_user_id: Optional[int],
    action: str,
    severity: str,
    details: Optional[str],
) -> str:
    payload = "|".join([
        prev_hash or "GENESIS",
        str(actor_user_id or ""),
        str(company_id or ""),
        str(target_user_id or ""),
        action,
        severity,
        details or "",
    ])
    return hmac.new(_audit_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def log_audit(
    db: Session,
    action: str,
    details: Optional[str] = None,
    actor_user_id: Optional[int] = None,
    company_id: Optional[int] = None,
    target_user_id: Optional[int] = None,
    severity: str = "INFO",
    request: Optional[Request] = None,
    ip_address: Optional[str] = None,
) -> None:
    ip = ip_address or (get_client_ip(request) if request else None)
    ua = (request.headers.get("user-agent") or "")[:255] if request else None
    clean_action = action[:120]
    clean_details = (details or "")[:500] if details else None

    last_row = db.query(AuditLog.entry_hash).order_by(AuditLog.id.desc()).with_for_update().first()
    prev_hash = (last_row[0] if last_row and last_row[0] else "GENESIS")
    entry_hash = _compute_entry_hash(
        prev_hash=prev_hash,
        actor_user_id=actor_user_id,
        company_id=company_id,
        target_user_id=target_user_id,
        action=clean_action,
        severity=severity,
        details=clean_details,
    )

    entry = AuditLog(
        actor_user_id=actor_user_id,
        company_id=company_id,
        target_user_id=target_user_id,
        action=clean_action,
        details=clean_details,
        severity=severity,
        ip_address=ip,
        user_agent=ua,
        prev_hash=prev_hash,
        entry_hash=entry_hash,
    )
    db.add(entry)
    db.flush()


def verify_audit_integrity(db: Session, company_id: Optional[int] = None, limit: int = 1000) -> dict:
    """Verify HMAC integrity of audit log entries to detect unauthorized tampering."""
    q = db.query(AuditLog)
    if company_id is not None:
        q = q.filter(AuditLog.company_id == company_id)
    rows = q.order_by(AuditLog.id.asc()).limit(limit).all()

    signed_count = 0
    tampered_ids: list[int] = []
    prev_seen_hash: Optional[str] = None
    for row in rows:
        if not row.entry_hash:
            continue
        signed_count += 1
        if company_id is None and prev_seen_hash is not None and (row.prev_hash or "GENESIS") != prev_seen_hash:
            tampered_ids.append(row.id)
        expected = _compute_entry_hash(
            prev_hash=row.prev_hash or "GENESIS",
            actor_user_id=row.actor_user_id,
            company_id=row.company_id,
            target_user_id=row.target_user_id,
            action=row.action,
            severity=row.severity,
            details=row.details,
        )
        if not hmac.compare_digest(row.entry_hash, expected) and row.id not in tampered_ids:
            tampered_ids.append(row.id)
        prev_seen_hash = row.entry_hash

    return {
        "total_checked": len(rows),
        "signed_entries": signed_count,
        "valid": len(tampered_ids) == 0,
        "tampered_ids": tampered_ids,
    }
