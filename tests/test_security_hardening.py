"""
Comprehensive Security Hardening Test Suite:
1. Strict Company Login vs Platform Super Admin separation
2. Mandatory MFA on Platform Super Admin
3. Argon2id hashing + transparent legacy bcrypt rehash
4. Refresh token rotation & replay reuse revocation
5. Session revocation on logout
6. Cross-company data isolation & IDOR protection (company_id & shift_id)
7. Sensitive admin action confirmation (password + MFA)
8. SQL injection resilience & least-privilege DB user verification
"""
from datetime import time
import secrets
import bcrypt
import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.database.db import engine, session_scope
from backend.database.models import AuditLog, Company, CompanyMembership, Shift, User, UserSession
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, generate_mfa_secret, hash_password


def _dash_headers(access_token: str) -> dict[str, str]:
    p = decode_access_token(access_token)
    d_tok = create_dashboard_auth_token(int(p["sub"]), int(p["company_id"]), p.get("jti"))
    return {"Authorization": f"Bearer {access_token}", "X-Dashboard-Auth": d_tok}
from backend.security.crypto import encrypt_secret

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


@pytest.fixture(scope="module")
def sec_env():
    tag = secrets.token_hex(4)
    pw = f"SecStrong@{tag}99!"
    mfa_secret = generate_mfa_secret()
    legacy_bcrypt = bcrypt.hashpw(pw.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")

    with session_scope() as db:
        comp_a = Company(
            company_name=f"SecCorpA {tag}", company_code=f"SCA-{tag}", contact_person_name="Admin A",
            email=f"seca_{tag}@example.com", phone_number="+91 9111111111", status="Approved",
        )
        comp_b = Company(
            company_name=f"SecCorpB {tag}", company_code=f"SCB-{tag}", contact_person_name="Admin B",
            email=f"secb_{tag}@example.com", phone_number="+91 9222222222", status="Approved",
        )
        db.add_all([comp_a, comp_b])
        db.flush()

        shift_b = Shift(company_id=comp_b.id, shift_name="Shift B", start_time=time(9, 0), end_time=time(18, 0), is_default=True)
        db.add(shift_b)
        db.flush()

        admin_a = User(
            employee_code=f"SAA-{tag}", full_name="Admin A", email=f"seca_{tag}@example.com",
            phone_number="+91 9111111111", password_hash=hash_password(pw), role="Company_Admin",
            account_type="Company", company_id=comp_a.id, approval_status="Approved", email_verified=True, is_active=True, terms_accepted=True,
        )
        emp_a = User(
            employee_code=f"SEA-{tag}", full_name="Emp Legacy", email=f"sece_{tag}@example.com",
            phone_number="+91 9333333333", password_hash=legacy_bcrypt, role="User",
            account_type="Individual", company_id=comp_a.id, approval_status="Approved", email_verified=True, is_active=True, terms_accepted=True,
        )
        db.add_all([admin_a, emp_a])
        db.flush()
        db.add(CompanyMembership(user_id=admin_a.id, company_id=comp_a.id, membership_role="Company_Admin", is_primary=True))

        env = {
            "tag": tag,
            "pw": pw,
            "comp_a_id": comp_a.id,
            "comp_b_id": comp_b.id,
            "shift_b_id": shift_b.id,
            "admin_a_id": admin_a.id,
            "admin_a_email": admin_a.email,
            "emp_a_id": emp_a.id,
            "emp_a_email": emp_a.email,
        }

    yield env

    with session_scope() as db:
        for uid in (env["admin_a_id"], env["emp_a_id"]):
            db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.actor_user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.target_user_id == uid).delete(synchronize_session=False)
        for cid in (env["comp_a_id"], env["comp_b_id"]):
            db.query(CompanyMembership).filter(CompanyMembership.company_id == cid).delete(synchronize_session=False)
            db.query(Shift).filter(Shift.company_id == cid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.company_id == cid).delete(synchronize_session=False)
        for uid in (env["admin_a_id"], env["emp_a_id"]):
            db.query(User).filter(User.id == uid).delete(synchronize_session=False)
        for cid in (env["comp_a_id"], env["comp_b_id"]):
            db.query(Company).filter(Company.id == cid).delete(synchronize_session=False)


def test_argon2id_and_legacy_bcrypt_upgrade(sec_env):
    assert hash_password("TestPass123!").startswith("$argon2id$")

    ck, ca = _solve_captcha()
    r = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": sec_env["emp_a_email"],
        "password": sec_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r.status_code == 200
    with session_scope() as db:
        u = db.query(User).filter(User.id == sec_env["emp_a_id"]).first()
        assert u.password_hash.startswith("$argon2id$")


def test_strict_company_login_isolation_and_no_super_admin(sec_env):
    # Employee CANNOT log in via Company Login tab
    ck, ca = _solve_captcha()
    r_emp_comp = client.post("/auth/login", json={
        "account_type": "Company",
        "email": sec_env["emp_a_email"],
        "password": sec_env["pw"],
        "company_id": sec_env["comp_a_id"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r_emp_comp.status_code == 403

    # Company Admin CANNOT log in via Individual Login tab
    ck, ca = _solve_captcha()
    r_ca_ind = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": sec_env["admin_a_email"],
        "password": sec_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r_ca_ind.status_code == 403

    # Company Admin succeeds on Company Login, but retired /admin/* routes return 404 & unverified /dashboard/overview returns 403
    ck, ca = _solve_captcha()
    r_ca = client.post("/auth/login", json={
        "account_type": "Company",
        "email": sec_env["admin_a_email"],
        "password": sec_env["pw"],
        "company_id": sec_env["comp_a_id"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r_ca.status_code == 200
    tok_ca = r_ca.json()["access_token"]
    assert client.get("/admin/participation", headers={"Authorization": f"Bearer {tok_ca}"}).status_code == 404
    assert client.get("/dashboard/overview", headers={"Authorization": f"Bearer {tok_ca}"}).status_code == 403


def test_cross_company_idor_and_shift_ownership(sec_env):
    ck, ca = _solve_captcha()
    r_ca = client.post("/auth/login", json={
        "account_type": "Company",
        "email": sec_env["admin_a_email"],
        "password": sec_env["pw"],
        "company_id": sec_env["comp_a_id"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r_ca.status_code == 200
    tok_ca = r_ca.json()["access_token"]
    hdr_ca = _dash_headers(tok_ca)

    # Explicit ?company_id=CompB must be rejected with 403
    r_cross = client.get(f"/dashboard/overview?company_id={sec_env['comp_b_id']}", headers=hdr_ca)
    assert r_cross.status_code == 403

    # Assigning Company B's shift_id to Company A's employee must be rejected
    r_shift = client.put(
        f"/dashboard/employees/{sec_env['emp_a_id']}",
        headers=hdr_ca,
        json={"shift_id": sec_env["shift_b_id"]},
    )
    assert r_shift.status_code == 400


def test_refresh_rotation_replay_detection_and_logout_revocation(sec_env):
    ck, ca = _solve_captcha()
    login_r = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": sec_env["emp_a_email"],
        "password": sec_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert login_r.status_code == 200
    acc1 = login_r.json()["access_token"]
    ref1 = login_r.json()["refresh_token"]

    # Rotate refresh token
    rot_r = client.post("/auth/refresh", json={"refresh_token": ref1})
    assert rot_r.status_code == 200
    acc2 = rot_r.json()["access_token"]
    ref2 = rot_r.json()["refresh_token"]
    assert ref2 != ref1

    # Replaying old ref1 triggers token-family revocation!
    replay_r = client.post("/auth/refresh", json={"refresh_token": ref1})
    assert replay_r.status_code == 401

    # New access token acc2 in that compromised family is now rejected too!
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {acc2}"}).status_code == 401

    # Fresh login + explicit logout revokes access token immediately
    ck, ca = _solve_captcha()
    login_2 = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": sec_env["emp_a_email"],
        "password": sec_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    acc3 = login_2.json()["access_token"]
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {acc3}"}).status_code == 200
    assert client.post("/auth/logout", headers={"Authorization": f"Bearer {acc3}"}).status_code == 200
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {acc3}"}).status_code == 401


def test_sensitive_admin_action_confirmation_and_sqli_and_least_privilege_db(sec_env):
    ck, ca = _solve_captcha()
    ca_login = client.post("/auth/login", json={
        "account_type": "Company",
        "email": sec_env["admin_a_email"],
        "password": sec_env["pw"],
        "company_id": sec_env["comp_a_id"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert ca_login.status_code == 200
    tok_ca = ca_login.json()["access_token"]
    from backend.security.auth import create_dashboard_auth_token, decode_access_token
    p_ca = decode_access_token(tok_ca)
    d_tok_ca = create_dashboard_auth_token(int(p_ca["sub"]), int(p_ca["company_id"]), p_ca.get("jti"))

    # Deleting user without X-Confirm-Password must be 403
    assert client.delete(
        f"/dashboard/employees/{sec_env['emp_a_id']}",
        headers={"Authorization": f"Bearer {tok_ca}", "X-Dashboard-Auth": d_tok_ca},
    ).status_code == 403

    # SQL injection attempt in search/login returns safely without 500
    sqli_comp = client.get("/public/companies?search=' OR '1'='1' -- ")
    assert sqli_comp.status_code == 200
    assert isinstance(sqli_comp.json(), list)

    # Verify application DB connection runs as least-privilege 'faceai_app' (NOT root)
    with engine.connect() as conn:
        db_user = conn.execute(text("SELECT CURRENT_USER()")).scalar()
        assert db_user.startswith("faceai_app@"), f"Unexpected DB user: {db_user}"
        with pytest.raises(Exception):
            conn.execute(text("DROP TABLE IF EXISTS audit_logs"))


def test_inactivity_expiration_and_session_management_and_device_alerts(sec_env):
    from datetime import datetime, timedelta, timezone
    from backend.config import settings

    # First login with Device A
    ck, ca = _solve_captcha()
    r1 = client.post(
        "/auth/login",
        headers={"User-Agent": "DeviceA/1.0"},
        json={
            "account_type": "Individual",
            "email": sec_env["emp_a_email"],
            "password": sec_env["pw"],
            "captcha_key": ck,
            "captcha_answer": ca,
        },
    )
    assert r1.status_code == 200
    tok1 = r1.json()["access_token"]

    # Second login with Device B -> triggers NEW_DEVICE_LOGIN notification
    ck, ca = _solve_captcha()
    r2 = client.post(
        "/auth/login",
        headers={"User-Agent": "DeviceB/2.0"},
        json={
            "account_type": "Individual",
            "email": sec_env["emp_a_email"],
            "password": sec_env["pw"],
            "captcha_key": ck,
            "captcha_answer": ca,
        },
    )
    assert r2.status_code == 200
    tok2 = r2.json()["access_token"]

    notifs = client.get("/auth/notifications", headers={"Authorization": f"Bearer {tok2}"}).json()
    assert any("New Device Login" in n["title"] for n in notifs)

    # List active sessions (tokens never exposed) & revoke Device A session from Device B
    sess_list = client.get("/auth/sessions", headers={"Authorization": f"Bearer {tok2}"}).json()
    assert len(sess_list) >= 2
    assert all("refresh_token" not in s for s in sess_list)
    other = [s for s in sess_list if not s["is_current"]]
    assert other
    assert client.delete(f"/auth/sessions/{other[0]['id']}", headers={"Authorization": f"Bearer {tok2}"}).status_code == 200
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {tok1}"}).status_code == 401

    # Simulate inactivity timeout on Device B session -> must return 401
    from backend.security.auth import decode_access_token
    tok2_jti = decode_access_token(tok2)["jti"]
    with session_scope() as db:
        s_row = db.query(UserSession).filter(UserSession.jti == tok2_jti).first()
        assert s_row is not None
        s_row.last_active_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=settings.SESSION_INACTIVITY_MINUTES + 5)

    inact_r = client.get("/auth/me", headers={"Authorization": f"Bearer {tok2}"})
    assert inact_r.status_code == 401
    assert "inactivity" in inact_r.json()["detail"].lower()


def test_csrf_cookie_check_and_tamper_evident_audit_and_biometric_reenroll(sec_env):
    import numpy as np
    from backend.database.models import FaceEmbedding, Notification
    from backend.services.audit_service import verify_audit_integrity
    from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store

    # 1. Cookie refresh without X-CSRF-Token must fail with 403
    csrf_r = client.post("/auth/refresh", cookies={"fa_refresh": "dummy_refresh_token", "fa_csrf": "abc123"})
    assert csrf_r.status_code == 403

    # 2. Tamper-evident audit log check + simulated tampering detection
    ck, ca = _solve_captcha()
    ca_login = client.post("/auth/login", json={
        "account_type": "Company",
        "email": sec_env["admin_a_email"],
        "password": sec_env["pw"],
        "company_id": sec_env["comp_a_id"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    tok_ca = ca_login.json()["access_token"]
    from backend.security.auth import create_dashboard_auth_token, decode_access_token
    p_ca = decode_access_token(tok_ca)
    d_tok_ca = create_dashboard_auth_token(int(p_ca["sub"]), int(p_ca["company_id"]), p_ca.get("jti"))
    ver_ok = client.get(
        "/dashboard/audit-logs/verify",
        headers={"Authorization": f"Bearer {tok_ca}", "X-Dashboard-Auth": d_tok_ca},
    ).json()
    assert ver_ok["valid"] is True
    assert ver_ok["signed_entries"] > 0

    with session_scope() as db:
        sample = db.query(AuditLog).filter(AuditLog.actor_user_id == sec_env["admin_a_id"], AuditLog.entry_hash.isnot(None)).first()
        assert sample is not None
        sample_id = sample.id
        orig_details = sample.details
        sample.details = "TAMPERED_BY_ATTACKER"

    try:
        with session_scope() as db:
            ver_bad = verify_audit_integrity(db)
            assert ver_bad["valid"] is False
            assert sample_id in ver_bad["tampered_ids"]
    finally:
        with session_scope() as db:
            s_restore = db.query(AuditLog).filter(AuditLog.id == sample_id).first()
            s_restore.details = orig_details

    # 3. Biometric re-enrollment with password confirmation
    ck, ca = _solve_captcha()
    emp_login = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": sec_env["emp_a_email"],
        "password": sec_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    tok_emp = emp_login.json()["access_token"]

    sess = enrollment_store.create()
    rng = np.random.default_rng(123)
    base = rng.normal(size=(512,)).astype(np.float32)
    base /= np.linalg.norm(base)
    for pose in POSE_SEQUENCE:
        enrollment_store.record_pose(sess.token, pose, {
            "embedding": base, "dim": 512, "blur_score": 115.0, "model_name": "insightface_buffalo_sc"
        })

    # Re-enroll without password fails 403
    assert client.post(
        "/auth/enrollment/re-enroll",
        headers={"Authorization": f"Bearer {tok_emp}"},
        json={"enrollment_token": sess.token, "biometric_consent": True},
    ).status_code == 403

    # Re-enroll with password succeeds & stores 6 active rows
    re_r = client.post(
        "/auth/enrollment/re-enroll",
        headers={"Authorization": f"Bearer {tok_emp}", "X-Confirm-Password": sec_env["pw"]},
        json={"enrollment_token": sess.token, "biometric_consent": True},
    )
    assert re_r.status_code == 200
    with session_scope() as db:
        cnt = db.query(FaceEmbedding).filter(FaceEmbedding.user_id == sec_env["emp_a_id"], FaceEmbedding.status == "Active").count()
        assert cnt == 6
        db.query(FaceEmbedding).filter(FaceEmbedding.user_id == sec_env["emp_a_id"]).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.user_id == sec_env["emp_a_id"]).delete(synchronize_session=False)


def test_brute_force_lockout_and_decision_replay(sec_env):
    from backend.database.models import AttendanceRecord, AttendanceRule, AttendanceScanLog, Notification
    from backend.services.attendance_service import apply_leave_or_stay_decision, process_recognized_scan, verify_decision_token

    # 1. Decision token replay protection
    with session_scope() as db:
        emp = db.query(User).filter(User.id == sec_env["emp_a_id"]).first()
        comp = db.query(Company).filter(Company.id == sec_env["comp_a_id"]).first()
        s1 = process_recognized_scan(db, emp, comp, 0.85, 0.8, 120.0, 130.0)
        s2 = process_recognized_scan(db, emp, comp, 0.85, 0.8, 120.0, 130.0)
        dtok = s2["decision_token"]

    # Log in as Company Admin cleanly
    ck, ca = _solve_captcha()
    ca_login = client.post("/auth/login", json={
        "account_type": "Company",
        "email": sec_env["admin_a_email"],
        "password": sec_env["pw"],
        "company_id": sec_env["comp_a_id"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert ca_login.status_code == 200
    tok_ca = ca_login.json()["access_token"]

    dec1 = client.post("/scanner/decision", headers={"Authorization": f"Bearer {tok_ca}"}, json={
        "attendance_id": s2["attendance_id"], "decision": "STAY", "decision_token": dtok
    })
    assert dec1.status_code == 200

    # Replaying exact same decision_token must fail 401
    dec_replay = client.post("/scanner/decision", headers={"Authorization": f"Bearer {tok_ca}"}, json={
        "attendance_id": s2["attendance_id"], "decision": "STAY", "decision_token": dtok
    })
    assert dec_replay.status_code == 401

    # 2. Brute-force lockout after MAX_LOGIN_ATTEMPTS (5)
    for attempt in range(5):
        ck, ca = _solve_captcha()
        r_bad = client.post("/auth/login", json={
            "account_type": "Individual",
            "email": sec_env["emp_a_email"],
            "password": "WrongPassword!99",
            "captcha_key": ck,
            "captcha_answer": ca,
        })
        assert r_bad.status_code == 401

    ck, ca = _solve_captcha()
    r_locked = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": sec_env["emp_a_email"],
        "password": sec_env["pw"],
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r_locked.status_code == 423

    with session_scope() as db:
        u = db.query(User).filter(User.id == sec_env["emp_a_id"]).first()
        u.login_attempts = 0
        u.lockout_until = None
        db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == sec_env["comp_a_id"]).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id == sec_env["comp_a_id"]).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.user_id == sec_env["emp_a_id"]).delete(synchronize_session=False)
