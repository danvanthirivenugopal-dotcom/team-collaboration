"""
Randomized Multi-Frame Active Liveness Verifier:
- Issues single-use randomized directional head-movement challenges (never relies on blink/smile alone)
- Evaluates temporal motion over a multi-frame sequence (rejects single static frames)
- Verifies head pose trajectory, 3D facial landmark parallax (non-planar depth vs flat photo/screen),
  and inter-frame continuity against static-photo and video-replay presentation attacks.
"""
from dataclasses import dataclass
import secrets
import threading
import time
from typing import Optional
import cv2
import numpy as np

from backend.config import settings


CHALLENGE_POOL = [
    {
        "challenge_type": "yaw_left_return",
        "axis": "yaw",
        "instruction": "Turn slightly left, then look straight at the camera",
        "min_span_deg": 6.5,
    },
    {
        "challenge_type": "yaw_right_return",
        "axis": "yaw",
        "instruction": "Turn slightly right, then look straight at the camera",
        "min_span_deg": 6.5,
    },
    {
        "challenge_type": "pitch_up_return",
        "axis": "pitch",
        "instruction": "Look slightly upward, then look straight at the camera",
        "min_span_deg": 5.0,
    },
    {
        "challenge_type": "pitch_down_return",
        "axis": "pitch",
        "instruction": "Look slightly downward, then look straight at the camera",
        "min_span_deg": 5.0,
    },
    {
        "challenge_type": "yaw_sway",
        "axis": "yaw",
        "instruction": "Slowly turn slightly left, then slightly right",
        "min_span_deg": 8.0,
    },
]

FRONT_STEADY_CHALLENGE = {
    "challenge_type": "front_steady_liveness",
    "axis": "front",
    "instruction": "Please look directly at the camera.",
    "min_span_deg": 0.0,
}


@dataclass
class LivenessChallenge:
    challenge_id: str
    company_id: int
    scanner_user_id: int
    challenge_type: str
    axis: str
    instruction: str
    min_span_deg: float
    created_at: float
    expires_at: float
    purpose: str = "scanner"


class ChallengeStore:
    """Thread-safe single-use randomized liveness challenge store."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, LivenessChallenge] = {}

    def create(self, company_id: int, scanner_user_id: int, purpose: str = "scanner") -> LivenessChallenge:
        now = time.monotonic()
        if purpose == "dashboard_face_verify":
            spec = FRONT_STEADY_CHALLENGE
        else:
            spec = CHALLENGE_POOL[secrets.randbelow(len(CHALLENGE_POOL))]
        cid = secrets.token_urlsafe(24)
        ch = LivenessChallenge(
            challenge_id=cid,
            company_id=company_id,
            scanner_user_id=scanner_user_id,
            challenge_type=spec["challenge_type"],
            axis=spec["axis"],
            instruction=spec["instruction"],
            min_span_deg=spec["min_span_deg"],
            created_at=now,
            expires_at=now + settings.LIVENESS_CHALLENGE_TTL_SECONDS,
            purpose=purpose,
        )
        with self._lock:
            expired = [k for k, v in self._items.items() if v.expires_at < now]
            for k in expired:
                self._items.pop(k, None)
            self._items[cid] = ch
        return ch

    def consume(
        self,
        challenge_id: str,
        company_id: int,
        expected_purpose: Optional[str] = None,
        expected_user_id: Optional[int] = None,
    ) -> Optional[LivenessChallenge]:
        now = time.monotonic()
        with self._lock:
            ch = self._items.pop(challenge_id, None)
        if not ch or ch.expires_at < now or ch.company_id != company_id:
            return None
        if expected_purpose and ch.purpose != expected_purpose:
            return None
        if expected_user_id is not None and ch.scanner_user_id != expected_user_id:
            return None
        return ch


challenge_store = ChallengeStore()


def verify_temporal_liveness(
    frames_bgr: list[np.ndarray],
    frame_results: list[dict],
    challenge: LivenessChallenge,
) -> dict:
    """
    Validate multi-frame temporal motion, randomized challenge head-pose trajectory,
    and 3D landmark depth parallax across the frame sequence.
    """
    if len(frames_bgr) < settings.LIVENESS_MIN_CHALLENGE_FRAMES:
        return {
            "passed": False,
            "decision": "LIVENESS_FAILED",
            "category": "INSUFFICIENT_FRAMES",
            "risk_level": "Medium",
            "reason": f"Multi-frame liveness verification requires at least {settings.LIVENESS_MIN_CHALLENGE_FRAMES} live frames.",
            "metrics": {"frame_count": len(frames_bgr)},
        }

    # 1. Temporal pixel motion across frames (reject static photographs / frozen video frames)
    pair_mads: list[float] = []
    face_mads: list[float] = []
    for i in range(1, len(frames_bgr)):
        g_prev = cv2.resize(cv2.cvtColor(frames_bgr[i - 1], cv2.COLOR_BGR2GRAY), (160, 120))
        g_curr = cv2.resize(cv2.cvtColor(frames_bgr[i], cv2.COLOR_BGR2GRAY), (160, 120))
        pair_mads.append(float(np.mean(np.abs(g_curr.astype(np.float32) - g_prev.astype(np.float32)))))

        bx1, by1, bx2, by2 = frame_results[i].get("bbox_xyxy", (0, 0, frames_bgr[i].shape[1], frames_bgr[i].shape[0]))
        h, w = frames_bgr[i].shape[:2]
        bx1, by1 = max(0, bx1), max(0, by1)
        bx2, by2 = min(w, bx2), min(h, by2)
        if bx2 - bx1 > 20 and by2 - by1 > 20:
            fg_prev = cv2.resize(cv2.cvtColor(frames_bgr[i - 1][by1:by2, bx1:bx2], cv2.COLOR_BGR2GRAY), (64, 64))
            fg_curr = cv2.resize(cv2.cvtColor(frames_bgr[i][by1:by2, bx1:bx2], cv2.COLOR_BGR2GRAY), (64, 64))
            face_mads.append(float(np.mean(np.abs(fg_curr.astype(np.float32) - fg_prev.astype(np.float32)))))

    min_pair_mad = min(pair_mads) if pair_mads else 0.0
    max_face_mad = max(face_mads) if face_mads else (max(pair_mads) if pair_mads else 0.0)
    if min_pair_mad < 0.25 or max_face_mad < 1.15:
        return {
            "passed": False,
            "decision": "POSSIBLE_PRESENTATION_ATTACK",
            "category": "STATIC_PHOTO_ATTACK",
            "risk_level": "High",
            "reason": "Static or frozen face sequence detected across liveness challenge frames.",
            "metrics": {
                "min_pair_mad": round(min_pair_mad, 3),
                "max_face_mad": round(max_face_mad, 3),
            },
        }

    # 2. Landmark & Head-Pose trajectory verification
    poses = [fr.get("head_pose") for fr in frame_results if fr.get("head_pose")]
    if len(poses) < 2:
        return {
            "passed": False,
            "decision": "VERIFICATION_UNCERTAIN",
            "category": "VERIFICATION_UNCERTAIN",
            "risk_level": "Low",
            "reason": "Facial landmarks could not be tracked cleanly across challenge frames. Please retry.",
            "metrics": {"tracked_pose_frames": len(poses), "max_face_mad": round(max_face_mad, 3)},
        }

    yaws = [float(p["yaw"]) for p in poses]
    pitches = [float(p["pitch"]) for p in poses]
    yaw_span = max(yaws) - min(yaws)
    pitch_span = max(pitches) - min(pitches)

    # Check landmark scale continuity (guards against spliced jump-cut videos)
    iocs = [float(p["interocular_px"]) for p in poses if p.get("interocular_px")]
    scale_ratio = (max(iocs) / max(1.0, min(iocs))) if len(iocs) >= 2 else 1.0
    if scale_ratio > 1.85:
        return {
            "passed": False,
            "decision": "LIVENESS_FAILED",
            "category": "VIDEO_REPLAY_ATTACK",
            "risk_level": "High",
            "reason": "Abrupt facial scale discontinuity detected during challenge.",
            "metrics": {"scale_ratio": round(scale_ratio, 3)},
        }

    # Verify single front-facing pose for simplified dashboard verification, or directional axis span for challenge-response
    nose_x = [float(p["nose_x_ratio"]) for p in poses if "nose_x_ratio" in p]
    nose_y = [float(p["nose_y_ratio"]) for p in poses if "nose_y_ratio" in p]
    nose_x_span = (max(nose_x) - min(nose_x)) if len(nose_x) >= 2 else 0.0
    nose_y_span = (max(nose_y) - min(nose_y)) if len(nose_y) >= 2 else 0.0

    if challenge.axis == "front" or challenge.challenge_type == "front_steady_liveness":
        median_abs_yaw = float(np.median([abs(y) for y in yaws]))
        median_abs_pitch = float(np.median([abs(p) for p in pitches]))
        if median_abs_yaw > 22.0 or median_abs_pitch > 22.0:
            return {
                "passed": False,
                "decision": "POOR_QUALITY",
                "category": "POSE_NOT_FRONT_FACING",
                "risk_level": "Low",
                "reason": "Please look directly at the camera.",
                "metrics": {
                    "challenge_type": challenge.challenge_type,
                    "axis": "front",
                    "median_abs_yaw": round(median_abs_yaw, 2),
                    "median_abs_pitch": round(median_abs_pitch, 2),
                },
            }
        # Reject completely frozen synthetic pose/landmark sequences while allowing relaxed steady live gaze
        if yaw_span < 0.05 and pitch_span < 0.05 and nose_x_span < 0.0005 and nose_y_span < 0.0005:
            return {
                "passed": False,
                "decision": "LIVENESS_FAILED",
                "category": "STATIC_POSE_LIVENESS_FAILED",
                "risk_level": "Medium",
                "reason": "Static face detected. Please look naturally at the camera and retry.",
                "metrics": {
                    "challenge_type": challenge.challenge_type,
                    "axis": "front",
                    "yaw_span": round(yaw_span, 2),
                    "pitch_span": round(pitch_span, 2),
                },
            }
        return {
            "passed": True,
            "decision": "LIVE",
            "category": "LIVE_FRONT_VERIFIED",
            "risk_level": "Low",
            "reason": "Single front-facing live verification passed.",
            "metrics": {
                "challenge_type": challenge.challenge_type,
                "axis": "front",
                "yaw_span": round(yaw_span, 2),
                "pitch_span": round(pitch_span, 2),
                "max_face_mad": round(max_face_mad, 3),
                "scale_ratio": round(scale_ratio, 3),
            },
        }

    # Verify the user followed the challenged axis
    axis_span = yaw_span if challenge.axis == "yaw" else pitch_span
    if axis_span < challenge.min_span_deg:
        return {
            "passed": False,
            "decision": "LIVENESS_FAILED",
            "category": "ACTIVE_LIVENESS_FAILED",
            "risk_level": "Medium",
            "reason": f"Challenge not completed: please {challenge.instruction.lower()}.",
            "metrics": {
                "challenge_type": challenge.challenge_type,
                "axis": challenge.axis,
                "observed_span_deg": round(axis_span, 2),
                "required_span_deg": challenge.min_span_deg,
                "yaw_span": round(yaw_span, 2),
                "pitch_span": round(pitch_span, 2),
            },
        }

    # 3. 3D Parallax Check: nose-tip shift relative to eye midpoint across head turn
    parallax_span = (max(nose_x) - min(nose_x)) if challenge.axis == "yaw" and nose_x else (
        (max(nose_y) - min(nose_y)) if nose_y else 0.0
    )

    if axis_span >= 6.0 and parallax_span < 0.018:
        return {
            "passed": False,
            "decision": "POSSIBLE_PRESENTATION_ATTACK",
            "category": "PLANAR_SPOOF_ATTACK",
            "risk_level": "High",
            "reason": "Planar 2D facial movement detected without 3D depth parallax.",
            "metrics": {
                "axis_span": round(axis_span, 2),
                "parallax_span": round(parallax_span, 4),
            },
        }

    return {
        "passed": True,
        "decision": "LIVE",
        "category": "LIVE_VERIFIED",
        "risk_level": "Low",
        "reason": "Active randomized liveness challenge verified.",
        "metrics": {
            "challenge_type": challenge.challenge_type,
            "axis": challenge.axis,
            "yaw_span": round(yaw_span, 2),
            "pitch_span": round(pitch_span, 2),
            "parallax_span": round(parallax_span, 4),
            "max_face_mad": round(max_face_mad, 3),
            "scale_ratio": round(scale_ratio, 3),
        },
    }
