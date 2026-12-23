"""
Unified Common Face Scanner Engine Facade.
ONE loaded model stack (OpenCV + YOLOv8-Face + MediaPipe + InsightFace/ArcFace + MiniFASNet PAD)
shared across all three independent business operations:
  1. Registration  -> scan_enrollment_pose()      (5 poses + duplicate/consistency checks + front profile image)
  2. Attendance    -> scan_attendance_stream()    (multi-face recognition + liveness + Check-In / Leave-Stay)
                      scan_attendance_sequence()  (single-face active challenge sequence)
  3. Dashboard     -> scan_dashboard_verification() (single front-pose admin verification + RBAC guard)
"""
from __future__ import annotations

import hashlib
import logging
from typing import Callable, Optional
from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.models import Company, User
from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store
from backend.services.face_engine import FaceEngineUnavailableError, FaceQualityError, face_engine
from backend.services.profile_image_service import prepare_front_scan_profile_image
from backend.services.security_decision import (
    evaluate_admin_dashboard_face_verification,
    evaluate_attendance_sequence,
    evaluate_multi_face_frame,
)

logger = logging.getLogger("faceai.common_scanner")


def get_scanner_engine_status() -> dict:
    """Return runtime health of the shared CV/PAD model stack."""
    return face_engine.get_status()


def scan_enrollment_pose(
    db: Session,
    *,
    enrollment_token: str,
    pose_label: str,
    image_base64: str,
    duplicate_checker: Optional[Callable[[Session, object], Optional[int]]] = None,
) -> dict:
    """
    Common scanner pipeline for Registration / Re-enrollment:
    1. Validate active enrollment session & pose label.
    2. Compute SHA-256 digest to block identical replayed frames across distinct poses.
    3. Run shared FaceEngine extraction with safe foreground-subject selection & fast-fail ordering:
       YOLO count/primary -> size & centering -> ROI quality -> MediaPipe pose -> PAD liveness -> ArcFace embedding.
    4. Extract profile-photo crop ONLY when pose_label == 'front' (kept separate from biometric embeddings).
    5. Run duplicate-identity check against enrolled accounts.
    6. Record pose in EnrollmentSessionStore with cross-pose same-person consistency validation.
    """
    if pose_label not in POSE_SEQUENCE:
        raise FaceQualityError(f"Unsupported pose '{pose_label}'.", decision="POOR_QUALITY", category="POSE_MISMATCH")

    sess = enrollment_store.get(enrollment_token)
    if not sess:
        raise KeyError("Enrollment session expired. Restart live scanning.")

    include_diag = settings.APP_ENV != "production"
    frame_digest = hashlib.sha256((image_base64 or "").encode("utf-8")).hexdigest()

    try:
        info = face_engine.extract_embedding(
            image_base64,
            require_liveness=True,
            expected_pose=pose_label,
            return_image=(pose_label == "front"),
            allow_background_ignore=True,
            include_diagnostics=include_diag,
        )
    except FaceQualityError as exc:
        if include_diag and exc.metadata.get("diagnostics"):
            d = exc.metadata["diagnostics"]
            logger.info(
                "ENROLL_DIAG pose=%s accepted=False faces=%s box=%s center=%s yaw=%s pitch=%s roll=%s blur=%s bright=%s live=%s (%sms) reason=%s",
                pose_label, d.get("face_count"), d.get("bbox_xyxy"), d.get("centering_ok"),
                d.get("yaw"), d.get("pitch"), d.get("roll"), d.get("blur_score"), d.get("brightness"),
                d.get("liveness_score"), d.get("latency_ms"), d.get("rejection_reason"),
            )
        raise

    if pose_label == "front" and info.get("image_bgr") is not None:
        img_bgr = info.pop("image_bgr")
        try:
            info["front_photo_bytes"] = prepare_front_scan_profile_image(img_bgr, info["bbox_xyxy"])
        except HTTPException:
            info["front_photo_bytes"] = None
        del img_bgr
    else:
        info.pop("image_bgr", None)
        info["front_photo_bytes"] = None

    if duplicate_checker is not None:
        dup_uid = duplicate_checker(db, info["embedding"])
        if dup_uid is not None:
            raise ValueError("DUPLICATE_FACE")

    progress = enrollment_store.record_pose(
        enrollment_token,
        pose_label,
        info,
        frame_digest=frame_digest,
    )

    out = {
        "accepted": True,
        "captured_pose": pose_label,
        "face_box": info["face_box"],
        "quality": {
            "blur_score": info["blur_score"],
            "brightness": info["brightness"],
            "liveness_score": info["liveness_score"],
        },
        **progress,
    }
    if include_diag and info.get("diagnostics"):
        d = info["diagnostics"]
        out["diagnostics"] = d
        logger.info(
            "ENROLL_DIAG pose=%s accepted=True faces=%s box=%s center=%s yaw=%s pitch=%s roll=%s blur=%s bright=%s live=%s (%sms)",
            pose_label, d.get("face_count"), d.get("bbox_xyxy"), d.get("centering_ok"),
            d.get("yaw"), d.get("pitch"), d.get("roll"), d.get("blur_score"), d.get("brightness"),
            d.get("liveness_score"), d.get("latency_ms"),
        )
    return out


def scan_attendance_stream(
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
    """Common scanner pipeline for continuous multi-face Attendance Marking."""
    return evaluate_multi_face_frame(
        db=db,
        company=company,
        scanner_user=scanner_user,
        frames_b64=frames_b64,
        session_id=session_id,
        ip_address=ip_address,
        scanner_device_id=scanner_device_id,
        reset_tracks=reset_tracks,
    )


def scan_attendance_sequence(
    db: Session,
    *,
    company: Company,
    scanner_user: User,
    frames_b64: list[str],
    challenge_id: Optional[str],
    ip_address: Optional[str],
    scanner_device_id: Optional[int] = None,
) -> dict:
    """Common scanner pipeline for single-face Attendance challenge sequence."""
    return evaluate_attendance_sequence(
        db=db,
        company=company,
        scanner_user=scanner_user,
        frames_b64=frames_b64,
        challenge_id=challenge_id,
        ip_address=ip_address,
        scanner_device_id=scanner_device_id,
    )


def scan_dashboard_verification(
    db: Session,
    *,
    company: Company,
    admin_user: User,
    frames_b64: list[str],
    challenge_id: Optional[str],
    ip_address: Optional[str],
) -> dict:
    """Common scanner pipeline for straight-pose Company Dashboard Administrator Verification."""
    return evaluate_admin_dashboard_face_verification(
        db=db,
        company=company,
        admin_user=admin_user,
        frames_b64=frames_b64,
        challenge_id=challenge_id,
        ip_address=ip_address,
    )
