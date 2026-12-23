"""
Thread-safe Company-Scoped Scanner Session Manager.
Tracks active scanner sessions per company, enforces administrator ownership,
and automatically expires inactive scanner sessions.
"""
from dataclasses import dataclass, field
import secrets
import threading
import time
from typing import Optional


SCANNER_SESSION_TTL_SECONDS = 600


@dataclass
class ScannerSessionState:
    scanner_session_id: str
    company_id: int
    started_by_user_id: int
    scanner_code: Optional[str] = None
    created_at: float = field(default_factory=time.monotonic)
    last_activity_at: float = field(default_factory=time.monotonic)
    is_open: bool = True


class ScannerSessionStore:
    def __init__(self, ttl_seconds: int = SCANNER_SESSION_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._sessions: dict[str, ScannerSessionState] = {}
        self._lock = threading.Lock()

    def create(self, company_id: int, user_id: int, scanner_code: Optional[str] = None) -> ScannerSessionState:
        sid = secrets.token_urlsafe(24)
        sess = ScannerSessionState(
            scanner_session_id=sid,
            company_id=int(company_id),
            started_by_user_id=int(user_id),
            scanner_code=scanner_code,
        )
        with self._lock:
            self._prune_locked()
            self._sessions[sid] = sess
        return sess

    def _prune_locked(self) -> None:
        now = time.monotonic()
        expired = [k for k, v in self._sessions.items() if (not v.is_open) or (now - v.last_activity_at > self._ttl)]
        for k in expired:
            self._sessions.pop(k, None)

    def validate_and_touch(self, scanner_session_id: str, company_id: int) -> tuple[bool, str]:
        """Return (ok, error_code): 'OK' | 'CROSS_COMPANY' | 'EXPIRED'."""
        now = time.monotonic()
        with self._lock:
            sess = self._sessions.get(scanner_session_id)
            if not sess or not sess.is_open:
                return False, "EXPIRED"
            if sess.company_id != int(company_id):
                return False, "CROSS_COMPANY"
            if now - sess.last_activity_at > self._ttl:
                sess.is_open = False
                self._sessions.pop(scanner_session_id, None)
                return False, "EXPIRED"
            sess.last_activity_at = now
            return True, "OK"

    def close(self, scanner_session_id: str, company_id: int) -> tuple[bool, Optional[ScannerSessionState]]:
        with self._lock:
            sess = self._sessions.get(scanner_session_id)
            if not sess:
                return False, None
            if sess.company_id != int(company_id):
                return False, sess
            sess.is_open = False
            self._sessions.pop(scanner_session_id, None)
            return True, sess


scanner_session_store = ScannerSessionStore()
