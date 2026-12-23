"""
Tests for Windows-safe service startup (WinError 10013 guard, excluded port detection,
duplicate-instance skip), configurable CORS/ports, and refresh-token rotation preserving
active Company_Admin X-Dashboard-Auth via session family_id.
"""
from datetime import datetime
import socket
import secrets
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient
import pytest

from backend.config import Settings
from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRule,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    SecurityEvent,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.scripts import run_services
from backend.security.auth import hash_password
from backend.security.crypto import encrypt_embedding
from backend.services.face_engine import face_engine
from backend.services.pad_engine import pad_engine

client = TestClient(app)


def test_run_services_free_port_and_duplicate_healthy_skip_and_conflict_diagnosis():
    # 1. Bind ephemeral free port cleanly
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    free_port = s.getsockname()[1]
    s.close()

    assert run_services.ensure_port_ready("backend", "127.0.0.1", free_port) == "start"

    # 2. Occupy a local port to simulate another running process (reproduces WinError 10013 / EADDRINUSE)
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]
    try:
        can_bind, err = run_services.probe_socket_bind("127.0.0.1", busy_port)
        assert can_bind is False
        assert err is not None

        # Non-Face-AI process on port raises clear RuntimeError with actionable guidance
        with pytest.raises(RuntimeError) as exc_info:
            run_services.ensure_port_ready("backend", "127.0.0.1", busy_port)
        assert str(busy_port) in str(exc_info.value)

        # Healthy Face AI service on port skips duplicate startup gracefully (exit code 0)
        with patch.object(run_services, "check_existing_service_health", return_value=True):
            assert run_services.ensure_port_ready("backend", "127.0.0.1", busy_port) == "already_running"
            assert run_services.run_backend("127.0.0.1", busy_port) == 0
    finally:
        blocker.close()

    # 3. Excluded Windows port range raises clear guidance
    with patch.object(run_services, "is_port_in_excluded_range", return_value=(50000, 50059)):
        with patch.object(run_services, "probe_socket_bind", return_value=(False, PermissionError(10013, "WinError 10013"))):
            with pytest.raises(RuntimeError) as exc_ex:
                run_services.ensure_port_ready("backend", "127.0.0.1", 50010)
            assert "excluded port range 50000-50059" in str(exc_ex.value)


def test_dynamic_cors_origins_reflect_configured_frontend_port():
    cfg = Settings(FRONTEND_HOST="127.0.0.1", FRONTEND_PORT=8599, BACKEND_PORT=8099)
    origins = cfg.cors_origins_list
    assert "http://localhost:8599" in origins
    assert "http://127.0.0.1:8599" in origins


def test_dashboard_auth_survives_access_token_refresh_rotation():
    tag = secrets.token_hex(4)
    pw = f"RefreshKeep@{tag}1!"
    rng = np.random.default_rng(9911)
    vec = rng.normal(size=512).astype(np.float32)
    vec /= np.linalg.norm(vec)

    cids: list[int] = []
    uids: list[int] = []
    try:
        with session_scope() as db:
            comp = Company(
                company_name=f"RefreshCorp {tag}",
                company_code=f"RC-{tag}",
                contact_person_name="Refresh Owner",
                email=f"rc_{tag}@example.com",
                phone_number="+91 9666666601",
                status="Approved",
                approved_at=datetime.utcnow(),
                scanner_enabled=True,
            )
            db.add(comp)
            db.flush()
            cids.append(comp.id)
            db.add(AttendanceRule(company_id=comp.id, rule_name="RC Rule"))
            db.add(Shift(company_id=comp.id, shift_name="RC Shift", is_default=True))
            admin_u = User(
                employee_code=f"RCA-{tag}",
                full_name="Refresh Admin",
                email=f"rc_{tag}@example.com",
                phone_number="+91 9666666602",
                password_hash=hash_password(pw),
                role="Company_Admin",
                account_type="Company",
                company_id=comp.id,
                approval_status="Approved",
                email_verified=True,
                face_enrolled=True,
                biometric_consent=True,
                is_active=True,
                terms_accepted=True,
            )
            db.add(admin_u)
            db.flush()
            uids.append(admin_u.id)
            db.add(CompanyMembership(user_id=admin_u.id, company_id=comp.id, membership_role="Company_Admin", is_primary=True))
            db.add(FaceEmbedding(
                user_id=admin_u.id,
                company_id=comp.id,
                pose_label="aggregate",
                embedding_encrypted=encrypt_embedding(vec),
                embedding_dim=512,
                model_name="buffalo_sc",
                quality_score=0.95,
                status="Active",
            ))

        cap = client.get("/auth/captcha").json()
        pts = cap["question"].replace("What is ", "").replace("?", "").split()
        ans = str(int(pts[0]) + int(pts[2]) if pts[1] == "+" else int(pts[0]) - int(pts[2]))
        login1 = client.post("/auth/login", json={
            "account_type": "Company",
            "email": f"rc_{tag}@example.com",
            "password": pw,
            "company_id": cids[0],
            "captcha_key": cap["captcha_key"],
            "captcha_answer": ans,
        }).json()

        hdr1 = {"Authorization": f"Bearer {login1['access_token']}"}
        ch = client.post("/dashboard/face-verify/init", headers=hdr1).json()

        import base64
        import cv2
        imgs, b64s = [], []
        for i in range(ch["required_frames"]):
            im = np.random.default_rng(800 + i).integers(50, 210, size=(120, 120, 3), dtype=np.uint8)
            _, buf = cv2.imencode(".jpg", im)
            imgs.append(im)
            b64s.append("data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii"))

        idx = {"i": 0}
        yaws, pitches = [0.0, -10.5, -4.0, 1.0], [0.0, -8.5, -3.0, 0.5]

        def _fake_extract(b64, require_liveness=False, expected_pose=None, return_image=False, **kwargs):
            i = idx["i"] % 4
            idx["i"] += 1
            return {
                "embedding": vec,
                "dim": 512,
                "bbox_xyxy": (20, 15, 100, 105),
                "face_box": [0.16, 0.12, 0.83, 0.88],
                "blur_score": 165.0 + i,
                "brightness": 130.0,
                "liveness_score": 0.93,
                "pad": {"model_version": pad_engine.MODEL_VERSION, "print_prob": 0.03, "live_prob": 0.93, "replay_prob": 0.04, "adjusted_live_prob": 0.93, "verdict": "LIVE", "attack_category": None},
                "head_pose": {"yaw": yaws[i], "pitch": pitches[i], "roll": 0.4, "interocular_px": 50.0, "nose_x_ratio": yaws[i] * 0.008, "nose_y_ratio": 0.2 + pitches[i] * 0.008},
                "image_bgr": imgs[i],
            }

        with patch.object(face_engine, "get_status", return_value={"recognition_ready": True}):
            with patch.object(face_engine, "extract_embedding", side_effect=_fake_extract):
                vr = client.post("/dashboard/face-verify/verify", headers=hdr1, json={"challenge_id": ch["challenge_id"], "frames": b64s})
        assert vr.status_code == 200, vr.text
        dash_tok = vr.json()["dashboard_auth_token"]

        # Rotate access token via /auth/refresh -> same session family_id preserves dashboard_auth_token
        ref = client.post("/auth/refresh", json={"refresh_token": login1["refresh_token"]})
        assert ref.status_code == 200
        tok2 = ref.json()["access_token"]
        assert client.get("/dashboard/overview", headers={"Authorization": f"Bearer {tok2}", "X-Dashboard-Auth": dash_tok}).status_code == 200

        # New independent login (new family_id) still invalidates previous dashboard_auth_token
        cap2 = client.get("/auth/captcha").json()
        pts2 = cap2["question"].replace("What is ", "").replace("?", "").split()
        ans2 = str(int(pts2[0]) + int(pts2[2]) if pts2[1] == "+" else int(pts2[0]) - int(pts2[2]))
        login2 = client.post("/auth/login", json={
            "account_type": "Company",
            "email": f"rc_{tag}@example.com",
            "password": pw,
            "company_id": cids[0],
            "captcha_key": cap2["captcha_key"],
            "captcha_answer": ans2,
        }).json()
        assert client.get("/dashboard/overview", headers={"Authorization": f"Bearer {login2['access_token']}", "X-Dashboard-Auth": dash_tok}).status_code == 403
    finally:
        with session_scope() as db:
            db.query(User).filter(User.id.in_(uids)).update({"shift_id": None}, synchronize_session=False)
            db.query(SecurityEvent).filter(SecurityEvent.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(uids)).delete(synchronize_session=False)
            db.query(UserSession).filter(UserSession.user_id.in_(uids)).delete(synchronize_session=False)
            db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
            db.query(User).filter(User.id.in_(uids)).delete(synchronize_session=False)
            db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)
