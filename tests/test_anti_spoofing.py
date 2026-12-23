"""
Anti-Spoofing, Active Liveness, Security Decision Engine & Malpractice Monitoring Tests.
"""
import base64
import json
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
    Notification,
    SecurityEvent,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password


def _dash_headers(access_token: str) -> dict[str, str]:
    p = decode_access_token(access_token)
    d_tok = create_dashboard_auth_token(int(p["sub"]), int(p["company_id"]), p.get("jti"))
    return {"Authorization": f"Bearer {access_token}", "X-Dashboard-Auth": d_tok}
from backend.security.crypto import encrypt_embedding
from backend.services.face_engine import face_engine
from backend.services.liveness_challenge import challenge_store, verify_temporal_liveness
from backend.services.pad_engine import pad_engine

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _encode_bgr_b64(img_bgr: np.ndarray) -> str:
    ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    assert ok
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


def _make_textured_face_frame(seed: int = 1, shift_x: int = 0) -> np.ndarray:
    """Create a synthetic textured frame in memory (used alongside mocked or real extractors)."""
    rng = np.random.default_rng(seed)
    img = rng.integers(80, 175, size=(480, 640, 3), dtype=np.uint8)
    cx = 320 + shift_x
    cy = 240
    cv2.ellipse(img, (cx, cy), (95, 125), 0, 0, 360, (140, 165, 210), -1)
    cv2.circle(img, (cx - 35, cy - 25), 14, (45, 45, 45), -1)
    cv2.circle(img, (cx + 35, cy - 25), 14, (45, 45, 45), -1)
    cv2.ellipse(img, (cx, cy + 45), (30, 12), 0, 0, 180, (70, 60, 140), 3)
    return img


@pytest.fixture(scope="module")
def pad_env():
    tag = secrets.token_hex(4)
    pw = f"PadStrong@{tag}99!"
    rng = np.random.default_rng(303)
    emp_vec = rng.normal(size=(512,)).astype(np.float32)
    emp_vec /= np.linalg.norm(emp_vec)

    with session_scope() as db:
        comp_a = Company(
            company_name=f"PadCorpA {tag}", company_code=f"PCA-{tag}", contact_person_name="Admin A",
            email=f"pada_{tag}@example.com", phone_number="+91 9111111111", status="Approved",
        )
        comp_b = Company(
            company_name=f"PadCorpB {tag}", company_code=f"PCB-{tag}", contact_person_name="Admin B",
            email=f"padb_{tag}@example.com", phone_number="+91 9222222222", status="Approved",
        )
        db.add_all([comp_a, comp_b])
        db.flush()

        adm_a = User(
            employee_code=f"PAA-{tag}", full_name="PAD Admin A", email=f"pada_{tag}@example.com",
            phone_number="+91 9111111111", password_hash=hash_password(pw), role="Company_Admin",
            account_type="Company", company_id=comp_a.id, approval_status="Approved", email_verified=True, is_active=True, terms_accepted=True,
        )
        adm_b = User(
            employee_code=f"PAB-{tag}", full_name="PAD Admin B", email=f"padb_{tag}@example.com",
            phone_number="+91 9222222222", password_hash=hash_password(pw), role="Company_Admin",
            account_type="Company", company_id=comp_b.id, approval_status="Approved", email_verified=True, is_active=True, terms_accepted=True,
        )
        emp_a = User(
            employee_code=f"PEA-{tag}", full_name="PAD Employee", email=f"pade_{tag}@example.com",
            phone_number="+91 9333333333", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved", email_verified=True, is_active=True, terms_accepted=True,
            biometric_consent=True, face_enrolled=True,
        )
        db.add_all([adm_a, adm_b, emp_a])
        db.flush()

        db.add_all([
            CompanyMembership(user_id=adm_a.id, company_id=comp_a.id, membership_role="Company_Admin", is_primary=True),
            CompanyMembership(user_id=adm_b.id, company_id=comp_b.id, membership_role="Company_Admin", is_primary=True),
            FaceEmbedding(
                user_id=emp_a.id, company_id=comp_a.id, pose_label="aggregate",
                embedding_dim=512, embedding_encrypted=encrypt_embedding(emp_vec), model_name="insightface_buffalo_sc",
            ),
        ])

        env = {
            "tag": tag,
            "pw": pw,
            "comp_a_id": comp_a.id,
            "comp_b_id": comp_b.id,
            "adm_a_id": adm_a.id,
            "adm_b_id": adm_b.id,
            "emp_a_id": emp_a.id,
            "adm_a_email": adm_a.email,
            "adm_b_email": adm_b.email,
            "emp_vec": emp_vec,
        }

    yield env

    with session_scope() as db:
        for cid in (env["comp_a_id"], env["comp_b_id"]):
            db.query(SecurityEvent).filter(SecurityEvent.company_id == cid).delete(synchronize_session=False)
            db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == cid).delete(synchronize_session=False)
            db.query(AttendanceRecord).filter(AttendanceRecord.company_id == cid).delete(synchronize_session=False)
            db.query(Notification).filter(Notification.company_id == cid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.company_id == cid).delete(synchronize_session=False)
            db.query(CompanyMembership).filter(CompanyMembership.company_id == cid).delete(synchronize_session=False)
        for uid in (env["adm_a_id"], env["adm_b_id"], env["emp_a_id"]):
            db.query(FaceEmbedding).filter(FaceEmbedding.user_id == uid).delete(synchronize_session=False)
            db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.actor_user_id == uid).delete(synchronize_session=False)
            db.query(User).filter(User.id == uid).delete(synchronize_session=False)
        for cid in (env["comp_a_id"], env["comp_b_id"]):
            db.query(Company).filter(Company.id == cid).delete(synchronize_session=False)


def _company_login(email: str, pw: str, company_id: int) -> str:
    ck, ca = _solve_captcha()
    r = client.post("/auth/login", json={
        "account_type": "Company",
        "email": email,
        "password": pw,
        "company_id": company_id,
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_pad_onnx_models_loaded_and_passive_artifacts_detect_screen_spoof():
    st = pad_engine.get_status()
    assert st["available"] is True
    assert "MiniFASNetV2" in st["loaded_models"]
    assert "MiniFASNetV1SE" in st["loaded_models"]

    # Simulate a mobile-screen replay attack: periodic RGB grid moire + rectangular screen bezel + glare
    screen_img = _make_textured_face_frame(seed=7)
    yy, xx = np.mgrid[:480, :640]
    moire_pattern = (22.0 * np.sin(2 * np.pi * xx / 4.0) + 18.0 * np.cos(2 * np.pi * yy / 4.0)).astype(np.int16)
    screen_img = np.clip(screen_img.astype(np.int16) + moire_pattern[:, :, None], 0, 255).astype(np.uint8)
    # Draw crisp phone/tablet bezel rectangle around the face
    cv2.rectangle(screen_img, (150, 55), (490, 425), (15, 15, 15), 8)
    cv2.rectangle(screen_img, (158, 63), (482, 417), (245, 245, 245), 3)

    art = pad_engine.analyze_passive_artifacts(screen_img, (220, 115, 420, 365))
    assert art["moire_score"] > 0.25
    assert art["bezel_score"] >= 0.5

    pad_res = pad_engine.predict(screen_img, (220, 115, 420, 365))
    assert pad_res["model_available"] is True
    assert pad_res["verdict"] in ("POSSIBLE_PRESENTATION_ATTACK", "UNCERTAIN")


def test_single_frame_rejected_and_static_photo_and_replay_blocked(pad_env):
    tok_a = _company_login(pad_env["adm_a_email"], pad_env["pw"], pad_env["comp_a_id"])
    headers = {"Authorization": f"Bearer {tok_a}"}

    # 1. Single frame submission must be rejected (never accept single frame as proof of liveness)
    f0 = _encode_bgr_b64(_make_textured_face_frame(seed=11))
    r_single = client.post("/scanner/analyze", headers=headers, json={"image_base64": f0})
    assert r_single.status_code == 400
    assert r_single.json()["decision"] == "LIVENESS_FAILED"

    # 2. Initialize randomized liveness challenge & test identical static-frame attack
    ch = client.post("/scanner/liveness/init", headers=headers).json()
    assert ch["challenge_id"]
    assert ch["required_frames"] >= 3

    static_img = _make_textured_face_frame(seed=22)
    frames_static = [_encode_bgr_b64(static_img.copy()) for _ in range(4)]
    r_rep = client.post("/scanner/analyze", headers=headers, json={"challenge_id": ch["challenge_id"], "frames": frames_static})
    assert r_rep.status_code == 400

    # Mock extract_embedding returning identical static images (simulates holding still printed photo with slight noise)
    ch2 = client.post("/scanner/liveness/init", headers=headers).json()
    noisy_frames = []
    for k in range(4):
        im = static_img.copy()
        im[0, k, 0] = (int(im[0, k, 0]) + 1) % 255
        noisy_frames.append(_encode_bgr_b64(im))

    def _fake_extract_static(b64, require_liveness=False, expected_pose=None, return_image=False):
        return {
            "embedding": pad_env["emp_vec"],
            "dim": 512,
            "bbox_xyxy": (220, 115, 420, 365),
            "face_box": [0.34, 0.24, 0.65, 0.76],
            "blur_score": 140.0,
            "brightness": 132.0,
            "liveness_score": 0.85,
            "pad": {"model_version": pad_engine.MODEL_VERSION, "print_prob": 0.05, "live_prob": 0.90, "replay_prob": 0.05, "adjusted_live_prob": 0.90, "verdict": "LIVE", "attack_category": None},
            "head_pose": {"yaw": 0.5, "pitch": 0.2, "roll": 0.0, "interocular_px": 70.0, "nose_x_ratio": 0.0, "nose_y_ratio": 0.2},
            "image_bgr": static_img.copy(),
        }

    with patch.object(face_engine, "extract_embedding", side_effect=_fake_extract_static):
        r_static = client.post("/scanner/analyze", headers=headers, json={"challenge_id": ch2["challenge_id"], "frames": noisy_frames})
    assert r_static.status_code == 400
    assert r_static.json()["decision"] == "POSSIBLE_PRESENTATION_ATTACK"
    assert r_static.json()["detection_category"] == "STATIC_PHOTO_ATTACK"


def test_pad_attack_liveness_outcomes_and_live_matched_attendance(pad_env):
    tok_a = _company_login(pad_env["adm_a_email"], pad_env["pw"], pad_env["comp_a_id"])
    tok_b = _company_login(pad_env["adm_b_email"], pad_env["pw"], pad_env["comp_b_id"])
    hdr_a = _dash_headers(tok_a)
    hdr_b = _dash_headers(tok_b)
    face_engine.invalidate_company_cache(pad_env["comp_a_id"])

    # Prepare 4 moving live-like frames
    moving_imgs = [_make_textured_face_frame(seed=100 + i, shift_x=i * 12) for i in range(4)]
    moving_b64 = [_encode_bgr_b64(im) for im in moving_imgs]

    # Case A: PAD detects screen replay / printed attack -> POSSIBLE_PRESENTATION_ATTACK + SecurityEvent + Alert
    ch_pad = client.post("/scanner/liveness/init", headers=hdr_a).json()
    idx_counter = {"i": 0}

    def _fake_extract_spoof(b64, require_liveness=False, expected_pose=None, return_image=False):
        i = idx_counter["i"] % 4
        idx_counter["i"] += 1
        return {
            "embedding": pad_env["emp_vec"],
            "dim": 512,
            "bbox_xyxy": (220, 115, 420, 365),
            "face_box": [0.34, 0.24, 0.65, 0.76],
            "blur_score": 135.0,
            "brightness": 130.0,
            "liveness_score": 0.14,
            "pad": {"model_version": pad_engine.MODEL_VERSION, "print_prob": 0.12, "live_prob": 0.14, "replay_prob": 0.74, "adjusted_live_prob": 0.14, "verdict": "POSSIBLE_PRESENTATION_ATTACK", "attack_category": "SCREEN_REPLAY_ATTACK"},
            "head_pose": {"yaw": float(i * 4), "pitch": 0.0, "roll": 0.0, "interocular_px": 70.0, "nose_x_ratio": float(i * 0.04), "nose_y_ratio": 0.2},
            "image_bgr": moving_imgs[i],
        }

    with patch.object(face_engine, "extract_embedding", side_effect=_fake_extract_spoof):
        r_spoof = client.post("/scanner/analyze", headers=hdr_a, json={"challenge_id": ch_pad["challenge_id"], "frames": moving_b64})
    assert r_spoof.status_code == 400
    assert r_spoof.json()["decision"] == "POSSIBLE_PRESENTATION_ATTACK"
    assert r_spoof.json()["detection_category"] == "SCREEN_REPLAY_ATTACK"
    ev_id = r_spoof.json()["event_id"]

    # Case B: Uncertain PAD -> VERIFICATION_UNCERTAIN (no fraud accusation notification!)
    moving_b64_b = [_encode_bgr_b64(_make_textured_face_frame(seed=200 + i, shift_x=i * 10)) for i in range(4)]
    ch_unc = client.post("/scanner/liveness/init", headers=hdr_a).json()

    def _fake_extract_uncertain(b64, require_liveness=False, expected_pose=None, return_image=False):
        return {
            "embedding": pad_env["emp_vec"],
            "dim": 512,
            "bbox_xyxy": (220, 115, 420, 365),
            "face_box": [0.34, 0.24, 0.65, 0.76],
            "blur_score": 115.0,
            "brightness": 110.0,
            "liveness_score": 0.45,
            "pad": {"model_version": pad_engine.MODEL_VERSION, "print_prob": 0.25, "live_prob": 0.45, "replay_prob": 0.30, "adjusted_live_prob": 0.45, "verdict": "UNCERTAIN", "attack_category": None},
            "head_pose": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0, "interocular_px": 70.0, "nose_x_ratio": 0.0, "nose_y_ratio": 0.2},
            "image_bgr": moving_imgs[0],
        }

    with patch.object(face_engine, "extract_embedding", side_effect=_fake_extract_uncertain):
        r_unc = client.post("/scanner/analyze", headers=hdr_a, json={"challenge_id": ch_unc["challenge_id"], "frames": moving_b64_b})
    assert r_unc.status_code == 400
    assert r_unc.json()["decision"] == "VERIFICATION_UNCERTAIN"

    # Case C: Live PAD + Valid Randomized Active Liveness + Matched Employee -> LIVE_AND_MATCHED -> Check-In!
    moving_imgs_c = [_make_textured_face_frame(seed=300 + i, shift_x=i * 14) for i in range(4)]
    moving_b64_c = [_encode_bgr_b64(im) for im in moving_imgs_c]
    ch_ok = client.post("/scanner/liveness/init", headers=hdr_a).json()
    c_idx = {"i": 0}

    def _fake_extract_live(b64, require_liveness=False, expected_pose=None, return_image=False):
        i = c_idx["i"] % 4
        c_idx["i"] += 1
        # Provide movement on both yaw and pitch with genuine 3D nose-tip parallax
        yaws = [0.0, -10.5, -4.0, 1.0]
        pitches = [0.0, -8.5, -3.0, 0.5]
        return {
            "embedding": pad_env["emp_vec"],
            "dim": 512,
            "bbox_xyxy": (220, 115, 420, 365),
            "face_box": [0.34, 0.24, 0.65, 0.76],
            "blur_score": 160.0 + i,
            "brightness": 135.0,
            "liveness_score": 0.92,
            "pad": {"model_version": pad_engine.MODEL_VERSION, "print_prob": 0.03, "live_prob": 0.92, "replay_prob": 0.05, "adjusted_live_prob": 0.92, "verdict": "LIVE", "attack_category": None},
            "head_pose": {
                "yaw": yaws[i],
                "pitch": pitches[i],
                "roll": 0.5,
                "interocular_px": 72.0,
                "nose_x_ratio": yaws[i] * 0.008,
                "nose_y_ratio": 0.2 + pitches[i] * 0.008,
            },
            "image_bgr": moving_imgs_c[i],
        }

    with patch.object(face_engine, "extract_embedding", side_effect=_fake_extract_live):
        r_ok = client.post("/scanner/analyze", headers=hdr_a, json={"challenge_id": ch_ok["challenge_id"], "frames": moving_b64_c})
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["decision"] == "LIVE_AND_MATCHED"
    assert body["action"] == "CHECK_IN"
    assert body["user_id"] == pad_env["emp_a_id"]

    # Verify Malpractice Security Monitoring API + Company Isolation + No raw images/embeddings stored
    evs_a = client.get("/dashboard/security-events", headers=hdr_a)
    assert evs_a.status_code == 200
    rows_a = evs_a.json()
    assert any(r["event_id"] == ev_id and r["verification_result"] == "POSSIBLE_PRESENTATION_ATTACK" for r in rows_a)
    for row in rows_a:
        meta = row.get("technical_metadata") or ""
        assert "data:image" not in meta
        assert "embedding" not in meta

    # Company B cannot see or review Company A's security events
    evs_b = client.get("/dashboard/security-events", headers=hdr_b).json()
    assert all(r["event_id"] != ev_id for r in evs_b)
    rev_cross = client.put(f"/dashboard/security-events/{ev_id}", headers=hdr_b, json={"review_status": "Dismissed"})
    assert rev_cross.status_code == 404

    # Company A Admin can review event
    rev_ok = client.put(f"/dashboard/security-events/{ev_id}", headers=hdr_a, json={"review_status": "Confirmed_Incident"})
    assert rev_ok.status_code == 200


def test_planar_2d_photo_motion_rejected_by_temporal_liveness():
    ch = challenge_store.create(company_id=1, scanner_user_id=1)
    # Override to deterministic yaw challenge
    ch.axis = "yaw"
    ch.min_span_deg = 6.5

    imgs = [_make_textured_face_frame(seed=400 + i, shift_x=i * 8) for i in range(4)]
    # Yaw changes 10 degrees but nose_x_ratio stays flat (0.002) -> planar 2D spoof!
    frame_results = [
        {"bbox_xyxy": (200, 100, 420, 360), "head_pose": {"yaw": float(i * 3.5), "pitch": 0.0, "roll": 0.0, "interocular_px": 70.0, "nose_x_ratio": 0.001 * i, "nose_y_ratio": 0.2}}
        for i in range(4)
    ]
    res = verify_temporal_liveness(imgs, frame_results, ch)
    assert res["passed"] is False
    assert res["decision"] == "POSSIBLE_PRESENTATION_ATTACK"
    assert res["category"] == "PLANAR_SPOOF_ATTACK"
