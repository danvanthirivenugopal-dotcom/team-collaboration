"""Thread-safe sliding-window in-memory rate limiter."""
from collections import defaultdict, deque
import threading
import time
from fastapi import HTTPException, Request, status

from backend.config import settings
from backend.security.auth import get_client_ip


class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, bucket_key: str, limit: int, window_seconds: int = 60) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            q = self._hits[bucket_key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many requests. Please wait a moment and try again.",
                )
            q.append(now)


rate_limiter = SlidingWindowRateLimiter()


def limit_auth_requests(request: Request) -> None:
    ip = get_client_ip(request)
    rate_limiter.check(f"auth:{ip}", settings.AUTH_RATE_LIMIT_PER_MINUTE, 60)


def limit_scanner_requests(request: Request) -> None:
    ip = get_client_ip(request)
    rate_limiter.check(f"scanner:{ip}", 180, 60)


def limit_multi_stream_requests(request: Request) -> None:
    ip = get_client_ip(request)
    rate_limiter.check(f"scanner_multi:{ip}", 300, 60)


def limit_dashboard_verify_requests(request: Request, user_id: int, is_init: bool = False) -> None:
    ip = get_client_ip(request)
    limit = 20 if is_init else 12
    bucket = "dash_verify_init" if is_init else "dash_verify"
    rate_limiter.check(f"{bucket}:{user_id}:{ip}", limit, 300)


def limit_dashboard_verify_detect(request: Request, user_id: int) -> None:
    ip = get_client_ip(request)
    rate_limiter.check(f"dash_verify_detect:{user_id}:{ip}", 240, 60)


def limit_enrollment_frame_requests(request: Request) -> None:
    ip = get_client_ip(request)
    rate_limiter.check(f"enroll_frame:{ip}", 240, 60)
