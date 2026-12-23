"""
Full 14-Case Security Test Matrix for Account-Level Isolation + Company-Level Data Isolation:
- Company A: Admin A1, Admin A2, Company Admin A, Employee A
- Company B: Admin B1, Admin B2, Company Admin B, Employee B
Verifies Personal Account Dashboard vs Shared Company Dashboard boundaries directly against FastAPI.
"""
from datetime import date, datetime, timezone
import io
import secrets
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AuditLog,
    Company,
    CompanyMembership,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import (
    create_access_token,
    create_dashboard_auth_token,
    decode_access_token,
    hash_password,
)


def _tiny_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (100, 140, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def test_full_14_case_account_and_company_isolation():
    tag = secrets.token_hex(4)
    pw = f"SecIso!{tag}99"
    pw_hash = hash_password(pw)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    comp_a_id = comp_b_id = None
    uids: list[int] = []
    client = TestClient(app)

    try:
        with session_scope() as db:
            ca = Company(
                company_name=f"SecCorpA {tag}", company_code=f"SCA-{tag.upper()}",
                contact_person_name="CA A", email=f"sca_{tag}@example.com", official_email=f"sca_{tag}@example.com",
                phone_number="9333333300", status="Approved", verification_status="Verified",
                scanner_enabled=True, approved_at=now, verified_at=now, activated_at=now,
            )
            cb = Company(
                company_name=f"SecCorpB {tag}", company_code=f"SCB-{tag.upper()}",
                contact_person_name="CA B", email=f"scb_{tag}@example.com", official_email=f"scb_{tag}@example.com",
                phone_number="9444444400", status="Approved", verification_status="Verified",
                scanner_enabled=True, approved_at=now, verified_at=now, activated_at=now,
            )
            db.add_all([ca, cb])
            db.flush()
            comp_a_id, comp_b_id = ca.id, cb.id

            def _mk(cid, code, name, email, role, acc_type):
                u = User(
                    company_id=cid, employee_code=code, full_name=name, email=email,
                    phone_number="9333333399", password_hash=pw_hash, role=role, account_type=acc_type,
                    approval_status="Approved", account_status="Active", is_active=True,
                    email_verified=True, face_enrolled=True, biometric_consent=True, approved_at=now,
                )
                db.add(u)
                db.flush()
                db.add(CompanyMembership(user_id=u.id, company_id=cid, membership_role=role, is_primary=True, is_active=True))
                uids.append(u.id)
                return u

            ca_a = _mk(comp_a_id, f"SCAA-{tag}", "Company Admin A", f"scaa_{tag}@example.com", "Company_Admin", "Company")
            ca_a2 = _mk(comp_a_id, f"SCAA2-{tag}", "Company Admin A2", f"scaa2_{tag}@example.com", "Company_Admin", "Company")
            a1 = _mk(comp_a_id, f"SA1-{tag}", "Admin A1", f"sa1_{tag}@example.com", "Admin", "Individual")
            a2 = _mk(comp_a_id, f"SA2-{tag}", "Admin A2", f"sa2_{tag}@example.com", "Admin", "Individual")
            emp_a = _mk(comp_a_id, f"SEA-{tag}", "Emp A", f"sea_{tag}@example.com", "User", "Individual")
            ca_b = _mk(comp_b_id, f"SCAB-{tag}", "Company Admin B", f"scab_{tag}@example.com", "Company_Admin", "Company")
            b1 = _mk(comp_b_id, f"SB1-{tag}", "Admin B1", f"sb1_{tag}@example.com", "Admin", "Individual")
            b2 = _mk(comp_b_id, f"SB2-{tag}", "Admin B2", f"sb2_{tag}@example.com", "Admin", "Individual")
            emp_b = _mk(comp_b_id, f"SEB-{tag}", "Emp B", f"seb_{tag}@example.com", "User", "Individual")

            # Add attendance records in Company A & Company B
            db.add(AttendanceRecord(user_id=emp_a.id, company_id=comp_a_id, attendance_date=date.today(), check_in_time=now, status="Checked_In"))
            db.add(AttendanceRecord(user_id=emp_b.id, company_id=comp_b_id, attendance_date=date.today(), check_in_time=now, status="Checked_In"))
            ca_a_id, ca_a2_id, a1_id, a2_id = ca_a.id, ca_a2.id, a1.id, a2.id
            ca_b_id, b1_id, b2_id = ca_b.id, b1.id, b2.id

        with patch("backend.routers.auth.verify_and_consume_captcha", return_value=True):
            def _login(email: str, acc_type: str) -> str:
                r = client.post("/auth/login", json={
                    "account_type": acc_type, "email": email, "password": pw,
                    "captcha_key": secrets.token_hex(6), "captcha_answer": "OK",
                })
                assert r.status_code == 200, r.text
                return r.json()["access_token"]

            t_caa = _login(f"scaa_{tag}@example.com", "Company")
            t_caa2 = _login(f"scaa2_{tag}@example.com", "Company")
            t_a1 = _login(f"sa1_{tag}@example.com", "Individual")
            t_a2 = _login(f"sa2_{tag}@example.com", "Individual")
            t_cab = _login(f"scab_{tag}@example.com", "Company")
            t_b1 = _login(f"sb1_{tag}@example.com", "Individual")
            t_b2 = _login(f"sb2_{tag}@example.com", "Individual")

        h_caa = {"Authorization": f"Bearer {t_caa}", "X-Dashboard-Auth": create_dashboard_auth_token(ca_a_id, comp_a_id, decode_access_token(t_caa)["jti"])}
        h_caa2 = {"Authorization": f"Bearer {t_caa2}", "X-Dashboard-Auth": create_dashboard_auth_token(ca_a2_id, comp_a_id, decode_access_token(t_caa2)["jti"])}
        h_a1 = {"Authorization": f"Bearer {t_a1}"}
        h_a2 = {"Authorization": f"Bearer {t_a2}"}
        h_cab = {"Authorization": f"Bearer {t_cab}", "X-Dashboard-Auth": create_dashboard_auth_token(ca_b_id, comp_b_id, decode_access_token(t_cab)["jti"])}
        h_b1 = {"Authorization": f"Bearer {t_b1}"}
        h_b2 = {"Authorization": f"Bearer {t_b2}"}

        # Case 1 & 2: Admin A1 and Admin A2 open their OWN personal dashboards
        acc_a1 = client.get("/dashboard/my-account", headers=h_a1)
        acc_a2 = client.get("/dashboard/my-account", headers=h_a2)
        assert acc_a1.status_code == 200 and acc_a1.json()["user_id"] == a1_id
        assert acc_a2.status_code == 200 and acc_a2.json()["user_id"] == a2_id
        assert acc_a1.json()["current_session_ref"] != acc_a2.json()["current_session_ref"]

        # Case 3: Admin A1 tries to open Admin A2's personal dashboard & activity -> DENIED (403)
        assert client.get(f"/dashboard/my-account?user_id={a2_id}", headers=h_a1).status_code == 403
        assert client.get(f"/dashboard/my-account/activity?user_id={a2_id}", headers=h_a1).status_code == 403

        # Case 4: Admin A2 tries to modify Admin A1's profile / photo -> DENIED (403)
        assert client.put(f"/dashboard/employees/{a1_id}", json={"full_name": "Hacked"}, headers=h_a2).status_code == 403
        assert client.put(
            f"/dashboard/employees/{a1_id}/profile-image",
            files={"file": ("x.jpg", _tiny_jpeg_bytes(), "image/jpeg")},
            headers=h_a2,
        ).status_code == 403
        # Company Admin A also cannot modify Company Admin A2's personal profile or photo
        assert client.put(f"/dashboard/employees/{ca_a2_id}", json={"full_name": "Hijacked"}, headers=h_caa).status_code == 403
        assert client.put(
            f"/dashboard/employees/{ca_a2_id}/profile-image",
            files={"file": ("x.jpg", _tiny_jpeg_bytes(), "image/jpeg")},
            headers=h_caa,
        ).status_code == 403

        # Case 5 & 6: BOTH Admin A1 and Admin A2 can access shared Company A attendance
        att_a1 = client.get("/dashboard/attendance", headers=h_a1)
        att_a2 = client.get("/dashboard/attendance", headers=h_a2)
        assert att_a1.status_code == 200 and len(att_a1.json()) == 1 and att_a1.json()[0]["full_name"] == "Emp A"
        assert att_a2.status_code == 200 and len(att_a2.json()) == 1 and att_a2.json()[0]["full_name"] == "Emp A"

        # Case 7, 8, 9: Strict cross-company tenant isolation
        assert client.get(f"/dashboard/attendance?company_id={comp_b_id}", headers=h_a1).status_code == 403
        assert client.get(f"/dashboard/attendance?company_id={comp_b_id}", headers=h_a2).status_code == 403
        assert client.get(f"/dashboard/attendance?company_id={comp_a_id}", headers=h_b1).status_code == 403
        assert client.get(f"/dashboard/attendance?company_id={comp_a_id}", headers=h_b2).status_code == 403
        assert client.get(f"/dashboard/overview?company_id={comp_b_id}", headers=h_caa).status_code == 403
        assert client.get(f"/dashboard/overview?company_id={comp_a_id}", headers=h_cab).status_code == 403

        # Case 10 & 11: Changing company_id or user_id in API request -> DENIED (403)
        assert client.get(f"/dashboard/my-account?company_id={comp_b_id}", headers=h_a1).status_code == 403
        assert client.get(f"/dashboard/my-context?target_user_id={a2_id}", headers=h_a1).status_code == 403

        # Case 12: Logged-out user accesses protected API -> DENIED (401)
        assert client.post("/auth/logout", headers=h_a1).status_code == 200
        assert client.get("/dashboard/my-account", headers=h_a1).status_code == 401
        assert client.get("/dashboard/attendance", headers=h_a1).status_code == 401

        # Case 13: Expired or invalid token reused -> DENIED (401)
        expired_tok = create_access_token(a2_id, "Admin", "Individual", company_id=comp_a_id, expires_minutes=-5)
        assert client.get("/dashboard/my-account", headers={"Authorization": f"Bearer {expired_tok}"}).status_code == 401
        assert client.get("/dashboard/my-account", headers={"Authorization": "Bearer invalid.jwt.token"}).status_code == 401

        # Case 14: Fresh Admin A2 login returns ONLY Admin A2 data
        with patch("backend.routers.auth.verify_and_consume_captcha", return_value=True):
            t_a2_fresh = _login(f"sa2_{tag}@example.com", "Individual")
        fresh_acc = client.get("/dashboard/my-account", headers={"Authorization": f"Bearer {t_a2_fresh}"}).json()
        assert fresh_acc["user_id"] == a2_id and fresh_acc["email"] == f"sa2_{tag}@example.com"

        # Verify security audit logs recorded unauthorized personal & cross-company attempts without leaking secrets
        with session_scope() as db:
            sec_actions = {
                r.action
                for r in db.query(AuditLog).filter(AuditLog.company_id == comp_a_id, AuditLog.severity == "SECURITY").all()
            }
            assert "UNAUTHORIZED_ACCOUNT_ACCESS" in sec_actions
            assert "UNAUTHORIZED_PROFILE_MODIFICATION" in sec_actions
            assert "CROSS_COMPANY_ACCESS_DENIED" in sec_actions

    finally:
        with session_scope() as db:
            for cid in (comp_a_id, comp_b_id):
                if cid:
                    db.query(AuditLog).filter(AuditLog.company_id == cid).delete(synchronize_session=False)
                    db.query(AttendanceRecord).filter(AttendanceRecord.company_id == cid).delete(synchronize_session=False)
                    db.query(CompanyMembership).filter(CompanyMembership.company_id == cid).delete(synchronize_session=False)
            for uid in uids:
                db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            for uid in uids:
                db.query(User).filter(User.id == uid).delete(synchronize_session=False)
            for cid in (comp_a_id, comp_b_id):
                if cid:
                    db.query(Company).filter(Company.id == cid).delete(synchronize_session=False)
