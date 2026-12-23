"""
End-to-end API, RBAC, isolation, attendance state-machine, and security tests.
Runs against the configured MySQL database (sbsteqgf_faceai) and cleans up ALL test records afterwards.
"""
from datetime import date, time
import secrets
import pyotp
import pytest
from fastapi.testclient import TestClient

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    AuditLog,
    CaptchaVerification,
    Company,
    CompanyMembership,
    FeedbackComment,
    LeaveRequest,
    Notification,
    SecurityEvent,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, generate_mfa_secret, hash_password


def _dash_headers(access_token: str) -> dict[str, str]:
    p = decode_access_token(access_token)
    d_tok = create_dashboard_auth_token(int(p["sub"]), int(p["company_id"]), p.get("jti"))
    return {"Authorization": f"Bearer {access_token}", "X-Dashboard-Auth": d_tok}
from backend.security.crypto import decrypt_embedding, encrypt_embedding, encrypt_secret
from backend.services.attendance_service import (
    apply_leave_or_stay_decision,
    process_recognized_scan,
)
import numpy as np

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    q = data["question"]  # "What is A + B?" or "What is A - B?"
    parts = q.replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    ans = str(a + b) if op == "+" else str(a - b)
    return data["captcha_key"], ans


@pytest.fixture(scope="module")
def seeded_env():
    tag = secrets.token_hex(4)
    pw = f"Test@{tag}9!"
    ids = {"companies": [], "users": [], "comments": []}

    with session_scope() as db:
        comp_a = Company(
            company_name=f"TestCorp A {tag}",
            company_code=f"TCA-{tag}",
            contact_person_name="Owner A",
            email=f"ownera_{tag}@example.com",
            phone_number="+91 9000000001",
            status="Approved",
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"TestCorp B {tag}",
            company_code=f"TCB-{tag}",
            contact_person_name="Owner B",
            email=f"ownerb_{tag}@example.com",
            phone_number="+91 9000000002",
            status="Approved",
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        ids["companies"] = [comp_a.id, comp_b.id]

        db.add_all([
            AttendanceRule(company_id=comp_a.id, rule_name="Rule A", shift_start_time=time(9, 0), shift_end_time=time(18, 0), grace_period_minutes=15, leave_credit_points=1.5),
            AttendanceRule(company_id=comp_b.id, rule_name="Rule B", shift_start_time=time(10, 0), shift_end_time=time(19, 0), grace_period_minutes=10, leave_credit_points=1.0),
        ])

        owner_a = User(
            employee_code=f"OA-{tag}", full_name="Owner A", email=f"ownera_{tag}@example.com",
            phone_number="+91 9000000001", password_hash=hash_password(pw), role="Company_Admin",
            account_type="Company", company_id=comp_a.id, approval_status="Approved", is_active=True, terms_accepted=True,
        )
        owner_b = User(
            employee_code=f"OB-{tag}", full_name="Owner B", email=f"ownerb_{tag}@example.com",
            phone_number="+91 9000000002", password_hash=hash_password(pw), role="Company_Admin",
            account_type="Company", company_id=comp_b.id, approval_status="Approved", is_active=True, terms_accepted=True,
        )
        emp_a = User(
            employee_code=f"EA-{tag}", full_name="Employee A", email=f"empa_{tag}@example.com",
            phone_number="+91 9000000003", password_hash=hash_password(pw), role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved", is_active=True, terms_accepted=True,
        )
        hr_a = User(
            employee_code=f"HRA-{tag}", full_name="HR Admin A", email=f"hra_{tag}@example.com",
            phone_number="+91 9000000004", password_hash=hash_password(pw), role="Admin",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved", is_active=True, terms_accepted=True,
        )
        dev_a = User(
            employee_code=f"DEVA-{tag}", full_name="Dev A", email=f"deva_{tag}@example.com",
            phone_number="+91 9000000005", password_hash=hash_password(pw), role="Developer",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved", is_active=True, terms_accepted=True,
        )
        db.add_all([owner_a, owner_b, emp_a, hr_a, dev_a])
        db.flush()
        ids["users"] = [owner_a.id, owner_b.id, emp_a.id, hr_a.id, dev_a.id]

        db.add_all([
            CompanyMembership(user_id=owner_a.id, company_id=comp_a.id, membership_role="Company_Admin", is_primary=True),
            CompanyMembership(user_id=owner_b.id, company_id=comp_b.id, membership_role="Company_Admin", is_primary=True),
        ])

        env = {
            "tag": tag,
            "pw": pw,
            "comp_a_id": comp_a.id,
            "comp_b_id": comp_b.id,
            "owner_a_email": owner_a.email,
            "owner_b_email": owner_b.email,
            "emp_a_id": emp_a.id,
            "emp_a_email": emp_a.email,
            "hr_a_email": hr_a.email,
            "dev_a_email": dev_a.email,
        }

    yield env

    # Cleanup all test rows cleanly
    with session_scope() as db:
        for cid in ids["companies"]:
            db.query(SecurityEvent).filter(SecurityEvent.company_id == cid).delete(synchronize_session=False)
            db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == cid).delete(synchronize_session=False)
            db.query(AttendanceRecord).filter(AttendanceRecord.company_id == cid).delete(synchronize_session=False)
            db.query(LeaveRequest).filter(LeaveRequest.company_id == cid).delete(synchronize_session=False)
            db.query(Notification).filter(Notification.company_id == cid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.company_id == cid).delete(synchronize_session=False)
            db.query(CompanyMembership).filter(CompanyMembership.company_id == cid).delete(synchronize_session=False)
            db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).delete(synchronize_session=False)
            db.query(Shift).filter(Shift.company_id == cid).delete(synchronize_session=False)
        for uid in ids["users"]:
            db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.actor_user_id == uid).delete(synchronize_session=False)
            db.query(User).filter(User.id == uid).delete(synchronize_session=False)
        for cid in ids["companies"]:
            db.query(Company).filter(Company.id == cid).delete(synchronize_session=False)
        db.query(FeedbackComment).filter(FeedbackComment.author_name.like(f"%{tag}%")).delete(synchronize_session=False)


def _login(email: str, password: str, account_type: str = "Individual", company_id=None, mfa_code=None) -> dict:
    ck, ca = _solve_captcha()
    r = client.post("/auth/login", json={
        "account_type": account_type,
        "email": email,
        "password": password,
        "company_id": company_id,
        "captcha_key": ck,
        "captcha_answer": ca,
        "mfa_code": mfa_code,
    })
    assert r.status_code == 200, r.text
    return r.json()


def test_public_health_and_stats():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["database"] == "connected"

    s = client.get("/public/stats")
    assert s.status_code == 200
    assert "total_users" in s.json()
    assert "recognition_performance" in s.json()

    ts = client.get("/public/tech-stack")
    assert ts.status_code == 200
    assert len(ts.json()["items"]) > 5


def test_captcha_replay_and_invalid_login(seeded_env):
    ck, ca = _solve_captcha()
    # First use with wrong password consumes CAPTCHA
    r1 = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": seeded_env["emp_a_email"],
        "password": "WrongPassword1!",
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r1.status_code == 401

    # Replay same CAPTCHA must fail
    r2 = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": seeded_env["emp_a_email"],
        "password": seeded_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r2.status_code == 400


def test_biometric_encryption_roundtrip():
    rng = np.random.default_rng(42)
    vec = rng.normal(size=(512,)).astype(np.float32)
    vec /= np.linalg.norm(vec)
    enc = encrypt_embedding(vec)
    assert enc != vec.tobytes()
    dec = decrypt_embedding(enc, 512)
    assert np.allclose(vec, dec, atol=1e-5)


def test_rbac_and_company_isolation(seeded_env):
    owner_a = _login(seeded_env["owner_a_email"], seeded_env["pw"], "Company", seeded_env["comp_a_id"])
    tok_a = owner_a["access_token"]
    emp_a = _login(seeded_env["emp_a_email"], seeded_env["pw"], "Individual")
    tok_emp = emp_a["access_token"]
    hr_a = _login(seeded_env["hr_a_email"], seeded_env["pw"], "Individual")
    tok_hr = hr_a["access_token"]

    # Unauthorized scanner access denied
    assert client.get("/scanner/status").status_code == 401
    assert client.get("/scanner/status", headers={"Authorization": f"Bearer {tok_emp}"}).status_code == 403
    assert client.get("/scanner/status", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 200

    # Regular HR Admin cannot modify shift timing / attendance rules (Page 6 rule!)
    rule_upd = client.put("/dashboard/rules", headers={"Authorization": f"Bearer {tok_hr}"}, json={
        "rule_name": "HR Hack",
        "shift_start_time": "08:00:00",
        "shift_end_time": "17:00:00",
        "grace_period_minutes": 5,
        "early_departure_minutes": 5,
        "min_working_hours": 8.0,
        "crosses_midnight": False,
        "allow_multiple_stays": True,
        "leave_credit_points": 1.0,
    })
    assert rule_upd.status_code == 403

    # Retired global /admin/companies endpoint returns 404 (Super Admin removed)
    assert client.get("/admin/companies", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 404

    # Company A cannot log into Company B
    ck, ca = _solve_captcha()
    cross = client.post("/auth/login", json={
        "account_type": "Company",
        "email": seeded_env["owner_a_email"],
        "password": seeded_env["pw"],
        "company_id": seeded_env["comp_b_id"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert cross.status_code == 403


def test_first_and_second_scan_attendance_workflow(seeded_env):
    with session_scope() as db:
        emp = db.query(User).filter(User.id == seeded_env["emp_a_id"]).first()
        comp = db.query(Company).filter(Company.id == seeded_env["comp_a_id"]).first()

        # 1st scan -> CHECK_IN
        s1 = process_recognized_scan(db, emp, comp, 0.82, 0.75, 120.0, 128.0)
        assert s1["action"] == "CHECK_IN"
        assert s1["headline"] == f"Welcome, {emp.full_name}"
        assert s1["message"] == "Attendance successfully marked."
        att_id = s1["attendance_id"]

        # 2nd scan -> LEAVE_OR_STAY_PROMPT
        s2 = process_recognized_scan(db, emp, comp, 0.81, 0.74, 118.0, 130.0)
        assert s2["action"] == "LEAVE_OR_STAY_PROMPT"
        assert s2["requires_decision"] is True
        assert s2["headline"] == f"{emp.full_name}, are you leaving now?"

        # Choose STAY -> keep active, check_out_time remains None
        stay_res = apply_leave_or_stay_decision(db, att_id, "STAY", comp.id, emp.id)
        assert stay_res["action"] == "STAY"
        assert stay_res["message"] == "You are still checked in."
        assert stay_res["check_out_time"] is None

        # 3rd scan after STAY -> prompts again!
        s3 = process_recognized_scan(db, emp, comp, 0.80, 0.73, 115.0, 129.0)
        assert s3["action"] == "LEAVE_OR_STAY_PROMPT"

        # Choose LEAVE -> records check-out & duration
        leave_res = apply_leave_or_stay_decision(db, att_id, "LEAVE", comp.id, emp.id)
        assert leave_res["action"] == "LEAVE"
        assert leave_res["check_out_time"] is not None

        # 4th scan after LEAVE -> ALREADY_CHECKED_OUT (no duplicate!)
        s4 = process_recognized_scan(db, emp, comp, 0.83, 0.76, 121.0, 127.0)
        assert s4["action"] == "ALREADY_CHECKED_OUT"
        assert s4["check_out_time"] == leave_res["check_out_time"]


def test_leave_request_and_reports(seeded_env):
    emp = _login(seeded_env["emp_a_email"], seeded_env["pw"], "Individual")
    owner_a = _login(seeded_env["owner_a_email"], seeded_env["pw"], "Company", seeded_env["comp_a_id"])
    tok_emp = emp["access_token"]
    tok_owner = owner_a["access_token"]
    hdr_owner = _dash_headers(tok_owner)

    lr = client.post("/dashboard/my-leaves", headers={"Authorization": f"Bearer {tok_emp}"}, json={
        "leave_type": "Casual",
        "start_date": str(date.today()),
        "end_date": str(date.today()),
        "reason": "Family event test request",
    })
    assert lr.status_code == 201
    leave_id = lr.json()["id"]

    app_r = client.put(f"/dashboard/leaves/{leave_id}", headers=hdr_owner, json={
        "status": "Approved",
        "review_note": "Approved in test",
        "award_credit_points": True,
    })
    assert app_r.status_code == 200
    assert app_r.json()["credit_points_awarded"] == 1.5

    # Export real PDF and Excel reports
    pdf_r = client.get("/dashboard/reports/export?fmt=pdf", headers=hdr_owner)
    assert pdf_r.status_code == 200
    assert pdf_r.content.startswith(b"%PDF")

    xlsx_r = client.get("/dashboard/reports/export?fmt=xlsx", headers=hdr_owner)
    assert xlsx_r.status_code == 200
    assert xlsx_r.content[:2] == b"PK"


def test_developer_console_and_no_secret_leak(seeded_env):
    owner_a = _login(seeded_env["owner_a_email"], seeded_env["pw"], "Company", seeded_env["comp_a_id"])
    r = client.get("/developer/diagnostics", headers=_dash_headers(owner_a["access_token"]))
    assert r.status_code == 200
    body_text = r.text.lower()
    assert "password" not in body_text
    assert "secret_key" not in body_text
    assert "fernet" not in body_text

    # Developer & Regular employee have identical employee-level access and are forbidden from diagnostics
    dev = _login(seeded_env["dev_a_email"], seeded_env["pw"], "Individual")
    assert client.get("/developer/diagnostics", headers={"Authorization": f"Bearer {dev['access_token']}"}).status_code == 403
    emp = _login(seeded_env["emp_a_email"], seeded_env["pw"], "Individual")
    assert client.get("/developer/diagnostics", headers={"Authorization": f"Bearer {emp['access_token']}"}).status_code == 403


def test_comment_submission_and_moderation(seeded_env):
    owner_a = _login(seeded_env["owner_a_email"], seeded_env["pw"], "Company", seeded_env["comp_a_id"])
    tag = seeded_env["tag"]
    sub = client.post("/public/comments", json={
        "author_name": f"Tester {tag}",
        "rating": 5,
        "comment_text": "Clean interface and fast check-in workflow!",
    })
    assert sub.status_code == 201
    cid = sub.json()["id"]

    mod = client.put(
        f"/dashboard/comments/{cid}",
        json={"visibility_status": "PUBLIC", "sentiment_category": "POSITIVE"},
        headers=_dash_headers(owner_a["access_token"]),
    )
    assert mod.status_code == 200
    pub = client.get("/public/comments").json()
    assert any(c["id"] == cid for c in pub)


def test_rate_limiting_enforced():
    from fastapi import HTTPException
    from backend.security.rate_limit import SlidingWindowRateLimiter
    rl = SlidingWindowRateLimiter()
    for _ in range(5):
        rl.check("test:ip", limit=5, window_seconds=60)
    with pytest.raises(HTTPException) as exc_info:
        rl.check("test:ip", limit=5, window_seconds=60)
    assert exc_info.value.status_code == 429


def test_live_enrollment_init_incomplete_and_quality_rejections(seeded_env):
    import base64
    import cv2

    # 1. Initialize live enrollment session
    init_r = client.post("/auth/enrollment/init")
    assert init_r.status_code == 200
    init_data = init_r.json()
    tok = init_data["enrollment_token"]
    assert init_data["poses"] == ["front", "left", "right", "up", "down"]

    # 2. Dark / empty frame must be rejected cleanly by real CV pipeline
    dark = np.zeros((320, 320, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", dark)
    assert ok
    dark_b64 = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")
    frame_r = client.post("/auth/enrollment/frame", json={
        "enrollment_token": tok,
        "pose_label": "front",
        "image_base64": dark_b64,
    })
    assert frame_r.status_code == 400

    # 3. Incomplete enrollment (0/5 poses) must be rejected when submitting registration
    reg_r = client.post("/auth/register/individual", json={
        "full_name": "Incomplete User",
        "country_code": "+91",
        "phone_number": "9000011111",
        "company_id": seeded_env["comp_a_id"],
        "email": f"incomplete_{seeded_env['tag']}@example.com",
        "password": seeded_env["pw"],
        "confirm_password": seeded_env["pw"],
        "terms_accepted": True,
        "biometric_consent": True,
        "enrollment_token": tok,
    })
    assert reg_r.status_code == 400
    assert "Incomplete" in reg_r.json()["detail"]

    # 4. Attendance scanner rejects dark/empty frame and leaves no attendance row
    owner_a = _login(seeded_env["owner_a_email"], seeded_env["pw"], "Company", seeded_env["comp_a_id"])
    scan_r = client.post(
        "/scanner/analyze",
        headers={"Authorization": f"Bearer {owner_a['access_token']}"},
        json={"image_base64": dark_b64},
    )
    assert scan_r.status_code == 400


def test_enrollment_status_and_biometric_withdrawal(seeded_env):
    from backend.database.models import FaceEmbedding
    from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store

    # Populate a valid 5-pose session in server RAM and complete registration
    sess = enrollment_store.create()
    rng = np.random.default_rng(77)
    base_vec = rng.normal(size=(512,)).astype(np.float32)
    base_vec /= np.linalg.norm(base_vec)

    for pose in POSE_SEQUENCE:
        v = base_vec + rng.normal(scale=0.01, size=(512,)).astype(np.float32)
        v /= np.linalg.norm(v)
        enrollment_store.record_pose(sess.token, pose, {
            "embedding": v,
            "dim": 512,
            "blur_score": 110.0,
            "model_name": "insightface_buffalo_sc",
        })

    email = f"bio_{seeded_env['tag']}@example.com"
    reg_r = client.post("/auth/register/individual", json={
        "full_name": "Biometric User",
        "country_code": "+91",
        "phone_number": "9000022222",
        "company_id": seeded_env["comp_a_id"],
        "email": email,
        "password": seeded_env["pw"],
        "confirm_password": seeded_env["pw"],
        "terms_accepted": True,
        "biometric_consent": True,
        "enrollment_token": sess.token,
    })
    assert reg_r.status_code == 201, reg_r.text
    uid = reg_r.json()["user_id"]

    try:
        # Duplicate face session with same vector must be rejected (409 Conflict)
        sess_dup = enrollment_store.create()
        for pose in POSE_SEQUENCE:
            enrollment_store.record_pose(sess_dup.token, pose, {
                "embedding": base_vec,
                "dim": 512,
                "blur_score": 110.0,
                "model_name": "insightface_buffalo_sc",
            })
        dup_r = client.post("/auth/register/individual", json={
            "full_name": "Duplicate Face User",
            "country_code": "+91",
            "phone_number": "9000033333",
            "company_id": seeded_env["comp_a_id"],
            "email": f"dup_{seeded_env['tag']}@example.com",
            "password": seeded_env["pw"],
            "confirm_password": seeded_env["pw"],
            "terms_accepted": True,
            "biometric_consent": True,
            "enrollment_token": sess_dup.token,
        })
        assert dup_r.status_code == 409

        # Approve & promote Guest -> User so they can log in and check /auth/enrollment/status
        with session_scope() as db:
            u = db.query(User).filter(User.id == uid).first()
            u.approval_status = "Approved"
            u.account_status = "Active"
            u.is_active = True
            u.role = "User"

        login_res = _login(email, seeded_env["pw"], "Individual")
        tok = login_res["access_token"]

        stat_r = client.get("/auth/enrollment/status", headers={"Authorization": f"Bearer {tok}"})
        assert stat_r.status_code == 200
        sdata = stat_r.json()
        assert sdata["face_enrolled"] is True
        assert len(sdata["templates"]) == 6  # 5 poses + aggregate
        assert all(t["status"] == "Active" for t in sdata["templates"])
        assert "embedding_encrypted" not in stat_r.text

        # Withdraw consent requires current password confirmation
        assert client.delete("/auth/enrollment", headers={"Authorization": f"Bearer {tok}"}).status_code == 403
        del_r = client.delete(
            "/auth/enrollment",
            headers={"Authorization": f"Bearer {tok}", "X-Confirm-Password": seeded_env["pw"]},
        )
        assert del_r.status_code == 200
        assert del_r.json()["deleted_count"] == 6

        stat_after = client.get("/auth/enrollment/status", headers={"Authorization": f"Bearer {tok}"}).json()
        assert stat_after["face_enrolled"] is False
        assert stat_after["templates"] == []
    finally:
        with session_scope() as db:
            db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.actor_user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.target_user_id == uid).delete(synchronize_session=False)
            db.query(FaceEmbedding).filter(FaceEmbedding.user_id == uid).delete(synchronize_session=False)
            db.query(CompanyMembership).filter(CompanyMembership.user_id == uid).delete(synchronize_session=False)
            db.query(User).filter(User.id == uid).delete(synchronize_session=False)
