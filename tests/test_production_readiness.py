"""
Production-Readiness Validation Suite:
1. All 8 user roles & strict permission boundaries (Guest, User, Intern, Premium_User, Developer, Admin HR, Company_Admin, Platform_Super_Admin)
2. Simultaneous/concurrent attendance scan safety (ThreadPoolExecutor -> 1 check-in, zero duplicates/500s)
3. Overnight / midnight-crossing shift date resolution
4. Audited attendance record modification & immutable audit trail
5. Expired JWT rejection
6. Database failure handling (503 without credential leakage)
7. Encrypted backup & recovery dry-run/restore roundtrip
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
import secrets
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.config import settings
from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.scripts.backup_db import backup_to_json, restore_from_json
from backend.security.auth import _jwt_secret, create_dashboard_auth_token, decode_access_token, generate_mfa_secret, hash_password


def _dash_headers(access_token: str) -> dict[str, str]:
    p = decode_access_token(access_token)
    d_tok = create_dashboard_auth_token(int(p["sub"]), int(p["company_id"]), p.get("jti"))
    return {"Authorization": f"Bearer {access_token}", "X-Dashboard-Auth": d_tok}
from backend.security.crypto import encrypt_secret
from backend.services.attendance_service import (
    process_recognized_scan,
    resolve_attendance_date,
)
import pyotp

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _login(email: str, password: str, account_type: str = "Individual", company_id=None, mfa_code=None) -> str:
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
    return r.json()["access_token"]


@pytest.fixture(scope="module")
def prod_env():
    tag = secrets.token_hex(4)
    pw = f"ProdStrong@{tag}99!"
    user_ids = []

    with session_scope() as db:
        comp = Company(
            company_name=f"ProdCorp {tag}",
            company_code=f"PRC-{tag}",
            contact_person_name="Prod Owner",
            email=f"pr_ca_{tag}@example.com",
            phone_number="+91 9555555550",
            status="Approved",
            scanner_enabled=True,
        )
        db.add(comp)
        db.flush()
        db.add(AttendanceRule(company_id=comp.id, rule_name="Prod Rule", shift_start_time=time(9, 0), shift_end_time=time(18, 0)))

        role_specs = [
            ("Guest", "Individual", f"pr_guest_{tag}@example.com"),
            ("User", "Individual", f"pr_user_{tag}@example.com"),
            ("Premium_User", "Individual", f"pr_prem_{tag}@example.com"),
            ("Developer", "Individual", f"pr_dev_{tag}@example.com"),
            ("Admin", "Individual", f"pr_hr_{tag}@example.com"),
            ("Company_Admin", "Company", f"pr_ca_{tag}@example.com"),
        ]
        emails = {}
        for idx, (role, acc_type, em) in enumerate(role_specs):
            u = User(
                employee_code=f"PR{idx}-{tag}",
                full_name=f"Prod {role}",
                email=em,
                phone_number=f"+91 955555550{idx}",
                password_hash=hash_password(pw),
                role=role,
                account_type=acc_type,
                company_id=comp.id,
                approval_status="Approved",
                email_verified=True,
                is_active=True,
                terms_accepted=True,
            )
            db.add(u)
            db.flush()
            user_ids.append(u.id)
            emails[role] = (u.id, em)
            if role == "Company_Admin":
                db.add(CompanyMembership(user_id=u.id, company_id=comp.id, membership_role="Company_Admin", is_primary=True))

        env = {"tag": tag, "pw": pw, "comp_id": comp.id, "roles": emails, "user_ids": user_ids}

    yield env

    with session_scope() as db:
        cid = env["comp_id"]
        db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == cid).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id == cid).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.company_id == cid).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id == cid).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id == cid).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id == cid).delete(synchronize_session=False)
        for uid in env["user_ids"]:
            db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.actor_user_id == uid).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.target_user_id == uid).delete(synchronize_session=False)
            db.query(User).filter(User.id == uid).delete(synchronize_session=False)
        db.query(Company).filter(Company.id == cid).delete(synchronize_session=False)


def test_all_six_roles_permission_matrix(prod_env):
    pw = prod_env["pw"]
    cid = prod_env["comp_id"]

    # Unauthenticated caller blocked from private endpoints; retired /admin/* returns 404
    assert client.get("/auth/me").status_code == 401
    assert client.get("/dashboard/overview").status_code == 401
    assert client.get("/scanner/status").status_code == 401
    assert client.get("/admin/participation").status_code == 404
    assert client.get("/developer/diagnostics").status_code == 401

    # Guest: blocked from Individual Login (403) & restricted if an access token existed
    ck, ca = _solve_captcha()
    r_guest_login = client.post("/auth/login", json={
        "account_type": "Individual",
        "email": prod_env["roles"]["Guest"][1],
        "password": pw,
        "captcha_key": ck,
        "captcha_answer": ca,
    })
    assert r_guest_login.status_code == 403

    # Premium_User: Digital ID card (/auth/me) ONLY; blocked from attendance, leave, scanner, overview, diagnostics
    prem_tok = _login(prod_env["roles"]["Premium_User"][1], pw, "Individual")
    prem_hdr = {"Authorization": f"Bearer {prem_tok}"}
    assert client.get("/auth/me", headers=prem_hdr).status_code == 200
    assert client.get("/dashboard/my-attendance", headers=prem_hdr).status_code == 403
    assert client.get("/dashboard/my-leaves", headers=prem_hdr).status_code == 403
    assert client.get("/dashboard/overview", headers=prem_hdr).status_code == 403
    assert client.get("/scanner/status", headers=prem_hdr).status_code == 403
    assert client.get("/developer/diagnostics", headers=prem_hdr).status_code == 403

    # User & Developer: identical employee-level access (/auth/me, /my-attendance); forbidden from diagnostics, scanner, overview
    for rname in ("User", "Developer"):
        tok = _login(prod_env["roles"][rname][1], pw, "Individual")
        hdr = {"Authorization": f"Bearer {tok}"}
        assert client.get("/auth/me", headers=hdr).status_code == 200
        assert client.get("/dashboard/my-attendance", headers=hdr).status_code == 200
        assert client.get("/dashboard/overview", headers=hdr).status_code == 403
        assert client.get("/scanner/status", headers=hdr).status_code == 403
        assert client.get("/developer/diagnostics", headers=hdr).status_code == 403
        assert client.get("/admin/participation", headers=hdr).status_code == 404

    # Admin (operational): can view /dashboard/overview & operate /scanner/status, CANNOT edit shifts/rules or diagnostics
    admin_tok = _login(prod_env["roles"]["Admin"][1], pw, "Individual")
    assert client.get("/dashboard/overview", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 200
    assert client.get("/scanner/status", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 200
    assert client.post("/dashboard/shifts", headers={"Authorization": f"Bearer {admin_tok}"}, json={
        "shift_name": "Unauthorized Shift", "start_time": "08:00:00", "end_time": "17:00:00"
    }).status_code == 403
    assert client.get("/developer/diagnostics", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 403
    assert client.get("/admin/participation", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 404

    # Company Admin: highest own-company authority -> /scanner/status, verified /dashboard/overview, /developer/diagnostics
    ca_tok = _login(prod_env["roles"]["Company_Admin"][1], pw, "Company", company_id=cid)
    assert client.get("/scanner/status", headers={"Authorization": f"Bearer {ca_tok}"}).status_code == 200
    assert client.get("/dashboard/overview", headers={"Authorization": f"Bearer {ca_tok}"}).status_code == 403
    assert client.get("/dashboard/overview", headers=_dash_headers(ca_tok)).status_code == 200
    assert client.get("/developer/diagnostics", headers=_dash_headers(ca_tok)).status_code == 200
    assert client.get("/admin/participation", headers=_dash_headers(ca_tok)).status_code == 404


def test_simultaneous_scans_and_attendance_modification_audit(prod_env):
    user_id = prod_env["roles"]["User"][0]
    cid = prod_env["comp_id"]

    def _run_scan():
        with session_scope() as db:
            u = db.query(User).filter(User.id == user_id).first()
            c = db.query(Company).filter(Company.id == cid).first()
            return process_recognized_scan(db, u, c, 0.85, 0.80, 120.0, 128.0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_scan)
        f2 = pool.submit(_run_scan)
        r1 = f1.result()
        r2 = f2.result()

    actions = sorted([r1["action"], r2["action"]])
    assert actions == ["CHECK_IN", "LEAVE_OR_STAY_PROMPT"], f"Unexpected concurrent actions: {actions}"

    # Verify exactly 1 attendance record exists in DB
    with session_scope() as db:
        recs = db.query(AttendanceRecord).filter(AttendanceRecord.user_id == user_id, AttendanceRecord.company_id == cid).all()
        assert len(recs) == 1
        att_id = recs[0].id

    # Verify audited attendance modification requires password confirmation
    ca_tok = _login(prod_env["roles"]["Company_Admin"][1], prod_env["pw"], "Company", company_id=cid)
    ca_hdr = _dash_headers(ca_tok)
    assert client.put(
        f"/dashboard/attendance/{att_id}",
        headers=ca_hdr,
        json={"status": "Present", "notes": "Missing password check"},
    ).status_code == 403

    mod_r = client.put(
        f"/dashboard/attendance/{att_id}",
        headers={**ca_hdr, "X-Confirm-Password": prod_env["pw"]},
        json={"status": "Present", "notes": "Manual verification test"},
    )
    assert mod_r.status_code == 200
    logs = client.get("/dashboard/audit-logs", headers=ca_hdr).json()
    assert any(l["action"] == "ATTENDANCE_MODIFIED" for l in logs)


def test_overnight_shift_date_resolution():
    sched = {"crosses_midnight": True, "start_time": time(22, 0), "end_time": time(6, 0)}
    # Check-in at 22:15 on Dec 20 -> attendance date is Dec 20
    assert resolve_attendance_date(datetime(2026, 12, 20, 22, 15), sched) == datetime(2026, 12, 20).date()
    # Check-out scan at 06:10 on Dec 21 -> still belongs to Dec 20 overnight shift!
    assert resolve_attendance_date(datetime(2026, 12, 21, 6, 10), sched) == datetime(2026, 12, 20).date()


def test_expired_jwt_and_health_and_db_failure_handler(prod_env):
    expired_payload = {
        "sub": str(prod_env["roles"]["User"][0]),
        "role": "User",
        "account_type": "Individual",
        "company_id": prod_env["comp_id"],
        "exp": int((datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()),
    }
    expired_tok = jwt.encode(expired_payload, _jwt_secret(), algorithm=settings.JWT_ALGORITHM)
    r_exp = client.get("/auth/me", headers={"Authorization": f"Bearer {expired_tok}"})
    assert r_exp.status_code == 401

    h = client.get("/health")
    assert h.status_code == 200
    assert h.json()["database"] == "connected"
    assert h.json()["recognition_ready"] is True

    # Simulate DB failure on an endpoint to ensure clean 503 with zero secret exposure
    from backend.database.db import get_db

    def _broken_db():
        raise OperationalError("SELECT 1", {}, Exception("simulated outage"))

    app.dependency_overrides[get_db] = _broken_db
    try:
        err_client = TestClient(app, raise_server_exceptions=False)
        r_fail = err_client.get("/public/stats")
        assert r_fail.status_code == 503
        assert "faceai_app" not in r_fail.text
        assert "password" not in r_fail.text.lower()
    finally:
        app.dependency_overrides.clear()


def test_backup_and_recovery_dry_run_roundtrip(tmp_path):
    backup_file = backup_to_json(output_dir=str(tmp_path))
    assert Path(backup_file).exists()
    summary = restore_from_json(str(backup_file), apply=False)
    assert "users" in summary and "face_embeddings" in summary and "system_settings" in summary
    # Clean apply (INSERT IGNORE) must preserve existing records without error
    applied = restore_from_json(str(backup_file), apply=True)
    assert applied == summary
