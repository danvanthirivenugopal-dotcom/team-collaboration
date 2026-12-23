"""
Twin & Similar-Face Ambiguity Detection, Multi-Frame Consensus, Calibration, and Secondary Verification Service:
- Compares top-1 and top-2 distinct candidates using cosine similarity + configurable margin
- Detects twin/lookalike score collisions, cross-frame identity inconsistency, and admin-flagged accounts
- Enforces Argon2id-hashed personal PINs with brute-force lockout & single-use signed ambiguity tokens
- Never reveals candidate names or private metadata prior to verified secondary authentication
"""
from datetime import datetime, timedelta, timezone
import re
import secrets
import threading
import time
from typing import Iterable, Optional
import jwt
import numpy as np
from fastapi import HTTPException, Request, status

from backend.config import settings
from backend.security.auth import hash_password, verify_password

_PIN_RE = re.compile(r"^[A-Za-z0-9]{4,10}$")

_tok_lock = threading.Lock()
_consumed_tokens: dict[str, float] = {}
_token_failures: dict[str, tuple[int, float]] = {}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def validate_pin_format(pin: str) -> str:
    clean = (pin or "").strip()
    if not _PIN_RE.match(clean):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Personal verification PIN must be 4 to 10 letters or digits (no spaces or symbols).",
        )
    if len(set(clean.lower())) == 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please choose a non-trivial PIN (not all identical characters).",
        )
    return clean


def hash_secondary_pin(pin: str) -> str:
    clean = validate_pin_format(pin)
    return hash_password(clean)


def verify_secondary_pin(pin: str, pin_hash: Optional[str]) -> bool:
    if not pin or not pin_hash:
        return False
    return verify_password(pin.strip(), pin_hash)


def score_candidates_with_ambiguity(
    embedding: np.ndarray,
    candidates: list[tuple[int, str, str, np.ndarray]],
    *,
    match_threshold: Optional[float] = None,
    ambiguity_margin: Optional[float] = None,
    runner_up_floor: Optional[float] = None,
    flagged_user_ids: Optional[set[int]] = None,
) -> dict:
    """
    Evaluate face embedding against all authorized company candidates.
    Ranks distinct employees by best cosine similarity and classifies into:
    - CLEAR_MATCH
    - AMBIGUOUS_IDENTITY (close runner-up score OR flagged twin/lookalike profile)
    - UNKNOWN_FACE
    """
    thresh = float(match_threshold if match_threshold is not None else settings.FACE_MATCH_THRESHOLD)
    margin_req = float(ambiguity_margin if ambiguity_margin is not None else settings.FACE_AMBIGUITY_MARGIN)
    floor = float(runner_up_floor if runner_up_floor is not None else settings.FACE_AMBIGUITY_RUNNER_UP_FLOOR)
    flagged = flagged_user_ids or set()

    if embedding is None or not candidates:
        return {
            "outcome": "UNKNOWN_FACE",
            "reason": "NO_CANDIDATES",
            "best_uid": None,
            "best_name": None,
            "best_code": None,
            "best_sim": 0.0,
            "second_uid": None,
            "second_sim": -1.0,
            "margin": 1.0,
            "candidate_ids": [],
        }

    emb = np.asarray(embedding, dtype=np.float32).ravel()
    emb_norm = float(np.linalg.norm(emb))
    if emb_norm <= 0.0:
        return {
            "outcome": "UNKNOWN_FACE",
            "reason": "ZERO_NORM_EMBEDDING",
            "best_uid": None,
            "best_name": None,
            "best_code": None,
            "best_sim": 0.0,
            "second_uid": None,
            "second_sim": -1.0,
            "margin": 1.0,
            "candidate_ids": [],
        }
    emb = emb / emb_norm

    valid_meta: list[tuple[int, str, str]] = []
    valid_vecs: list[np.ndarray] = []
    for uid, uname, ucode, ref_vec in candidates:
        ref = np.asarray(ref_vec, dtype=np.float32).ravel()
        if ref.size != emb.size:
            continue
        rn = float(np.linalg.norm(ref))
        if rn <= 0.0:
            continue
        valid_meta.append((int(uid), uname, ucode))
        valid_vecs.append(ref if abs(rn - 1.0) < 1e-3 else (ref / rn))

    per_user_best: dict[int, tuple[float, str, str]] = {}
    if valid_vecs:
        mat = np.stack(valid_vecs, axis=0)
        sims = mat @ emb
        for idx, (uid_i, uname, ucode) in enumerate(valid_meta):
            sim = float(sims[idx])
            prev = per_user_best.get(uid_i)
            if prev is None or sim > prev[0]:
                per_user_best[uid_i] = (sim, uname, ucode)

    if not per_user_best:
        return {
            "outcome": "UNKNOWN_FACE",
            "reason": "NO_VALID_TEMPLATES",
            "best_uid": None,
            "best_name": None,
            "best_code": None,
            "best_sim": 0.0,
            "second_uid": None,
            "second_sim": -1.0,
            "margin": 1.0,
            "candidate_ids": [],
        }

    ranked = sorted(
        ((sim, uid, uname, ucode) for uid, (sim, uname, ucode) in per_user_best.items()),
        key=lambda item: item[0],
        reverse=True,
    )
    best_sim, best_uid, best_name, best_code = ranked[0]
    if len(ranked) >= 2:
        second_sim, second_uid, _sname, _scode = ranked[1]
        margin = float(best_sim - second_sim)
    else:
        second_sim, second_uid = -1.0, None
        margin = 1.0

    plausible_ids = [uid for sim, uid, _, _ in ranked if sim >= max(floor, thresh - 0.06)]
    if best_uid not in plausible_ids and best_sim >= thresh:
        plausible_ids.insert(0, best_uid)

    if best_sim < thresh:
        return {
            "outcome": "UNKNOWN_FACE",
            "reason": "BELOW_MATCH_THRESHOLD",
            "best_uid": None,
            "best_name": None,
            "best_code": None,
            "best_sim": round(float(best_sim), 4),
            "second_uid": second_uid,
            "second_sim": round(float(second_sim), 4) if second_uid is not None else -1.0,
            "margin": round(float(margin), 4),
            "candidate_ids": [],
        }

    if second_uid is not None and second_sim >= floor and margin < margin_req:
        return {
            "outcome": "AMBIGUOUS_IDENTITY",
            "reason": "SCORE_MARGIN_TOO_CLOSE",
            "best_uid": best_uid,
            "best_name": best_name,
            "best_code": best_code,
            "best_sim": round(float(best_sim), 4),
            "second_uid": second_uid,
            "second_sim": round(float(second_sim), 4),
            "margin": round(float(margin), 4),
            "candidate_ids": plausible_ids,
        }

    if (best_uid in flagged) or (second_uid is not None and second_uid in flagged and second_sim >= floor):
        return {
            "outcome": "AMBIGUOUS_IDENTITY",
            "reason": "TWIN_FLAG_ENABLED",
            "best_uid": best_uid,
            "best_name": best_name,
            "best_code": best_code,
            "best_sim": round(float(best_sim), 4),
            "second_uid": second_uid,
            "second_sim": round(float(second_sim), 4) if second_uid is not None else -1.0,
            "margin": round(float(margin), 4),
            "candidate_ids": list(dict.fromkeys([*plausible_ids, *[uid for uid in flagged if per_user_best.get(uid, (-1.0,))[0] >= floor]])),
        }

    return {
        "outcome": "CLEAR_MATCH",
        "reason": "UNIQUE_HIGH_CONFIDENCE_MATCH",
        "best_uid": best_uid,
        "best_name": best_name,
        "best_code": best_code,
        "best_sim": round(float(best_sim), 4),
        "second_uid": second_uid,
        "second_sim": round(float(second_sim), 4) if second_uid is not None else -1.0,
        "margin": round(float(margin), 4),
        "candidate_ids": [best_uid],
    }


def evaluate_multi_frame_votes(votes: list[dict], *, min_consensus: Optional[int] = None) -> dict:
    """
    Combine distinct non-identical frame match results to guard against single-frame flukes
    or candidate switching between similar-looking people/twins.
    """
    req = int(min_consensus if min_consensus is not None else settings.MULTI_FRAME_CONSENSUS_FRAMES)
    if not votes:
        return {"status": "PENDING", "reason": "NO_VOTES"}

    ambiguous_votes = [v for v in votes if v["outcome"] == "AMBIGUOUS_IDENTITY"]
    matched_votes = [v for v in votes if v["outcome"] == "CLEAR_MATCH" and v.get("best_uid") is not None]
    unknown_votes = [v for v in votes if v["outcome"] == "UNKNOWN_FACE"]

    all_cands: list[int] = []
    for v in votes:
        for cid in v.get("candidate_ids") or []:
            if cid not in all_cands:
                all_cands.append(int(cid))
        if v.get("best_uid") is not None and int(v["best_uid"]) not in all_cands:
            all_cands.append(int(v["best_uid"]))

    if ambiguous_votes:
        best_v = max(ambiguous_votes, key=lambda x: float(x.get("best_sim") or 0.0))
        return {
            "status": "AMBIGUOUS_IDENTITY",
            "reason": best_v.get("reason") or "AMBIGUOUS_IDENTITY",
            "candidate_ids": all_cands,
            "best_sim": best_v.get("best_sim", 0.0),
            "second_sim": best_v.get("second_sim", -1.0),
            "margin": best_v.get("margin", 0.0),
        }

    distinct_uids = {int(v["best_uid"]) for v in matched_votes}
    if len(distinct_uids) > 1:
        best_v = max(matched_votes, key=lambda x: float(x.get("best_sim") or 0.0))
        return {
            "status": "AMBIGUOUS_IDENTITY",
            "reason": "INCONSISTENT_MULTI_FRAME_IDENTITY",
            "candidate_ids": all_cands,
            "best_sim": best_v.get("best_sim", 0.0),
            "second_sim": best_v.get("second_sim", -1.0),
            "margin": 0.0,
        }

    if matched_votes and unknown_votes:
        # Mixed unknown/match across frames: wait until min_consensus matches accumulate unless inconsistent
        if len(matched_votes) >= req:
            win = matched_votes[-1]
            return {
                "status": "CLEAR_MATCH",
                "reason": "CONSISTENT_MULTI_FRAME_MATCH",
                "best_uid": int(win["best_uid"]),
                "best_name": win["best_name"],
                "best_code": win["best_code"],
                "best_sim": round(float(np.mean([float(v["best_sim"]) for v in matched_votes])), 4),
                "second_sim": win.get("second_sim", -1.0),
                "margin": win.get("margin", 1.0),
            }
        return {"status": "PENDING", "reason": "AWAITING_CONFIRMATION"}

    if len(matched_votes) >= req and len(distinct_uids) == 1:
        win = matched_votes[-1]
        return {
            "status": "CLEAR_MATCH",
            "reason": "CONSISTENT_MULTI_FRAME_MATCH",
            "best_uid": int(win["best_uid"]),
            "best_name": win["best_name"],
            "best_code": win["best_code"],
            "best_sim": round(float(np.mean([float(v["best_sim"]) for v in matched_votes])), 4),
            "second_sim": win.get("second_sim", -1.0),
            "margin": win.get("margin", 1.0),
        }

    if not matched_votes and len(unknown_votes) >= 1:
        last_u = unknown_votes[-1]
        return {
            "status": "UNKNOWN_FACE",
            "reason": last_u.get("reason") or "BELOW_MATCH_THRESHOLD",
            "best_sim": last_u.get("best_sim", 0.0),
        }

    return {"status": "PENDING", "reason": "AWAITING_CONFIRMATION"}


def _get_ambiguity_jwt_secret() -> str:
    from backend.security.auth import _jwt_secret
    return _jwt_secret()


def issue_ambiguity_token(
    *,
    company_id: int,
    scanner_user_id: int,
    candidate_ids: list[int],
    similarity_score: float,
    liveness_score: float,
    blur_score: float,
    brightness_score: float,
    reason: str,
    scanner_device_id: Optional[int] = None,
    track_id: Optional[int] = None,
    session_key: Optional[str] = None,
    ttl_seconds: int = 120,
) -> str:
    """Issue short-lived server-signed token binding live camera verification metrics without exposing candidate identities."""
    now = datetime.now(timezone.utc)
    payload = {
        "type": "twin_ambiguity_verify",
        "jti": secrets.token_hex(16),
        "company_id": int(company_id),
        "scanner_user_id": int(scanner_user_id),
        "candidate_ids": [int(c) for c in candidate_ids],
        "similarity_score": round(float(similarity_score), 4),
        "liveness_score": round(float(liveness_score), 4),
        "blur_score": round(float(blur_score), 2),
        "brightness_score": round(float(brightness_score), 2),
        "reason": str(reason)[:64],
        "scanner_device_id": int(scanner_device_id) if scanner_device_id else None,
        "track_id": int(track_id) if track_id is not None else None,
        "session_key": session_key,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, _get_ambiguity_jwt_secret(), algorithm=settings.JWT_ALGORITHM)


def inspect_ambiguity_token(token: str, expected_company_id: int) -> dict:
    """Decode & check replay/failure state without consuming until success or failure limit reached."""
    try:
        payload = jwt.decode(token, _get_ambiguity_jwt_secret(), algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Verification session expired. Please scan again.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid secondary verification session.")

    if payload.get("type") != "twin_ambiguity_verify":
        raise HTTPException(status_code=401, detail="Invalid verification token type.")
    if int(payload.get("company_id", -1)) != int(expected_company_id):
        raise HTTPException(status_code=403, detail="Cross-company verification rejected.")

    jti = str(payload.get("jti") or "")
    now_mono = time.monotonic()
    with _tok_lock:
        expired = [k for k, exp_ts in _consumed_tokens.items() if now_mono > exp_ts]
        for k in expired:
            _consumed_tokens.pop(k, None)
            _token_failures.pop(k, None)
        expired_fail = [k for k, (_c, exp_ts) in _token_failures.items() if now_mono > exp_ts]
        for k in expired_fail:
            _token_failures.pop(k, None)
        if not jti or jti in _consumed_tokens:
            raise HTTPException(status_code=401, detail="Verification token was already used or revoked.")
    return payload


def record_ambiguity_token_failure(jti: str) -> int:
    """Record a failed attempt on a verification token; permanently invalidate after 3 failures."""
    now_mono = time.monotonic()
    with _tok_lock:
        prev = _token_failures.get(jti)
        cnt = (prev[0] if prev and now_mono <= prev[1] else 0) + 1
        _token_failures[jti] = (cnt, now_mono + 300.0)
        if cnt >= 3:
            _consumed_tokens[jti] = now_mono + 300.0
        return cnt


def consume_ambiguity_token(jti: str) -> None:
    now_mono = time.monotonic()
    with _tok_lock:
        _consumed_tokens[jti] = now_mono + 300.0
        _token_failures.pop(jti, None)


def calibrate_similarity_thresholds(
    samples: Iterable[dict],
    *,
    threshold_grid: Optional[list[float]] = None,
    margin_grid: Optional[list[float]] = None,
) -> dict:
    """
    Calibrate (threshold, ambiguity_margin) empirically over labeled validation records containing:
    - top1_sim: float
    - top2_sim: float
    - top1_correct: bool
    - is_twin_or_lookalike: bool (optional)
    Returns best parameters plus measured FAR, FRR, and twin auto-accept rate.
    """
    data = list(samples)
    if not data:
        return {
            "threshold": settings.FACE_MATCH_THRESHOLD,
            "ambiguity_margin": settings.FACE_AMBIGUITY_MARGIN,
            "far": 0.0,
            "frr": 0.0,
            "twin_auto_accept_rate": 0.0,
            "sample_count": 0,
        }

    t_grid = threshold_grid or [0.40, 0.43, 0.45, 0.48, 0.52, 0.55]
    m_grid = margin_grid or [0.05, 0.08, 0.10, 0.12]
    floor = settings.FACE_AMBIGUITY_RUNNER_UP_FLOOR

    best_cfg = None
    for thresh in t_grid:
        for marg in m_grid:
            false_accepts = 0
            impostor_or_wrong = 0
            false_rejects = 0
            genuine_total = 0
            twin_wrong_auto = 0
            twin_total = 0
            ambiguous_prompts = 0

            for s in data:
                s1 = float(s["top1_sim"])
                s2 = float(s.get("top2_sim", -1.0))
                is_gen = bool(s.get("is_genuine", True))
                top1_ok = bool(s.get("top1_correct", False))
                is_twin = bool(s.get("is_twin_or_lookalike", False))

                gap = s1 - s2 if s2 >= 0 else 1.0
                if s1 < thresh:
                    decision = "REJECT"
                elif s2 >= floor and gap < marg:
                    decision = "AMBIGUOUS"
                    ambiguous_prompts += 1
                else:
                    decision = "AUTO_ACCEPT"

                if is_gen:
                    genuine_total += 1
                    if decision == "REJECT":
                        false_rejects += 1
                if (not is_gen) or (not top1_ok):
                    impostor_or_wrong += 1
                    if decision == "AUTO_ACCEPT":
                        false_accepts += 1
                if is_twin:
                    twin_total += 1
                    if decision == "AUTO_ACCEPT" and not top1_ok:
                        twin_wrong_auto += 1

            far = false_accepts / max(1, impostor_or_wrong)
            frr = false_rejects / max(1, genuine_total)
            twin_err = twin_wrong_auto / max(1, twin_total)
            # Prioritize zero wrong auto-accepts / twin mistakes, then low FRR
            score = (far * 100.0) + (twin_err * 200.0) + (frr * 10.0) + (ambiguous_prompts * 0.01)
            candidate = {
                "threshold": round(thresh, 3),
                "ambiguity_margin": round(marg, 3),
                "far": round(far, 4),
                "frr": round(frr, 4),
                "twin_auto_accept_rate": round(twin_err, 4),
                "ambiguous_prompts": ambiguous_prompts,
                "sample_count": len(data),
                "_score": score,
            }
            if best_cfg is None or candidate["_score"] < best_cfg["_score"]:
                best_cfg = candidate

    best_cfg.pop("_score", None)
    return best_cfg
