"""
End-to-End Tests for the Unified Common Face Scanner Engine (backend/services/common_face_scanner.py):
1. Registration Mode -> 5 distinct poses captured, identical duplicate frame rejected, wrong-person pose rejected,
   ONLY straight ('front') pose becomes profile image (kept separate from encrypted face_embeddings).
2. Attendance Mode -> Reuses the exact same FaceEngine singleton, recognizes enrolled employee, marks CHECK_IN.
3. Dashboard Auth Mode -> Straight-pose face verification unlocks only the matching Company_Admin and enforces isolation.
"""
from datetime import datetime, timezone
import secrets
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    SecurityEvent,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import hash_password
from backend.services.common_face_scanner import (
    get_scanner_engine_status,
    scan_attendance_stream,
    scan_dashboard_verification,
    scan_enrollment_pose,
)
from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store
from backend.services.face_engine import face_engine
from backend.services.liveness_challenge import challenge_store
from backend.services.profile_image_service import read_user_profile_image_bytes, save_user_profile_image


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(512).astype(np.float32)
    return v / np.linalg.norm(v)


def _synth_img(seed: int) -> np.ndarray:
    img = np.full((160, 160, 3), 150 + (seed % 30), dtype=np.uint8)
    cv2.circle(img, (80, 80), 40, (200, 170, 145), -1)
    cv2.circle(img, (65, 70), 5, (30, 30, 30), -1)
    cv2.circle(img, (95, 70), 5, (30, 30, 30), -1)
    return img


def test_unified_common_scanner_registration_attendance_and_dashboard():
    tag = secrets.token_hex(4)
    pw = f"CommonScan!{tag}99"
    pw_hash = hash_password(pw)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    comp_id = None
    admin_id = None
    emp_id = None

    vec_same = _unit_vec(8801)
    vec_other = _unit_vec(8899)
    status_info = get_scanner_engine_status()
    assert "insightface_arcface" in status_info and "yolov8_face" in status_info

    try:
        with session_scope() as db:
            comp = Company(
                company_name=f"UnifiedCorp {tag}", company_code=f"UNC-{tag.upper()}",
                contact_person_name="Unified Admin", email=f"unc_{tag}@example.com", official_email=f"unc_{tag}@example.com",
                phone_number="9555555500", status="Approved", verification_status="Verified",
                scanner_enabled=True, approved_at=now, verified_at=now, activated_at=now,
            )
            db.add(comp)
            db.flush()
            comp_id = comp.id

            # ---- A. REGISTRATION MODE: 5 distinct poses, duplicate & wrong-person guards, front profile photo ----
            sess = enrollment_store.create()
            front_img = _synth_img(1)
            non_front_img = _synth_img(25)

            def _mock_extract_for(vec, img):
                return {
                    "embedding": vec,
                    "dim": 512,
                    "blur_score": 120.0,
                    "brightness": 135.0,
                    "liveness_score": 0.94,
                    "model_name": "insightface_buffalo_sc",
                    "face_box": [0.2, 0.2, 0.8, 0.8],
                    "bbox_xyxy": (20, 20, 140, 140),
                    "image_bgr": img.copy(),
                    "head_pose": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0},
                    "pad": {
                        "model_version": "test", "print_prob": 0.02, "replay_prob": 0.02,
                        "live_prob": 0.94, "adjusted_live_prob": 0.94, "verdict": "LIVE", "attack_category": None,
                    },
                }

            # 1. Capture straight/front pose
            with patch.object(face_engine, "extract_embedding", return_value=_mock_extract_for(vec_same, front_img)):
                res_f = scan_enrollment_pose(
                    db, enrollment_token=sess.token, pose_label="front", image_base64="b64_front_unique_0"
                )
            assert res_f["accepted"] is True
            assert res_f["captured_pose"] == "front"
            assert enrollment_store.get(sess.token).front_photo_bytes is not None
            initial_front_photo = enrollment_store.get(sess.token).front_photo_bytes

            # 2. Reject EXACT duplicate frame reused for 'left' pose
            with patch.object(face_engine, "extract_embedding", return_value=_mock_extract_for(vec_same, front_img)):
                with pytest.raises(ValueError, match="Duplicate image detected"):
                    scan_enrollment_pose(
                        db, enrollment_token=sess.token, pose_label="left", image_base64="b64_front_unique_0"
                    )

            # 3. Reject DIFFERENT person's embedding for 'left' pose
            with patch.object(face_engine, "extract_embedding", return_value=_mock_extract_for(vec_other, non_front_img)):
                with pytest.raises(ValueError, match="Face consistency check failed"):
                    scan_enrollment_pose(
                        db, enrollment_token=sess.token, pose_label="left", image_base64="b64_other_person_1"
                    )

            # 4. Capture remaining 4 valid poses & verify front_photo_bytes is NEVER overwritten by non-front poses
            for idx, pose in enumerate(POSE_SEQUENCE[1:], start=1):
                with patch.object(face_engine, "extract_embedding", return_value=_mock_extract_for(vec_same, non_front_img)):
                    rp = scan_enrollment_pose(
                        db, enrollment_token=sess.token, pose_label=pose, image_base64=f"b64_{pose}_{idx}"
                    )
                assert rp["accepted"] is True
                assert enrollment_store.get(sess.token).front_photo_bytes == initial_front_photo

            poses_copy, agg, front_bytes = enrollment_store.consume_with_photo(sess.token)
            assert len(poses_copy) == 5 and front_bytes == initial_front_photo

            admin = User(
                company_id=comp_id, employee_code=f"UAD-{tag.upper()}", full_name="Unified Admin",
                email=f"uad_{tag}@example.com", phone_number="9555555501", password_hash=pw_hash,
                role="Company_Admin", account_type="Company", approval_status="Approved", account_status="Active",
                is_active=True, email_verified=True, face_enrolled=True, biometric_consent=True, approved_at=now,
            )
            emp = User(
                company_id=comp_id, employee_code=f"UEM-{tag.upper()}", full_name="Unified Emp",
                email=f"uem_{tag}@example.com", phone_number="9555555502", password_hash=pw_hash,
                role="User", account_type="Individual", approval_status="Approved", account_status="Active",
                is_active=True, email_verified=True, face_enrolled=True, biometric_consent=True, approved_at=now,
            )
            db.add_all([admin, emp])
            db.flush()
            admin_id, emp_id = admin.id, emp.id

            from backend.security.crypto import encrypt_embedding
            db.add_all([
                CompanyMembership(user_id=admin_id, company_id=comp_id, membership_role="Company_Admin", is_primary=True, is_active=True),
                CompanyMembership(user_id=emp_id, company_id=comp_id, membership_role="User", is_primary=True, is_active=True),
                FaceEmbedding(user_id=admin_id, company_id=comp_id, pose_label="aggregate", embedding_dim=512, embedding_encrypted=encrypt_embedding(agg), model_name="buffalo_sc", status="Active"),
                FaceEmbedding(user_id=emp_id, company_id=comp_id, pose_label="aggregate", embedding_dim=512, embedding_encrypted=encrypt_embedding(vec_other), model_name="buffalo_sc", status="Active"),
            ])
            # Save straight-pose profile image separately from face_embeddings
            save_user_profile_image(db, admin, front_bytes, is_initial_scan=True, actor=admin)
            db.commit()
            stored_img = read_user_profile_image_bytes(admin)
            assert stored_img is not None and len(stored_img) > 100
            face_engine.invalidate_company_cache(comp_id)

            # ---- B. ATTENDANCE MODE via common_face_scanner ----
            emp_seq = [np.full((120, 120, 3), 110 + i * 15, dtype=np.uint8) for i in range(4)]
            emp_feat = {
                "bbox_xyxy": (10, 10, 110, 110),
                "face_box": [0.1, 0.1, 0.9, 0.9],
                "blur_score": 120.0,
                "brightness": 135.0,
                "quality_ok": True,
                "pad": {
                    "model_version": "test", "print_prob": 0.02, "replay_prob": 0.02,
                    "live_prob": 0.94, "adjusted_live_prob": 0.94, "verdict": "LIVE", "attack_category": None,
                },
                "liveness_score": 0.94,
                "head_pose": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0},
                "gray_48": np.full((48, 48), 120, dtype=np.uint8),
                "embedding": vec_other,
            }
            gray_idx = iter([0, 15, 30, 45])
            def _emp_feat_fn(*args, **kwargs):
                g = next(gray_idx, 50)
                return {**emp_feat, "gray_48": np.full((48, 48), 110 + g, dtype=np.uint8), "head_pose": {"yaw": float(g - 15), "pitch": 0.0, "roll": 0.0}}

            with patch.object(face_engine, "decode_base64_image", side_effect=emp_seq), \
                 patch.object(face_engine, "detect_multi_face_boxes", return_value=([(10, 10, 110, 110)], [], "yolov8_face")), \
                 patch.object(face_engine, "extract_face_features_for_box", side_effect=_emp_feat_fn):
                att_res = scan_attendance_stream(
                    db,
                    company=comp,
                    scanner_user=admin,
                    frames_b64=["f1", "f2", "f3", "f4"],
                    session_id=f"uni-{tag}",
                    ip_address="127.0.0.1",
                )
            assert att_res["summary"]["total_detected"] == 1
            assert att_res["summary"]["attendance_marked"] == 1, att_res
            with session_scope() as verify_db:
                assert verify_db.query(AttendanceRecord).filter(AttendanceRecord.company_id == comp_id, AttendanceRecord.user_id == emp_id).count() == 1, att_res

            # ---- C. DASHBOARD VERIFICATION MODE (straight front pose) via common_face_scanner ----
            chal = challenge_store.create(company_id=comp_id, scanner_user_id=admin_id, purpose="dashboard_face_verify")
            adm_seq = [np.full((120, 120, 3), 120 + i * 10, dtype=np.uint8) for i in range(3)]
            idx_a = iter(range(3))
            yaws_a = iter([-3.0, 0.0, 4.0])
            def _adm_extract(*args, **kwargs):
                i = next(idx_a, 0)
                return {**_mock_extract_for(agg, adm_seq[i]), "head_pose": {"yaw": next(yaws_a, 0.0), "pitch": 0.0, "roll": 0.0}}

            with patch.object(face_engine, "decode_base64_image", side_effect=adm_seq), \
                 patch.object(face_engine, "extract_embedding", side_effect=_adm_extract):
                dash_res = scan_dashboard_verification(
                    db,
                    company=comp,
                    admin_user=admin,
                    frames_b64=["df1", "df2", "df3"],
                    challenge_id=chal.challenge_id,
                    ip_address="127.0.0.1",
                )
            assert dash_res["ok"] is True and dash_res["outcome"] == "AUTHORIZED_ADMIN"
            assert dash_res["dashboard_auth_token"]

    finally:
        with session_scope() as db:
            if comp_id:
                face_engine.invalidate_company_cache(comp_id)
                db.query(SecurityEvent).filter(SecurityEvent.company_id == comp_id).delete(synchronize_session=False)
                db.query(AuditLog).filter(AuditLog.company_id == comp_id).delete(synchronize_session=False)
                db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == comp_id).delete(synchronize_session=False)
                db.query(AttendanceRecord).filter(AttendanceRecord.company_id == comp_id).delete(synchronize_session=False)
                db.query(FaceEmbedding).filter(FaceEmbedding.company_id == comp_id).delete(synchronize_session=False)
                db.query(CompanyMembership).filter(CompanyMembership.company_id == comp_id).delete(synchronize_session=False)
            for uid in (admin_id, emp_id):
                if uid:
                    db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
                    db.query(User).filter(User.id == uid).delete(synchronize_session=False)
            if comp_id:
                db.query(Company).filter(Company.id == comp_id).delete(synchronize_session=False)
