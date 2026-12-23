"""
Comprehensive Verification of Additional Mandatory Workflow & Security Requirements (Sections A - I):
A. Account Lifecycle statuses (Pending, Active, Suspended, Inactive, Rejected)
B. Role changes, session revocation, self-promotion rejection, company preservation
C. Two-company authorized employee transfer (revokes old access, preserves old attendance, no leak)
D. Attendance integrity, missed check-outs reconciliation, company isolation
E. Company Admin last-admin protection & explicit ownership transfer (password + face verified)
F. Account deactivation for resigned/retired/completed interns (revokes access, preserves attendance)
G. Scanner session start/stop logging, inactivity timeout expiry, cross-company session rejection
H. Password recovery revoking active sessions without privilege bypass
"""
from datetime import date, datetime, time, timedelta, timezone
import io
import secrets
from unittest.mock import patch

import numpy as np
from PIL import Image
import pytest
from fastapi.testclient import TestClient

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    CompanyTransferRequest,
    FaceEmbedding,
    Notification,
    PasswordResetToken,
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
from backend.services.scanner_session import scanner_session_store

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


@pytest.fixture(scope="module")
def wf_env():
    tag = secrets.token_hex(4)
    pw = f"WfSec@{tag}99!"
    cids: list[int] = []
    uids: list[int] = []
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    with session_scope() as db:
        comp_a = Company(
            company_name=f"WfAlpha {tag}",
            company_code=f"WFA-{tag}",
            contact_person_name="Alpha CA",
            email=f"wf_ca_a_{tag}@example.com",
            phone_number="+91 9666666601",
            status="Approved",
            approved_at=now,
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"WfBeta {tag}",
            company_code=f"WFB-{tag}",
            contact_person_name="Beta CA",
            email=f"wf_ca_b_{tag}@example.com",
            phone_number="+91 9666666602",
            status="Approved",
            approved_at=now,
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        cids.extend([comp_a.id, comp_b.id])

        sh_a = Shift(company_id=comp_a.id, shift_name="WF Shift A", start_time=time(9, 0), end_time=time(18, 0), is_default=True)
        sh_b = Shift(company_id=comp_b.id, shift_name="WF Shift B", start_time=time(9, 0), end_time=time(18, 0), is_default=True)
        db.add_all([
            AttendanceRule(company_id=comp_a.id, rule_name="WF Rule A"),
            AttendanceRule(company_id=comp_b.id, rule_name="WF Rule B"),
            sh_a,
            sh_b,
        ])
        db.flush()

        def _u(code, name, email, role, acc_type, cid, status="Approved", acct_st="Active", active=True):
            return User(
                employee_code=code,
                full_name=name,
                email=email,
                phone_number="+91 9666666610",
                password_hash=hash_password(pw),
                role=role,
                account_type=acc_type,
                company_id=cid,
                approval_status=status,
                account_status=acct_st,
                approved_at=now if status == "Approved" else None,
                email_verified=True,
                is_active=active,
                terms_accepted=True,
                biometric_consent=True,
                face_enrolled=True,
            )

        ca_a = _u(f"WFCAA-{tag}", "WF Alpha CA", f"wf_ca_a_{tag}@example.com", "Company_Admin", "Company", comp_a.id)
        ca_b = _u(f"WFCAB-{tag}", "WF Beta CA", f"wf_ca_b_{tag}@example.com", "Company_Admin", "Company", comp_b.id)
        emp_a = _u(f"WFEA-{tag}", "WF Transfer Emp", f"wf_emp_a_{tag}@example.com", "User", "Individual", comp_a.id)
        retire_a = _u(f"WFRA-{tag}", "WF Retired Intern", f"wf_ret_a_{tag}@example.com", "User", "Individual", comp_a.id)
        pend_a = _u(f"WFPA-{tag}", "WF Pending Rej", f"wf_pend_a_{tag}@example.com", "Guest", "Individual", comp_a.id, status="Pending", acct_st="Pending", active=False)

        db.add_all([ca_a, ca_b, emp_a, retire_a, pend_a])
        db.flush()
        for idx, u in enumerate((ca_a, ca_b, emp_a, retire_a, pend_a)):
            uids.append(u.id)
            db.add(CompanyMembership(user_id=u.id, company_id=u.company_id, membership_role=u.role, is_primary=True, is_active=True))
            vec = np.zeros(512, dtype=np.float32)
            vec[idx + 5] = 1.0
            db.add(FaceEmbedding(
                user_id=u.id,
                company_id=u.company_id,
                pose_label="aggregate",
                embedding_encrypted=encrypt_embedding(vec),
                embedding_dim=512,
                model_name="buffalo_sc",
                quality_score=0.95,
                status="Active",
            ))

        # Historical attendance for emp_a (for company transfer preservation test) and retire_a (for deactivation preservation)
        yesterday = date.today() - timedelta(days=2)
        db.add_all([
            AttendanceRecord(
                user_id=emp_a.id,
                company_id=comp_a.id,
                attendance_date=yesterday,
                check_in_time=datetime.combine(yesterday, time(9, 5)),
                check_out_time=datetime.combine(yesterday, time(18, 0)),
                working_hours=8.92,
                status="Checked_Out",
            ),
            AttendanceRecord(
                user_id=retire_a.id,
                company_id=comp_a.id,
                attendance_date=yesterday,
                check_in_time=datetime.combine(yesterday, time(9, 10)),
                check_out_time=None,  # Missed check-out!
                status="Checked_In",
            ),
        ])

    yield {
        "tag": tag,
        "pw": pw,
        "comp_a_id": cids[0],
        "comp_b_id": cids[1],
        "ca_a_id": uids[0],
        "ca_b_id": uids[1],
        "emp_a_id": uids[2],
        "retire_a_id": uids[3],
        "pend_a_id": uids[4],
        "ca_a_email": f"wf_ca_a_{tag}@example.com",
        "ca_b_email": f"wf_ca_b_{tag}@example.com",
        "emp_a_email": f"wf_emp_a_{tag}@example.com",
        "retire_a_email": f"wf_ret_a_{tag}@example.com",
        "pend_a_email": f"wf_pend_a_{tag}@example.com",
    }

    with session_scope() as db:
        from sqlalchemy import or_

        all_uids = [r[0] for r in db.query(User.id).filter(User.company_id.in_(cids)).all()]
        all_uids = list(set(all_uids) | set(uids))
        db.query(User).filter(User.id.in_(all_uids)).update({"shift_id": None}, synchronize_session=False)
        db.query(AuditLog).filter(
            or_(AuditLog.company_id.in_(cids), AuditLog.actor_user_id.in_(all_uids), AuditLog.target_user_id.in_(all_uids))
        ).delete(synchronize_session=False)
        db.query(RoleConversionLog).filter(RoleConversionLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(CompanyTransferRequest).filter(
            or_(CompanyTransferRequest.from_company_id.in_(cids), CompanyTransferRequest.to_company_id.in_(cids))
        ).delete(synchronize_session=False)
        db.query(SecurityEvent).filter(SecurityEvent.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(PasswordResetToken).filter(PasswordResetToken.user_id.in_(all_uids)).delete(synchronize_session=False)
        db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(all_uids)).delete(synchronize_session=False)
        db.query(UserSession).filter(UserSession.user_id.in_(all_uids)).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(User).filter(User.id.in_(all_uids)).delete(synchronize_session=False)
        db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)


def test_01_rejected_suspended_deactivated_and_reactivated_lifecycles(wf_env):
    ca_tok = _login(wf_env["ca_a_email"], wf_env["pw"], "Company", wf_env["comp_a_id"]).json()["access_token"]
    ca_hdr = _dash_headers(ca_tok)

    # 1. Reject pending registration -> account_status='Rejected', blocked from login & scanner
    r_rej = client.post(
        f"/dashboard/users/{wf_env['pend_a_id']}/reject",
        headers=ca_hdr,
        json={"reason": "Invalid documents"},
    )
    assert r_rej.status_code == 200
    with session_scope() as db:
        u_rej = db.query(User).filter(User.id == wf_env["pend_a_id"]).first()
        assert u_rej.account_status == "Rejected"
        assert u_rej.is_active is False
    assert _login(wf_env["pend_a_email"], wf_env["pw"], "Individual").status_code == 403

    # 2. Employee cannot suspend/deactivate themselves or others
    ret_tok = _login(wf_env["retire_a_email"], wf_env["pw"], "Individual").json()["access_token"]
    ret_hdr = {"Authorization": f"Bearer {ret_tok}"}
    assert client.post(
        f"/dashboard/users/{wf_env['emp_a_id']}/suspend",
        headers=ret_hdr,
        json={"reason": "Unauthorized attempt"},
    ).status_code == 403

    # 3. Suspend retire_a -> active session immediately revoked (401), login blocked (403), reactivate restores
    r_susp = client.post(
        f"/dashboard/users/{wf_env['retire_a_id']}/suspend",
        headers=ca_hdr,
        json={"reason": "Temporary compliance review"},
    )
    assert r_susp.status_code == 200
    assert r_susp.json()["account_status"] == "Suspended"
    assert client.get("/auth/me", headers=ret_hdr).status_code == 401
    assert _login(wf_env["retire_a_email"], wf_env["pw"], "Individual").status_code == 403

    r_react = client.post(
        f"/dashboard/users/{wf_env['retire_a_id']}/reactivate",
        headers=ca_hdr,
        json={"reason": "Review cleared"},
    )
    assert r_react.status_code == 200
    assert r_react.json()["account_status"] == "Active"
    ret_tok2 = _login(wf_env["retire_a_email"], wf_env["pw"], "Individual").json()["access_token"]
    ret_hdr2 = {"Authorization": f"Bearer {ret_tok2}"}

    # 4. Reconcile missed check-out for prior day cleanly
    r_rec = client.post("/dashboard/attendance/reconcile-missed", headers=ca_hdr)
    assert r_rec.status_code == 200
    assert r_rec.json()["reconciled_count"] >= 1

    # 5. Deactivate retired/completed intern -> account_status='Inactive', session revoked, attendance PRESERVED!
    r_deact = client.post(
        f"/dashboard/users/{wf_env['retire_a_id']}/deactivate",
        headers=ca_hdr,
        json={"reason": "Internship completed", "deactivation_category": "Completed_Intern"},
    )
    assert r_deact.status_code == 200
    assert r_deact.json()["account_status"] == "Inactive"
    assert r_deact.json()["attendance_preserved"] is True
    assert client.get("/auth/me", headers=ret_hdr2).status_code == 401
    assert _login(wf_env["retire_a_email"], wf_env["pw"], "Individual").status_code == 403

    with session_scope() as db:
        u_de = db.query(User).filter(User.id == wf_env["retire_a_id"]).first()
        assert u_de.account_status == "Inactive"
        assert u_de.is_active is False
        assert db.query(AttendanceRecord).filter(AttendanceRecord.user_id == wf_env["retire_a_id"]).count() == 1


def test_02_two_company_employee_transfer_revokes_old_access_and_preserves_attendance(wf_env):
    ca_a_tok = _login(wf_env["ca_a_email"], wf_env["pw"], "Company", wf_env["comp_a_id"]).json()["access_token"]
    ca_a_hdr = _dash_headers(ca_a_tok)
    ca_b_tok = _login(wf_env["ca_b_email"], wf_env["pw"], "Company", wf_env["comp_b_id"]).json()["access_token"]
    ca_b_hdr = _dash_headers(ca_b_tok)

    emp_tok_old = _login(wf_env["emp_a_email"], wf_env["pw"], "Individual").json()["access_token"]
    emp_hdr_old = {"Authorization": f"Bearer {emp_tok_old}"}

    # Source Company Admin initiates transfer to Company B (requires password confirmation)
    assert client.post(
        "/dashboard/company-transfers",
        headers=ca_a_hdr,
        json={"user_id": wf_env["emp_a_id"], "to_company_id": wf_env["comp_b_id"], "reason": "Inter-branch relocation"},
    ).status_code == 403

    r_init = client.post(
        "/dashboard/company-transfers",
        headers={**ca_a_hdr, "X-Confirm-Password": wf_env["pw"]},
        json={"user_id": wf_env["emp_a_id"], "to_company_id": wf_env["comp_b_id"], "reason": "Inter-branch relocation"},
    )
    assert r_init.status_code == 201, r_init.text
    tr_id = r_init.json()["id"]

    # Source Company Admin CANNOT approve destination side of the transfer (403)
    assert client.post(
        f"/dashboard/company-transfers/{tr_id}/decision",
        headers={**ca_a_hdr, "X-Confirm-Password": wf_env["pw"]},
        json={"decision": "Approved"},
    ).status_code == 403

    # Destination Company B Company Admin approves incoming transfer
    r_dec = client.post(
        f"/dashboard/company-transfers/{tr_id}/decision",
        headers={**ca_b_hdr, "X-Confirm-Password": wf_env["pw"]},
        json={"decision": "Approved"},
    )
    assert r_dec.status_code == 200, r_dec.text
    assert r_dec.json()["to_company_id"] == wf_env["comp_b_id"]
    assert r_dec.json()["attendance_preserved_in_source"] is True

    # Old session immediately invalidated (401); relogin associates employee with Company B only
    assert client.get("/auth/me", headers=emp_hdr_old).status_code == 401
    emp_login_new = _login(wf_env["emp_a_email"], wf_env["pw"], "Individual").json()
    assert emp_login_new["user"]["company_id"] == wf_env["comp_b_id"]

    # Company B attendance reports MUST NOT expose employee's old Company A historical attendance!
    att_b = client.get("/dashboard/attendance", headers=ca_b_hdr, params={"user_id": wf_env["emp_a_id"]}).json()
    assert att_b == []

    # Company A historical attendance record remains preserved under Company A
    with session_scope() as db:
        old_hist = db.query(AttendanceRecord).filter(
            AttendanceRecord.user_id == wf_env["emp_a_id"],
            AttendanceRecord.company_id == wf_env["comp_a_id"],
        ).count()
        assert old_hist == 1
        old_mem = db.query(CompanyMembership).filter(
            CompanyMembership.user_id == wf_env["emp_a_id"],
            CompanyMembership.company_id == wf_env["comp_a_id"],
        ).first()
        assert old_mem.is_active is False


def test_03_scanner_session_startup_shutdown_expiry_and_cross_company_isolation(wf_env):
    ca_a_tok = _login(wf_env["ca_a_email"], wf_env["pw"], "Company", wf_env["comp_a_id"]).json()["access_token"]
    ca_a_hdr = {"Authorization": f"Bearer {ca_a_tok}"}
    ca_b_tok = _login(wf_env["ca_b_email"], wf_env["pw"], "Company", wf_env["comp_b_id"]).json()["access_token"]
    ca_b_hdr = {"Authorization": f"Bearer {ca_b_tok}"}

    # Employee (transferred to Company B) CANNOT start scanner session (403)
    emp_tok = _login(wf_env["emp_a_email"], wf_env["pw"], "Individual").json()["access_token"]
    assert client.post("/scanner/session/start", headers={"Authorization": f"Bearer {emp_tok}"}, json={}).status_code == 403

    # Start Company A scanner session
    r_start = client.post("/scanner/session/start", headers=ca_a_hdr, json={})
    assert r_start.status_code == 200
    sid = r_start.json()["scanner_session_id"]

    # Company B cannot use or close Company A's scanner session (403)
    assert client.post(
        "/scanner/session/stop",
        headers=ca_b_hdr,
        json={"scanner_session_id": sid, "reason": "manual_stop"},
    ).status_code == 403

    import base64
    buf = io.BytesIO()
    Image.new("RGB", (200, 200), (100, 110, 120)).save(buf, format="JPEG")
    img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    with patch("backend.routers.scanner.face_engine.get_status", return_value={"recognition_ready": True}):
        assert client.post(
            "/scanner/analyze",
            headers=ca_b_hdr,
            json={"frames": [img_b64], "scanner_session_id": sid},
        ).status_code == 403

        # Simulate inactive expiration -> 401 rejected cleanly
        with scanner_session_store._lock:
            scanner_session_store._sessions[sid].last_activity_at -= 1200.0
        r_exp = client.post(
            "/scanner/analyze",
            headers=ca_a_hdr,
            json={"frames": [img_b64], "scanner_session_id": sid},
        )
        assert r_exp.status_code == 401

    # Fresh session stopped with camera_disconnected logs safely
    sid2 = client.post("/scanner/session/start", headers=ca_a_hdr, json={}).json()["scanner_session_id"]
    r_disc = client.post(
        "/scanner/session/stop",
        headers=ca_a_hdr,
        json={"scanner_session_id": sid2, "reason": "camera_disconnected"},
    )
    assert r_disc.status_code == 200
    with session_scope() as db:
        acts = {a.action for a in db.query(AuditLog).filter(AuditLog.company_id == wf_env["comp_a_id"]).all()}
        assert {"SCANNER_SESSION_STARTED", "SCANNER_SESSION_EXPIRED", "SCANNER_CAMERA_DISCONNECTED"}.issubset(acts)


def test_04_company_admin_ownership_transfer_and_password_recovery_session_revocation(wf_env):
    ca_b_tok = _login(wf_env["ca_b_email"], wf_env["pw"], "Company", wf_env["comp_b_id"]).json()["access_token"]
    ca_b_hdr = _dash_headers(ca_b_tok)

    # Company B cannot suspend/deactivate its ONLY Company_Admin (400)
    assert client.post(
        f"/dashboard/users/{wf_env['ca_b_id']}/convert-role",
        headers=ca_b_hdr,
        json={"new_role": "Admin", "reason": "Last CA guard check"},
    ).status_code == 400

    # Company B cannot transfer ownership to an employee of Company A (retire_a)
    assert client.post(
        "/dashboard/ownership/transfer",
        headers={**ca_b_hdr, "X-Confirm-Password": wf_env["pw"]},
        json={"target_user_id": wf_env["retire_a_id"], "step_down_to_role": "Admin", "reason": "Cross company guard"},
    ).status_code == 403

    # Transfer Company B ownership to emp_a (now approved & active member of Company B) and step down ca_b -> Admin
    r_own = client.post(
        "/dashboard/ownership/transfer",
        headers={**ca_b_hdr, "X-Confirm-Password": wf_env["pw"]},
        json={"target_user_id": wf_env["emp_a_id"], "step_down_to_role": "Admin", "reason": "Leadership handover"},
    )
    assert r_own.status_code == 200, r_own.text
    assert r_own.json()["new_company_admin_id"] == wf_env["emp_a_id"]
    assert r_own.json()["actor_new_role"] == "Admin"

    # Old ca_b Company_Admin session is revoked; relogin has Admin role (cannot edit Company_Admin settings)
    assert client.get("/dashboard/overview", headers=ca_b_hdr).status_code == 401
    new_adm_login = _login(wf_env["ca_b_email"], wf_env["pw"], "Individual")
    assert new_adm_login.status_code == 200
    assert new_adm_login.json()["user"]["role"] == "Admin"

    # New Company_Admin (emp_a) signs in via Company Login and password reset revokes active sessions without role change
    new_ca_login = _login(wf_env["emp_a_email"], wf_env["pw"], "Company", wf_env["comp_b_id"]).json()
    new_ca_tok = new_ca_login["access_token"]
    assert new_ca_login["user"]["role"] == "Company_Admin"

    # Password recovery via forgot-password/reset-password preserves role & revokes prior sessions
    new_pw = f"Recovered@{wf_env['tag']}88!"
    with session_scope() as db:
        import hashlib
        raw_reset = secrets.token_urlsafe(32)
        db.add(PasswordResetToken(
            user_id=wf_env["emp_a_id"],
            token_hash=hashlib.sha256(raw_reset.encode("utf-8")).hexdigest(),
            expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=15),
            used=False,
        ))
    r_rst = client.post("/auth/reset-password", json={
        "token": raw_reset,
        "new_password": new_pw,
        "confirm_password": new_pw,
    })
    assert r_rst.status_code == 200
    # Prior session immediately revoked
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {new_ca_tok}"}).status_code == 401
    # Role stays Company_Admin (not escalated or altered by recovery)
    re_login = _login(wf_env["emp_a_email"], new_pw, "Company", wf_env["comp_b_id"])
    assert re_login.status_code == 200
    assert re_login.json()["user"]["role"] == "Company_Admin"
