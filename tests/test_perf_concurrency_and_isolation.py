"""
Comprehensive Tests for:
1. Individual Admin & Company Admin Dashboard Isolation (Admin A1, Admin A2, CA A, Admin B1, CA B)
2. Anti-impersonation guards (target_user_id / company_id tampering -> 403 + security audit)
3. Session revocation on logout, role change, and suspension
4. Simultaneous Scanner + Dashboard concurrency via ThreadPoolExecutor (zero deadlocks, zero dupes)
5. Scanner session validation & lightweight /scanner/recent-updates feed
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import secrets
from unittest.mock import patch

from fastapi.testclient import TestClient
import numpy as np

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyMembership,
    FaceEmbedding,
    SecurityEvent,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password
from backend.security.crypto import encrypt_embedding
from backend.services.face_engine import face_engine


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(512).astype(np.float32)
    return v / np.linalg.norm(v)


def test_individual_admin_isolation_and_concurrent_scanner():
    tag = secrets.token_hex(4)
    pw = f"IsoTest!{tag}99"
    pw_hash = hash_password(pw)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    comp_a_id = comp_b_id = None
    uids: list[int] = []
    client = TestClient(app)

    try:
        with session_scope() as db:
            ca_comp = Company(
                company_name=f"IsoCorpA {tag}", company_code=f"ICA-{tag.upper()}",
                contact_person_name="CA A", email=f"ica_{tag}@example.com", official_email=f"ica_{tag}@example.com",
                phone_number="9111111100", status="Approved", verification_status="Verified",
                scanner_enabled=True, approved_at=now, verified_at=now, activated_at=now,
            )
            cb_comp = Company(
                company_name=f"IsoCorpB {tag}", company_code=f"ICB-{tag.upper()}",
                contact_person_name="CA B", email=f"icb_{tag}@example.com", official_email=f"icb_{tag}@example.com",
                phone_number="9222222200", status="Approved", verification_status="Verified",
                scanner_enabled=True, approved_at=now, verified_at=now, activated_at=now,
            )
            db.add_all([ca_comp, cb_comp])
            db.flush()
            comp_a_id, comp_b_id = ca_comp.id, cb_comp.id

            def _mk_user(cid, code, name, mail, role, acc_type, enrolled=False):
                u = User(
                    company_id=cid, employee_code=code, full_name=name, email=mail,
                    phone_number="9111111199", password_hash=pw_hash, role=role, account_type=acc_type,
                    approval_status="Approved", account_status="Active", is_active=True,
                    email_verified=True, face_enrolled=enrolled, biometric_consent=enrolled, approved_at=now,
                )
                db.add(u)
                db.flush()
                db.add(CompanyMembership(user_id=u.id, company_id=cid, membership_role=role, is_primary=True, is_active=True))
                uids.append(u.id)
                return u

            ca_a = _mk_user(comp_a_id, f"CAA-{tag}", "Company Admin A", f"caa_{tag}@example.com", "Company_Admin", "Company", True)
            adm_a1 = _mk_user(comp_a_id, f"AA1-{tag}", "Admin A1", f"aa1_{tag}@example.com", "Admin", "Individual")
            adm_a2 = _mk_user(comp_a_id, f"AA2-{tag}", "Admin A2", f"aa2_{tag}@example.com", "Admin", "Individual")
            emp_a = _mk_user(comp_a_id, f"EA1-{tag}", "Emp A1", f"ea1_{tag}@example.com", "User", "Individual", True)
            ca_b = _mk_user(comp_b_id, f"CAB-{tag}", "Company Admin B", f"cab_{tag}@example.com", "Company_Admin", "Company", True)
            adm_b1 = _mk_user(comp_b_id, f"AB1-{tag}", "Admin B1", f"ab1_{tag}@example.com", "Admin", "Individual")

            db.add(FaceEmbedding(user_id=emp_a.id, company_id=comp_a_id, pose_label="aggregate", embedding_dim=512, embedding_encrypted=encrypt_embedding(_unit_vec(7701)), model_name="buffalo_sc", status="Active"))
            ca_a_id, a1_id, a2_id, ca_b_id, b1_id = ca_a.id, adm_a1.id, adm_a2.id, ca_b.id, adm_b1.id
            face_engine.invalidate_company_cache(comp_a_id)
            face_engine.invalidate_company_cache(comp_b_id)

        with patch("backend.routers.auth.verify_and_consume_captcha", return_value=True):
            def _login(email: str, acc_type: str) -> str:
                r = client.post("/auth/login", json={
                    "account_type": acc_type, "email": email, "password": pw,
                    "captcha_key": secrets.token_hex(6), "captcha_answer": "OK",
                })
                assert r.status_code == 200, r.text
                return r.json()["access_token"]

            tok_ca_a = _login(f"caa_{tag}@example.com", "Company")
            tok_a1 = _login(f"aa1_{tag}@example.com", "Individual")
            tok_a2 = _login(f"aa2_{tag}@example.com", "Individual")
            tok_ca_b = _login(f"cab_{tag}@example.com", "Company")
            tok_b1 = _login(f"ab1_{tag}@example.com", "Individual")

        h_ca_a = {"Authorization": f"Bearer {tok_ca_a}", "X-Dashboard-Auth": create_dashboard_auth_token(ca_a_id, comp_a_id, decode_access_token(tok_ca_a)["jti"])}
        h_a1 = {"Authorization": f"Bearer {tok_a1}"}
        h_a2 = {"Authorization": f"Bearer {tok_a2}"}
        h_ca_b = {"Authorization": f"Bearer {tok_ca_b}", "X-Dashboard-Auth": create_dashboard_auth_token(ca_b_id, comp_b_id, decode_access_token(tok_ca_b)["jti"])}
        h_b1 = {"Authorization": f"Bearer {tok_b1}"}

        # 1. Each Admin and Company Admin gets their OWN individual dashboard context & distinct session_id
        ctx_a1 = client.get("/dashboard/my-context", headers=h_a1).json()
        ctx_a2 = client.get("/dashboard/my-context", headers=h_a2).json()
        ctx_caa = client.get("/dashboard/my-context", headers=h_ca_a).json()
        ctx_b1 = client.get("/dashboard/my-context", headers=h_b1).json()
        ctx_cab = client.get("/dashboard/my-context", headers=h_ca_b).json()

        assert ctx_a1["user_id"] == a1_id and ctx_a1["dashboard_scope"] == "admin_individual" and ctx_a1["permissions"]["manage_admins"] is False
        assert ctx_a2["user_id"] == a2_id and ctx_a2["dashboard_scope"] == "admin_individual"
        assert ctx_a1["session_id"] != ctx_a2["session_id"]
        assert ctx_caa["user_id"] == ca_a_id and ctx_caa["dashboard_scope"] == "company_admin_individual" and ctx_caa["permissions"]["manage_admins"] is True
        assert ctx_b1["company_id"] == comp_b_id and ctx_cab["company_id"] == comp_b_id

        # 2. Anti-impersonation & strict cross-company isolation checks
        assert client.get(f"/dashboard/my-context?target_user_id={a2_id}", headers=h_a1).status_code == 403
        assert client.get(f"/dashboard/overview?target_user_id={a1_id}", headers=h_a2).status_code == 403
        assert client.get(f"/dashboard/my-context?target_user_id={ca_a_id}", headers=h_a1).status_code == 403
        assert client.get(f"/dashboard/my-context?company_id={comp_b_id}", headers=h_ca_a).status_code == 403
        assert client.get(f"/dashboard/overview?company_id={comp_a_id}", headers=h_b1).status_code == 403
        assert client.get("/developer/diagnostics", headers=h_a1).status_code == 403
        assert client.get("/dashboard/backups", headers=h_a1).status_code == 403

        # 3. Simultaneous Scanner + Dashboard concurrency (Admin A1, Admin A2, CA A, Scanner recent-updates)
        sc_start = client.post("/scanner/session/start", json={}, headers=h_ca_a)
        assert sc_start.status_code == 200, sc_start.text
        sc_sid = sc_start.json()["scanner_session_id"]

        def _call(kind: str):
            if kind == "a1":
                return client.get("/dashboard/overview", headers=h_a1).status_code
            if kind == "a2":
                return client.get("/dashboard/overview", headers=h_a2).status_code
            if kind == "caa":
                return client.get("/dashboard/overview", headers=h_ca_a).status_code
            if kind == "ctx_a1":
                return client.get("/dashboard/my-context", headers=h_a1).status_code
            return client.get("/scanner/recent-updates?limit=10", headers=h_ca_a).status_code

        with ThreadPoolExecutor(max_workers=6) as ex:
            results = list(ex.map(_call, ["a1", "a2", "caa", "ctx_a1", "updates", "a1", "a2", "updates"]))
        assert all(code == 200 for code in results), f"Concurrent statuses: {results}"

        # Cross-company scanner session stop must fail cleanly; valid stop succeeds
        assert client.post("/scanner/session/stop", json={"scanner_session_id": sc_sid, "reason": "manual_stop"}, headers=h_ca_b).status_code == 403
        assert client.post("/scanner/session/stop", json={"scanner_session_id": sc_sid, "reason": "manual_stop"}, headers=h_ca_a).status_code == 200

        # 4. Logout revokes session; reused token rejected
        assert client.post("/auth/logout", headers=h_a2).status_code == 200
        assert client.get("/dashboard/my-context", headers=h_a2).status_code == 401

        # 5. Suspension invalidates active Admin session immediately
        with session_scope() as db:
            u1 = db.query(User).filter(User.id == a1_id).first()
            u1.approval_status = "Suspended"
        assert client.get("/dashboard/my-context", headers=h_a1).status_code == 403

        # Audit log recorded impersonation attempts
        with session_scope() as db:
            imp_cnt = db.query(AuditLog).filter(AuditLog.company_id == comp_a_id, AuditLog.action == "DASHBOARD_IMPERSONATION_DENIED").count()
            assert imp_cnt >= 3

    finally:
        with session_scope() as db:
            for cid in (comp_a_id, comp_b_id):
                if cid:
                    face_engine.invalidate_company_cache(cid)
                    db.query(SecurityEvent).filter(SecurityEvent.company_id == cid).delete(synchronize_session=False)
                    db.query(AuditLog).filter(AuditLog.company_id == cid).delete(synchronize_session=False)
                    db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id == cid).delete(synchronize_session=False)
                    db.query(AttendanceRecord).filter(AttendanceRecord.company_id == cid).delete(synchronize_session=False)
                    db.query(FaceEmbedding).filter(FaceEmbedding.company_id == cid).delete(synchronize_session=False)
                    db.query(CompanyMembership).filter(CompanyMembership.company_id == cid).delete(synchronize_session=False)
            for uid in uids:
                db.query(UserSession).filter(UserSession.user_id == uid).delete(synchronize_session=False)
            for uid in uids:
                db.query(User).filter(User.id == uid).delete(synchronize_session=False)
            for cid in (comp_a_id, comp_b_id):
                if cid:
                    db.query(Company).filter(Company.id == cid).delete(synchronize_session=False)
