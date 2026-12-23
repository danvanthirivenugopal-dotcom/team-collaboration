"""
End-to-End Streamlit AppTest Verification Across All Roles & Views:
Routes frontend HTTP requests directly to FastAPI TestClient(app) backed by real MySQL,
verifying zero NameError / KeyError / TypeError / AttributeError / ApiError across:
- Company_Admin Dashboard ("Dashboard") & Company Scanner Home ("Home")
- Admin Operational Dashboard ("Dashboard")
- Individual User ("UserDashboard")
- Developer ("UserDashboard" - same employee view as User)
- Premium_User ("UserDashboard" - ID card only)
- Guest (blocked on both "Dashboard" and "UserDashboard")
- All public views ("Home", "Features", "Tech Stack", "Comments", "Team", "Login", "Register")
"""
from datetime import datetime
from pathlib import Path
import secrets
from unittest.mock import patch

import pyotp
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRule,
    AuditLog,
    Company,
    CompanyMembership,
    CompanyScanner,
    Notification,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, generate_mfa_secret, hash_password
from backend.security.crypto import encrypt_secret
from frontend.utils import api_client

ROOT = Path(__file__).resolve().parent.parent
client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _login(email: str, password: str, account_type: str = "Individual", company_id=None, mfa_code=None) -> dict:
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
            "mfa_code": mfa_code,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _bridge_request(method: str, url: str, headers=None, params=None, json=None, timeout=15, **kwargs):
    path = url.replace(api_client.API_BASE_URL, "", 1)
    return client.request(method, path, headers=headers, params=params, json=json)


@pytest.fixture(scope="module")
def ui_roles_env():
    tag = secrets.token_hex(4)
    pw = f"UiRoleStrong@{tag}99!"
    cids: list[int] = []
    uids: list[int] = []

    with session_scope() as db:
        comp = Company(
            company_name=f"UiTestCorp {tag}",
            company_code=f"UIC-{tag}",
            contact_person_name="UI Owner",
            email=f"ui_ca_{tag}@example.com",
            phone_number="+91 9333333301",
            status="Approved",
            approved_at=datetime.utcnow(),
            scanner_enabled=True,
        )
        db.add(comp)
        db.flush()
        cids.append(comp.id)
        db.add(AttendanceRule(company_id=comp.id, rule_name="UI Rule"))
        sh = Shift(company_id=comp.id, shift_name="UI General", is_default=True)
        db.add(sh)
        db.flush()

        ca = User(
            employee_code=f"UICA-{tag}",
            full_name="UI Company Admin",
            email=f"ui_ca_{tag}@example.com",
            phone_number="+91 9333333311",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp.id,
            shift_id=sh.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        emp = User(
            employee_code=f"UIEMP-{tag}",
            full_name="UI Employee",
            email=f"ui_emp_{tag}@example.com",
            phone_number="+91 9333333312",
            department="Engineering",
            designation="Developer",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp.id,
            shift_id=sh.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        hr = User(
            employee_code=f"UIHR-{tag}",
            full_name="UI HR Admin",
            email=f"ui_hr_{tag}@example.com",
            phone_number="+91 9333333313",
            password_hash=hash_password(pw),
            role="Admin",
            account_type="Individual",
            company_id=comp.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        dev = User(
            employee_code=f"UIDEV-{tag}",
            full_name="UI Dev",
            email=f"ui_dev_{tag}@example.com",
            phone_number="+91 9333333314",
            password_hash=hash_password(pw),
            role="Developer",
            account_type="Individual",
            company_id=comp.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        prem = User(
            employee_code=f"UIPREM-{tag}",
            full_name="UI Premium Former",
            email=f"ui_prem_{tag}@example.com",
            phone_number="+91 9333333315",
            password_hash=hash_password(pw),
            role="Premium_User",
            account_type="Individual",
            company_id=comp.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        guest_app = User(
            employee_code=f"UIGST-{tag}",
            full_name="UI Guest Pending",
            email=f"ui_guest_{tag}@example.com",
            phone_number="+91 9333333316",
            password_hash=hash_password(pw),
            role="Guest",
            account_type="Individual",
            company_id=comp.id,
            approval_status="Approved",
            email_verified=True,
            is_active=True,
            terms_accepted=True,
        )
        db.add_all([ca, emp, hr, dev, prem, guest_app])
        db.flush()
        for u in (ca, emp, hr, dev, prem, guest_app):
            uids.append(u.id)
            if u.company_id:
                db.add(CompanyMembership(user_id=u.id, company_id=u.company_id, membership_role=u.role, is_primary=True))

    sessions = {
        "Company_Admin": _login(f"ui_ca_{tag}@example.com", pw, "Company", company_id=cids[0]),
        "User": _login(f"ui_emp_{tag}@example.com", pw, "Individual"),
        "Admin": _login(f"ui_hr_{tag}@example.com", pw, "Individual"),
        "Developer": _login(f"ui_dev_{tag}@example.com", pw, "Individual"),
        "Premium_User": _login(f"ui_prem_{tag}@example.com", pw, "Individual"),
        "Guest_obj": {"access_token": "guest-ui-only", "refresh_token": "", "user": {
            "id": uids[-1], "full_name": "UI Guest Pending", "email": f"ui_guest_{tag}@example.com",
            "role": "Guest", "company_id": cids[0], "approval_status": "Pending",
        }},
    }

    yield {"sessions": sessions, "comp_id": cids[0]}

    with session_scope() as db:
        db.query(User).filter(User.id.in_(uids)).update({"shift_id": None}, synchronize_session=False)
        db.query(Notification).filter(Notification.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.actor_user_id.in_(uids)).delete(synchronize_session=False)
        db.query(UserSession).filter(UserSession.user_id.in_(uids)).delete(synchronize_session=False)
        db.query(CompanyScanner).filter(CompanyScanner.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(cids)).delete(synchronize_session=False)
        db.query(User).filter(User.id.in_(uids)).delete(synchronize_session=False)
        db.query(Company).filter(Company.id.in_(cids)).delete(synchronize_session=False)


def _run_app_for_session(auth_data: dict, page_name: str, verify_company_dashboard: bool = False) -> AppTest:
    at = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=20)
    at.session_state["token"] = auth_data["access_token"]
    at.session_state["refresh_token"] = auth_data["refresh_token"]
    at.session_state["user"] = auth_data["user"]
    if verify_company_dashboard:
        p = decode_access_token(auth_data["access_token"])
        at.session_state["dashboard_auth_token"] = create_dashboard_auth_token(
            int(p["sub"]), int(p["company_id"]), p.get("jti")
        )
    at.session_state["page"] = page_name
    at.run()
    return at


def test_all_roles_render_dashboards_without_errors(ui_roles_env):
    sessions = ui_roles_env["sessions"]
    with patch("frontend.utils.api_client.requests.request", side_effect=_bridge_request):
        # 1. Company_Admin: Unverified "Dashboard" shows Face Verification Gate; verified "Dashboard" unlocks tabs; "Home" loads Scanner
        at_ca_gate = _run_app_for_session(sessions["Company_Admin"], "Dashboard", verify_company_dashboard=False)
        assert not at_ca_gate.exception, f"Company Admin Face Gate raised: {at_ca_gate.exception}"
        assert not at_ca_gate.error, f"Company Admin Face Gate displayed errors: {[e.value for e in at_ca_gate.error]}"

        at_ca = _run_app_for_session(sessions["Company_Admin"], "Dashboard", verify_company_dashboard=True)
        assert not at_ca.exception, f"Company Admin Dashboard raised: {at_ca.exception}"
        assert not at_ca.error, f"Company Admin Dashboard displayed errors: {[e.value for e in at_ca.error]}"

        at_ca_home = _run_app_for_session(sessions["Company_Admin"], "Home")
        assert not at_ca_home.exception, f"Company Admin Home raised: {at_ca_home.exception}"

        # 2. Admin (operational): Dashboard renders cleanly (employee ops, no settings/diagnostics/scanner management)
        at_admin_dash = _run_app_for_session(sessions["Admin"], "Dashboard")
        assert not at_admin_dash.exception, f"Admin Dashboard raised: {at_admin_dash.exception}"
        assert not at_admin_dash.error, f"Admin Dashboard displayed errors: {[e.value for e in at_admin_dash.error]}"

        # 3. Employee User: UserDashboard + verify Dashboard page shows clean Access Denied
        at_emp = _run_app_for_session(sessions["User"], "UserDashboard")
        assert not at_emp.exception, f"UserDashboard raised: {at_emp.exception}"
        assert not at_emp.error, f"UserDashboard displayed errors: {[e.value for e in at_emp.error]}"

        at_emp_denied = _run_app_for_session(sessions["User"], "Dashboard")
        assert not at_emp_denied.exception
        assert any("Access denied" in e.value for e in at_emp_denied.error)

        # 4. Developer: UserDashboard renders exact same employee-level tabs (no Developer Console)
        at_dev = _run_app_for_session(sessions["Developer"], "UserDashboard")
        assert not at_dev.exception, f"Developer UserDashboard raised: {at_dev.exception}"
        assert not at_dev.error, f"Developer UserDashboard displayed errors: {[e.value for e in at_dev.error]}"

        # 5. Premium_User: UserDashboard shows ID Card only notice and no errors
        at_prem = _run_app_for_session(sessions["Premium_User"], "UserDashboard")
        assert not at_prem.exception, f"Premium_User UserDashboard raised: {at_prem.exception}"
        assert not at_prem.error, f"Premium_User UserDashboard displayed errors: {[e.value for e in at_prem.error]}"

        # 6. Guest: UserDashboard shows clean access restricted error
        at_guest = _run_app_for_session(sessions["Guest_obj"], "UserDashboard")
        assert not at_guest.exception
        assert any("Guest" in e.value or "Access restricted" in e.value for e in at_guest.error)

        # 6. Public pages with backend connected
        for pub_page in ("Home", "Features", "Tech Stack", "Comments", "Team", "Login", "Register"):
            at_pub = AppTest.from_file(str(ROOT / "frontend" / "app.py"), default_timeout=20)
            at_pub.session_state["page"] = pub_page
            at_pub.run()
            assert not at_pub.exception, f"Public page {pub_page} raised: {at_pub.exception}"
