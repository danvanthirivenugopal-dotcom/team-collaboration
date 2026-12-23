"""
Comprehensive Test Suite for the 6-Role Company-Based RBAC Architecture:
- Complete removal of Platform_Super_Admin & /admin/* routes
- Roles: Guest, User, Premium_User, Developer, Admin, Company_Admin
- Unknown face -> GUEST_REGISTRATION_REQUIRED -> /auth/register/guest -> Guest role blocked from attendance/dashboard
- Admin operational permissions & strict separation from Company_Admin
- Company_Admin full own-company authority, last-Company_Admin guard & strict cross-company isolation
- Role conversion logs (actor_role, operation_status), attendance & biometric preservation
"""
from datetime import date, datetime, time, timezone
import io
import secrets
from unittest.mock import patch

import numpy as np
from PIL import Image
import pytest
from fastapi.testclient import TestClient

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceCorrectionRequest,
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    LeaveRequest,
    Notification,
    RoleConversionLog,
    SecurityEvent,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password
from backend.security.crypto import encrypt_embedding
from backend.services.attendance_service import process_recognized_scan
from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    d = r.json()
    parts = d["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return d["captcha_key"], str(a + b if op == "+" else a - b)


def _login(email: str, password: str, account_type: str = "Individual", company_id=None):
    ck, ca = _solve_captcha()
    return client.post(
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


def _dash_headers(tok: str) -> dict[str, str]:
    p = decode_access_token(tok)
    d_tok = create_dashboard_auth_token(int(p["sub"]), int(p["company_id"]), p.get("jti"))
    return {"Authorization": f"Bearer {tok}", "X-Dashboard-Auth": d_tok}


def _make_enrollment_token(seed: int) -> str:
    sess = enrollment_store.create()
    rng = np.random.default_rng(seed)
    vec = rng.normal(size=512).astype(np.float32)
    vec /= np.linalg.norm(vec)
    for pose in POSE_SEQUENCE:
        enrollment_store.record_pose(
            sess.token,
            pose,
            {
                "embedding": vec.copy(),
                "dim": 512,
                "blur_score": 165.0,
                "brightness": 130.0,
                "liveness_score": 0.94,
                "model_name": "buffalo_sc",
            },
        )
    return sess.token


@pytest.fixture(scope="module")
def rbac6_env():
    tag = secrets.token_hex(4)
    pw = f"Rbac6@{tag}99!"
    cids: list[int] = []
    uids: list[int] = []
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    with session_scope() as db:
        comp_a = Company(
            company_name=f"Rbac6Alpha {tag}",
            company_code=f"R6A-{tag}",
            contact_person_name="Alpha CA",
            email=f"r6_ca_a_{tag}@example.com",
            phone_number="+91 9777777701",
            status="Approved",
            approved_at=now,
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"Rbac6Beta {tag}",
            company_code=f"R6B-{tag}",
            contact_person_name="Beta CA",
            email=f"r6_ca_b_{tag}@example.com",
            phone_number="+91 9777777702",
            status="Approved",
            approved_at=now,
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        cids.extend([comp_a.id, comp_b.id])

        sh_a = Shift(company_id=comp_a.id, shift_name="R6 Shift A", start_time=time(9, 0), end_time=time(18, 0), is_default=True)
        sh_b = Shift(company_id=comp_b.id, shift_name="R6 Shift B", start_time=time(9, 0), end_time=time(18, 0), is_default=True)
        db.add_all([
            AttendanceRule(company_id=comp_a.id, rule_name="R6 Rule A"),
            AttendanceRule(company_id=comp_b.id, rule_name="R6 Rule B"),
            sh_a,
            sh_b,
        ])
        db.flush()

        def _u(code, name, email, role, acc_type, cid, status="Approved"):
            return User(
                employee_code=code,
                full_name=name,
                email=email,
                phone_number="+91 9777777710",
                password_hash=hash_password(pw),
                role=role,
                account_type=acc_type,
                company_id=cid,
                approval_status=status,
                approved_at=now if status == "Approved" else None,
                email_verified=True,
                is_active=True,
                terms_accepted=True,
                biometric_consent=True,
            )

        ca_a = _u(f"R6CAA-{tag}", "Alpha CA", f"r6_ca_a_{tag}@example.com", "Company_Admin", "Company", comp_a.id)
        ca_b = _u(f"R6CAB-{tag}", "Beta CA", f"r6_ca_b_{tag}@example.com", "Company_Admin", "Company", comp_b.id)
        admin_a = _u(f"R6ADA-{tag}", "Alpha Admin", f"r6_adm_a_{tag}@example.com", "Admin", "Individual", comp_a.id)
        dev_a = _u(f"R6DVA-{tag}", "Alpha Dev", f"r6_dev_a_{tag}@example.com", "Developer", "Individual", comp_a.id)
        user_a = _u(f"R6USA-{tag}", "Alpha User", f"r6_usr_a_{tag}@example.com", "User", "Individual", comp_a.id)
        prem_a = _u(f"R6PRA-{tag}", "Alpha Prem", f"r6_prm_a_{tag}@example.com", "Premium_User", "Individual", comp_a.id)
        guest_pend_a = _u(f"R6GPA-{tag}", "Alpha Guest", f"r6_gst_a_{tag}@example.com", "Guest", "Individual", comp_a.id, status="Pending")
        emp_b = _u(f"R6USB-{tag}", "Beta User", f"r6_usr_b_{tag}@example.com", "User", "Individual", comp_b.id)

        db.add_all([ca_a, ca_b, admin_a, dev_a, user_a, prem_a, guest_pend_a, emp_b])
        db.flush()

        for u in (ca_a, ca_b, admin_a, dev_a, user_a, prem_a, guest_pend_a, emp_b):
            uids.append(u.id)
            db.add(CompanyMembership(user_id=u.id, company_id=u.company_id, membership_role=u.role, is_primary=True))

        # Baseline attendance record for user_a so Admin can correct it
        att_a = AttendanceRecord(
            user_id=user_a.id,
            company_id=comp_a.id,
            attendance_date=date.today(),
            check_in_time=now,
            status="Checked_In",
        )
        db.add(att_a)
        db.flush()
        att_a_id = att_a.id

    yield {
        "tag": tag,
        "pw": pw,
        "comp_a_id": cids[0],
        "comp_b_id": cids[1],
        "ca_a_id": uids[0],
        "ca_b_id": uids[1],
        "admin_a_id": uids[2],
        "dev_a_id": uids[3],
        "user_a_id": uids[4],
        "prem_a_id": uids[5],
        "guest_pend_a_id": uids[6],
        "emp_b_id": uids[7],
        "att_a_id": att_a_id,
        "ca_a_email": f"r6_ca_a_{tag}@example.com",
        "ca_b_email": f"r6_ca_b_{tag}@example.com",
        "admin_a_email": f"r6_adm_a_{tag}@example.com",
        "dev_a_email": f"r6_dev_a_{tag}@example.com",
        "user_a_email": f"r6_usr_a_{tag}@example.com",
        "prem_a_email": f"r6_prm_a_{tag}@example.com",
        "guest_pend_a_email": f"r6_gst_a_{tag}@example.com",
    }

    with session_scope() as db:
        from sqlalchemy import or_

        all_uids = [r[0] for r in db.query(User.id).filter(User.company_id.in_(cids)).all()]
        all_uids = list(set(all_uids) | set(uids))
        db.query(User).filter(User.id.in_(all_uids)).update({"shift_id": None}, synchronize_session=False)
        db.query(AuditLog).filter(
            or_(
                AuditLog.company_id.in_(cids),
                AuditLog.actor_user_id.in_(all_uids),
                AuditLog.target_user_id.in_(all_uids),
            )
        ).delete(synchronize_session=False)
        db.query(RoleConversionLog).filter(RoleConversionLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(SecurityEvent).filter(SecurityEvent.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceCorrectionRequest).filter(AttendanceCorrectionRequest.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(LeaveRequest).filter(LeaveRequest.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(all_uids)).delete(synchronize_session=False)
        db.query(UserSession).filter(UserSession.user_id.in_(all_uids)).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(User).filter(User.id.in_(all_uids)).delete(synchronize_session=False)
        db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)


def test_01_unknown_face_scanner_guest_registration_and_restrictions(rbac6_env):
    ca_tok = _login(rbac6_env["ca_a_email"], rbac6_env["pw"], "Company", rbac6_env["comp_a_id"]).json()["access_token"]
    ca_hdr = {"Authorization": f"Bearer {ca_tok}"}

    # 1. Unknown face at Company A scanner emits GUEST_REGISTRATION_REQUIRED with company_id
    import base64
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (140, 160, 180)).save(buf, format="JPEG")
    img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    with patch("backend.routers.scanner.face_engine.get_status", return_value={"recognition_ready": True}), \
         patch("backend.routers.scanner.evaluate_attendance_sequence", return_value={
             "ok": False,
             "decision": "UNKNOWN_FACE",
             "detection_category": "UNKNOWN_FACE",
             "risk_level": "Medium",
             "message": "Unknown face detected. Redirecting to Guest Registration.",
         }):
        r_scan = client.post(
            "/scanner/analyze",
            headers=ca_hdr,
            json={"frames": [img_b64]},
        )
        assert r_scan.status_code == 404, r_scan.text
        data = r_scan.json()
        assert data["action"] == "GUEST_REGISTRATION_REQUIRED"
        assert data["company_id"] == rbac6_env["comp_a_id"]

    # 2. Complete /auth/register/guest -> saved as role="Guest", approval_status="Pending"
    g_tok_enroll = _make_enrollment_token(7101)
    g_email = f"r6_scangst_{rbac6_env['tag']}@example.com"
    g_pw = "GuestStrong@991!"
    r_reg = client.post(
        "/auth/register/guest",
        json={
            "full_name": "Scanner Visitor",
            "country_code": "+91",
            "phone_number": "9777777799",
            "company_id": rbac6_env["comp_a_id"],
            "email": g_email,
            "password": g_pw,
            "confirm_password": g_pw,
            "terms_accepted": True,
            "biometric_consent": True,
            "enrollment_token": g_tok_enroll,
            "registration_source": "scanner_guest",
        },
    )
    assert r_reg.status_code == 201, r_reg.text
    assert r_reg.json()["role"] == "Guest"
    assert r_reg.json()["approval_status"] == "Pending"

    # 3. Duplicate email or duplicate face must NOT create duplicate Guest accounts
    g_tok_dup = _make_enrollment_token(7101)
    r_dup = client.post(
        "/auth/register/guest",
        json={
            "full_name": "Scanner Visitor Dup",
            "country_code": "+91",
            "phone_number": "9777777798",
            "company_id": rbac6_env["comp_a_id"],
            "email": f"r6_scangst_dup_{rbac6_env['tag']}@example.com",
            "password": g_pw,
            "confirm_password": g_pw,
            "terms_accepted": True,
            "biometric_consent": True,
            "enrollment_token": g_tok_dup,
            "registration_source": "scanner_guest",
        },
    )
    assert r_dup.status_code == 409

    # 4. Pending Registration vs Active Guest separation + verification before approval
    assert _login(g_email, g_pw, "Individual").status_code == 403
    with session_scope() as db:
        g_user = db.query(User).filter(User.email == g_email).first()
        comp_a = db.query(Company).filter(Company.id == rbac6_env["comp_a_id"]).first()
        # Pending Registration state: approval_status='Pending', is_active=False, role='Guest'
        assert g_user.approval_status == "Pending"
        assert g_user.is_active is False
        assert g_user.role == "Guest"
        assert g_user.company_id == rbac6_env["comp_a_id"]
        scan_res = process_recognized_scan(db, g_user, comp_a, 0.9, 0.9, 120.0, 130.0)
        assert scan_res["action"] == "GUEST_PENDING_PROMOTION"
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == g_user.id).count() == 0
        g_uid = g_user.id

    # Unverified approval rejected with 400; verified approval activates Guest account (is_active=True, role='Guest')
    ca_dash_hdr = _dash_headers(ca_tok)
    assert client.post(
        f"/dashboard/users/{g_uid}/approve",
        headers=ca_dash_hdr,
        json={"reason": "Unverified test", "verification_confirmed": False},
    ).status_code == 400
    r_app_guest = client.post(
        f"/dashboard/users/{g_uid}/approve",
        headers=ca_dash_hdr,
        json={"reason": "Verified scanner visitor", "verification_confirmed": True},
    )
    assert r_app_guest.status_code == 200, r_app_guest.text

    # Active Guest state: Approved + Active, STILL role='Guest' -> blocked from login & attendance marking
    assert _login(g_email, g_pw, "Individual").status_code == 403
    with session_scope() as db:
        g_active = db.query(User).filter(User.id == g_uid).first()
        comp_a = db.query(Company).filter(Company.id == rbac6_env["comp_a_id"]).first()
        assert g_active.approval_status == "Approved"
        assert g_active.is_active is True
        assert g_active.role == "Guest"
        scan_active_guest = process_recognized_scan(db, g_active, comp_a, 0.9, 0.9, 120.0, 130.0)
        assert scan_active_guest["action"] == "GUEST_PENDING_PROMOTION"
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == g_active.id).count() == 0


def test_02_user_developer_and_premium_user_permissions(rbac6_env):
    pw = rbac6_env["pw"]

    # User and Developer have identical employee-level access and BOTH are excluded from /developer/*
    for em in (rbac6_env["user_a_email"], rbac6_env["dev_a_email"]):
        tok = _login(em, pw, "Individual").json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}
        assert client.get("/auth/me", headers=hdr).status_code == 200
        assert client.get("/dashboard/my-attendance", headers=hdr).status_code == 200
        assert client.get("/dashboard/my-leaves", headers=hdr).status_code == 200
        assert client.get("/dashboard/my-leave-balance", headers=hdr).status_code == 200
        assert client.get("/dashboard/my-announcements", headers=hdr).status_code == 200
        assert client.get("/developer/diagnostics", headers=hdr).status_code == 403
        assert client.get("/developer/logs", headers=hdr).status_code == 403
        assert client.get("/scanner/status", headers=hdr).status_code == 403
        assert client.get("/dashboard/overview", headers=hdr).status_code == 403

    # Premium_User retains Digital ID card (/auth/me) ONLY
    prem_tok = _login(rbac6_env["prem_a_email"], pw, "Individual").json()["access_token"]
    prem_hdr = {"Authorization": f"Bearer {prem_tok}"}
    me_res = client.get("/auth/me", headers=prem_hdr)
    assert me_res.status_code == 200
    assert me_res.json()["role"] == "Premium_User"

    for blocked_url in (
        "/dashboard/my-attendance",
        "/dashboard/my-leaves",
        "/dashboard/my-leave-balance",
        "/dashboard/my-attendance/corrections",
        "/dashboard/my-announcements",
        "/scanner/status",
        "/dashboard/overview",
        "/developer/diagnostics",
    ):
        assert client.get(blocked_url, headers=prem_hdr).status_code == 403

    # Premium_User blocked from scanner attendance marking
    with session_scope() as db:
        prem_u = db.query(User).filter(User.id == rbac6_env["prem_a_id"]).first()
        comp_a = db.query(Company).filter(Company.id == rbac6_env["comp_a_id"]).first()
        p_scan = process_recognized_scan(db, prem_u, comp_a, 0.9, 0.9, 120.0, 130.0)
        assert p_scan["action"] == "ATTENDANCE_NOT_PERMITTED"
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == prem_u.id).count() == 0


def test_03_admin_operational_scope_and_restrictions(rbac6_env):
    r_adm = _login(rbac6_env["admin_a_email"], rbac6_env["pw"], "Individual")
    assert r_adm.status_code == 200
    assert r_adm.json()["redirect_to"] == "Dashboard"
    adm_hdr = {"Authorization": f"Bearer {r_adm.json()['access_token']}"}

    # Allowed operational & scanner monitoring functions in own company
    assert client.get("/scanner/status", headers=adm_hdr).status_code == 200
    assert client.get("/dashboard/scanners", headers=adm_hdr).status_code == 200
    assert client.get("/dashboard/overview", headers=adm_hdr).status_code == 200
    assert client.get("/dashboard/users/directory", headers=adm_hdr).status_code == 200
    assert client.get("/dashboard/audit-logs", headers=adm_hdr).status_code == 200

    # Admin CANNOT register/modify scanners (Company_Admin-only setting)
    assert client.post("/dashboard/scanners", headers=adm_hdr, json={"scanner_name": "Unauthorized Kiosk"}).status_code == 403

    # Attendance correction allowed for Admin (with password confirmation & audit note)
    assert client.put(
        f"/dashboard/attendance/{rbac6_env['att_a_id']}",
        headers=adm_hdr,
        json={"status": "Late", "notes": "Missing confirm password"},
    ).status_code == 403
    r_corr = client.put(
        f"/dashboard/attendance/{rbac6_env['att_a_id']}",
        headers={**adm_hdr, "X-Confirm-Password": rbac6_env["pw"]},
        json={"status": "Late", "notes": "Admin manual adjustment"},
    )
    assert r_corr.status_code == 200, r_corr.text

    # Permitted transition: Guest -> User (also approves pending Guest cleanly)
    r_app = client.post(
        f"/dashboard/users/{rbac6_env['guest_pend_a_id']}/approve",
        headers=adm_hdr,
        json={"reason": "Onboarded visitor"},
    )
    assert r_app.status_code == 200
    assert client.post(
        f"/dashboard/users/{rbac6_env['guest_pend_a_id']}/convert-role",
        headers=adm_hdr,
        json={"new_role": "User", "reason": "Guest converted to User by Admin"},
    ).status_code == 200

    # Disallowed escalations & Company_Admin-only settings blocked with 403
    assert client.post(
        f"/dashboard/users/{rbac6_env['user_a_id']}/convert-role",
        headers=adm_hdr,
        json={"new_role": "Admin", "reason": "Blocked Admin creation"},
    ).status_code == 403
    assert client.post(
        f"/dashboard/users/{rbac6_env['user_a_id']}/convert-role",
        headers=adm_hdr,
        json={"new_role": "Company_Admin", "reason": "Blocked CA escalation"},
    ).status_code == 403
    assert client.post(
        "/dashboard/employees",
        headers=adm_hdr,
        json={
            "full_name": "Illegal Admin Create",
            "email": f"bad_adm_{rbac6_env['tag']}@example.com",
            "phone_number": "9777777788",
            "role": "Admin",
            "password": "BadCreate@123!",
        },
    ).status_code == 403
    assert client.post("/dashboard/shifts", headers=adm_hdr, json={
        "shift_name": "Illegal Shift", "start_time": "08:00:00", "end_time": "17:00:00"
    }).status_code == 403
    assert client.put("/dashboard/settings", headers=adm_hdr, json={"scanner_enabled": False}).status_code == 403
    assert client.post("/dashboard/backups/run", headers=adm_hdr).status_code == 403
    assert client.get("/developer/diagnostics", headers=adm_hdr).status_code == 403
    assert client.get("/dashboard/comments", headers=adm_hdr).status_code == 403


def test_04_company_admin_authority_last_admin_guard_and_cross_company_isolation(rbac6_env):
    ca_a_tok = _login(rbac6_env["ca_a_email"], rbac6_env["pw"], "Company", rbac6_env["comp_a_id"]).json()["access_token"]
    ca_a_hdr = _dash_headers(ca_a_tok)

    # Last active Company_Admin cannot demote themselves or be deactivated without a replacement
    r_last_demote = client.post(
        f"/dashboard/users/{rbac6_env['ca_a_id']}/convert-role",
        headers=ca_a_hdr,
        json={"new_role": "Admin", "reason": "Should fail as last active Company_Admin"},
    )
    assert r_last_demote.status_code == 400

    # Company_Admin can create another Admin and another Company_Admin ONLY within own company
    co_ca_email = f"r6_co_ca_{rbac6_env['tag']}@example.com"
    assert client.post(
        "/dashboard/employees",
        headers=ca_a_hdr,
        params={"company_id": rbac6_env["comp_b_id"]},
        json={
            "full_name": "Cross Comp Admin",
            "email": f"r6_cross_ca_{rbac6_env['tag']}@example.com",
            "phone_number": "9777777767",
            "role": "Company_Admin",
            "password": "CoAdmin@9911!",
            "approval_status": "Approved",
        },
    ).status_code == 403

    r_mk_ca = client.post(
        "/dashboard/employees",
        headers=ca_a_hdr,
        json={
            "full_name": "Co Company Admin",
            "email": co_ca_email,
            "phone_number": "9777777766",
            "department": "Management",
            "designation": "Co-Founder",
            "role": "Company_Admin",
            "password": "CoAdmin@9911!",
            "approval_status": "Approved",
        },
    )
    assert r_mk_ca.status_code == 201, r_mk_ca.text
    co_ca_id = r_mk_ca.json()["id"]
    with session_scope() as db:
        co_u = db.query(User).filter(User.id == co_ca_id).first()
        assert co_u.company_id == rbac6_env["comp_a_id"]

    # Now Company_Admin A can demote co_ca -> Admin & promote back; company_id NEVER changes
    r_demote_co = client.post(
        f"/dashboard/users/{co_ca_id}/convert-role",
        headers=ca_a_hdr,
        json={"new_role": "Admin", "reason": "Restructured co-admin to Admin"},
    )
    assert r_demote_co.status_code == 200
    with session_scope() as db:
        co_u = db.query(User).filter(User.id == co_ca_id).first()
        assert co_u.company_id == rbac6_env["comp_a_id"]

    # Check RoleConversionLog recorded company_id, target_user_id, actor_user_id, actor_role & operation_status
    with session_scope() as db:
        logs = db.query(RoleConversionLog).filter(RoleConversionLog.company_id == rbac6_env["comp_a_id"]).all()
        assert any(
            l.actor_role == "Company_Admin"
            and l.operation_status == "SUCCESS"
            and l.company_id == rbac6_env["comp_a_id"]
            and l.target_user_id == co_ca_id
            for l in logs
        )
        assert any(l.actor_role == "Admin" and l.operation_status == "DENIED" for l in logs)

    # Cross-company isolation: Company A's Company_Admin CANNOT view or modify Company B's employee
    assert client.get(f"/dashboard/users/{rbac6_env['emp_b_id']}", headers=ca_a_hdr).status_code == 403
    assert client.post(
        f"/dashboard/users/{rbac6_env['emp_b_id']}/convert-role",
        headers=ca_a_hdr,
        json={"new_role": "Developer", "reason": "Cross-tenant hack"},
    ).status_code == 403

    # All retired /admin/* routes stay completely removed (404)
    for retired in ("/admin/participation", "/admin/companies", "/admin/users/directory", "/admin/backups/run"):
        assert client.get(retired, headers=ca_a_hdr).status_code == 404
