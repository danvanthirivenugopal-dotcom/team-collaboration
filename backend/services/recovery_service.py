"""
Face-Verification Password Recovery Service:
- Opaque recovery sessions preventing account enumeration (always binds user_id/company_id server-side)
- 1:1 biometric verification with PAD (MiniFASNetV2+V1SE ONNX) + randomized active temporal liveness
- Short-lived, single-use recovery JWT + DB PasswordResetToken binding
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import threading
import time
from typing import Optional
import jwt
import numpy as np
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.models import FaceEmbedding, PasswordResetToken, User
from backend.security.auth import _jwt_secret
from backend.security.crypto import decrypt_embedding
from backend.services.audit_service import log_audit
from backend.services.face_engine import FaceQualityError, face_engine
from backend.services.liveness_challenge import challenge_store, verify_temporal_liveness
from backend.services.security_decision import record_security_event


RECOVERY_TTL_SECONDS = 300
MAX_FACE_VERIFY_ATTEMPTS = 5


@dataclass
class RecoverySession:
    recovery_session_id: str
    user_id: Optional[int]
    company_id: Optional[int]
    has_biometrics: bool
    created_at: float
    expires_at: float
    attempts: int = 0
    verified: bool = False
    recovery_token_jti: Optional[str] = None
    consumed: bool = False


class RecoverySessionStore:
    """Thread-safe server-side recovery session store."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, RecoverySession] = {}

    def create(self, user_id: Optional[int], company_id: Optional[int], has_biometrics: bool) -> RecoverySession:
        now = time.monotonic()
        sid = secrets.token_urlsafe(24)
        sess = RecoverySession(
            recovery_session_id=sid,
            user_id=user_id,
            company_id=company_id,
            has_biometrics=has_biometrics,
            created_at=now,
            expires_at=now + RECOVERY_TTL_SECONDS,
        )
        with self._lock:
            expired = [k for k, v in self._sessions.items() if v.expires_at < now or v.consumed]
            for k in expired:
                self._sessions.pop(k, None)
            self._sessions[sid] = sess
        return sess

    def get(self, recovery_session_id: str) -> Optional[RecoverySession]:
        now = time.monotonic()
        with self._lock:
            s = self._sessions.get(recovery_session_id)
            if not s or s.expires_at < now or s.consumed:
                return None
            return s

    def increment_attempt(self, recovery_session_id: str) -> tuple[bool, Optional[RecoverySession]]:
        now = time.monotonic()
        with self._lock:
            s = self._sessions.get(recovery_session_id)
            if not s or s.expires_at < now or s.consumed:
                return False, None
            s.attempts += 1
            if s.attempts > MAX_FACE_VERIFY_ATTEMPTS:
                self._sessions.pop(recovery_session_id, None)
                return False, None
            return True, s

    def mark_verified(self, recovery_session_id: str, jti: str) -> bool:
        now = time.monotonic()
        with self._lock:
            s = self._sessions.get(recovery_session_id)
            if not s or s.expires_at < now or s.consumed or s.user_id is None:
                return False
            s.verified = True
            s.recovery_token_jti = jti
            return True

    def consume_verified(self, recovery_session_id: str, jti: str) -> Optional[RecoverySession]:
        now = time.monotonic()
        with self._lock:
            s = self._sessions.get(recovery_session_id)
            if (
                not s
                or s.expires_at < now
                or s.consumed
                or not s.verified
                or s.recovery_token_jti != jti
            ):
                return None
            s.consumed = True
            self._sessions.pop(recovery_session_id, None)
            return s


recovery_store = RecoverySessionStore()


def create_recovery_jwt(user_id: int, recovery_session_id: str, ttl_seconds: int = RECOVERY_TTL_SECONDS) -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    jti = secrets.token_hex(16)
    payload = {
        "purpose": "face_recovery_reset",
        "sub": str(user_id),
        "recovery_session_id": recovery_session_id,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    token = jwt.encode(payload, _jwt_secret(), algorithm=settings.JWT_ALGORITHM)
    return token, jti


def verify_recovery_jwt(token: str) -> dict:
    payload = jwt.decode(token, _jwt_secret(), algorithms=[settings.JWT_ALGORITHM])
    if payload.get("purpose") != "face_recovery_reset":
        raise jwt.InvalidTokenError("Invalid recovery token purpose.")
    return payload


def _fail(decision: str, category: str, message: str, event_id: Optional[int] = None) -> dict:
    return {
        "ok": False,
        "decision": decision,
        "detection_category": category,
        "message": message,
        "event_id": event_id,
    }


def evaluate_recovery_face_sequence(
    db: Session,
    *,
    rec_sess: RecoverySession,
    challenge_id: str,
    frames_b64: list[str],
    ip_address: Optional[str],
) -> dict:
    """
    Independently verify live face, PAD, active randomized challenge, and 1:1 face match
    strictly against the account identified in Step 1 (never trusting frontend IDs).
    """
    if len(frames_b64) < settings.LIVENESS_MIN_CHALLENGE_FRAMES:
        return _fail(
            "LIVENESS_FAILED",
            "INSUFFICIENT_FRAMES",
            "Active multi-frame liveness verification is required. Single static images are not accepted.",
        )

    challenge = challenge_store.consume(challenge_id, company_id=0)
    if not challenge:
        return _fail(
            "VERIFICATION_UNCERTAIN",
            "EXPIRED_OR_INVALID_CHALLENGE",
            "Liveness challenge expired or already used. Requesting a fresh verification challenge.",
        )

    frame_results: list[dict] = []
    frames_bgr: list[np.ndarray] = []
    for b64 in frames_b64[:6]:
        try:
            info = face_engine.extract_embedding(b64, require_liveness=False, return_image=True)
            frames_bgr.append(info.pop("image_bgr"))
            frame_results.append(info)
        except FaceQualityError as exc:
            return _fail(exc.decision, exc.category, str(exc))

    # PAD evaluation across all challenge frames
    pad_list = [fr["pad"] for fr in frame_results]
    mean_live_prob = float(np.mean([p["adjusted_live_prob"] for p in pad_list]))
    attack_frames = [p for p in pad_list if p["verdict"] == "POSSIBLE_PRESENTATION_ATTACK"]
    uncertain_frames = [p for p in pad_list if p["verdict"] == "UNCERTAIN"]

    pad_meta = {
        "context": "password_recovery",
        "live_prob": round(mean_live_prob, 4),
        "challenge_type": challenge.challenge_type,
        "attack_frames": len(attack_frames),
    }

    if len(attack_frames) >= 2 or (len(attack_frames) >= 1 and mean_live_prob < settings.PAD_LIVE_THRESHOLD) or mean_live_prob < 0.36:
        cat = attack_frames[0].get("attack_category") if attack_frames else "PRESENTATION_ATTACK"
        ev = record_security_event(
            db,
            company_id=rec_sess.company_id,
            scanner_id=rec_sess.user_id,
            matched_user_id=None,
            detection_category=cat or "PRESENTATION_ATTACK",
            verification_result="POSSIBLE_PRESENTATION_ATTACK",
            risk_level="High",
            metadata=pad_meta,
            ip_address=ip_address,
            notify_admins=bool(rec_sess.company_id),
        )
        log_audit(
            db,
            action="RECOVERY_PRESENTATION_ATTACK_BLOCKED",
            details=f"Recovery PAD blocked ({cat})",
            actor_user_id=rec_sess.user_id,
            company_id=rec_sess.company_id,
            severity="SECURITY",
            ip_address=ip_address,
        )
        db.commit()
        return _fail(
            "POSSIBLE_PRESENTATION_ATTACK",
            cat or "PRESENTATION_ATTACK",
            "Verification blocked: possible photograph or screen presentation attack detected. Present a live face.",
            event_id=ev.id,
        )

    if mean_live_prob < settings.PAD_LIVE_THRESHOLD or len(uncertain_frames) > len(pad_list) // 2:
        return _fail(
            "VERIFICATION_UNCERTAIN",
            "VERIFICATION_UNCERTAIN",
            "Verification confidence was uncertain. Improve lighting and retry.",
        )

    # Temporal Active Liveness Verification
    active_res = verify_temporal_liveness(frames_bgr, frame_results, challenge)
    if not active_res["passed"]:
        dec = active_res["decision"]
        if dec == "POSSIBLE_PRESENTATION_ATTACK":
            record_security_event(
                db,
                company_id=rec_sess.company_id,
                scanner_id=rec_sess.user_id,
                matched_user_id=None,
                detection_category=active_res["category"],
                verification_result="POSSIBLE_PRESENTATION_ATTACK",
                risk_level="High",
                metadata=pad_meta,
                ip_address=ip_address,
                notify_admins=False,
            )
            db.commit()
        return _fail(dec, active_res["category"], active_res["reason"])

    # Pick sharpest near-frontal frame
    best_frame = max(
        frame_results,
        key=lambda fr: fr["blur_score"] - 2.0 * abs((fr.get("head_pose") or {}).get("yaw", 0.0)),
    )

    # 1:1 Comparison against Step-1 registered account ONLY (generic failure prevents account enumeration)
    if rec_sess.user_id is None or not rec_sess.has_biometrics:
        return _fail(
            "UNKNOWN_FACE",
            "FACE_MISMATCH_OR_UNAVAILABLE",
            "Face verification did not match an eligible enrolled account. Try again or request administrator-assisted recovery.",
        )

    emb_row = (
        db.query(FaceEmbedding)
        .filter(
            FaceEmbedding.user_id == rec_sess.user_id,
            FaceEmbedding.pose_label == "aggregate",
            FaceEmbedding.status == "Active",
        )
        .first()
    )
    user = db.query(User).filter(User.id == rec_sess.user_id, User.is_active == True).first()
    if not emb_row or not user:
        return _fail(
            "UNKNOWN_FACE",
            "FACE_MISMATCH_OR_UNAVAILABLE",
            "Face verification did not match an eligible enrolled account. Try again or request administrator-assisted recovery.",
        )

    ref_vec = decrypt_embedding(emb_row.embedding_encrypted, emb_row.embedding_dim)
    sim = face_engine.cosine_similarity(best_frame["embedding"], ref_vec)
    if sim < settings.FACE_MATCH_THRESHOLD:
        log_audit(
            db,
            action="RECOVERY_FACE_MISMATCH",
            details=f"Face recovery mismatch (sim={sim:.3f})",
            actor_user_id=user.id,
            company_id=user.company_id,
            severity="WARNING",
            ip_address=ip_address,
        )
        db.commit()
        return _fail(
            "UNKNOWN_FACE",
            "FACE_MISMATCH",
            "Face verification did not match the registered account. Try again or request administrator-assisted recovery.",
        )

    # Verified! Issue single-use short-lived recovery token bound to user + recovery session
    raw_token, jti = create_recovery_jwt(user.id, rec_sess.recovery_session_id, ttl_seconds=RECOVERY_TTL_SECONDS)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

    # Invalidate any prior unused reset tokens for this user so only the newest verified token is valid
    db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user.id,
        PasswordResetToken.used == False,
    ).update({"used": True}, synchronize_session=False)

    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=now_utc + timedelta(seconds=RECOVERY_TTL_SECONDS),
            used=False,
        )
    )
    recovery_store.mark_verified(rec_sess.recovery_session_id, jti)
    record_security_event(
        db,
        company_id=user.company_id,
        scanner_id=user.id,
        matched_user_id=user.id,
        detection_category="RECOVERY_LIVE_VERIFIED",
        verification_result="LIVE_AND_MATCHED",
        risk_level="Low",
        metadata={"context": "password_recovery", "live_prob": round(mean_live_prob, 4), "similarity_score": round(sim, 4)},
        ip_address=ip_address,
        notify_admins=False,
    )
    log_audit(
        db,
        action="RECOVERY_FACE_VERIFIED",
        details="Account owner verified via PAD + active liveness + 512-D ArcFace",
        actor_user_id=user.id,
        company_id=user.company_id,
        severity="SECURITY",
        ip_address=ip_address,
    )
    db.commit()

    return {
        "ok": True,
        "decision": "LIVE_AND_MATCHED",
        "recovery_token": raw_token,
        "expires_in_seconds": RECOVERY_TTL_SECONDS,
        "message": "Face identity verified successfully. Proceed to create a new password.",
    }
