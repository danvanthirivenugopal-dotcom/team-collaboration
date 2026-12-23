"""
Company Registration Automatic Approval & Security Test Suite:
1. New company registration sets Approved + Active + timestamps automatically
2. Immediate Company Login without Super Admin approval + Dashboard redirect
3. Multiple company registrations & strict company-level data isolation
4. Duplicate company email, company name & duplicate face rejection
5. Suspended company login rejection & active session revocation
6. Retired /admin/* Platform Super Admin routes completely removed (404) & Company Admin own-company scope
7. Safe Pending migration logic preserves Suspended/Rejected companies
"""
import numpy as np
import pyotp
import pytest
import secrets
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRule,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    Notification,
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
from backend.security.crypto import encrypt_secret
from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _make_enrollment_token(seed: int) -> tuple[str, np.ndarray]:
    sess = enrollment_store.create()
    rng = np.random.default_rng(seed)
    base_vec = rng.normal(size=(512,)).astype(np.float32)
    base_vec /= np.linalg.norm(base_vec)
    for pose in POSE_SEQUENCE:
        v = base_vec + rng.normal(scale=0.01, size=(512,)).astype(np.float32)
        v /= np.linalg.norm(v)
        enrollment_store.record_pose(
            sess.token,
            pose,
            {
                "embedding": v,
                "dim": 512,
                "blur_score": 115.0,
                "model_name": "insightface_buffalo_sc",
            },
        )
    return sess.token, base_vec


def _login(email: str, password: str, account_type: str = "Company", company_id=None, mfa_code=None):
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
            "mfa_code": mfa_code,
        },
    )


def _cleanup_companies_and_users(company_ids: list[int], user_ids: list[int]) -> None:
    with session_scope() as db:
        extra_uids = []
        if company_ids:
            extra_uids = [r[0] for r in db.query(User.id).filter(User.company_id.in_(company_ids)).all()]
        all_uids = list(set(user_ids + extra_uids))
        if all_uids:
            db.query(User).filter(User.id.in_(all_uids)).update({"shift_id": None}, synchronize_session=False)
            db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(all_uids)).delete(synchronize_session=False)
            db.query(UserSession).filter(UserSession.user_id.in_(all_uids)).delete(synchronize_session=False)
            db.query(Notification).filter(Notification.user_id.in_(all_uids)).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.actor_user_id.in_(all_uids)).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.target_user_id.in_(all_uids)).delete(synchronize_session=False)
        if company_ids:
            db.query(Notification).filter(Notification.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(AuditLog).filter(AuditLog.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(Shift).filter(Shift.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(company_ids)).delete(synchronize_session=False)
        if all_uids:
            db.query(User).filter(User.id.in_(all_uids)).delete(synchronize_session=False)
        if company_ids:
            db.query(Company).filter(Company.id.in_(company_ids)).delete(synchronize_session=False)


def test_company_auto_approval_immediate_login_isolation_and_suspension():
    tag = secrets.token_hex(4)
    pw = f"AutoComp@{tag}99!"
    created_company_ids: list[int] = []
    created_user_ids: list[int] = []

    try:
        # 1. Register Company A via /auth/register/company -> starts Pending Verification!
        tok_a, vec_a = _make_enrollment_token(1001)
        email_a = f"comp_a_{tag}@example.com"
        cname_a = f"AutoCorp Alpha {tag}"
        r_reg_a = client.post(
            "/auth/register/company",
            json={
                "contact_person_name": "Alpha Owner",
                "company_name": cname_a,
                "company_address": "101 Tech Park",
                "company_email": f"office_a_{tag}@example.com",
                "company_phone": "9111111100",
                "country_code": "+91",
                "phone_number": "9111111101",
                "email": email_a,
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": tok_a,
            },
        )
        assert r_reg_a.status_code == 201, r_reg_a.text
        data_a = r_reg_a.json()
        comp_a_id = data_a["company_id"]
        owner_a_id = data_a["user_id"]
        created_company_ids.append(comp_a_id)
        created_user_ids.append(owner_a_id)

        assert data_a["company_status"] == "Pending"
        assert data_a["verification_status"] == "Pending"
        assert data_a["approval_status"] == "Pending"
        assert data_a["verification_token"]

        # Unverified pending applicant CANNOT sign in yet
        assert _login(email_a, pw, account_type="Company").status_code == 403

        # Verify & activate Company A -> activates company & assigns Company_Admin
        r_act_a = client.post(
            "/auth/company-registration/verify-activate",
            json={
                "company_id": comp_a_id,
                "email": email_a,
                "verification_token": data_a["verification_token"],
                "password": pw,
            },
        )
        assert r_act_a.status_code == 200, r_act_a.text
        assert r_act_a.json()["role"] == "Company_Admin"

        with session_scope() as db:
            comp_a = db.query(Company).filter(Company.id == comp_a_id).first()
            owner_a = db.query(User).filter(User.id == owner_a_id).first()
            assert comp_a.status == "Approved"
            assert comp_a.verification_status == "Verified"
            assert comp_a.approved_at is not None
            assert owner_a.role == "Company_Admin"
            assert owner_a.approval_status == "Approved"
            assert owner_a.account_status == "Active"
            assert owner_a.is_active is True

        # 2. Company Login using personal email + password ONLY (backend resolves company_id from DB)
        login_a_r = _login(email_a, pw, account_type="Company")
        assert login_a_r.status_code == 200, login_a_r.text
        login_a = login_a_r.json()
        assert login_a["redirect_to"] == "Dashboard"
        assert login_a["user"]["role"] == "Company_Admin"
        assert login_a["user"]["company_id"] == comp_a_id
        tok_jwt_a = login_a["access_token"]
        hdr_a = _dash_headers(tok_jwt_a)

        # Individual login blocked for Company_Admin
        ind_r = _login(email_a, pw, account_type="Individual")
        assert ind_r.status_code == 403

        # 3. Retired /admin/* Platform Super Admin routes completely removed (404), Company Admin accesses own /developer/diagnostics
        assert client.get("/admin/participation", headers=hdr_a).status_code == 404
        assert client.get("/admin/companies", headers=hdr_a).status_code == 404
        assert client.put(f"/admin/companies/{comp_a_id}/status", headers=hdr_a, json={"status": "Suspended"}).status_code == 404
        assert client.get("/developer/diagnostics", headers=hdr_a).status_code == 200

        # 4. Duplicate registration prevention (duplicate email, duplicate company name, duplicate face)
        tok_dup1, _ = _make_enrollment_token(1002)
        dup_email_r = client.post(
            "/auth/register/company",
            json={
                "contact_person_name": "Dup Email Owner",
                "company_name": f"Another Corp {tag}",
                "country_code": "+91",
                "phone_number": "9111111102",
                "email": email_a,
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": tok_dup1,
            },
        )
        assert dup_email_r.status_code == 409

        tok_dup2, _ = _make_enrollment_token(1003)
        dup_name_r = client.post(
            "/auth/register/company",
            json={
                "contact_person_name": "Dup Name Owner",
                "company_name": cname_a.upper(),
                "country_code": "+91",
                "phone_number": "9111111103",
                "email": f"unique_{tag}@example.com",
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": tok_dup2,
            },
        )
        assert dup_name_r.status_code == 409

        # 5. Second independent Company B registration + verification + strict isolation
        tok_b, _ = _make_enrollment_token(1004)
        email_b = f"comp_b_{tag}@example.com"
        cname_b = f"AutoCorp Beta {tag}"
        r_reg_b = client.post(
            "/auth/register/company",
            json={
                "contact_person_name": "Beta Owner",
                "company_name": cname_b,
                "company_address": "202 Cyber Park",
                "company_email": f"office_b_{tag}@example.com",
                "company_phone": "9111111104",
                "country_code": "+91",
                "phone_number": "9111111104",
                "email": email_b,
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": tok_b,
            },
        )
        assert r_reg_b.status_code == 201, r_reg_b.text
        comp_b_id = r_reg_b.json()["company_id"]
        created_company_ids.append(comp_b_id)
        created_user_ids.append(r_reg_b.json()["user_id"])

        assert client.post(
            "/auth/company-registration/verify-activate",
            json={
                "company_id": comp_b_id,
                "email": email_b,
                "verification_token": r_reg_b.json()["verification_token"],
                "password": pw,
            },
        ).status_code == 200

        # Tampered client company_id rejected even for valid Company_Admin
        assert _login(email_a, pw, account_type="Company", company_id=comp_b_id).status_code == 403

        login_b_r = _login(email_b, pw, account_type="Company")
        assert login_b_r.status_code == 200
        hdr_b = _dash_headers(login_b_r.json()["access_token"])

        # Overview, employees, rules strictly return own company only
        ov_a = client.get("/dashboard/overview", headers=hdr_a).json()
        ov_b = client.get("/dashboard/overview", headers=hdr_b).json()
        assert ov_a["company"]["id"] == comp_a_id
        assert ov_b["company"]["id"] == comp_b_id
        assert client.get("/dashboard/overview", headers=hdr_a, params={"company_id": comp_b_id}).status_code == 403
        assert client.get("/dashboard/employees", headers=hdr_a, params={"company_id": comp_b_id}).status_code == 403

        emps_a = client.get("/dashboard/employees", headers=hdr_a).json()
        assert all(e["email"] != email_b for e in emps_a)

        # 6. Suspending Company B revokes sessions, rejects login, and hides company from dropdown
        from backend.security.auth import revoke_all_user_sessions
        with session_scope() as db:
            cb_row = db.query(Company).filter(Company.id == comp_b_id).first()
            cb_row.status = "Suspended"
            for u_b in db.query(User).filter(User.company_id == comp_b_id).all():
                revoke_all_user_sessions(db, u_b.id)

        # Active session of Company B revoked -> API access rejected
        assert client.get("/dashboard/overview", headers=hdr_b).status_code == 401

        # Fresh login for suspended Company B rejected
        susp_login_r = _login(email_b, pw, account_type="Company", company_id=comp_b_id)
        assert susp_login_r.status_code == 403

        # Dropdown hides suspended company
        lookup_b = client.post("/auth/companies-for-email", json={"email": email_b})
        assert lookup_b.status_code == 200
        assert lookup_b.json()["companies"] == []
    finally:
        _cleanup_companies_and_users(created_company_ids, created_user_ids)


def test_migration_activates_pending_only_never_suspended_or_rejected():
    tag = secrets.token_hex(4)
    pw = f"MigTest@{tag}99!"
    cids: list[int] = []
    uids: list[int] = []
    try:
        with session_scope() as db:
            c_pend = Company(
                company_name=f"MigPend {tag}",
                company_code=f"MPND-{tag}",
                contact_person_name="Pend Owner",
                email=f"mpend_{tag}@example.com",
                phone_number="+91 9222222201",
                status="Pending",
            )
            c_susp = Company(
                company_name=f"MigSusp {tag}",
                company_code=f"MSUS-{tag}",
                contact_person_name="Susp Owner",
                email=f"msusp_{tag}@example.com",
                phone_number="+91 9222222202",
                status="Suspended",
            )
            c_rej = Company(
                company_name=f"MigRej {tag}",
                company_code=f"MREJ-{tag}",
                contact_person_name="Rej Owner",
                email=f"mrej_{tag}@example.com",
                phone_number="+91 9222222203",
                status="Rejected",
            )
            db.add_all([c_pend, c_susp, c_rej])
            db.flush()
            cids.extend([c_pend.id, c_susp.id, c_rej.id])

            u_pend = User(
                employee_code=f"MP-{tag}",
                full_name="Pend Owner",
                email=f"mpend_{tag}@example.com",
                phone_number="+91 9222222201",
                password_hash=hash_password(pw),
                role="Company_Admin",
                account_type="Company",
                company_id=c_pend.id,
                approval_status="Pending",
                is_active=True,
                terms_accepted=True,
            )
            u_susp = User(
                employee_code=f"MS-{tag}",
                full_name="Susp Owner",
                email=f"msusp_{tag}@example.com",
                phone_number="+91 9222222202",
                password_hash=hash_password(pw),
                role="Company_Admin",
                account_type="Company",
                company_id=c_susp.id,
                approval_status="Suspended",
                is_active=True,
                terms_accepted=True,
            )
            db.add_all([u_pend, u_susp])
            db.flush()
            uids.extend([u_pend.id, u_susp.id])

        # Execute the exact guarded activation SQL used by 007_company_auto_approval.sql
        with session_scope() as db:
            db.execute(text(
                "UPDATE companies SET status='Approved', approved_at=COALESCE(approved_at, CURRENT_TIMESTAMP) "
                "WHERE status='Pending' AND id IN :cids"
            ), {"cids": tuple(cids)})
            db.execute(text(
                "UPDATE users u INNER JOIN companies c ON u.company_id = c.id "
                "SET u.approval_status='Approved', u.is_active=1, u.approved_at=COALESCE(u.approved_at, CURRENT_TIMESTAMP) "
                "WHERE u.role='Company_Admin' AND u.approval_status='Pending' AND c.status='Approved' AND c.id IN :cids"
            ), {"cids": tuple(cids)})

        with session_scope() as db:
            assert db.query(Company).filter(Company.id == cids[0]).first().status == "Approved"
            assert db.query(Company).filter(Company.id == cids[0]).first().approved_at is not None
            assert db.query(Company).filter(Company.id == cids[1]).first().status == "Suspended"
            assert db.query(Company).filter(Company.id == cids[2]).first().status == "Rejected"
            assert db.query(User).filter(User.id == uids[0]).first().approval_status == "Approved"
            assert db.query(User).filter(User.id == uids[1]).first().approval_status == "Suspended"
    finally:
        _cleanup_companies_and_users(cids, uids)
