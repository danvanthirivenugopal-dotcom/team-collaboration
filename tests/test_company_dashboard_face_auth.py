"""
Face-Verified Company Dashboard Access Control Test Suite (Scenarios 1-12):
1. Correct authenticated Company_Admin face -> GREEN, AUTHORIZED_ADMIN, unlocks /dashboard/*, zero attendance marked
2. Wrong Company_Admin face (second admin in same company) -> RED, 403, no unlock
3. Same-company employee face -> RED, 403, "Access Denied" + employee name message
4. Employee / Admin from another company -> RED, 403, "Access Restricted", zero external PII leaked
5. Unknown face -> RED, 403, "Face Not Recognized"
6. Failed PAD spoof & failed temporal active liveness -> RED, 403, LIVENESS_FAILED
7. Direct /dashboard/* API access & Streamlit URL access without face verification -> blocked / gated
8. Expired dashboard_auth_token -> 403 rejected & UI re-gates
9. Logout & explicit /dashboard/face-verify/revoke invalidate token; Company login redirects to Home scanner
10. Company account switching -> Company A dashboard token rejected on Company B admin session
11. Multiple faces during admin verification -> 400 MULTIPLE_FACES, rejected
12. Simultaneous attendance scanner (/scanner/analyze-multi) works independently alongside admin verification + rate limiting (429)
"""
import base64
from datetime import datetime
import secrets
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    Notification,
    SecurityEvent,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password
from backend.security.crypto import encrypt_embedding
from backend.services.face_engine import FaceQualityError, face_engine
from backend.services.liveness_challenge import challenge_store
from backend.services.pad_engine import pad_engine
from frontend.utils import api_client

client = TestClient(app)
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _login(email: str, password: str, account_type: str = "Company", company_id=None) -> dict:
    ck, ca = _solve_captcha()
    r = client.post(
        "/auth/login",
        json={
            "account_type": account_type,
            "email": email,
            "password": password,
            "company_id": company_id,
            "captcha_key": ck,
            "captcha_answer": ca,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.normal(size=512).astype(np.float32)
    return v / np.linalg.norm(v)


def _make_b64_frames(seed_base: int = 10, n: int = 4) -> tuple[list[str], list[np.ndarray]]:
    imgs: list[np.ndarray] = []
    b64s: list[str] = []
    for i in range(n):
        rng = np.random.default_rng(seed_base + i)
        img = rng.integers(50, 210, size=(120, 120, 3), dtype=np.uint8)
        ok, buf = cv2.imencode(".jpg", img)
        assert ok
        imgs.append(img)
        b64s.append("data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii"))
    return b64s, imgs


def _mock_live_extractor(vec: np.ndarray, imgs: list[np.ndarray], spoof: bool = False, static_pose: bool = False):
    idx = {"i": 0}
    yaws = [0.0, -10.5, -4.0, 1.0]
    pitches = [0.0, -8.5, -3.0, 0.5]

    def _fn(b64, require_liveness=False, expected_pose=None, return_image=False, **kwargs):
        i = idx["i"] % len(imgs)
        idx["i"] += 1
        y = 0.2 if static_pose else yaws[i % 4]
        p = 0.2 if static_pose else pitches[i % 4]
        pad_info = (
            {
                "model_version": pad_engine.MODEL_VERSION,
                "print_prob": 0.15,
                "live_prob": 0.12,
                "replay_prob": 0.73,
                "adjusted_live_prob": 0.12,
                "verdict": "POSSIBLE_PRESENTATION_ATTACK",
                "attack_category": "SCREEN_REPLAY_ATTACK",
            }
            if spoof
            else {
                "model_version": pad_engine.MODEL_VERSION,
                "print_prob": 0.03,
                "live_prob": 0.93,
                "replay_prob": 0.04,
                "adjusted_live_prob": 0.93,
                "verdict": "LIVE",
                "attack_category": None,
            }
        )
        return {
            "embedding": vec,
            "dim": 512,
            "bbox_xyxy": (20, 15, 100, 105),
            "face_box": [0.16, 0.12, 0.83, 0.88],
            "blur_score": 165.0 + i,
            "brightness": 130.0,
            "liveness_score": pad_info["adjusted_live_prob"],
            "pad": pad_info,
            "head_pose": {
                "yaw": y,
                "pitch": p,
                "roll": 0.4,
                "interocular_px": 50.0,
                "nose_x_ratio": y * 0.008,
                "nose_y_ratio": 0.2 + p * 0.008,
            },
            "image_bgr": imgs[i],
        }

    return _fn


@pytest.fixture(scope="module")
def face_auth_env():
    tag = secrets.token_hex(4)
    pw = f"FaceAuthStrong@{tag}1!"
    cids: list[int] = []
    uids: list[int] = []

    vec_admin_a1 = _unit_vec(7101)
    vec_admin_a2 = _unit_vec(7102)
    vec_emp_a = _unit_vec(7103)
    vec_emp_b = _unit_vec(7104)
    vec_admin_b = _unit_vec(7105)
    vec_unknown = _unit_vec(7999)

    with session_scope() as db:
        comp_a = Company(
            company_name=f"VerifyAlpha {tag}",
            company_code=f"VA-{tag}",
            contact_person_name="Alpha Owner One",
            email=f"va_owner1_{tag}@example.com",
            phone_number="+91 9444444401",
            status="Approved",
            approved_at=datetime.utcnow(),
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"VerifyBeta {tag}",
            company_code=f"VB-{tag}",
            contact_person_name="Beta Owner",
            email=f"vb_owner_{tag}@example.com",
            phone_number="+91 9444444402",
            status="Approved",
            approved_at=datetime.utcnow(),
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        cids.extend([comp_a.id, comp_b.id])
        db.add_all([
            AttendanceRule(company_id=comp_a.id, rule_name="Alpha Rule"),
            AttendanceRule(company_id=comp_b.id, rule_name="Beta Rule"),
            Shift(company_id=comp_a.id, shift_name="Alpha Shift", is_default=True),
            Shift(company_id=comp_b.id, shift_name="Beta Shift", is_default=True),
        ])

        admin_a1 = User(
            employee_code=f"VAA1-{tag}",
            full_name="Alpha Admin One",
            email=f"va_admin1_{tag}@example.com",
            phone_number="+91 9444444411",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_a.id,
            approval_status="Approved",
            email_verified=True,
            face_enrolled=True,
            biometric_consent=True,
            is_active=True,
            terms_accepted=True,
        )
        admin_a2 = User(
            employee_code=f"VAA2-{tag}",
            full_name="Alpha Admin Two",
            email=f"va_admin2_{tag}@example.com",
            phone_number="+91 9444444412",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_a.id,
            approval_status="Approved",
            email_verified=True,
            face_enrolled=True,
            biometric_consent=True,
            is_active=True,
            terms_accepted=True,
        )
        emp_a = User(
            employee_code=f"VAE-{tag}",
            full_name=f"Priya Employee {tag}",
            email=f"va_emp_{tag}@example.com",
            phone_number="+91 9444444413",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            approval_status="Approved",
            email_verified=True,
            face_enrolled=True,
            biometric_consent=True,
            is_active=True,
            terms_accepted=True,
        )
        emp_b = User(
            employee_code=f"VBE-{tag}",
            full_name=f"External Secret Employee {tag}",
            email=f"vb_emp_{tag}@example.com",
            phone_number="+91 9444444414",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_b.id,
            approval_status="Approved",
            email_verified=True,
            face_enrolled=True,
            biometric_consent=True,
            is_active=True,
            terms_accepted=True,
        )
        admin_b = User(
            employee_code=f"VBA-{tag}",
            full_name="Beta Admin",
            email=f"vb_admin_{tag}@example.com",
            phone_number="+91 9444444415",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_b.id,
            approval_status="Approved",
            email_verified=True,
            face_enrolled=True,
            biometric_consent=True,
            is_active=True,
            terms_accepted=True,
        )
        db.add_all([admin_a1, admin_a2, emp_a, emp_b, admin_b])
        db.flush()

        for u, vec in (
            (admin_a1, vec_admin_a1),
            (admin_a2, vec_admin_a2),
            (emp_a, vec_emp_a),
            (emp_b, vec_emp_b),
            (admin_b, vec_admin_b),
        ):
            uids.append(u.id)
            db.add(CompanyMembership(user_id=u.id, company_id=u.company_id, membership_role=u.role, is_primary=True))
            db.add(FaceEmbedding(
                user_id=u.id,
                company_id=u.company_id,
                pose_label="aggregate",
                embedding_encrypted=encrypt_embedding(vec),
                embedding_dim=512,
                model_name="buffalo_l/ArcFace",
                quality_score=0.95,
                status="Active",
            ))

    face_engine.invalidate_company_cache(cids[0])
    face_engine.invalidate_company_cache(cids[1])

    yield {
        "tag": tag,
        "pw": pw,
        "comp_a_id": cids[0],
        "comp_b_id": cids[1],
        "admin_a1_id": uids[0],
        "admin_a1_email": f"va_admin1_{tag}@example.com",
        "admin_a2_email": f"va_admin2_{tag}@example.com",
        "emp_a_id": uids[2],
        "emp_a_name": f"Priya Employee {tag}",
        "emp_b_name": f"External Secret Employee {tag}",
        "admin_b_email": f"vb_admin_{tag}@example.com",
        "vecs": {
            "admin_a1": vec_admin_a1,
            "admin_a2": vec_admin_a2,
            "emp_a": vec_emp_a,
            "emp_b": vec_emp_b,
            "unknown": vec_unknown,
        },
    }

    with session_scope() as db:
        db.query(User).filter(User.id.in_(uids)).update({"shift_id": None}, synchronize_session=False)
        db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(SecurityEvent).filter(SecurityEvent.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(uids)).delete(synchronize_session=False)
        db.query(UserSession).filter(UserSession.user_id.in_(uids)).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(User).filter(User.id.in_(uids)).delete(synchronize_session=False)
        db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)


def _run_face_verify_attempt(auth_headers: dict, extract_fn):
    ch_r = client.post("/dashboard/face-verify/init", headers=auth_headers)
    assert ch_r.status_code == 200, ch_r.text
    ch = ch_r.json()
    frames_b64, _ = _make_b64_frames(seed_base=50, n=ch["required_frames"])
    with patch.object(face_engine, "get_status", return_value={"recognition_ready": True}):
        with patch.object(face_engine, "extract_embedding", side_effect=extract_fn):
            return client.post(
                "/dashboard/face-verify/verify",
                headers=auth_headers,
                json={"challenge_id": ch["challenge_id"], "frames": frames_b64},
            )


def test_scenario_7_9_login_redirect_and_unverified_dashboard_blocked(face_auth_env):
    login_data = _login(face_auth_env["admin_a1_email"], face_auth_env["pw"], "Company", face_auth_env["comp_a_id"])
    assert login_data["user"]["role"] == "Company_Admin"
    hdr = {"Authorization": f"Bearer {login_data['access_token']}"}

    # Scanner endpoints remain accessible immediately
    assert client.get("/scanner/status", headers=hdr).status_code == 200

    # Status reports verification required
    st_r = client.get("/dashboard/face-verify/status", headers=hdr)
    assert st_r.status_code == 200
    assert st_r.json()["required"] is True
    assert st_r.json()["verified"] is False

    # Scenario 7: Direct API calls to Company Dashboard routes fail with 403 without X-Dashboard-Auth
    assert client.get("/dashboard/overview", headers=hdr).status_code == 403
    assert client.get("/dashboard/employees", headers=hdr).status_code == 403
    assert client.get("/dashboard/rules", headers=hdr).status_code == 403
    assert client.get("/dashboard/analytics", headers=hdr).status_code == 403

    # Direct UI URL/session navigation to "Dashboard" shows Face Verification Gate instead of Company Dashboard tabs
    def _bridge(method, url, headers=None, params=None, json=None, timeout=15, **kwargs):
        return client.request(method, url.replace(api_client.API_BASE_URL, "", 1), headers=headers, params=params, json=json)

    with patch("frontend.utils.api_client.requests.request", side_effect=_bridge):
        # Verify Company Login via frontend UI using personal email + password routes Company_Admin straight to Dashboard
        at_login = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=20)
        at_login.session_state["page"] = "Login"
        at_login.run()
        at_login.selectbox(key="login_account_type_select").select("Company").run()
        at_login.text_input(key="login_email_Company").input(face_auth_env["admin_a1_email"]).run()
        at_login.text_input(key="login_password_Company").input(face_auth_env["pw"]).run()
        cap_obj = at_login.session_state["login_captcha"]
        q_parts = cap_obj["question"].replace("What is ", "").replace("?", "").split()
        ans = str(int(q_parts[0]) + int(q_parts[2]) if q_parts[1] == "+" else int(q_parts[0]) - int(q_parts[2]))
        at_login.text_input(key="login_cap_ans_Company").input(ans).run()
        at_login.button(key="btn_sign_in_Company").click().run()
        assert not at_login.exception
        assert at_login.session_state["page"] == "Dashboard"
        assert "dashboard_auth_token" not in at_login.session_state

        # Direct UI navigation to "Dashboard" shows Face Verification Gate instead of Company Dashboard tabs
        at = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=20)
        at.session_state["token"] = login_data["access_token"]
        at.session_state["refresh_token"] = login_data["refresh_token"]
        at.session_state["user"] = login_data["user"]
        at.session_state["page"] = "Dashboard"
        at.run()
        assert not at.exception
        markdown_blob = "\n".join(m.value for m in at.markdown)
        assert "Live Administrator Face Verification Scanner" in markdown_blob
        assert "Administrator Verification Rule" in markdown_blob
        assert "Scanner Stopped" in markdown_blob
        assert "BLUE • DETECTING FACE" in markdown_blob
        assert len(at.tabs) == 0

        # Clicking START CAMERA SCANNER toggles active scanner with ORANGE • VERIFYING IDENTITY
        at.button(key="toggle_admin_verify_scanner").click().run()
        assert not at.exception
        markdown_active = "\n".join(m.value for m in at.markdown)
        assert "ORANGE • VERIFYING IDENTITY" in markdown_active
        assert "VERIFYING IDENTITY" in markdown_active

        # Live lightweight detect endpoint returns normalized box & zero attendance records
        def _fake_det(img_bgr, max_faces=4, run_insight=False):
            return ([(20, 15, 100, 105)], [], "yolov8_face")

        with patch.object(face_engine, "detect_multi_face_boxes", side_effect=_fake_det):
            det_r = client.post(
                "/dashboard/face-verify/detect",
                headers=hdr,
                json={"image_base64": _make_b64_frames(40, 1)[0][0]},
            )
        assert det_r.status_code == 200
        assert det_r.json()["faces_detected"] == 1
        assert len(det_r.json()["face_box"]) == 4

        # Verify shared scanner UI markers exist in index.html for identical visual design
        html_src = (ROOT / "frontend" / "components" / "live_scanner_component" / "index.html").read_text(encoding="utf-8")
        for marker in ("ADMIN VERIFIED", "VERIFYING IDENTITY", "ACCESS DENIED", "DETECTING FACE", "/dashboard/face-verify/detect"):
            assert marker in html_src, f"Missing unified admin_verify marker: {marker}"


def test_scenario_2_3_4_5_6_11_unauthorized_faces_and_spoofing_rejected(face_auth_env):
    login_data = _login(face_auth_env["admin_a1_email"], face_auth_env["pw"], "Company", face_auth_env["comp_a_id"])
    hdr = {"Authorization": f"Bearer {login_data['access_token']}"}
    _, imgs = _make_b64_frames(seed_base=100, n=4)

    # Scenario 2: Wrong Company_Admin face (Admin #2 in same company) -> 403 RED
    r_wrong = _run_face_verify_attempt(hdr, _mock_live_extractor(face_auth_env["vecs"]["admin_a2"], imgs))
    assert r_wrong.status_code == 403
    b_wrong = r_wrong.json()
    assert b_wrong["visual_status"] == "RED"
    assert b_wrong["outcome"] == "ACCESS_DENIED_SAME_COMPANY"
    assert "not the currently signed-in administrator" in b_wrong["detail"]
    assert "dashboard_auth_token" not in b_wrong

    # Scenario 3: Same-company employee face -> 403 Access Denied + employee name
    r_emp = _run_face_verify_attempt(hdr, _mock_live_extractor(face_auth_env["vecs"]["emp_a"], imgs))
    assert r_emp.status_code == 403
    b_emp = r_emp.json()
    assert b_emp["visual_status"] == "RED"
    assert b_emp["status_label"] == "ACCESS DENIED"
    assert b_emp["recognized_name"] == face_auth_env["emp_a_name"]
    assert b_emp["outcome"] == "ACCESS_DENIED_SAME_COMPANY"
    assert b_emp["title"] == "Access Denied"
    assert face_auth_env["emp_a_name"] in b_emp["detail"]
    assert "does not have permission to access the Company Administrator Dashboard" in b_emp["detail"]

    # Scenario 4: Employee from Company B -> 403 Access Restricted, NEVER leaks external name or Company B name
    r_other = _run_face_verify_attempt(hdr, _mock_live_extractor(face_auth_env["vecs"]["emp_b"], imgs))
    assert r_other.status_code == 403
    b_other = r_other.json()
    assert b_other["visual_status"] == "RED"
    assert b_other["status_label"] == "ACCESS DENIED"
    assert b_other["recognized_name"] is None
    assert b_other["outcome"] == "ACCESS_RESTRICTED_OTHER_COMPANY"
    assert b_other["title"] == "Access Restricted"
    assert "not registered in this company" in b_other["detail"]
    assert face_auth_env["emp_b_name"] not in r_other.text
    assert "VerifyBeta" not in r_other.text

    # Scenario 5: Unknown face -> 403 Face Not Recognized
    r_unk = _run_face_verify_attempt(hdr, _mock_live_extractor(face_auth_env["vecs"]["unknown"], imgs))
    assert r_unk.status_code == 403
    b_unk = r_unk.json()
    assert b_unk["visual_status"] == "RED"
    assert b_unk["outcome"] == "FACE_NOT_RECOGNIZED"
    assert b_unk["title"] == "Face Not Recognized"

    # Scenario 6a: Presentation Attack Detection (screen/photo spoof) -> 403 LIVENESS_FAILED
    r_pad = _run_face_verify_attempt(hdr, _mock_live_extractor(face_auth_env["vecs"]["admin_a1"], imgs, spoof=True))
    assert r_pad.status_code == 403
    assert r_pad.json()["outcome"] == "LIVENESS_FAILED"
    assert r_pad.json()["visual_status"] == "RED"

    # Scenario 6b: Temporal Active Liveness failed (static image / no head motion) -> 403 LIVENESS_FAILED
    r_static = _run_face_verify_attempt(hdr, _mock_live_extractor(face_auth_env["vecs"]["admin_a1"], imgs, static_pose=True))
    assert r_static.status_code == 403
    assert r_static.json()["outcome"] == "LIVENESS_FAILED"

    # Scenario 11: Multiple faces in camera frame -> 400 MULTIPLE_FACES
    def _multi_face_err(*args, **kwargs):
        raise FaceQualityError("Multiple faces detected during administrator verification.", decision="MULTIPLE_FACES")

    r_mf = _run_face_verify_attempt(hdr, _multi_face_err)
    assert r_mf.status_code == 400
    assert r_mf.json()["outcome"] == "MULTIPLE_FACES"
    assert r_mf.json()["title"] == "Multiple Faces Detected"

    # Confirm zero attendance records were created during any verification checks
    with session_scope() as db:
        cnt = db.query(AttendanceRecord).filter(AttendanceRecord.company_id == face_auth_env["comp_a_id"]).count()
        assert cnt == 0


def test_scenario_1_8_9_10_verified_unlock_expiry_logout_and_company_switch(face_auth_env):
    login_a = _login(face_auth_env["admin_a1_email"], face_auth_env["pw"], "Company", face_auth_env["comp_a_id"])
    tok_a = login_a["access_token"]
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    _, imgs = _make_b64_frames(seed_base=200, n=4)

    # Scenario 1: Correct authenticated Company_Admin face -> GREEN AUTHORIZED_ADMIN
    r_ok = _run_face_verify_attempt(hdr_a, _mock_live_extractor(face_auth_env["vecs"]["admin_a1"], imgs))
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["ok"] is True
    assert body["outcome"] == "AUTHORIZED_ADMIN"
    assert body["visual_status"] == "GREEN"
    assert body["status_label"] == "ADMIN VERIFIED"
    assert body["recognized_name"] == "Alpha Admin One"
    dash_tok = body["dashboard_auth_token"]
    assert dash_tok
    assert "embedding" not in r_ok.text.lower()

    # Admin verification must NOT mark employee/admin attendance!
    with session_scope() as db:
        cnt = db.query(AttendanceRecord).filter(AttendanceRecord.company_id == face_auth_env["comp_a_id"]).count()
        assert cnt == 0

    hdr_dash = {"Authorization": f"Bearer {tok_a}", "X-Dashboard-Auth": dash_tok}
    assert client.get("/dashboard/face-verify/status", headers=hdr_dash).json()["verified"] is True
    ov = client.get("/dashboard/overview", headers=hdr_dash)
    assert ov.status_code == 200
    assert ov.json()["company"]["id"] == face_auth_env["comp_a_id"]

    # Cross-purpose protection: attendance scanner /scanner/analyze rejects dashboard_face_verify challenges
    ch_admin = client.post("/dashboard/face-verify/init", headers=hdr_a).json()
    r_cross_purpose = client.post(
        "/scanner/analyze",
        headers=hdr_a,
        json={"challenge_id": ch_admin["challenge_id"], "frames": _make_b64_frames(210, 4)[0]},
    )
    assert r_cross_purpose.status_code == 400

    # Scenario 10: Company account switching (Company B admin cannot reuse Company A's dashboard_auth_token)
    login_b = _login(face_auth_env["admin_b_email"], face_auth_env["pw"], "Company", face_auth_env["comp_b_id"])
    hdr_b_stolen = {"Authorization": f"Bearer {login_b['access_token']}", "X-Dashboard-Auth": dash_tok}
    assert client.get("/dashboard/overview", headers=hdr_b_stolen).status_code == 403

    # Scenario 8: Expired dashboard_auth_token -> 403
    payload_a = decode_access_token(tok_a)
    expired_dash_tok = create_dashboard_auth_token(
        user_id=int(payload_a["sub"]),
        company_id=int(payload_a["company_id"]),
        jti=payload_a.get("jti"),
        expires_minutes=-1,
    )
    assert client.get(
        "/dashboard/overview",
        headers={"Authorization": f"Bearer {tok_a}", "X-Dashboard-Auth": expired_dash_tok},
    ).status_code == 403

    # Scenario 9: Logout revokes session & dashboard_auth_token; fresh login requires re-verification
    lo = client.post("/auth/logout", headers=hdr_dash)
    assert lo.status_code == 200
    assert client.get("/dashboard/overview", headers=hdr_dash).status_code == 401

    login_a2 = _login(face_auth_env["admin_a1_email"], face_auth_env["pw"], "Company", face_auth_env["comp_a_id"])
    # Old dashboard_auth_token bound to previous session jti rejected on new login session!
    assert client.get(
        "/dashboard/overview",
        headers={"Authorization": f"Bearer {login_a2['access_token']}", "X-Dashboard-Auth": dash_tok},
    ).status_code == 403


def test_scenario_12_simultaneous_attendance_independent_and_rate_limit(face_auth_env):
    login_a = _login(face_auth_env["admin_a1_email"], face_auth_env["pw"], "Company", face_auth_env["comp_a_id"])
    hdr_a = {"Authorization": f"Bearer {login_a['access_token']}"}
    _, imgs = _make_b64_frames(seed_base=300, n=4)

    # Start an admin verification challenge (pending, incomplete)
    ch_r = client.post("/dashboard/face-verify/init", headers=hdr_a)
    assert ch_r.status_code == 200

    # Simultaneously, multi-face attendance scanner marks Company A employee attendance cleanly!
    def _fake_detect(img_bgr, max_faces=12, run_insight=True):
        return ([(20, 15, 100, 105)], [], "yolov8_face")

    rng_thumb = np.random.default_rng(311)
    gray_48 = rng_thumb.integers(40, 210, size=(48, 48), dtype=np.uint8)

    def _fake_extract_box(img_bgr, bbox, insight_faces=None, compute_embedding=True):
        return {
            "bbox_xyxy": bbox,
            "face_box": [0.15, 0.15, 0.65, 0.80],
            "blur_score": 160.0,
            "brightness": 130.0,
            "quality_ok": True,
            "pad": {
                "model_version": pad_engine.MODEL_VERSION,
                "adjusted_live_prob": 0.92,
                "print_prob": 0.04,
                "replay_prob": 0.04,
                "verdict": "LIVE",
                "attack_category": None,
            },
            "liveness_score": 0.92,
            "head_pose": {"yaw": 1.0, "pitch": 0.5, "roll": 0.0},
            "gray_48": gray_48,
            "embedding": face_auth_env["vecs"]["emp_a"] if compute_embedding else None,
        }

    with patch.object(face_engine, "get_status", return_value={"recognition_ready": True}):
        with patch.object(face_engine, "detect_multi_face_boxes", side_effect=_fake_detect):
            with patch.object(face_engine, "extract_face_features_for_box", side_effect=_fake_extract_box):
                mf_r = client.post(
                    "/scanner/analyze-multi",
                    headers=hdr_a,
                    json={
                        "session_id": f"mf_indep_{face_auth_env['tag']}",
                        "frames": _make_b64_frames(310, 2)[0],
                    },
                )
    assert mf_r.status_code == 200, mf_r.text
    mf = mf_r.json()
    assert mf["summary"]["attendance_marked"] == 1
    assert mf["faces"][0]["employee_name"] == face_auth_env["emp_a_name"]
    assert mf["faces"][0]["visual_status"] == "GREEN"

    # Explicit revoke clears active dashboard auth token
    ok_r = _run_face_verify_attempt(hdr_a, _mock_live_extractor(face_auth_env["vecs"]["admin_a1"], imgs))
    assert ok_r.status_code == 200
    d_tok = ok_r.json()["dashboard_auth_token"]
    rev_r = client.post(
        "/dashboard/face-verify/revoke",
        headers={"Authorization": f"Bearer {login_a['access_token']}", "X-Dashboard-Auth": d_tok},
    )
    assert rev_r.status_code == 200
    assert client.get(
        "/dashboard/overview",
        headers={"Authorization": f"Bearer {login_a['access_token']}", "X-Dashboard-Auth": d_tok},
    ).status_code == 403

    # Repeated verification attempts hit backend rate limiter (429)
    login_a2_rate = _login(face_auth_env["admin_a2_email"], face_auth_env["pw"], "Company", face_auth_env["comp_a_id"])
    hdr_a2 = {"Authorization": f"Bearer {login_a2_rate['access_token']}"}
    got_429 = False
    for _ in range(15):
        r_lim = _run_face_verify_attempt(hdr_a2, _mock_live_extractor(face_auth_env["vecs"]["unknown"], imgs))
        if r_lim.status_code == 429:
            got_429 = True
            break
    assert got_429, "Expected rate limiter (429 Too Many Requests) on repeated failed face verification attempts"
