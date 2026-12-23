"""
Security Decision Engine for Multi-Frame Anti-Spoofing & Active Liveness Attendance Verification.

Enforces the exact verification pipeline:
1. Detect face (reject MULTIPLE_FACES or missing face)
2. Check image quality (blur, brightness, size -> POOR_QUALITY)
3. Perform Presentation Attack Detection (MiniFASNetV2+V1SE ONNX + passive screen/print checks)
4. Verify randomized active liveness over multi-frame sequence (head pose, 3D parallax, motion)
5. Generate normalized 512-D ArcFace embedding from best frame
6. Compare against authorized enrolled company employees (cosine similarity -> UNKNOWN_FACE)
7. Verify company association & account approval
8. Check attendance status
9. Mark attendance ONLY on LIVE_AND_MATCHED

Structured outcomes:
- LIVE_AND_MATCHED
- POSSIBLE_PRESENTATION_ATTACK
- LIVENESS_FAILED
- UNKNOWN_FACE
- MULTIPLE_FACES
- POOR_QUALITY
- VERIFICATION_UNCERTAIN
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import threading
import time
from typing import Optional
import cv2
import numpy as np
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.db import session_scope
from backend.database.models import Company, FaceEmbedding, SecurityEvent, User
from backend.security.auth import create_dashboard_auth_token
from backend.security.crypto import decrypt_embedding
from backend.services.attendance_service import log_scan_event, process_recognized_scan
from backend.services.audit_service import log_audit
from backend.services.notification_service import create_notification
from backend.services.face_engine import FaceQualityError, face_engine
from backend.services.liveness_challenge import challenge_store, verify_temporal_liveness
from backend.services.twin_verification_service import (
    consume_ambiguity_token,
    evaluate_multi_frame_votes,
    inspect_ambiguity_token,
    issue_ambiguity_token,
    record_ambiguity_token_failure,
    score_candidates_with_ambiguity,
    verify_secondary_pin,
)


def _get_company_flagged_user_ids(db: Session, company_id: int) -> set[int]:
    rows = (
        db.query(User.id)
        .filter(
            User.company_id == company_id,
            User.is_active == True,
            User.approval_status == "Approved",
            User.require_secondary_verification == True,
        )
        .all()
    )
    return {int(r[0]) for r in rows}


def record_security_event(
    db: Session,
    *,
    company_id: Optional[int],
    scanner_id: Optional[int],
    matched_user_id: Optional[int],
    detection_category: str,
    verification_result: str,
    risk_level: str,
    metadata: dict,
    ip_address: Optional[str] = None,
    notify_admins: bool = False,
) -> SecurityEvent:
    """Persist non-sensitive security telemetry without storing raw camera frames or biometrics."""
    safe_meta = {
        k: v
        for k, v in (metadata or {}).items()
        if k not in ("embedding", "image_bgr", "image_base64", "frames")
    }
    ev = SecurityEvent(
        company_id=company_id,
        scanner_id=scanner_id,
        matched_user_id=matched_user_id,
        detection_category=detection_category[:64],
        verification_result=verification_result,
        risk_level=risk_level,
        review_status="Dismissed" if verification_result == "LIVE_AND_MATCHED" else "Pending_Review",
        technical_metadata=json.dumps(safe_meta, default=str)[:4000],
        ip_address=ip_address,
    )
    db.add(ev)
    db.flush()

    if notify_admins and company_id and verification_result == "POSSIBLE_PRESENTATION_ATTACK":
        create_notification(
            db,
            title="Scanner Anti-Spoofing Alert",
            message=(
                f"Possible presentation attack ({detection_category}) blocked at company scanner "
                f"(Event #{ev.id}). Review in Security Monitoring before taking any action."
            ),
            notification_type="SECURITY",
            company_id=company_id,
        )
        log_audit(
            db,
            action="SECURITY_PRESENTATION_ATTACK_BLOCKED",
            details=f"Event #{ev.id} {detection_category} ({risk_level})",
            severity="SECURITY",
            actor_user_id=scanner_id,
            company_id=company_id,
            ip_address=ip_address,
        )
    return ev


def _reject(
    db: Session,
    *,
    company: Company,
    scanner_user: User,
    decision: str,
    category: str,
    risk_level: str,
    message: str,
    metadata: dict,
    ip_address: Optional[str],
    scan_event_type: str,
    matched_user_id: Optional[int] = None,
    notify_admins: bool = False,
    scanner_device_id: Optional[int] = None,
) -> dict:
    ev = record_security_event(
        db,
        company_id=company.id,
        scanner_id=scanner_user.id,
        matched_user_id=matched_user_id,
        detection_category=category,
        verification_result=decision,
        risk_level=risk_level,
        metadata=metadata,
        ip_address=ip_address,
        notify_admins=notify_admins,
    )
    log_scan_event(
        db,
        event_type=scan_event_type,
        company_id=company.id,
        matched_user_id=matched_user_id,
        scanned_by_user_id=scanner_user.id,
        scanner_device_id=scanner_device_id,
        similarity_score=metadata.get("similarity_score"),
        liveness_score=metadata.get("live_prob"),
        blur_score=metadata.get("blur_score"),
        brightness_score=metadata.get("brightness"),
        message=message[:255],
        ip_address=ip_address,
    )
    db.commit()
    return {
        "ok": False,
        "decision": decision,
        "detection_category": category,
        "risk_level": risk_level,
        "event_id": ev.id,
        "message": message,
        "metadata": metadata,
    }


def evaluate_attendance_sequence(
    db: Session,
    *,
    company: Company,
    scanner_user: User,
    challenge_id: Optional[str],
    frames_b64: list[str],
    ip_address: Optional[str],
    scanner_device_id: Optional[int] = None,
) -> dict:
    """Execute the 9-step multi-frame anti-spoofing, active liveness, and recognition workflow."""
    t0 = time.perf_counter()

    # Validate active challenge
    if not challenge_id or len(frames_b64) < settings.LIVENESS_MIN_CHALLENGE_FRAMES:
        msg = (
            "Active multi-frame liveness verification is required. "
            "Single-image scans are not accepted."
        )
        return _reject(
            db,
            company=company,
            scanner_user=scanner_user,
            decision="LIVENESS_FAILED",
            category="SINGLE_FRAME_OR_NO_CHALLENGE",
            risk_level="Medium",
            message=msg,
            metadata={"frame_count": len(frames_b64), "has_challenge_id": bool(challenge_id)},
            ip_address=ip_address,
            scan_event_type="LIVENESS_FAILED",
        )

    challenge = challenge_store.consume(challenge_id, company.id, expected_purpose="scanner")
    if not challenge:
        return _reject(
            db,
            company=company,
            scanner_user=scanner_user,
            decision="VERIFICATION_UNCERTAIN",
            category="EXPIRED_OR_INVALID_CHALLENGE",
            risk_level="Low",
            message="Liveness challenge expired or already used. Requesting a fresh verification challenge.",
            metadata={"frame_count": len(frames_b64)},
            ip_address=ip_address,
            scan_event_type="VERIFICATION_UNCERTAIN",
        )

    # Steps 1, 2 & 3 per frame: face detection, quality, and PAD evaluation
    frame_results: list[dict] = []
    frames_bgr: list[np.ndarray] = []
    for idx, b64 in enumerate(frames_b64[:6]):
        try:
            info = face_engine.extract_embedding(b64, require_liveness=False, return_image=True)
            frames_bgr.append(info.pop("image_bgr"))
            frame_results.append(info)
        except FaceQualityError as exc:
            decision = exc.decision
            category = exc.category
            if decision == "MULTIPLE_FACES":
                return _reject(
                    db,
                    company=company,
                    scanner_user=scanner_user,
                    decision="MULTIPLE_FACES",
                    category="MULTIPLE_FACES",
                    risk_level="Medium",
                    message=str(exc),
                    metadata={"failed_frame_index": idx, "challenge_type": challenge.challenge_type},
                    ip_address=ip_address,
                    scan_event_type="MULTIPLE_FACES",
                )
            return _reject(
                db,
                company=company,
                scanner_user=scanner_user,
                decision="POOR_QUALITY",
                category="LOW_QUALITY",
                risk_level="Low",
                message=str(exc),
                metadata={"failed_frame_index": idx, "challenge_type": challenge.challenge_type},
                ip_address=ip_address,
                scan_event_type="LOW_QUALITY",
            )

    # Aggregate Presentation Attack Detection (Step 3) across all challenge frames
    pad_list = [fr["pad"] for fr in frame_results]
    mean_live_prob = float(np.mean([p["adjusted_live_prob"] for p in pad_list]))
    max_print_prob = float(max(p["print_prob"] for p in pad_list))
    max_replay_prob = float(max(p["replay_prob"] for p in pad_list))
    attack_frames = [p for p in pad_list if p["verdict"] == "POSSIBLE_PRESENTATION_ATTACK"]
    uncertain_frames = [p for p in pad_list if p["verdict"] == "UNCERTAIN"]

    pad_summary = {
        "model_version": pad_list[0].get("model_version"),
        "live_prob": round(mean_live_prob, 4),
        "max_print_prob": round(max_print_prob, 4),
        "max_replay_prob": round(max_replay_prob, 4),
        "attack_frames": len(attack_frames),
        "total_frames": len(pad_list),
        "blur_score": round(float(np.mean([fr["blur_score"] for fr in frame_results])), 2),
        "brightness": round(float(np.mean([fr["brightness"] for fr in frame_results])), 2),
        "challenge_type": challenge.challenge_type,
    }

    if len(attack_frames) >= 2 or (len(attack_frames) >= 1 and mean_live_prob < settings.PAD_LIVE_THRESHOLD) or mean_live_prob < 0.36:
        cat = attack_frames[0].get("attack_category") if attack_frames else (
            "SCREEN_REPLAY_ATTACK" if max_replay_prob >= max_print_prob else "PRINT_ATTACK"
        )
        pad_summary["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return _reject(
            db,
            company=company,
            scanner_user=scanner_user,
            decision="POSSIBLE_PRESENTATION_ATTACK",
            category=cat or "PRESENTATION_ATTACK",
            risk_level="High",
            message="Verification blocked: possible photograph or screen presentation attack detected. Present a live face.",
            metadata=pad_summary,
            ip_address=ip_address,
            scan_event_type="POSSIBLE_PRESENTATION_ATTACK",
            notify_admins=True,
        )

    if mean_live_prob < settings.PAD_LIVE_THRESHOLD or len(uncertain_frames) > len(pad_list) // 2:
        pad_summary["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return _reject(
            db,
            company=company,
            scanner_user=scanner_user,
            decision="VERIFICATION_UNCERTAIN",
            category="VERIFICATION_UNCERTAIN",
            risk_level="Low",
            message="Verification confidence was uncertain under current lighting. Please look at the camera and retry.",
            metadata=pad_summary,
            ip_address=ip_address,
            scan_event_type="VERIFICATION_UNCERTAIN",
            notify_admins=False,  # Never accuse an employee on uncertain prediction
        )

    # Step 4: Active Randomized Temporal Liveness Verification
    active_res = verify_temporal_liveness(frames_bgr, frame_results, challenge)
    pad_summary.update(active_res.get("metrics", {}))
    if not active_res["passed"]:
        pad_summary["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        dec = active_res["decision"]
        return _reject(
            db,
            company=company,
            scanner_user=scanner_user,
            decision=dec,
            category=active_res["category"],
            risk_level=active_res["risk_level"],
            message=active_res["reason"],
            metadata=pad_summary,
            ip_address=ip_address,
            scan_event_type="POSSIBLE_PRESENTATION_ATTACK" if dec == "POSSIBLE_PRESENTATION_ATTACK" else (
                "VERIFICATION_UNCERTAIN" if dec == "VERIFICATION_UNCERTAIN" else "LIVENESS_FAILED"
            ),
            notify_admins=(dec == "POSSIBLE_PRESENTATION_ATTACK"),
        )

    # Step 5 & 6: Multi-frame ambiguity-aware 512-D ArcFace recognition
    ranked_frames = sorted(
        frame_results,
        key=lambda fr: fr["blur_score"] - 2.0 * abs((fr.get("head_pose") or {}).get("yaw", 0.0)),
        reverse=True,
    )
    best_frame = ranked_frames[0]

    # Pick up to 3 distinct (non-identical) frames so repeated identical frames do not inflate confidence
    distinct_eval_frames: list[tuple[int, dict]] = []
    for idx_fr, fr in enumerate(frame_results):
        if fr.get("embedding") is None:
            continue
        if idx_fr > 0 and idx_fr - 1 < len(frames_bgr) and idx_fr < len(frames_bgr):
            g_prev = cv2.resize(cv2.cvtColor(frames_bgr[idx_fr - 1], cv2.COLOR_BGR2GRAY), (48, 48)).astype(np.float32)
            g_cur = cv2.resize(cv2.cvtColor(frames_bgr[idx_fr], cv2.COLOR_BGR2GRAY), (48, 48)).astype(np.float32)
            if float(np.mean(np.abs(g_cur - g_prev))) < 0.08:
                continue
        distinct_eval_frames.append((idx_fr, fr))
        if len(distinct_eval_frames) >= 3:
            break
    if not distinct_eval_frames:
        distinct_eval_frames = [(0, best_frame)]

    candidates = face_engine.get_company_candidates(db, company.id)
    flagged_ids = face_engine.get_company_flagged_user_ids(db, company.id)
    frame_votes = [
        score_candidates_with_ambiguity(fr["embedding"], candidates, flagged_user_ids=flagged_ids)
        for _i, fr in distinct_eval_frames
    ]
    min_cons = min(len(frame_votes), int(settings.MULTI_FRAME_CONSENSUS_FRAMES))
    consensus = evaluate_multi_frame_votes(frame_votes, min_consensus=max(1, min_cons))

    if consensus["status"] == "AMBIGUOUS_IDENTITY":
        best_sim = float(consensus.get("best_sim") or 0.0)
        pad_summary["similarity_score"] = round(best_sim, 4)
        pad_summary["ambiguity_margin"] = consensus.get("margin")
        pad_summary["ambiguity_reason"] = consensus.get("reason")
        pad_summary["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        v_tok = issue_ambiguity_token(
            company_id=company.id,
            scanner_user_id=scanner_user.id,
            candidate_ids=consensus.get("candidate_ids") or [],
            similarity_score=best_sim,
            liveness_score=mean_live_prob,
            blur_score=best_frame["blur_score"],
            brightness_score=best_frame["brightness"],
            reason=consensus.get("reason") or "AMBIGUOUS_IDENTITY",
            scanner_device_id=scanner_device_id,
        )
        ev = record_security_event(
            db,
            company_id=company.id,
            scanner_id=scanner_user.id,
            matched_user_id=None,
            detection_category="AMBIGUOUS_IDENTITY",
            verification_result="VERIFICATION_UNCERTAIN",
            risk_level="Medium",
            metadata=pad_summary,
            ip_address=ip_address,
            notify_admins=False,
        )
        log_scan_event(
            db,
            event_type="VERIFICATION_UNCERTAIN",
            company_id=company.id,
            matched_user_id=None,
            scanned_by_user_id=scanner_user.id,
            scanner_device_id=scanner_device_id,
            similarity_score=best_sim,
            liveness_score=mean_live_prob,
            blur_score=best_frame["blur_score"],
            brightness_score=best_frame["brightness"],
            message="Similar facial profiles detected; secondary identity verification required",
            ip_address=ip_address,
        )
        db.commit()
        return {
            "ok": False,
            "decision": "AMBIGUOUS_IDENTITY",
            "requires_secondary_verification": True,
            "verification_token": v_tok,
            "detection_category": "AMBIGUOUS_IDENTITY",
            "risk_level": "Medium",
            "event_id": ev.id,
            "face_box": best_frame.get("face_box"),
            "message": "Similar facial profiles detected. Additional verification required.",
            "metadata": pad_summary,
        }

    best_user_id = consensus.get("best_uid") if consensus["status"] == "CLEAR_MATCH" else None
    best_sim = float(consensus.get("best_sim") or -1.0) if best_user_id is not None else float(consensus.get("best_sim") or -1.0)

    best_user = (
        db.query(User)
        .filter(
            User.id == best_user_id,
            User.company_id == company.id,
            User.is_active == True,
            User.approval_status == "Approved",
        )
        .first()
        if best_user_id is not None
        else None
    )

    pad_summary["similarity_score"] = round(best_sim, 4) if best_sim >= 0 else None
    pad_summary["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

    if best_user is None or best_sim < settings.FACE_MATCH_THRESHOLD:
        return _reject(
            db,
            company=company,
            scanner_user=scanner_user,
            decision="UNKNOWN_FACE",
            category="UNKNOWN_FACE",
            risk_level="Medium",
            message="Face not recognized among authorized employees of this company. Attendance was NOT marked.",
            metadata=pad_summary,
            ip_address=ip_address,
            scan_event_type="UNKNOWN_FACE",
        )

    # Steps 7, 8 & 9: Record SecurityEvent(LIVE_AND_MATCHED) + mark attendance
    record_security_event(
        db,
        company_id=company.id,
        scanner_id=scanner_user.id,
        matched_user_id=best_user.id,
        detection_category="LIVE_VERIFIED",
        verification_result="LIVE_AND_MATCHED",
        risk_level="Low",
        metadata=pad_summary,
        ip_address=ip_address,
        notify_admins=False,
    )

    res = process_recognized_scan(
        db=db,
        user=best_user,
        company=company,
        similarity_score=best_sim,
        liveness_score=mean_live_prob,
        blur_score=best_frame["blur_score"],
        brightness_score=best_frame["brightness"],
        actor_user_id=scanner_user.id,
        ip_address=ip_address,
        scanner_device_id=scanner_device_id,
    )
    if res.get("action") in ("GUEST_PENDING_PROMOTION", "ATTENDANCE_NOT_PERMITTED"):
        res["ok"] = False
        res["decision"] = res["action"]
        res["detection_category"] = res["action"]
        res["risk_level"] = "Medium"
        res["face_box"] = best_frame.get("face_box")
        return res
    res["ok"] = True
    res["decision"] = "LIVE_AND_MATCHED"
    res["face_box"] = best_frame.get("face_box")
    res["security_summary"] = {
        "pad_model": pad_summary.get("model_version"),
        "live_prob": pad_summary.get("live_prob"),
        "challenge_type": challenge.challenge_type,
        "latency_ms": pad_summary.get("latency_ms"),
    }
    return res


# ==================== REAL-TIME MULTI-FACE TRACKING & ATTENDANCE ====================

@dataclass
class _TrackState:
    track_id: int
    bbox_xyxy: tuple[int, int, int, int]
    face_box: list[float]
    last_seen: float
    frames_seen: int = 0
    gray_history: deque = field(default_factory=lambda: deque(maxlen=5))
    pose_history: deque = field(default_factory=lambda: deque(maxlen=5))
    pad_history: deque = field(default_factory=lambda: deque(maxlen=5))
    identity_votes: deque = field(default_factory=lambda: deque(maxlen=4))
    cached_user_id: Optional[int] = None
    cached_employee_code: Optional[str] = None
    cached_user_name: Optional[str] = None
    cached_similarity: Optional[float] = None
    cached_embedding: Optional[object] = None
    recognition_cached_until: float = 0.0
    unknown_frames_count: int = 0
    guest_prompted: bool = False
    attendance_cooldown_until: float = 0.0
    security_logged_until: float = 0.0
    visual_status: str = "BLUE"  # GREEN | ORANGE | RED | BLUE
    recognition_status: str = "RECOGNIZING"
    attendance_status: str = "SCANNING"
    status_label: str = "DETECTING FACE"
    pending_decision: Optional[dict] = None
    pending_secondary_verification: Optional[dict] = None


class MultiFaceTrackManager:
    """Thread-safe tracker & per-track recognition cache with automatic TTL expiry."""

    TRACK_TTL_SECONDS = 6.0
    SESSION_TTL_SECONDS = 180.0
    RECOGNITION_CACHE_SECONDS = 10.0
    ATTENDANCE_COOLDOWN_SECONDS = 8.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, dict] = {}

    def _get_session(self, session_key: str, reset: bool = False) -> dict:
        now = time.monotonic()
        with self._lock:
            stale_keys = [k for k, v in self._sessions.items() if now - v["last_used"] > self.SESSION_TTL_SECONDS]
            for sk in stale_keys:
                self._sessions.pop(sk, None)
            if reset or session_key not in self._sessions:
                self._sessions[session_key] = {"next_id": 1, "tracks": {}, "last_used": now}
            sess = self._sessions[session_key]
            sess["last_used"] = now
            # Purge expired tracks
            expired = [tid for tid, tr in sess["tracks"].items() if now - tr.last_seen > self.TRACK_TTL_SECONDS]
            for tid in expired:
                sess["tracks"].pop(tid, None)
            return sess

    @staticmethod
    def _center_dist_norm(a: list[float], b: list[float]) -> float:
        ax, ay = (a[0] + a[2]) * 0.5, (a[1] + a[3]) * 0.5
        bx, by = (b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5
        return float(((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5)

    def match_boxes_to_tracks(
        self,
        session_key: str,
        boxes_xyxy: list[tuple[int, int, int, int]],
        norm_boxes: list[list[float]],
        reset: bool = False,
    ) -> tuple[list[int], set[int]]:
        """
        Match detected boxes to active tracks and indicate which indices already have valid cached recognition.
        Returns (track_ids_per_box, skip_embedding_indices).
        """
        now = time.monotonic()
        sess = self._get_session(session_key, reset=reset)
        with self._lock:
            tracks: dict[int, _TrackState] = sess["tracks"]
            used_tids: set[int] = set()
            assigned_tids: list[int] = []
            skip_emb: set[int] = set()

            # Build candidate pairs scored by IoU + proximity
            pairs = []
            for bi, (bxy, nb) in enumerate(zip(boxes_xyxy, norm_boxes)):
                for tid, tr in tracks.items():
                    iou = face_engine._bbox_iou(bxy, tr.bbox_xyxy)
                    dist = self._center_dist_norm(nb, tr.face_box)
                    if iou >= 0.20 or dist <= 0.14:
                        score = iou * 2.0 - dist
                        pairs.append((score, bi, tid))
            pairs.sort(reverse=True)

            box_to_tid: dict[int, int] = {}
            for _, bi, tid in pairs:
                if bi in box_to_tid or tid in used_tids:
                    continue
                box_to_tid[bi] = tid
                used_tids.add(tid)

            for bi, (bxy, nb) in enumerate(zip(boxes_xyxy, norm_boxes)):
                if bi in box_to_tid:
                    tid = box_to_tid[bi]
                    tr = tracks[tid]
                    gap_seconds = now - tr.last_seen
                    tr.bbox_xyxy = bxy
                    tr.face_box = nb
                    tr.last_seen = now
                    tr.frames_seen += 1
                    # On brief occlusion re-entry (>0.75s gap), force fresh embedding verification
                    if gap_seconds <= 0.75 and (
                        (tr.cached_user_id is not None and now < tr.recognition_cached_until and now < tr.attendance_cooldown_until)
                        or (tr.pending_secondary_verification is not None and now < tr.attendance_cooldown_until)
                    ):
                        skip_emb.add(bi)
                else:
                    tid = sess["next_id"]
                    sess["next_id"] += 1
                    tr = _TrackState(
                        track_id=tid,
                        bbox_xyxy=bxy,
                        face_box=nb,
                        last_seen=now,
                        frames_seen=1,
                    )
                    tracks[tid] = tr
                assigned_tids.append(tid)
            return assigned_tids, skip_emb

    def get_track(self, session_key: str, track_id: int) -> Optional[_TrackState]:
        with self._lock:
            sess = self._sessions.get(session_key)
            if not sess:
                return None
            return sess["tracks"].get(track_id)

    def notify_decision(self, attendance_id: int, decision_result: dict) -> None:
        """Immediately synchronize any active track awaiting LEAVE/STAY for this attendance_id."""
        now = time.monotonic()
        action = decision_result.get("action")
        new_label = "IDENTITY VERIFIED • Checked Out" if action == "LEAVE" else "IDENTITY VERIFIED • Still Checked In"
        new_att = "CHECKED_OUT" if action == "LEAVE" else "MARKED"
        with self._lock:
            for sess in self._sessions.values():
                for tr in sess["tracks"].values():
                    if tr.pending_decision and int(tr.pending_decision.get("attendance_id", -1)) == int(attendance_id):
                        tr.pending_decision = None
                        tr.visual_status = "GREEN"
                        tr.attendance_status = new_att
                        tr.status_label = new_label
                        tr.attendance_cooldown_until = now + self.ATTENDANCE_COOLDOWN_SECONDS

    def notify_secondary_verified(
        self,
        session_key: Optional[str],
        track_id: Optional[int],
        employee: User,
        att_res: dict,
        similarity: float,
    ) -> None:
        """Update track state after secondary PIN verification succeeds."""
        if not session_key or track_id is None:
            return
        now = time.monotonic()
        with self._lock:
            sess = self._sessions.get(session_key)
            if not sess:
                return
            tr = sess["tracks"].get(int(track_id))
            if not tr:
                return
            tr.pending_secondary_verification = None
            tr.cached_user_id = employee.id
            tr.cached_user_name = employee.full_name
            tr.cached_employee_code = employee.employee_code or f"EMP-{employee.id}"
            tr.cached_similarity = similarity
            tr.recognition_cached_until = now + self.RECOGNITION_CACHE_SECONDS
            tr.attendance_cooldown_until = now + self.ATTENDANCE_COOLDOWN_SECONDS
            tr.recognition_status = "RECOGNIZED"
            act = att_res.get("action")
            if act == "LEAVE_OR_STAY_PROMPT":
                tr.visual_status = "ORANGE"
                tr.attendance_status = "UNMARKED"
                tr.status_label = "Confirm Leave / Stay"
                tr.pending_decision = {
                    "attendance_id": att_res["attendance_id"],
                    "decision_token": att_res["decision_token"],
                    "user_name": att_res["user_name"],
                    "employee_code": att_res.get("employee_code"),
                    "company_name": att_res.get("company_name"),
                    "check_in_time": att_res.get("check_in_time"),
                    "headline": att_res.get("headline"),
                }
            elif act == "ALREADY_CHECKED_OUT":
                tr.visual_status = "GREEN"
                tr.attendance_status = "CHECKED_OUT"
                tr.status_label = "IDENTITY VERIFIED"
                tr.pending_decision = None
            else:
                tr.visual_status = "GREEN"
                tr.attendance_status = "MARKED"
                tr.status_label = "IDENTITY VERIFIED"
                tr.pending_decision = None

    def notify_secondary_failed(
        self,
        session_key: Optional[str],
        track_id: Optional[int],
        *,
        clear_pending: bool = False,
    ) -> None:
        if not session_key or track_id is None:
            return
        with self._lock:
            sess = self._sessions.get(session_key)
            if not sess:
                return
            tr = sess["tracks"].get(int(track_id))
            if not tr:
                return
            tr.visual_status = "RED"
            tr.recognition_status = "SECONDARY_VERIFICATION_FAILED"
            tr.attendance_status = "REJECTED"
            tr.status_label = "IDENTITY VERIFICATION FAILED"
            if clear_pending:
                tr.pending_secondary_verification = None
                tr.identity_votes.clear()


multi_face_tracker = MultiFaceTrackManager()


def _process_single_employee_attendance_isolated(
    company_id: int,
    user_id: int,
    scanner_user_id: int,
    similarity_score: float,
    liveness_score: float,
    blur_score: float,
    brightness_score: float,
    pad_meta: dict,
    ip_address: Optional[str],
    scanner_device_id: Optional[int],
) -> dict:
    """Execute attendance state machine inside an isolated DB transaction so employees never block each other."""
    with session_scope() as iso_db:
        emp = (
            iso_db.query(User)
            .filter(
                User.id == user_id,
                User.company_id == company_id,
                User.is_active == True,
                User.approval_status == "Approved",
            )
            .first()
        )
        comp = iso_db.query(Company).filter(Company.id == company_id).first()
        if not emp or not comp:
            return {"ok": False, "reason": "Employee no longer authorized."}
        record_security_event(
            iso_db,
            company_id=comp.id,
            scanner_id=scanner_user_id,
            matched_user_id=emp.id,
            detection_category="MULTI_FACE_LIVE_VERIFIED",
            verification_result="LIVE_AND_MATCHED",
            risk_level="Low",
            metadata={**pad_meta, "similarity_score": round(similarity_score, 4)},
            ip_address=ip_address,
            notify_admins=False,
        )
        res = process_recognized_scan(
            db=iso_db,
            user=emp,
            company=comp,
            similarity_score=similarity_score,
            liveness_score=liveness_score,
            blur_score=blur_score,
            brightness_score=brightness_score,
            actor_user_id=scanner_user_id,
            ip_address=ip_address,
            scanner_device_id=scanner_device_id,
        )
        res["employee_code"] = emp.employee_code or f"EMP-{emp.id}"
        if res.get("action") in ("GUEST_PENDING_PROMOTION", "ATTENDANCE_NOT_PERMITTED"):
            res["ok"] = False
            res["reason"] = "GUEST PENDING" if res["action"] == "GUEST_PENDING_PROMOTION" else "ID CARD ONLY"
            return res
        res["ok"] = True
        return res


def evaluate_multi_face_frame(
    db: Session,
    *,
    company: Company,
    scanner_user: User,
    frames_b64: list[str],
    session_id: Optional[str],
    ip_address: Optional[str],
    scanner_device_id: Optional[int] = None,
    reset_tracks: bool = False,
) -> dict:
    """
    Simultaneous multi-face detection (YOLOv8-Face), tracking, individual PAD & temporal liveness,
    cached 512-D ArcFace recognition, and non-blocking parallel per-employee attendance marking.
    """
    t0 = time.perf_counter()
    if not frames_b64:
        return {
            "ok": True,
            "session_id": session_id or f"c{company.id}_u{scanner_user.id}",
            "summary": {
                "total_detected": 0,
                "total_recognized": 0,
                "attendance_marked": 0,
                "awaiting_decision": 0,
                "unknown_faces": 0,
                "processing_ms": 0.0,
            },
            "faces": [],
            "events": [],
        }

    session_key = f"{company.id}:{scanner_user.id}:{session_id or 'default'}"
    candidates = face_engine.get_company_candidates(db, company.id)
    flagged_ids = face_engine.get_company_flagged_user_ids(db, company.id)

    final_faces_payload: list[dict] = []
    emitted_events: list[dict] = []
    detector_used = "yolov8_face"

    for frame_idx, b64 in enumerate(frames_b64[:6]):
        img_bgr = face_engine.decode_base64_image(b64)
        # First fast detection pass via YOLOv8-Face without heavy InsightFace unless needed
        boxes, insight_faces, detector_used = face_engine.detect_multi_face_boxes(img_bgr, max_faces=12, run_insight=False)
        norm_boxes = [face_engine._normalize_box(b, img_bgr.shape) for b in boxes]
        track_ids, skip_emb = multi_face_tracker.match_boxes_to_tracks(
            session_key,
            boxes,
            norm_boxes,
            reset=(reset_tracks and frame_idx == 0),
        )
        if boxes and len(skip_emb) < len(boxes) and not insight_faces:
            insight_faces = face_engine._insight_app.get(img_bgr) if face_engine._insight_app is not None else []

        # Only extract heavy ArcFace embeddings for faces not already cached on their track
        feat_list = [
            face_engine.extract_face_features_for_box(
                img_bgr,
                b,
                insight_faces=insight_faces,
                compute_embedding=(bi not in skip_emb),
            )
            for bi, b in enumerate(boxes)
        ]

        now = time.monotonic()
        pending_attendance_jobs: list[tuple[_TrackState, dict, float, float]] = []
        seen_user_ids_in_frame: dict[int, float] = {}
        current_tracks: list[tuple[_TrackState, dict]] = []

        for bi, (tid, feat) in enumerate(zip(track_ids, feat_list)):
            tr = multi_face_tracker.get_track(session_key, tid)
            if not tr:
                continue

            # Detect abrupt face-swap or occlusion swap within same track box (appearance + embedding continuity)
            if tr.gray_history and (tr.cached_user_id is not None or tr.pending_secondary_verification is not None or tr.identity_votes):
                prev_g = tr.gray_history[-1].astype(np.float32)
                cur_g = feat["gray_48"].astype(np.float32)
                appearance_mad = float(np.mean(np.abs(cur_g - prev_g)))
                emb_mismatch = False
                if (
                    tr.cached_user_id is not None
                    and getattr(tr, "cached_embedding", None) is not None
                    and feat.get("embedding") is not None
                ):
                    try:
                        cos_cont = float(np.dot(feat["embedding"], tr.cached_embedding))
                        if cos_cont < 0.42:
                            emb_mismatch = True
                    except Exception:
                        emb_mismatch = False
                if appearance_mad > 52.0 or emb_mismatch or (appearance_mad > 32.0 and feat.get("embedding") is None):
                    tr.cached_user_id = None
                    tr.cached_user_name = None
                    tr.cached_employee_code = None
                    tr.cached_embedding = None
                    tr.cached_similarity = 0.0
                    tr.unknown_frames_count = 0
                    tr.guest_prompted = False
                    tr.recognition_cached_until = 0.0
                    tr.attendance_cooldown_until = 0.0
                    tr.pending_decision = None
                    tr.pending_secondary_verification = None
                    tr.frames_seen = 1
                    tr.gray_history.clear()
                    tr.pose_history.clear()
                    tr.pad_history.clear()
                    tr.identity_votes.clear()
                    if feat["embedding"] is None:
                        feat = face_engine.extract_face_features_for_box(
                            img_bgr, boxes[bi], insight_faces=insight_faces, compute_embedding=True
                        )

            prev_frame_gray = tr.gray_history[-1] if tr.gray_history else None
            prev_small_bgr = getattr(tr, "last_small_bgr", None)
            cur_small_bgr = cv2.resize(img_bgr, (32, 32)).astype(np.float32)
            tr.last_small_bgr = cur_small_bgr
            tr.gray_history.append(feat["gray_48"])
            if feat["head_pose"]:
                tr.pose_history.append(feat["head_pose"])
            tr.pad_history.append(feat["pad"])
            current_tracks.append((tr, feat))

            gray_delta = (
                float(np.mean(np.abs(feat["gray_48"].astype(np.float32) - prev_frame_gray.astype(np.float32))))
                if prev_frame_gray is not None
                else 999.0
            )
            bgr_delta = (
                float(np.mean(np.abs(cur_small_bgr - prev_small_bgr)))
                if prev_small_bgr is not None
                else 999.0
            )
            frame_diff_ok = (prev_frame_gray is None) or (gray_delta >= 0.08) or (bgr_delta >= 0.08)

            # 1. Per-face image quality gate
            if not feat["quality_ok"]:
                tr.visual_status = "RED"
                tr.recognition_status = "POOR_QUALITY"
                tr.attendance_status = "REJECTED"
                tr.status_label = "Low Quality / Move Closer"
                continue

            # 2. Individual PAD anti-spoofing gate
            pad_hist = list(tr.pad_history)
            mean_live = float(np.mean([p["adjusted_live_prob"] for p in pad_hist]))
            attack_cnt = sum(1 for p in pad_hist if p["verdict"] == "POSSIBLE_PRESENTATION_ATTACK")
            if attack_cnt >= 2 or (attack_cnt >= 1 and mean_live < settings.PAD_LIVE_THRESHOLD) or mean_live < 0.36:
                tr.visual_status = "RED"
                tr.recognition_status = "SPOOF_BLOCKED"
                tr.attendance_status = "REJECTED"
                tr.status_label = "Spoof / Photo Blocked"
                tr.cached_user_id = None
                tr.pending_secondary_verification = None
                tr.identity_votes.clear()
                if now >= tr.security_logged_until:
                    tr.security_logged_until = now + 6.0
                    cat = pad_hist[-1].get("attack_category") or "PRESENTATION_ATTACK"
                    record_security_event(
                        db,
                        company_id=company.id,
                        scanner_id=scanner_user.id,
                        matched_user_id=None,
                        detection_category=cat,
                        verification_result="POSSIBLE_PRESENTATION_ATTACK",
                        risk_level="High",
                        metadata={"track_id": tid, "live_prob": round(mean_live, 4), "multi_face": True},
                        ip_address=ip_address,
                        notify_admins=True,
                    )
                    log_scan_event(
                        db,
                        event_type="POSSIBLE_PRESENTATION_ATTACK",
                        company_id=company.id,
                        scanned_by_user_id=scanner_user.id,
                        scanner_device_id=scanner_device_id,
                        liveness_score=mean_live,
                        blur_score=feat["blur_score"],
                        brightness_score=feat["brightness"],
                        message=f"Multi-face track #{tid}: {cat} blocked",
                        ip_address=ip_address,
                    )
                    db.commit()
                continue

            # Record valid non-identical quality frame vote even during frame 1 so multi-frame consensus spans >=2 real frames
            if (
                tr.cached_user_id is None
                and tr.pending_secondary_verification is None
                and frame_diff_ok
                and feat.get("embedding") is not None
                and candidates
            ):
                tr.identity_votes.append(
                    score_candidates_with_ambiguity(feat["embedding"], candidates, flagged_user_ids=flagged_ids)
                )

            # 3. Minimum multi-frame temporal liveness gate (Frame 1 shows BLUE DETECTING FACE)
            if tr.frames_seen < 2:
                tr.visual_status = "BLUE"
                tr.recognition_status = "RECOGNIZING"
                tr.attendance_status = "SCANNING"
                tr.status_label = "DETECTING FACE"
                continue

            gray_list = list(tr.gray_history)
            face_mads = [
                float(np.mean(np.abs(gray_list[i].astype(np.float32) - gray_list[i - 1].astype(np.float32))))
                for i in range(1, len(gray_list))
            ]
            max_mad = max(face_mads) if face_mads else 0.0
            pose_list = list(tr.pose_history)
            yaw_span = (max(p["yaw"] for p in pose_list) - min(p["yaw"] for p in pose_list)) if len(pose_list) >= 2 else 0.0
            if len(gray_list) >= 3 and ((max_mad < 0.08) or (max_mad < 0.25 and yaw_span < 0.35 and mean_live < 0.72)):
                tr.visual_status = "RED"
                tr.recognition_status = "LIVENESS_FAILED"
                tr.attendance_status = "REJECTED"
                tr.status_label = "Static Face / Liveness Failed"
                if now >= tr.security_logged_until:
                    tr.security_logged_until = now + 6.0
                    record_security_event(
                        db,
                        company_id=company.id,
                        scanner_id=scanner_user.id,
                        matched_user_id=None,
                        detection_category="STATIC_FACE_MULTI_STREAM",
                        verification_result="LIVENESS_FAILED",
                        risk_level="Medium",
                        metadata={"track_id": tid, "max_mad": round(max_mad, 3)},
                        ip_address=ip_address,
                    )
                    db.commit()
                continue

            if mean_live < settings.PAD_LIVE_THRESHOLD and mean_live < settings.LIVENESS_MIN_SCORE:
                tr.visual_status = "BLUE"
                tr.recognition_status = "VERIFYING_LIVENESS"
                tr.attendance_status = "SCANNING"
                tr.status_label = "DETECTING FACE"
                continue

            # 4. Individual Multi-Frame Ambiguity-Aware 512-D ArcFace Recognition
            if tr.pending_secondary_verification is not None:
                if now < tr.attendance_cooldown_until:
                    if tr.recognition_status != "SECONDARY_VERIFICATION_FAILED":
                        tr.visual_status = "ORANGE"
                        tr.recognition_status = "AMBIGUOUS_IDENTITY"
                        tr.attendance_status = "VERIFICATION_REQUIRED"
                        tr.status_label = "SIMILAR FACE DETECTED - VERIFY IDENTITY"
                    continue
                # Cooldown expired without completion: re-evaluate cleanly on fresh frame
                tr.pending_secondary_verification = None
                tr.identity_votes.clear()
                if feat.get("embedding") is not None and candidates:
                    tr.identity_votes.append(
                        score_candidates_with_ambiguity(feat["embedding"], candidates, flagged_user_ids=flagged_ids)
                    )

            if tr.cached_user_id is not None and now < tr.recognition_cached_until:
                uid = tr.cached_user_id
                sim = float(tr.cached_similarity or 0.0)
            else:
                if not candidates:
                    uid, sim = None, 0.0
                else:
                    consensus = evaluate_multi_frame_votes(
                        list(tr.identity_votes),
                        min_consensus=int(settings.MULTI_FRAME_CONSENSUS_FRAMES),
                    )
                    if consensus["status"] == "PENDING":
                        tr.visual_status = "BLUE"
                        tr.recognition_status = "RECOGNIZING"
                        tr.attendance_status = "SCANNING"
                        tr.status_label = "DETECTING FACE"
                        continue
                    if consensus["status"] == "AMBIGUOUS_IDENTITY":
                        tr.cached_user_id = None
                        tr.cached_user_name = None
                        tr.cached_employee_code = None
                        tr.visual_status = "ORANGE"
                        tr.recognition_status = "AMBIGUOUS_IDENTITY"
                        tr.attendance_status = "VERIFICATION_REQUIRED"
                        tr.status_label = "SIMILAR FACE DETECTED - VERIFY IDENTITY"
                        tr.attendance_cooldown_until = now + 25.0
                        best_s = float(consensus.get("best_sim") or 0.0)
                        v_tok = issue_ambiguity_token(
                            company_id=company.id,
                            scanner_user_id=scanner_user.id,
                            candidate_ids=consensus.get("candidate_ids") or [],
                            similarity_score=best_s,
                            liveness_score=mean_live,
                            blur_score=feat["blur_score"],
                            brightness_score=feat["brightness"],
                            reason=consensus.get("reason") or "AMBIGUOUS_IDENTITY",
                            scanner_device_id=scanner_device_id,
                            track_id=tid,
                            session_key=session_key,
                        )
                        tr.pending_secondary_verification = {
                            "track_id": tid,
                            "verification_token": v_tok,
                            "message": "Similar facial profiles detected. Additional verification required.",
                        }
                        if now >= tr.security_logged_until:
                            tr.security_logged_until = now + 8.0
                            record_security_event(
                                db,
                                company_id=company.id,
                                scanner_id=scanner_user.id,
                                matched_user_id=None,
                                detection_category="AMBIGUOUS_IDENTITY",
                                verification_result="VERIFICATION_UNCERTAIN",
                                risk_level="Medium",
                                metadata={
                                    "track_id": tid,
                                    "reason": consensus.get("reason"),
                                    "similarity_score": round(best_s, 4),
                                    "margin": consensus.get("margin"),
                                },
                                ip_address=ip_address,
                            )
                            log_scan_event(
                                db,
                                event_type="VERIFICATION_UNCERTAIN",
                                company_id=company.id,
                                scanned_by_user_id=scanner_user.id,
                                scanner_device_id=scanner_device_id,
                                similarity_score=best_s,
                                liveness_score=mean_live,
                                blur_score=feat["blur_score"],
                                brightness_score=feat["brightness"],
                                message=f"Multi-face track #{tid}: ambiguous identity requires PIN verification",
                                ip_address=ip_address,
                            )
                            db.commit()
                        emitted_events.append(
                            {
                                "ok": False,
                                "action": "SECONDARY_VERIFICATION_REQUIRED",
                                "track_id": tid,
                                "message": "Similar facial profiles detected. Additional verification required.",
                            }
                        )
                        continue
                    if consensus["status"] == "CLEAR_MATCH":
                        uid = int(consensus["best_uid"])
                        sim = float(consensus["best_sim"])
                        tr.cached_user_id = uid
                        tr.cached_user_name = consensus["best_name"]
                        tr.cached_employee_code = consensus["best_code"]
                        tr.cached_similarity = sim
                        if feat.get("embedding") is not None:
                            tr.cached_embedding = feat["embedding"]
                        tr.recognition_cached_until = now + multi_face_tracker.RECOGNITION_CACHE_SECONDS
                    else:
                        uid = None
                        sim = float(consensus.get("best_sim") or 0.0)
                        tr.cached_user_id = None
                        tr.cached_user_name = None
                        tr.cached_employee_code = None
                        tr.cached_embedding = None

            if uid is None:
                tr.visual_status = "RED"
                tr.recognition_status = "UNKNOWN_FACE"
                tr.attendance_status = "UNKNOWN"
                tr.status_label = "UNKNOWN"
                tr.unknown_frames_count = int(getattr(tr, "unknown_frames_count", 0)) + 1
                if now >= tr.security_logged_until:
                    tr.security_logged_until = now + 6.0
                    log_scan_event(
                        db,
                        event_type="UNKNOWN_FACE",
                        company_id=company.id,
                        scanned_by_user_id=scanner_user.id,
                        scanner_device_id=scanner_device_id,
                        similarity_score=sim,
                        liveness_score=mean_live,
                        blur_score=feat["blur_score"],
                        brightness_score=feat["brightness"],
                        message=f"Multi-face track #{tid}: unknown face rejected",
                        ip_address=ip_address,
                    )
                    db.commit()
                if tr.unknown_frames_count >= 3 and not getattr(tr, "guest_prompted", False):
                    tr.guest_prompted = True
                    emitted_events.append(
                        {
                            "ok": False,
                            "action": "GUEST_REGISTRATION_REQUIRED",
                            "track_id": tid,
                            "company_id": company.id,
                            "company_name": company.company_name,
                            "message": "Unknown face detected. Redirecting to Guest registration for this company.",
                        }
                    )
                continue
            tr.unknown_frames_count = 0

            # Deduplicate if the same employee matched multiple boxes in one frame
            if uid in seen_user_ids_in_frame:
                continue
            seen_user_ids_in_frame[uid] = sim

            tr.recognition_status = "RECOGNIZED"
            # Trigger independent attendance workflow if cooldown expired
            if now >= tr.attendance_cooldown_until:
                pending_attendance_jobs.append((tr, feat, sim, mean_live))

        # 5. Execute attendance operations independently per recognized employee
        if pending_attendance_jobs:
            if len(pending_attendance_jobs) == 1:
                tr, feat, sim, mean_live = pending_attendance_jobs[0]
                att_results = [
                    _process_single_employee_attendance_isolated(
                        company.id,
                        int(tr.cached_user_id),
                        scanner_user.id,
                        sim,
                        mean_live,
                        feat["blur_score"],
                        feat["brightness"],
                        feat["pad"],
                        ip_address,
                        scanner_device_id,
                    )
                ]
            else:
                with ThreadPoolExecutor(max_workers=min(5, len(pending_attendance_jobs))) as pool:
                    futures = [
                        pool.submit(
                            _process_single_employee_attendance_isolated,
                            company.id,
                            int(tr.cached_user_id),
                            scanner_user.id,
                            sim,
                            mean_live,
                            feat["blur_score"],
                            feat["brightness"],
                            feat["pad"],
                            ip_address,
                            scanner_device_id,
                        )
                        for tr, feat, sim, mean_live in pending_attendance_jobs
                    ]
                    att_results = [f.result() for f in futures]

            for (tr, _, _, _), att_res in zip(pending_attendance_jobs, att_results):
                tr.attendance_cooldown_until = now + multi_face_tracker.ATTENDANCE_COOLDOWN_SECONDS
                if not att_res.get("ok"):
                    tr.visual_status = "RED"
                    tr.attendance_status = "REJECTED"
                    tr.status_label = att_res.get("reason", "Unauthorized")
                    continue
                act = att_res.get("action")
                if act == "CHECK_IN":
                    tr.visual_status = "GREEN"
                    tr.attendance_status = "MARKED"
                    tr.status_label = "IDENTITY VERIFIED"
                    tr.pending_decision = None
                elif act == "LEAVE_OR_STAY_PROMPT":
                    tr.visual_status = "ORANGE"
                    tr.attendance_status = "UNMARKED"
                    tr.status_label = "Confirm Leave / Stay"
                    tr.pending_decision = {
                        "attendance_id": att_res["attendance_id"],
                        "decision_token": att_res["decision_token"],
                        "user_name": att_res["user_name"],
                        "employee_code": att_res.get("employee_code"),
                        "company_name": att_res.get("company_name"),
                        "check_in_time": att_res.get("check_in_time"),
                        "headline": att_res.get("headline"),
                    }
                elif act == "ALREADY_CHECKED_OUT":
                    tr.visual_status = "GREEN"
                    tr.attendance_status = "CHECKED_OUT"
                    tr.status_label = "IDENTITY VERIFIED"
                    tr.pending_decision = None
                emitted_events.append(att_res)

        # Build latest frame response payload
        if frame_idx == len(frames_b64[:6]) - 1:
            final_faces_payload = [
                {
                    "track_id": tr.track_id,
                    "face_box": tr.face_box,
                    "employee_name": tr.cached_user_name if tr.recognition_status == "RECOGNIZED" else None,
                    "employee_code": tr.cached_employee_code if tr.recognition_status == "RECOGNIZED" else None,
                    "recognition_status": tr.recognition_status,
                    "attendance_status": tr.attendance_status,
                    "visual_status": tr.visual_status,
                    "status_label": tr.status_label,
                    "confidence": round(float(tr.cached_similarity), 4) if tr.cached_similarity is not None and tr.recognition_status == "RECOGNIZED" else None,
                    "liveness_score": round(float(feat["liveness_score"]), 3),
                    "blur_score": round(float(feat["blur_score"]), 1),
                    "pending_decision": tr.pending_decision,
                    "pending_secondary_verification": tr.pending_secondary_verification,
                }
                for tr, feat in current_tracks
            ]

    total_detected = len(final_faces_payload)
    total_recognized = sum(1 for f in final_faces_payload if f["recognition_status"] == "RECOGNIZED")
    marked_count = sum(1 for f in final_faces_payload if f["visual_status"] == "GREEN")
    awaiting_count = sum(1 for f in final_faces_payload if f["visual_status"] == "ORANGE")
    ambiguous_count = sum(1 for f in final_faces_payload if f["recognition_status"] == "AMBIGUOUS_IDENTITY")
    unknown_count = sum(1 for f in final_faces_payload if f["recognition_status"] == "UNKNOWN_FACE")

    return {
        "ok": True,
        "session_id": session_id or f"c{company.id}_u{scanner_user.id}",
        "detector": detector_used,
        "summary": {
            "total_detected": total_detected,
            "total_recognized": total_recognized,
            "attendance_marked": marked_count,
            "awaiting_decision": awaiting_count,
            "ambiguous_faces": ambiguous_count,
            "unknown_faces": unknown_count,
            "processing_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        },
        "faces": final_faces_payload,
        "events": emitted_events,
    }


def verify_secondary_identity_and_mark_attendance(
    db: Session,
    *,
    company: Company,
    scanner_user: User,
    verification_token: str,
    employee_code: str,
    pin: str,
    ip_address: Optional[str],
    scanner_device_id: Optional[int] = None,
) -> dict:
    """
    Verify secondary Employee ID + Argon2id personal PIN for an ambiguous/flagged scan,
    confirm candidate-set membership (never allowing arbitrary account takeover),
    record SecurityEvent, and complete attendance marking without touching unrelated accounts.
    """
    tok_data = inspect_ambiguity_token(verification_token, expected_company_id=company.id)
    jti = str(tok_data["jti"])
    candidate_ids = {int(c) for c in (tok_data.get("candidate_ids") or [])}
    track_id = tok_data.get("track_id")
    sess_key = tok_data.get("session_key")

    clean_code = (employee_code or "").strip()
    employee = (
        db.query(User)
        .filter(
            User.company_id == company.id,
            func.lower(User.employee_code) == clean_code.lower(),
            User.is_active == True,
            User.approval_status == "Approved",
        )
        .first()
    )

    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def _fail(msg: str, category: str, target_uid: Optional[int] = None, status_code: int = 401) -> dict:
        fails = record_ambiguity_token_failure(jti)
        multi_face_tracker.notify_secondary_failed(sess_key, track_id, clear_pending=(fails >= 3))
        record_security_event(
            db,
            company_id=company.id,
            scanner_id=scanner_user.id,
            matched_user_id=target_uid,
            detection_category=category,
            verification_result="VERIFICATION_UNCERTAIN",
            risk_level="High",
            metadata={
                "reason": category,
                "track_id": track_id,
                "attempt_count": fails,
            },
            ip_address=ip_address,
            notify_admins=(fails >= 3),
        )
        log_scan_event(
            db,
            event_type="VERIFICATION_UNCERTAIN",
            company_id=company.id,
            matched_user_id=target_uid,
            scanned_by_user_id=scanner_user.id,
            scanner_device_id=scanner_device_id,
            similarity_score=tok_data.get("similarity_score"),
            liveness_score=tok_data.get("liveness_score"),
            blur_score=tok_data.get("blur_score"),
            brightness_score=tok_data.get("brightness_score"),
            message=f"Secondary PIN verification failed ({category})",
            ip_address=ip_address,
        )
        db.commit()
        return {"ok": False, "status_code": status_code, "message": msg, "category": category}

    if not employee:
        return _fail("Identity verification failed. Invalid Employee ID or PIN.", "SECONDARY_EMPLOYEE_INVALID")

    # Enforce biometric-candidate binding when a candidate pool was captured (prevents typing an unrelated employee's ID)
    if candidate_ids and employee.id not in candidate_ids:
        return _fail("Identity verification failed. Live face does not match that Employee ID.", "SECONDARY_CANDIDATE_MISMATCH", target_uid=employee.id, status_code=403)

    if employee.secondary_pin_lockout_until and employee.secondary_pin_lockout_until > now:
        return _fail(
            "Too many failed PIN attempts. Secondary verification temporarily locked for this account.",
            "SECONDARY_PIN_LOCKED",
            target_uid=employee.id,
            status_code=429,
        )

    if not employee.secondary_pin_hash:
        return _fail(
            "Personal verification PIN is not configured for this account. Set a PIN in Account Settings or Employee Management.",
            "SECONDARY_PIN_NOT_SET",
            target_uid=employee.id,
            status_code=400,
        )

    if not verify_secondary_pin(pin, employee.secondary_pin_hash):
        employee.secondary_pin_attempts = int(employee.secondary_pin_attempts or 0) + 1
        if employee.secondary_pin_attempts >= int(settings.SECONDARY_PIN_MAX_ATTEMPTS):
            employee.secondary_pin_lockout_until = now + timedelta(minutes=int(settings.SECONDARY_PIN_LOCKOUT_MINUTES))
        return _fail("Identity verification failed. Invalid Employee ID or PIN.", "SECONDARY_PIN_INVALID", target_uid=employee.id)

    # Success: reset attempts, consume single-use token, audit & execute normal attendance state machine
    employee.secondary_pin_attempts = 0
    employee.secondary_pin_lockout_until = None
    consume_ambiguity_token(jti)

    sim_score = float(tok_data.get("similarity_score") or settings.FACE_MATCH_THRESHOLD)
    live_score = float(tok_data.get("liveness_score") or settings.PAD_LIVE_THRESHOLD)
    blur_score = float(tok_data.get("blur_score") or 60.0)
    bright_score = float(tok_data.get("brightness_score") or 128.0)

    record_security_event(
        db,
        company_id=company.id,
        scanner_id=scanner_user.id,
        matched_user_id=employee.id,
        detection_category="SECONDARY_VERIFICATION_PASSED",
        verification_result="LIVE_AND_MATCHED",
        risk_level="Low",
        metadata={"track_id": track_id, "similarity_score": round(sim_score, 4)},
        ip_address=ip_address,
        notify_admins=False,
    )
    log_audit(
        db,
        action="SECONDARY_VERIFICATION_PASSED",
        details=f"Confirmed ambiguous scan identity for {employee.employee_code} ({employee.full_name})",
        actor_user_id=scanner_user.id,
        company_id=company.id,
        target_user_id=employee.id,
        ip_address=ip_address,
    )

    att_res = process_recognized_scan(
        db=db,
        user=employee,
        company=company,
        similarity_score=sim_score,
        liveness_score=live_score,
        blur_score=blur_score,
        brightness_score=bright_score,
        actor_user_id=scanner_user.id,
        ip_address=ip_address,
        scanner_device_id=scanner_device_id,
    )
    multi_face_tracker.notify_secondary_verified(sess_key, track_id, employee, att_res, sim_score)
    att_res["ok"] = True
    att_res["decision"] = "LIVE_AND_MATCHED"
    att_res["employee_code"] = employee.employee_code or f"EMP-{employee.id}"
    att_res["track_id"] = track_id
    return att_res


# ==================== ADMIN FACE-VERIFIED DASHBOARD ACCESS ====================

def _reject_admin_verify(
    db: Session,
    *,
    company: Company,
    admin_user: User,
    outcome: str,
    title: str,
    detail: str,
    detection_category: str,
    verification_result: str,
    risk_level: str,
    metadata: dict,
    ip_address: Optional[str],
    face_box: Optional[list[float]] = None,
    matched_user_id: Optional[int] = None,
    recognized_name: Optional[str] = None,
    http_status: int = 403,
) -> dict:
    record_security_event(
        db,
        company_id=company.id,
        scanner_id=admin_user.id,
        matched_user_id=matched_user_id,
        detection_category=detection_category,
        verification_result=verification_result,
        risk_level=risk_level,
        metadata=metadata,
        ip_address=ip_address,
        notify_admins=(verification_result == "POSSIBLE_PRESENTATION_ATTACK"),
    )
    log_audit(
        db,
        action="ADMIN_DASHBOARD_FACE_REJECTED",
        details=f"{outcome}: {detail[:180]}",
        actor_user_id=admin_user.id,
        company_id=company.id,
        target_user_id=matched_user_id,
        severity="SECURITY",
        request=None,
        ip_address=ip_address,
    )
    db.commit()
    return {
        "ok": False,
        "http_status": http_status,
        "outcome": outcome,
        "title": title,
        "detail": detail,
        "visual_status": "RED",
        "status_label": "ACCESS DENIED",
        "recognized_name": recognized_name,
        "face_box": face_box,
        "liveness_verified": False,
        "face_matched": False,
    }


def evaluate_admin_dashboard_face_verification(
    db: Session,
    *,
    company: Company,
    admin_user: User,
    challenge_id: str,
    frames_b64: list[str],
    ip_address: Optional[str],
) -> dict:
    """
    Strictly verify that the live person in front of the camera IS the authenticated Company_Admin
    using single-face detection, PAD anti-spoofing, randomized temporal liveness, and 512-D ArcFace matching.
    Never triggers attendance marking and never discloses cross-company PII.
    """
    t0 = time.perf_counter()

    if len(frames_b64) < settings.LIVENESS_MIN_CHALLENGE_FRAMES:
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="LIVENESS_FAILED",
            title="Verification Incomplete",
            detail="Active multi-frame liveness verification is required before opening Company Dashboard.",
            detection_category="SINGLE_FRAME_OR_NO_CHALLENGE",
            verification_result="LIVENESS_FAILED",
            risk_level="Medium",
            metadata={"frame_count": len(frames_b64)},
            ip_address=ip_address,
            http_status=400,
        )

    challenge = challenge_store.consume(
        challenge_id,
        company.id,
        expected_purpose="dashboard_face_verify",
        expected_user_id=admin_user.id,
    )
    if not challenge:
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="CHALLENGE_EXPIRED",
            title="Verification Challenge Expired",
            detail="Verification challenge expired or already used. Please retry.",
            detection_category="EXPIRED_OR_INVALID_CHALLENGE",
            verification_result="VERIFICATION_UNCERTAIN",
            risk_level="Low",
            metadata={"frame_count": len(frames_b64)},
            ip_address=ip_address,
            http_status=400,
        )

    frame_results: list[dict] = []
    frames_bgr: list[np.ndarray] = []
    for idx, b64 in enumerate(frames_b64[:6]):
        try:
            info = face_engine.extract_embedding(b64, require_liveness=False, return_image=True)
            frames_bgr.append(info.pop("image_bgr"))
            frame_results.append(info)
        except FaceQualityError as exc:
            dec = exc.decision
            if dec == "MULTIPLE_FACES":
                return _reject_admin_verify(
                    db,
                    company=company,
                    admin_user=admin_user,
                    outcome="MULTIPLE_FACES",
                    title="Multiple Faces Detected",
                    detail="Only the authenticated administrator may appear in front of the camera during verification.",
                    detection_category="MULTIPLE_FACES",
                    verification_result="MULTIPLE_FACES",
                    risk_level="Medium",
                    metadata={"failed_frame_index": idx, "challenge_type": challenge.challenge_type},
                    ip_address=ip_address,
                    http_status=400,
                )
            return _reject_admin_verify(
                db,
                company=company,
                admin_user=admin_user,
                outcome="POOR_QUALITY",
                title="Adjust Camera & Lighting",
                detail=str(exc),
                detection_category="LOW_QUALITY",
                verification_result="POOR_QUALITY",
                risk_level="Low",
                metadata={"failed_frame_index": idx, "challenge_type": challenge.challenge_type},
                ip_address=ip_address,
                http_status=400,
            )

    # 1. Presentation Attack Detection (PAD)
    pad_list = [fr["pad"] for fr in frame_results]
    mean_live_prob = float(np.mean([p["adjusted_live_prob"] for p in pad_list]))
    attack_frames = [p for p in pad_list if p["verdict"] == "POSSIBLE_PRESENTATION_ATTACK"]
    uncertain_frames = [p for p in pad_list if p["verdict"] == "UNCERTAIN"]
    pad_meta = {
        "model_version": pad_list[0].get("model_version"),
        "live_prob": round(mean_live_prob, 4),
        "blur_score": round(float(np.mean([fr["blur_score"] for fr in frame_results])), 2),
        "brightness": round(float(np.mean([fr["brightness"] for fr in frame_results])), 2),
        "challenge_type": challenge.challenge_type,
        "admin_verify": True,
    }
    if len(attack_frames) >= 2 or (len(attack_frames) >= 1 and mean_live_prob < settings.PAD_LIVE_THRESHOLD) or mean_live_prob < 0.36:
        cat = attack_frames[0].get("attack_category") if attack_frames else "PRESENTATION_ATTACK"
        pad_meta["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="LIVENESS_FAILED",
            title="Verification Failed — Presentation Attack Blocked",
            detail="Possible photograph or screen replay detected. Present a live administrator face.",
            detection_category=cat or "PRESENTATION_ATTACK",
            verification_result="POSSIBLE_PRESENTATION_ATTACK",
            risk_level="High",
            metadata=pad_meta,
            ip_address=ip_address,
            face_box=frame_results[-1].get("face_box"),
            http_status=403,
        )

    if mean_live_prob < settings.PAD_LIVE_THRESHOLD or len(uncertain_frames) > len(pad_list) // 2:
        pad_meta["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="LIVENESS_FAILED",
            title="Liveness Verification Uncertain",
            detail="Liveness check confidence was too low. Please improve lighting and retry.",
            detection_category="VERIFICATION_UNCERTAIN",
            verification_result="VERIFICATION_UNCERTAIN",
            risk_level="Low",
            metadata=pad_meta,
            ip_address=ip_address,
            face_box=frame_results[-1].get("face_box"),
            http_status=403,
        )

    # 2. Temporal Single Front-Facing Pose & Liveness Verification
    active_res = verify_temporal_liveness(frames_bgr, frame_results, challenge)
    pad_meta.update(active_res.get("metrics", {}))
    if not active_res["passed"]:
        pad_meta["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        dec = active_res["decision"]
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="LIVENESS_FAILED" if dec != "POOR_QUALITY" else "POOR_QUALITY",
            title="Look Directly at Camera" if dec == "POOR_QUALITY" else "Liveness Verification Failed",
            detail=active_res["reason"],
            detection_category=active_res["category"],
            verification_result=dec,
            risk_level=active_res["risk_level"],
            metadata=pad_meta,
            ip_address=ip_address,
            face_box=frame_results[-1].get("face_box"),
            http_status=400 if dec == "POOR_QUALITY" else 403,
        )

    # 3. Extract sharpest front-facing probe embedding & validate front visibility
    best_frame = max(
        frame_results,
        key=lambda fr: fr["blur_score"] - 2.0 * abs((fr.get("head_pose") or {}).get("yaw", 0.0)),
    )
    best_pose = best_frame.get("head_pose")
    if best_pose and (abs(float(best_pose.get("yaw", 0.0))) > 22.0 or abs(float(best_pose.get("pitch", 0.0))) > 22.0):
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="POOR_QUALITY",
            title="Look Directly at Camera",
            detail="Please look directly at the camera.",
            detection_category="POSE_NOT_FRONT_FACING",
            verification_result="POOR_QUALITY",
            risk_level="Low",
            metadata={**pad_meta, "head_pose": best_pose},
            ip_address=ip_address,
            face_box=best_frame.get("face_box"),
            http_status=400,
        )
    probe_emb = best_frame["embedding"]
    fbox = best_frame.get("face_box")

    # 4. Compare strictly against authenticated Company_Admin's own enrolled template
    admin_emb_row = (
        db.query(FaceEmbedding)
        .filter(
            FaceEmbedding.user_id == admin_user.id,
            FaceEmbedding.pose_label == "aggregate",
            FaceEmbedding.status == "Active",
        )
        .first()
    )
    if not admin_emb_row or not admin_user.face_enrolled:
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="ADMIN_NOT_ENROLLED",
            title="Administrator Face Template Missing",
            detail="Your administrator account has no active enrolled face template.",
            detection_category="ADMIN_TEMPLATE_MISSING",
            verification_result="VERIFICATION_UNCERTAIN",
            risk_level="Medium",
            metadata=pad_meta,
            ip_address=ip_address,
            face_box=fbox,
            http_status=403,
        )

    admin_vec = decrypt_embedding(admin_emb_row.embedding_encrypted, admin_emb_row.embedding_dim)
    admin_sim = face_engine.cosine_similarity(probe_emb, admin_vec)
    pad_meta["admin_similarity"] = round(float(admin_sim), 4)
    pad_meta["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

    same_candidates = face_engine.get_company_candidates(db, company.id)
    flagged_ids = _get_company_flagged_user_ids(db, company.id)

    # Scenario A: Authorized Company Administrator (must pass ambiguity & reliability checks)
    if admin_sim >= settings.FACE_MATCH_THRESHOLD:
        if admin_user.role != "Company_Admin" or not admin_user.is_active or admin_user.approval_status != "Approved":
            return _reject_admin_verify(
                db,
                company=company,
                admin_user=admin_user,
                outcome="ACCESS_DENIED_ROLE",
                title="Access Denied",
                detail="Authenticated account does not hold active Company Administrator permissions.",
                detection_category="ADMIN_ROLE_INVALID",
                verification_result="UNKNOWN_FACE",
                risk_level="High",
                metadata=pad_meta,
                ip_address=ip_address,
                face_box=fbox,
                http_status=403,
            )

        # Check multi-frame identity consistency & ambiguity against other accounts in this company
        amb_res = score_candidates_with_ambiguity(probe_emb, same_candidates, flagged_user_ids=flagged_ids)
        if amb_res["outcome"] == "AMBIGUOUS_IDENTITY":
            return _reject_admin_verify(
                db,
                company=company,
                admin_user=admin_user,
                outcome="AMBIGUOUS_IDENTITY",
                title="Additional Verification Required",
                detail="Similar facial profiles detected. Additional verification required before opening Company Dashboard.",
                detection_category="ADMIN_AMBIGUOUS_IDENTITY",
                verification_result="VERIFICATION_UNCERTAIN",
                risk_level="High",
                metadata={**pad_meta, "ambiguity_reason": amb_res.get("reason"), "margin": amb_res.get("margin")},
                ip_address=ip_address,
                face_box=fbox,
                http_status=403,
            )
        if amb_res.get("best_uid") is not None and int(amb_res["best_uid"]) != int(admin_user.id):
            matched_other = db.query(User).filter(User.id == int(amb_res["best_uid"])).first()
            other_name = matched_other.full_name if matched_other else "Another Employee"
            return _reject_admin_verify(
                db,
                company=company,
                admin_user=admin_user,
                outcome="ACCESS_DENIED_EMPLOYEE",
                title="Access Denied",
                detail=f"Employee {other_name} is registered in this company but does not have permission to access the Company Administrator Dashboard.",
                detection_category="ADMIN_EMPLOYEE_MISMATCH",
                verification_result="UNKNOWN_FACE",
                risk_level="High",
                metadata={**pad_meta, "best_uid": int(amb_res["best_uid"]), "best_sim": amb_res.get("best_sim")},
                ip_address=ip_address,
                face_box=fbox,
                http_status=403,
            )

        dash_token = create_dashboard_auth_token(
            user_id=admin_user.id,
            company_id=company.id,
            jti=getattr(admin_user, "_token_jti", None),
            family_id=getattr(admin_user, "_session_family_id", None),
        )
        record_security_event(
            db,
            company_id=company.id,
            scanner_id=admin_user.id,
            matched_user_id=admin_user.id,
            detection_category="ADMIN_DASHBOARD_VERIFIED",
            verification_result="LIVE_AND_MATCHED",
            risk_level="Low",
            metadata=pad_meta,
            ip_address=ip_address,
            notify_admins=False,
        )
        log_audit(
            db,
            action="ADMIN_DASHBOARD_FACE_VERIFIED",
            details=f"Company_Admin {admin_user.email} face-verified for company #{company.id}",
            actor_user_id=admin_user.id,
            company_id=company.id,
            target_user_id=admin_user.id,
            ip_address=ip_address,
        )
        db.commit()
        return {
            "ok": True,
            "outcome": "AUTHORIZED_ADMIN",
            "title": "Administrator Verified",
            "message": "Identity Verified. Opening Company Dashboard...",
            "visual_status": "GREEN",
            "status_label": "ADMIN VERIFIED",
            "recognized_name": admin_user.full_name,
            "dashboard_auth_token": dash_token,
            "expires_in_seconds": settings.DASHBOARD_AUTH_EXPIRE_MINUTES * 60,
            "company_name": company.company_name,
            "admin_name": admin_user.full_name,
            "face_box": fbox,
            "liveness_verified": True,
            "face_matched": True,
        }

    # Scenario B: Check whether face belongs to an employee (or different account) in the SAME company
    best_same_uid = None
    best_same_sim = -1.0
    for cuid, _cname, _ccode, ref_vec in same_candidates:
        if cuid == admin_user.id:
            continue
        s = face_engine.cosine_similarity(probe_emb, ref_vec)
        if s > best_same_sim:
            best_same_sim = s
            best_same_uid = cuid

    if best_same_uid is not None and best_same_sim >= settings.FACE_MATCH_THRESHOLD:
        matched_u = db.query(User).filter(User.id == best_same_uid, User.company_id == company.id).first()
        if matched_u:
            if matched_u.role == "Company_Admin":
                msg = f"Face matches {matched_u.full_name}, which is not the currently signed-in administrator."
            else:
                msg = (
                    f"Employee {matched_u.full_name} is registered in this company "
                    "but does not have permission to access the Company Administrator Dashboard."
                )
            return _reject_admin_verify(
                db,
                company=company,
                admin_user=admin_user,
                outcome="ACCESS_DENIED_SAME_COMPANY",
                title="Access Denied",
                detail=msg,
                detection_category="ADMIN_DASHBOARD_UNAUTHORIZED_EMPLOYEE",
                verification_result="UNKNOWN_FACE",
                risk_level="High",
                metadata={**pad_meta, "matched_role": matched_u.role, "similarity_score": round(best_same_sim, 4)},
                ip_address=ip_address,
                face_box=fbox,
                matched_user_id=matched_u.id,
                recognized_name=matched_u.full_name,
                http_status=403,
            )

    # Scenario C: Check if face belongs to an account in ANOTHER company (NEVER expose external employee/company PII!)
    other_rows = (
        db.query(FaceEmbedding, User)
        .join(User, User.id == FaceEmbedding.user_id)
        .filter(
            FaceEmbedding.pose_label == "aggregate",
            FaceEmbedding.status == "Active",
            User.is_active == True,
            User.approval_status == "Approved",
            User.company_id != company.id,
        )
        .all()
    )
    best_other_sim = -1.0
    for emb_row, _ext_user in other_rows:
        try:
            ext_vec = decrypt_embedding(emb_row.embedding_encrypted, emb_row.embedding_dim)
            s = face_engine.cosine_similarity(probe_emb, ext_vec)
            if s > best_other_sim:
                best_other_sim = s
        except Exception:
            continue

    if best_other_sim >= settings.FACE_MATCH_THRESHOLD:
        return _reject_admin_verify(
            db,
            company=company,
            admin_user=admin_user,
            outcome="ACCESS_RESTRICTED_OTHER_COMPANY",
            title="Access Restricted",
            detail="This person is not registered in this company. Company Dashboard access is not permitted.",
            detection_category="ADMIN_DASHBOARD_CROSS_COMPANY_FACE",
            verification_result="UNKNOWN_FACE",
            risk_level="High",
            metadata={**pad_meta, "cross_company_match": True},
            ip_address=ip_address,
            face_box=fbox,
            matched_user_id=None,
            http_status=403,
        )

    # Scenario D: Unknown Face
    return _reject_admin_verify(
        db,
        company=company,
        admin_user=admin_user,
        outcome="FACE_NOT_RECOGNIZED",
        title="Face Not Recognized",
        detail="Unable to verify your identity. Dashboard access denied.",
        detection_category="ADMIN_DASHBOARD_UNKNOWN_FACE",
        verification_result="UNKNOWN_FACE",
        risk_level="Medium",
        metadata=pad_meta,
        ip_address=ip_address,
        face_box=fbox,
        matched_user_id=None,
        http_status=403,
    )
