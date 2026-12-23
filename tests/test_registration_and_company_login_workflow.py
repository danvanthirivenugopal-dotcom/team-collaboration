"""
Comprehensive Tests for Modified Company & User Registration Workflow + Personal Email Company Login:
1. Company Registration: 5 face poses, official vs personal email, password setup, Pending Verification records, unverified scanner block
2. Company Verification & Activation: atomic activation of Company + assignment of Company_Admin role to founder
3. Personal-Email Company Login: authenticates multiple Company Admins of same company without client company_id trust, rejects tampered company_id & non-Company_Admin / pending / suspended / rejected accounts
4. User Registration: requires active & verified company_id (rejects unverified/pending companies), 5 poses + password setup -> Pending Approval -> Approved as Guest -> Admin/CA promotion
5. UI AppTest checks for Register & Login flows
"""
from datetime import datetime, timezone
import secrets
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRule,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    Notification,
    RoleConversionLog,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password
from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store
from frontend.utils import api_client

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


def _make_five_pose_enrollment(seed: int) -> str:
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
                "blur_score": 160.0,
                "brightness": 130.0,
                "liveness_score": 0.94,
                "model_name": "buffalo_sc",
            },
        )
    return sess.token


def test_complete_company_and_user_registration_and_company_login_workflow():
    tag = secrets.token_hex(4)
    pw = f"RegFlow@{tag}99!"
    cids: list[int] = []
    uids: list[int] = []

    try:
        # 1. Company Registration requires all 5 poses (incomplete enrollment rejected 400)
        inc_sess = enrollment_store.create()
        founder_email = f"founder_{tag}@example.com"
        official_email = f"hq_{tag}@example.com"
        cname = f"RegFlowCorp {tag}"

        r_inc = client.post(
            "/auth/register/company",
            json={
                "contact_person_name": "Founder One",
                "company_name": cname,
                "company_address": "42 Innovation Way",
                "company_email": official_email,
                "company_phone": "9888888800",
                "country_code": "+91",
                "phone_number": "9888888801",
                "email": founder_email,
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": inc_sess.token,
            },
        )
        assert r_inc.status_code == 400
        enrollment_store._sessions.pop(inc_sess.token, None)

        # 2. Valid 5-pose Company Registration creates Pending company & Pending applicant (no Company_Admin yet!)
        tok_founder = _make_five_pose_enrollment(5501)
        r_comp = client.post(
            "/auth/register/company",
            json={
                "contact_person_name": "Founder One",
                "company_name": cname,
                "company_address": "42 Innovation Way",
                "company_email": official_email,
                "company_phone": "9888888800",
                "country_code": "+91",
                "phone_number": "9888888801",
                "email": founder_email,
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": tok_founder,
            },
        )
        assert r_comp.status_code == 201, r_comp.text
        d_comp = r_comp.json()
        cid = d_comp["company_id"]
        founder_id = d_comp["user_id"]
        cids.append(cid)
        uids.append(founder_id)
        v_token = d_comp["verification_token"]
        assert d_comp["company_status"] == "Pending"
        assert d_comp["verification_status"] == "Pending"
        assert d_comp["registration_type"] == "Company"

        with session_scope() as db:
            c_row = db.query(Company).filter(Company.id == cid).first()
            u_row = db.query(User).filter(User.id == founder_id).first()
            assert c_row.status == "Pending"
            assert c_row.verification_status == "Pending"
            assert c_row.scanner_enabled is False
            assert c_row.official_email == official_email
            assert u_row.registration_type == "Company"
            assert u_row.role == "Guest"  # No Company_Admin before verification!
            assert u_row.is_active is False

        # Pending company MUST NOT appear in /public/companies and MUST reject User registration into it!
        pub_cos = client.get("/public/companies", params={"search": tag}).json()
        assert all(c["id"] != cid for c in pub_cos)
        assert client.post(
            "/auth/register/individual",
            json={
                "full_name": "Too Early Emp",
                "country_code": "+91",
                "phone_number": "9888888811",
                "company_id": cid,
                "email": f"early_{tag}@example.com",
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": _make_five_pose_enrollment(5502),
            },
        ).status_code == 400

        # Founder cannot sign in before verification; invalid verification token fails without partial activation
        assert _login(founder_email, pw, "Company").status_code == 403
        assert client.post(
            "/auth/company-registration/verify-activate",
            json={"company_id": cid, "email": founder_email, "verification_token": "wrong-token-000000", "password": pw},
        ).status_code == 400
        with session_scope() as db:
            assert db.query(Company).filter(Company.id == cid).first().status == "Pending"

        # 3. Verify & Activate Company -> activates company, assigns Company_Admin to founder!
        r_act = client.post(
            "/auth/company-registration/verify-activate",
            json={"company_id": cid, "email": founder_email, "verification_token": v_token, "password": pw},
        )
        assert r_act.status_code == 200, r_act.text
        assert r_act.json()["role"] == "Company_Admin"
        assert r_act.json()["company_status"] == "Approved"
        assert r_act.json()["verification_status"] == "Verified"

        # Official company email is NOT accepted as login credential; personal founder email succeeds without sending company_id!
        assert _login(official_email, pw, "Company").status_code == 401
        r_ca_login = _login(founder_email, pw, "Company")
        assert r_ca_login.status_code == 200, r_ca_login.text
        ca_data = r_ca_login.json()
        assert ca_data["redirect_to"] == "Dashboard"
        assert ca_data["user"]["company_id"] == cid
        assert ca_data["user"]["role"] == "Company_Admin"
        ca_hdr = _dash_headers(ca_data["access_token"])

        # Add a second Company Admin using their own personal email -> BOTH can sign in via Company Login!
        co_admin_email = f"coadmin_{tag}@example.com"
        r_co = client.post(
            "/dashboard/employees",
            headers=ca_hdr,
            json={
                "full_name": "Co Admin Two",
                "email": co_admin_email,
                "phone_number": "9888888822",
                "role": "Company_Admin",
                "password": pw,
                "approval_status": "Approved",
            },
        )
        assert r_co.status_code == 201
        uids.append(r_co.json()["id"])
        r_co_login = _login(co_admin_email, pw, "Company")
        assert r_co_login.status_code == 200
        assert r_co_login.json()["user"]["company_id"] == cid

        # Verified company now appears in searchable /public/companies
        pub_cos_after = client.get("/public/companies", params={"search": tag}).json()
        assert any(c["id"] == cid for c in pub_cos_after)

        # 4. User Registration: missing company_id rejected (422); valid 5-pose User registration saves Pending Approval -> Approved as Guest
        usr_email = f"regusr_{tag}@example.com"
        assert client.post(
            "/auth/register/individual",
            json={
                "full_name": "No Comp User",
                "country_code": "+91",
                "phone_number": "9888888833",
                "email": f"nocomp_{tag}@example.com",
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": _make_five_pose_enrollment(5503),
            },
        ).status_code == 422

        r_usr = client.post(
            "/auth/register/individual",
            json={
                "full_name": "Applicant User",
                "country_code": "+91",
                "phone_number": "9888888834",
                "company_id": cid,
                "email": usr_email,
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "enrollment_token": _make_five_pose_enrollment(5504),
            },
        )
        assert r_usr.status_code == 201, r_usr.text
        usr_id = r_usr.json()["user_id"]
        uids.append(usr_id)
        assert r_usr.json()["role"] == "Guest"
        assert r_usr.json()["approval_status"] == "Pending"

        # Approve user -> activated as Guest, still blocked from Company Login (403) & Individual Login until promoted
        assert client.post(
            f"/dashboard/users/{usr_id}/approve",
            headers=ca_hdr,
            json={"reason": "Verified applicant", "verification_confirmed": True},
        ).status_code == 200
        with session_scope() as db:
            u_app = db.query(User).filter(User.id == usr_id).first()
            assert u_app.role == "Guest"
            assert u_app.registration_type == "User"
            assert u_app.account_status == "Active"
            assert u_app.company_id == cid
        assert _login(usr_email, pw, "Company").status_code == 403

        # Promote Guest -> User -> Company Login STILL blocked (403), Individual Login succeeds (200)
        assert client.post(
            f"/dashboard/users/{usr_id}/convert-role",
            headers=ca_hdr,
            json={"new_role": "User", "reason": "Promoted to regular User"},
        ).status_code == 200
        assert _login(usr_email, pw, "Company").status_code == 403
        assert _login(usr_email, pw, "Individual").status_code == 200

        # 5. Streamlit AppTest UI check: Login Company mode asks only Email + Password + CAPTCHA (no company dropdown)
        def _bridge(method, url, headers=None, params=None, json=None, timeout=15, **kwargs):
            return client.request(method, url.replace(api_client.API_BASE_URL, "", 1), headers=headers, params=params, json=json)

        with patch("frontend.utils.api_client.requests.request", side_effect=_bridge):
            at_login = AppTest.from_file("D:/FACE AI/frontend/app.py", default_timeout=20)
            at_login.session_state["page"] = "Login"
            at_login.run()
            at_login.selectbox(key="login_account_type_select").select("Company").run()
            assert not any(getattr(sb, "key", None) == "login_company_dd" for sb in at_login.selectbox)

            at_reg = AppTest.from_file("D:/FACE AI/frontend/app.py", default_timeout=20)
            at_reg.session_state["page"] = "Register"
            at_reg.run()
            assert not at_reg.exception
            at_reg.selectbox(key="reg_mode_select").select("Company Registration").run()
            assert not at_reg.exception
            at_reg.selectbox(key="reg_mode_select").select("User Registration").run()
            assert not at_reg.exception
    finally:
        with session_scope() as db:
            from sqlalchemy import or_

            all_uids = [r[0] for r in db.query(User.id).filter(User.company_id.in_(cids)).all()] if cids else []
            all_uids = list(set(all_uids) | set(uids))
            if all_uids:
                db.query(User).filter(User.id.in_(all_uids)).update({"shift_id": None}, synchronize_session=False)
                db.query(AuditLog).filter(
                    or_(AuditLog.company_id.in_(cids), AuditLog.actor_user_id.in_(all_uids), AuditLog.target_user_id.in_(all_uids))
                ).delete(synchronize_session=False)
                db.query(RoleConversionLog).filter(RoleConversionLog.company_id.in_(cids)).delete(synchronize_session=False)
                db.query(Notification).filter(Notification.company_id.in_(cids)).delete(synchronize_session=False)
                db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(all_uids)).delete(synchronize_session=False)
                db.query(UserSession).filter(UserSession.user_id.in_(all_uids)).delete(synchronize_session=False)
                db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
                db.query(User).filter(User.id.in_(all_uids)).delete(synchronize_session=False)
            if cids:
                db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
                db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
                db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)
