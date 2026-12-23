"""
Comprehensive Face-Verified Password Recovery Test Suite (All 15 Scenarios):
1. Correct registered email
2. Invalid email format
3. Unknown email (anti-enumeration)
4. Correct employee face
5. Different employee face
6. Printed photograph attack
7. Mobile-screen photograph attack
8. Failed liveness verification
9. Camera permission denied / alternative recovery path
10. New password mismatch
11. Weak & commonly compromised password rejection
12. Expired recovery token
13. Reusing a recovery token (replay)
14. Successful password reset (Argon2id, no auto-login)
15. Existing session & refresh token revocation
"""
import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
import secrets
from unittest.mock import patch
import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend.database.db import session_scope
from backend.database.models import (
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    Notification,
    PasswordResetToken,
    SecurityEvent,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import hash_password, verify_password
from backend.security.crypto import encrypt_embedding
from backend.services.face_engine import face_engine
from backend.services.pad_engine import pad_engine
from backend.services.recovery_service import create_recovery_jwt, recovery_store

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


def _make_moving_frames(seed_base: int = 10) -> tuple[list[np.ndarray], list[str]]:
    imgs = []
    for i in range(4):
        rng = np.random.default_rng(seed_base + i)
        im = rng.integers(80, 175, size=(480, 640, 3), dtype=np.uint8)
        cx = 320 + i * 12
        cv2.ellipse(im, (cx, 240), (92, 120), 0, 0, 360, (145, 168, 210), -1)
        imgs.append(im)
    return imgs, [_encode_bgr_b64(im) for im in imgs]


@pytest.fixture(scope="module")
def rec_env():
    tag = secrets.token_hex(4)
    pw = f"RecOrig@{tag}99!"
    rng = np.random.default_rng(909)
    vec_a = rng.normal(size=(512,)).astype(np.float32)
    vec_a /= np.linalg.norm(vec_a)
    vec_b = rng.normal(size=(512,)).astype(np.float32)
    vec_b /= np.linalg.norm(vec_b)

    with session_scope() as db:
        comp = Company(
            company_name=f"RecCorp {tag}", company_code=f"RC-{tag}", contact_person_name="Rec Admin",
            email=f"recadm_{tag}@example.com", phone_number="+91 9111111111", status="Approved",
        )
        db.add(comp)
        db.flush()

        user_a = User(
            employee_code=f"RA-{tag}", full_name="Alice Recovery", email=f"reca_{tag}@example.com",
            phone_number="+91 9222222222", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp.id, approval_status="Approved",
            email_verified=True, is_active=True, terms_accepted=True,
            biometric_consent=True, face_enrolled=True,
        )
        user_b = User(
            employee_code=f"RB-{tag}", full_name="Bob Other", email=f"recb_{tag}@example.com",
            phone_number="+91 9333333333", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp.id, approval_status="Approved",
            email_verified=True, is_active=True, terms_accepted=True,
            biometric_consent=True, face_enrolled=True,
        )
        db.add_all([user_a, user_b])
        db.flush()

        db.add_all([
            CompanyMembership(user_id=user_a.id, company_id=comp.id, membership_role="User", is_primary=True),
            CompanyMembership(user_id=user_b.id, company_id=comp.id, membership_role="User", is_primary=True),
            FaceEmbedding(
                user_id=user_a.id, company_id=comp.id, pose_label="aggregate",
                embedding_dim=512, embedding_encrypted=encrypt_embedding(vec_a), model_name="insightface_buffalo_sc",
            ),
            FaceEmbedding(
                user_id=user_b.id, company_id=comp.id, pose_label="aggregate",
                embedding_dim=512, embedding_encrypted=encrypt_embedding(vec_b), model_name="insightface_buffalo_sc",
            ),
        ])

        env = {
            "tag": tag,
            "pw": pw,
            "comp_id": comp.id,
            "user_a_id": user_a.id,
            "user_a_email": user_a.email,
            "user_b_id": user_b.id,
            "vec_a": vec_a,
            "vec_b": vec_b,
        }

    yield env

    with session_scope() as db:
        db.query(SecurityEvent).filter(SecurityEvent.company_id == env["comp_id"]).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.company_id == env["comp_id"]).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.company_id == env["comp_id"]).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id == env["comp_id"]).delete(synchronize_session=False)
        for uid in (env["user_a_id"], env["user_b_id"]):
            db.query(PasswordResetToken).filter(PasswordResetToken.user_id == uid).delete(synchronize_session=False)
            db.query(FaceEmbedding).filter(FaceEmbedding.user_id == uid).delete(synchronize_session=False)
            db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.actor_user_id == uid).delete(synchronize_session=False)
            db.query(User).filter(User.id == uid).delete(synchronize_session=False)
        db.query(Company).filter(Company.id == env["comp_id"]).delete(synchronize_session=False)


def _mock_live_extractor(vec: np.ndarray, imgs: list[np.ndarray], pad_verdict: str = "LIVE", attack_cat=None, live_prob: float = 0.92, yaw_seq=None):
    idx = {"i": 0}
    yaws = yaw_seq if yaw_seq is not None else [0.0, -10.5, -4.0, 0.5]
    pitches = [0.0, -8.5, -3.0, 0.5]

    def _fn(b64, require_liveness=False, expected_pose=None, return_image=False):
        i = idx["i"] % 4
        idx["i"] += 1
        return {
            "embedding": vec,
            "dim": 512,
            "bbox_xyxy": (220, 115, 420, 365),
            "face_box": [0.34, 0.24, 0.65, 0.76],
            "blur_score": 150.0,
            "brightness": 130.0,
            "liveness_score": live_prob,
            "pad": {
                "model_version": pad_engine.MODEL_VERSION,
                "print_prob": 0.78 if attack_cat == "PRINT_ATTACK" else 0.04,
                "live_prob": live_prob,
                "replay_prob": 0.78 if attack_cat == "SCREEN_REPLAY_ATTACK" else 0.04,
                "adjusted_live_prob": live_prob,
                "verdict": pad_verdict,
                "attack_category": attack_cat,
            },
            "head_pose": {
                "yaw": yaws[i],
                "pitch": pitches[i],
                "roll": 0.2,
                "interocular_px": 72.0,
                "nose_x_ratio": yaws[i] * 0.008,
                "nose_y_ratio": 0.2 + pitches[i] * 0.008,
            },
            "image_bgr": imgs[i],
        }

    return _fn


def test_1_2_3_email_validation_and_anti_enumeration(rec_env):
    # 2. Invalid email format -> 422
    r_inv = client.post("/auth/recovery/init", json={"email": "not-an-email"})
    assert r_inv.status_code == 422

    # 1. Correct registered email
    r_ok = client.post("/auth/recovery/init", json={"email": rec_env["user_a_email"]})
    assert r_ok.status_code == 200
    d_ok = r_ok.json()
    assert d_ok["recovery_session_id"]
    assert d_ok["challenge_id"]
    assert "user_id" not in d_ok and "company_id" not in d_ok

    # 3. Unknown email -> identical non-enumerating 200 response shape & message!
    r_unk = client.post("/auth/recovery/init", json={"email": f"nobody_{rec_env['tag']}@example.com"})
    assert r_unk.status_code == 200
    d_unk = r_unk.json()
    assert set(d_ok.keys()) == set(d_unk.keys())
    assert d_ok["message"] == d_unk["message"]

    # Unknown email cannot pass Step 2 even with a valid live face
    imgs, frames = _make_moving_frames(20)
    with patch.object(face_engine, "extract_embedding", side_effect=_mock_live_extractor(rec_env["vec_a"], imgs)):
        v_unk = client.post("/auth/recovery/verify-face", json={
            "recovery_session_id": d_unk["recovery_session_id"],
            "challenge_id": d_unk["challenge_id"],
            "frames": frames,
        })
    assert v_unk.status_code == 400
    assert "recovery_token" not in v_unk.json()


def test_5_6_7_8_face_mismatch_spoofs_and_failed_liveness(rec_env):
    imgs, frames = _make_moving_frames(40)

    def _init():
        return client.post("/auth/recovery/init", json={"email": rec_env["user_a_email"]}).json()

    # 5. Different employee face -> rejected
    s5 = _init()
    with patch.object(face_engine, "extract_embedding", side_effect=_mock_live_extractor(rec_env["vec_b"], imgs)):
        r5 = client.post("/auth/recovery/verify-face", json={
            "recovery_session_id": s5["recovery_session_id"], "challenge_id": s5["challenge_id"], "frames": frames,
        })
    assert r5.status_code == 400
    assert r5.json()["decision"] == "UNKNOWN_FACE"

    # 6. Printed photograph attack -> POSSIBLE_PRESENTATION_ATTACK
    s6 = _init()
    with patch.object(face_engine, "extract_embedding", side_effect=_mock_live_extractor(rec_env["vec_a"], imgs, pad_verdict="POSSIBLE_PRESENTATION_ATTACK", attack_cat="PRINT_ATTACK", live_prob=0.12)):
        r6 = client.post("/auth/recovery/verify-face", json={
            "recovery_session_id": s6["recovery_session_id"], "challenge_id": s6["challenge_id"], "frames": frames,
        })
    assert r6.status_code == 400
    assert r6.json()["decision"] == "POSSIBLE_PRESENTATION_ATTACK"
    assert r6.json()["detection_category"] == "PRINT_ATTACK"

    # 7. Mobile-screen photograph attack -> POSSIBLE_PRESENTATION_ATTACK
    s7 = _init()
    with patch.object(face_engine, "extract_embedding", side_effect=_mock_live_extractor(rec_env["vec_a"], imgs, pad_verdict="POSSIBLE_PRESENTATION_ATTACK", attack_cat="SCREEN_REPLAY_ATTACK", live_prob=0.15)):
        r7 = client.post("/auth/recovery/verify-face", json={
            "recovery_session_id": s7["recovery_session_id"], "challenge_id": s7["challenge_id"], "frames": frames,
        })
    assert r7.status_code == 400
    assert r7.json()["decision"] == "POSSIBLE_PRESENTATION_ATTACK"
    assert r7.json()["detection_category"] == "SCREEN_REPLAY_ATTACK"

    # 8. Failed liveness verification (single frame) & (static / insufficient pose)
    s8 = _init()
    r8_single = client.post("/auth/recovery/verify-face", json={
        "recovery_session_id": s8["recovery_session_id"], "challenge_id": s8["challenge_id"], "frames": [frames[0]],
    })
    assert r8_single.status_code == 400
    assert r8_single.json()["decision"] == "LIVENESS_FAILED"

    s8b = _init()
    static_imgs = [imgs[0].copy() for _ in range(4)]
    static_frames = [_encode_bgr_b64(im) for im in static_imgs]
    with patch.object(face_engine, "extract_embedding", side_effect=_mock_live_extractor(rec_env["vec_a"], static_imgs, yaw_seq=[0.0, 0.0, 0.0, 0.0])):
        r8_static = client.post("/auth/recovery/verify-face", json={
            "recovery_session_id": s8b["recovery_session_id"], "challenge_id": s8b["challenge_id"], "frames": static_frames,
        })
    assert r8_static.status_code == 400
    assert r8_static.json()["decision"] in ("POSSIBLE_PRESENTATION_ATTACK", "LIVENESS_FAILED")


def test_4_10_11_12_13_14_15_full_recovery_and_session_revocation(rec_env):
    # Create an active login session BEFORE password recovery (Test 15: must be revoked after reset!)
    ck, ca = _solve_captcha()
    pre_login = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": rec_env["user_a_email"],
        "password": rec_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert pre_login.status_code == 200
    old_access_tok = pre_login.json()["access_token"]
    old_refresh_tok = pre_login.json()["refresh_token"]
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {old_access_tok}"}).status_code == 200

    # Step 1 -> Step 2 (Test 4: Correct employee face verified!)
    s_init = client.post("/auth/recovery/init", json={"email": rec_env["user_a_email"]}).json()
    imgs, frames = _make_moving_frames(80)
    with patch.object(face_engine, "extract_embedding", side_effect=_mock_live_extractor(rec_env["vec_a"], imgs)):
        v_res = client.post("/auth/recovery/verify-face", json={
            "recovery_session_id": s_init["recovery_session_id"],
            "challenge_id": s_init["challenge_id"],
            "frames": frames,
        })
    assert v_res.status_code == 200, v_res.text
    v_body = v_res.json()
    assert v_body["decision"] == "LIVE_AND_MATCHED"
    rec_token = v_body["recovery_token"]

    # 10. New password mismatch -> 400
    r10 = client.post("/auth/recovery/reset-password", json={
        "recovery_session_id": s_init["recovery_session_id"],
        "recovery_token": rec_token,
        "new_password": f"NewStrong@{rec_env['tag']}1!",
        "confirm_password": f"Mismatch@{rec_env['tag']}2!",
    })
    assert r10.status_code == 400

    # 11. Weak & commonly compromised passwords -> 400 or 422
    for bad_pw in ("short1!", "Password@123", "Welcome1!", f"AliceRec@{rec_env['tag']}1!"):
        r11 = client.post("/auth/recovery/reset-password", json={
            "recovery_session_id": s_init["recovery_session_id"],
            "recovery_token": rec_token,
            "new_password": bad_pw,
            "confirm_password": bad_pw,
        })
        assert r11.status_code in (400, 422)

    # 12. Expired recovery token -> 400
    exp_tok, _ = create_recovery_jwt(rec_env["user_a_id"], s_init["recovery_session_id"], ttl_seconds=-10)
    r12 = client.post("/auth/recovery/reset-password", json={
        "recovery_session_id": s_init["recovery_session_id"],
        "recovery_token": exp_tok,
        "new_password": f"BrandNew@{rec_env['tag']}88!",
        "confirm_password": f"BrandNew@{rec_env['tag']}88!",
    })
    assert r12.status_code == 400

    # 14. Successful password reset (Argon2id, exact message, NO auto-login tokens returned)
    new_pw = f"BrandNew@{rec_env['tag']}88!"
    r14 = client.post("/auth/recovery/reset-password", json={
        "recovery_session_id": s_init["recovery_session_id"],
        "recovery_token": rec_token,
        "new_password": new_pw,
        "confirm_password": new_pw,
    })
    assert r14.status_code == 200, r14.text
    r14_body = r14.json()
    assert r14_body["message"] == "Your password has been reset successfully."
    assert "access_token" not in r14_body and "refresh_token" not in r14_body

    # Verify Argon2id hash stored & plaintext never stored
    with session_scope() as db:
        ua = db.query(User).filter(User.id == rec_env["user_a_id"]).first()
        assert ua.password_hash.startswith("$argon2id$")
        assert verify_password(new_pw, ua.password_hash)

    # 13. Reusing the same recovery token -> 400 (token replay blocked)
    r13 = client.post("/auth/recovery/reset-password", json={
        "recovery_session_id": s_init["recovery_session_id"],
        "recovery_token": rec_token,
        "new_password": f"Another@{rec_env['tag']}77!",
        "confirm_password": f"Another@{rec_env['tag']}77!",
    })
    assert r13.status_code == 400

    # 15. Pre-reset access & refresh sessions must be revoked
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {old_access_tok}"}).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": old_refresh_tok}).status_code == 401

    # Old password fails, new password succeeds on Login
    ck2, ca2 = _solve_captcha()
    r_old_pw = client.post("/auth/login", json={
        "account_type": "Individual", "email": rec_env["user_a_email"], "password": rec_env["pw"],
        "captcha_key": ck2, "captcha_answer": ca2,
    })
    assert r_old_pw.status_code == 401

    ck3, ca3 = _solve_captcha()
    r_new_pw = client.post("/auth/login", json={
        "account_type": "Individual", "email": rec_env["user_a_email"], "password": new_pw,
        "captcha_key": ck3, "captcha_answer": ca3,
    })
    assert r_new_pw.status_code == 200


def test_9_camera_permission_error_and_alternative_recovery_and_ui(rec_env):
    # Verify browser component handles camera permission denial & recovery mode cleanly
    html_src = Path("frontend/components/live_scanner_component/index.html").read_text(encoding="utf-8")
    assert "NotAllowedError" in html_src
    assert 'mode === "recovery"' in html_src
    assert "/auth/recovery/verify-face" in html_src

    # Verify alternative recovery endpoint works without weakening verification or leaking email existence
    r_assist = client.post("/auth/recovery/request-assist", json={
        "email": rec_env["user_a_email"],
        "reason": "Camera unavailable",
    })
    assert r_assist.status_code == 200
    assert "administrator-assisted recovery" in r_assist.json()["message"].lower()

    # Verify Streamlit 3-step Forgot Password UI renders cleanly without MFA field
    app_path = Path(__file__).resolve().parent.parent / "frontend" / "app.py"
    at = AppTest.from_file(str(app_path), default_timeout=15)
    at.run()
    at.session_state["page"] = "Login"
    at.run()
    at.button(key="forgot_btn_none").click().run()
    assert not at.exception
    assert at.session_state["rec_step"] == 1
    assert any(ti.label == "Registered Email Address" for ti in at.text_input)
    assert any(btn.label == "Continue" for btn in at.button)

    # Render Step 3 UI directly with verified session state check (Ensure Show passwords + Create New Password + Reset Password)
    at.session_state["rec_step"] = 3
    at.run()
    assert not at.exception
    assert any(cb.label == "Show passwords" for cb in at.checkbox)
    assert any(ti.label == "New Password" for ti in at.text_input)
    assert any(ti.label == "Confirm New Password" for ti in at.text_input)
    assert any(btn.label == "Reset Password" for btn in at.button)
