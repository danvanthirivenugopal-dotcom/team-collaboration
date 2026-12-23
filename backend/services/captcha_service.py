"""Database-backed single-use math CAPTCHA verification service."""
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from sqlalchemy.orm import Session

from backend.database.models import CaptchaVerification


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hash_answer(key: str, answer: str) -> str:
    normalized = answer.strip().lower()
    return hashlib.sha256(f"{key}:{normalized}".encode("utf-8")).hexdigest()


def create_captcha(db: Session, ttl_minutes: int = 10) -> dict:
    """Create a fresh CAPTCHA challenge and persist its salted hash in MySQL."""
    # Clean up expired entries opportunistically
    now = _utc_now()
    db.query(CaptchaVerification).filter(CaptchaVerification.expires_at < now).delete(synchronize_session=False)

    a = secrets.randbelow(18) + 2
    b = secrets.randbelow(12) + 1
    op = secrets.choice(["+", "-"])
    if op == "-" and b > a:
        a, b = b, a
    answer = str(a + b) if op == "+" else str(a - b)
    question = f"What is {a} {op} {b}?"
    key = secrets.token_hex(16)

    record = CaptchaVerification(
        captcha_key=key,
        captcha_answer_hash=_hash_answer(key, answer),
        expires_at=now + timedelta(minutes=ttl_minutes),
        used=False,
    )
    db.add(record)
    db.commit()
    return {"captcha_key": key, "question": question, "expires_in_seconds": ttl_minutes * 60}


def verify_and_consume_captcha(db: Session, captcha_key: str, answer: str) -> bool:
    """Verify CAPTCHA atomically and mark it used (prevents replay)."""
    now = _utc_now()
    record = (
        db.query(CaptchaVerification)
        .filter(CaptchaVerification.captcha_key == captcha_key)
        .with_for_update()
        .first()
    )
    if not record or record.used or record.expires_at < now:
        return False
    expected = _hash_answer(captcha_key, answer)
    valid = secrets.compare_digest(record.captcha_answer_hash, expected)
    record.used = True
    db.commit()
    return valid
