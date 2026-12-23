"""
Comprehensive Tests for Company-Specific Team Page, Synchronized Profile Photos,
Front-Scan Consent, Image Validation/Security, Biometric Preservation, and Multi-Tenant Isolation.
"""
from datetime import date, datetime, timezone
import io
import os
import secrets
import numpy as np
from PIL import Image
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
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
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password
from backend.security.crypto import encrypt_embedding
from backend.security.rate_limit import rate_limiter
from backend.services.enrollment_session import POSE_SEQUENCE, enrollment_store
from backend.services.profile_image_service import _resolve_safe_file

client = TestClient(app)


def _make_test_image_bytes(color: tuple[int, int, int] = (37, 99, 235), fmt: str = "PNG", size: tuple[int, int] = (180, 180)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=color)
    img.save(buf, format=fmt)
    return buf.getvalue()


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    d = r.json()
    parts = d["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    ans = str(a + b) if op == "+" else str(a - b)
    return d["captcha_key"], ans


def _login(email: str, password: str, account_type: str = "Individual", company_id=None) -> dict:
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
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(autouse=True)
def _clear_rate_limiter():
    rate_limiter._hits.clear()
    yield
    rate_limiter._hits.clear()


@pytest.fixture()
def team_photo_env():
    tag = secrets.token_hex(4)
    pw = f"Team@{tag}99!"
    company_ids: list[int] = []
    user_ids: list[int] = []
    stored_filenames: list[str] = []

    with session_scope() as db:
        comp_a = Company(
            company_name=f"Alpha Corp {tag}",
            company_code=f"ALP-{tag}",
            contact_person_name=f"Admin Alpha {tag}",
            email=f"alpha_admin_{tag}@example.com",
            phone_number="+91 9111100001",
            status="Approved",
            approved_at=datetime.now(timezone.utc).replace(tzinfo=None),
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"Beta Corp {tag}",
            company_code=f"BET-{tag}",
            contact_person_name=f"Admin Beta {tag}",
            email=f"beta_admin_{tag}@example.com",
            phone_number="+91 9222200001",
            status="Approved",
            approved_at=datetime.now(timezone.utc).replace(tzinfo=None),
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        company_ids.extend([comp_a.id, comp_b.id])
        db.add_all([
            AttendanceRule(company_id=comp_a.id, rule_name="Alpha Rule"),
            AttendanceRule(company_id=comp_b.id, rule_name="Beta Rule"),
        ])

        admin_a = User(
            employee_code=f"AA-{tag}",
            full_name=f"Admin Alpha {tag}",
            email=f"alpha_admin_{tag}@example.com",
            phone_number="+91 9111100001",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_a.id,
            department="Executive",
            designation="Company Creator",
            approval_status="Approved",
            is_active=True,
            face_enrolled=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        emp_a1 = User(
            employee_code=f"EA1-{tag}",
            full_name=f"Aarav UserOne {tag}",
            email=f"ea1_{tag}@example.com",
            phone_number="+91 9111100002",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            department="Engineering",
            designation="Software Engineer",
            approval_status="Approved",
            is_active=True,
            face_enrolled=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        emp_a2 = User(
            employee_code=f"EA2-{tag}",
            full_name=f"Bianca UserTwo {tag}",
            email=f"ea2_{tag}@example.com",
            phone_number="+91 9111100003",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            department="Operations",
            designation="Associate",
            approval_status="Approved",
            is_active=True,
            face_enrolled=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        dev_a1 = User(
            employee_code=f"DA1-{tag}",
            full_name=f"Chirag Dev {tag}",
            email=f"da1_{tag}@example.com",
            phone_number="+91 9111100004",
            password_hash=hash_password(pw),
            role="Developer",
            account_type="Individual",
            company_id=comp_a.id,
            department="AI Labs",
            designation="ML Engineer",
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        pending_a = User(
            employee_code=f"PA-{tag}",
            full_name=f"Pending Hidden {tag}",
            email=f"pa_{tag}@example.com",
            phone_number="+91 9111100005",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            approval_status="Pending",
            is_active=True,
            terms_accepted=True,
        )
        exited_a = User(
            employee_code=f"XA-{tag}",
            full_name=f"Exited Hidden {tag}",
            email=f"xa_{tag}@example.com",
            phone_number="+91 9111100006",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            approval_status="Approved",
            employment_status="Exited",
            is_active=False,
            terms_accepted=True,
        )
        admin_b = User(
            employee_code=f"AB-{tag}",
            full_name=f"Admin Beta {tag}",
            email=f"beta_admin_{tag}@example.com",
            phone_number="+91 9222200001",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_b.id,
            department="Management",
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        emp_b1 = User(
            employee_code=f"EB1-{tag}",
            full_name=f"OtherCorp User {tag}",
            email=f"eb1_{tag}@example.com",
            phone_number="+91 9222200002",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_b.id,
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )

        db.add_all([admin_a, emp_a1, emp_a2, dev_a1, pending_a, exited_a, admin_b, emp_b1])
        db.flush()
        user_ids.extend([u.id for u in (admin_a, emp_a1, emp_a2, dev_a1, pending_a, exited_a, admin_b, emp_b1)])

        db.add_all([
            CompanyMembership(user_id=admin_a.id, company_id=comp_a.id, membership_role="Company_Admin", is_primary=True, is_active=True),
            CompanyMembership(user_id=emp_a1.id, company_id=comp_a.id, membership_role="User", is_primary=True, is_active=True),
            CompanyMembership(user_id=emp_a2.id, company_id=comp_a.id, membership_role="User", is_primary=True, is_active=True),
            CompanyMembership(user_id=dev_a1.id, company_id=comp_a.id, membership_role="Developer", is_primary=True, is_active=True),
            CompanyMembership(user_id=admin_b.id, company_id=comp_b.id, membership_role="Company_Admin", is_primary=True, is_active=True),
            CompanyMembership(user_id=emp_b1.id, company_id=comp_b.id, membership_role="User", is_primary=True, is_active=True),
        ])

        # Seed biometric template + attendance history on emp_a1 to verify profile photo updates NEVER alter them
        vec = np.ones(512, dtype=np.float32)
        vec = vec / np.linalg.norm(vec)
        enc_vec = encrypt_embedding(vec)
        db.add(
            FaceEmbedding(
                user_id=emp_a1.id,
                company_id=comp_a.id,
                pose_label="aggregate",
                embedding_dim=512,
                embedding_encrypted=enc_vec,
                model_name="insightface_buffalo_sc",
                status="Active",
            )
        )
        db.add(
            AttendanceRecord(
                user_id=emp_a1.id,
                company_id=comp_a.id,
                attendance_date=date.today(),
                check_in_time=datetime.now(timezone.utc).replace(tzinfo=None),
                status="Checked_In",
            )
        )

        env = {
            "tag": tag,
            "pw": pw,
            "comp_a_id": comp_a.id,
            "comp_a_name": comp_a.company_name,
            "comp_b_id": comp_b.id,
            "admin_a_id": admin_a.id,
            "admin_a_email": admin_a.email,
            "emp_a1_id": emp_a1.id,
            "emp_a1_email": emp_a1.email,
            "emp_a2_id": emp_a2.id,
            "emp_a2_email": emp_a2.email,
            "dev_a1_id": dev_a1.id,
            "pending_a_id": pending_a.id,
            "exited_a_id": exited_a.id,
            "admin_b_id": admin_b.id,
            "admin_b_email": admin_b.email,
            "emp_b1_id": emp_b1.id,
            "orig_enc_vec": enc_vec,
            "extra_user_ids": [],
            "extra_company_ids": [],
        }

    try:
        yield env
    finally:
        all_uids = list(set(user_ids + env["extra_user_ids"]))
        all_cids = list(set(company_ids + env["extra_company_ids"]))
        with session_scope() as db:
            if all_uids:
                rows = db.query(User).filter(User.id.in_(all_uids)).all()
                for u in rows:
                    if u.profile_image_path:
                        stored_filenames.append(u.profile_image_path)
            if all_cids:
                db.query(Notification).filter(Notification.company_id.in_(all_cids)).delete(synchronize_session=False)
                db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(all_cids)).delete(synchronize_session=False)
                db.query(AuditLog).filter(AuditLog.company_id.in_(all_cids)).delete(synchronize_session=False)
                db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(all_cids)).delete(synchronize_session=False)
                db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(all_cids)).delete(synchronize_session=False)
                db.query(Shift).filter(Shift.company_id.in_(all_cids)).delete(synchronize_session=False)
            if all_uids:
                db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(all_uids)).delete(synchronize_session=False)
                db.query(UserSession).filter(UserSession.user_id.in_(all_uids)).delete(synchronize_session=False)
                db.query(AuditLog).filter(AuditLog.actor_user_id.in_(all_uids)).delete(synchronize_session=False)
                db.query(User).filter(User.id.in_(all_uids)).delete(synchronize_session=False)
            if all_cids:
                db.query(Company).filter(Company.id.in_(all_cids)).delete(synchronize_session=False)

        for fname in stored_filenames:
            p = _resolve_safe_file(fname)
            if p and p.exists():
                p.unlink(missing_ok=True)


def test_public_team_page_unchanged_and_private_endpoints_require_auth(team_photo_env):
    # Unauthenticated API calls strictly rejected
    assert client.get("/dashboard/team").status_code == 401
    assert client.get("/auth/me/profile-image").status_code == 401
    assert client.get(f"/dashboard/users/{team_photo_env['emp_a1_id']}/profile-image").status_code == 401

    def _run_public_team():
        import frontend.views.team as _team_mod
        _team_mod.render_team_page()

    at = AppTest.from_function(_run_public_team)
    at.run(timeout=20)
    assert not at.exception
    rendered = "\n".join(m.value for m in at.markdown)
    assert "Project Team" in rendered and "Role Structure" in rendered
    assert "Company Admin" in rendered
    assert "Guest" in rendered and "Premium User" in rendered and "Developer" in rendered
    assert "Platform Super Admin" not in rendered
    assert "team-member-photo" not in rendered
    assert "team-role-members" not in rendered
    assert team_photo_env["tag"] not in rendered


def test_image_validation_rejects_bad_formats_and_oversized_payloads(team_photo_env):
    emp_login = _login(team_photo_env["emp_a1_email"], team_photo_env["pw"], "Individual")
    hdr = {"Authorization": f"Bearer {emp_login['access_token']}"}

    # SVG/script rejected
    r_svg = client.put(
        "/auth/me/profile-image",
        headers=hdr,
        files={"file": ("evil.svg", b"<svg><script>alert(1)</script></svg>", "image/svg+xml")},
    )
    assert r_svg.status_code == 400

    # Tiny resolution rejected
    r_tiny = client.put(
        "/auth/me/profile-image",
        headers=hdr,
        files={"file": ("tiny.png", _make_test_image_bytes(size=(24, 24)), "image/png")},
    )
    assert r_tiny.status_code == 400

    # Oversized > 2 MB rejected
    r_big = client.put(
        "/auth/me/profile-image",
        headers=hdr,
        files={"file": ("huge.jpg", b"\xff\xd8\xff\xe0" + b"0" * (2 * 1024 * 1024 + 50), "image/jpeg")},
    )
    assert r_big.status_code == 400


def test_employee_and_company_admin_photo_sync_and_biometric_preservation(team_photo_env):
    tag = team_photo_env["tag"]
    emp_login = _login(team_photo_env["emp_a1_email"], team_photo_env["pw"], "Individual")
    emp_tok = emp_login["access_token"]
    emp_hdr = {"Authorization": f"Bearer {emp_tok}"}

    admin_a_login = _login(team_photo_env["admin_a_email"], team_photo_env["pw"], "Company", company_id=team_photo_env["comp_a_id"])
    admin_tok = admin_a_login["access_token"]
    admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

    admin_b_login = _login(team_photo_env["admin_b_email"], team_photo_env["pw"], "Company", company_id=team_photo_env["comp_b_id"])
    admin_b_hdr = {"Authorization": f"Bearer {admin_b_login['access_token']}"}

    # 1. Employee uploads profile photo
    img_v1 = _make_test_image_bytes(color=(16, 185, 129), fmt="PNG")
    r_up1 = client.put("/auth/me/profile-image", headers=emp_hdr, files={"file": ("emp_v1.png", img_v1, "image/png")})
    assert r_up1.status_code == 200, r_up1.text
    ver1 = r_up1.json()["profile_image_version"]
    assert r_up1.json()["has_profile_image"] is True
    assert "D:\\" not in r_up1.text and "storage" not in r_up1.text

    # Employee updates to new version -> bumps version & invalidates previous file cleanly
    img_v2 = _make_test_image_bytes(color=(239, 68, 68), fmt="JPEG")
    r_up2 = client.put("/auth/me/profile-image", headers=emp_hdr, files={"file": ("emp_v2.jpg", img_v2, "image/jpeg")})
    assert r_up2.status_code == 200
    assert r_up2.json()["profile_image_version"] > ver1

    # Synced ID Card, /auth/me, and /dashboard/team all show updated version and valid JPEG bytes
    me_res = client.get("/auth/me", headers=emp_hdr).json()
    card_res = client.get("/dashboard/id-card", headers=emp_hdr).json()
    assert me_res["profile_image_version"] == r_up2.json()["profile_image_version"]
    assert card_res["profile_image_version"] == r_up2.json()["profile_image_version"]

    img_card_bytes = client.get("/auth/me/profile-image", headers=emp_hdr).content
    img_team_bytes = client.get(f"/dashboard/users/{team_photo_env['emp_a1_id']}/profile-image", headers=admin_hdr).content
    assert img_card_bytes == img_team_bytes
    assert img_card_bytes[:3] == b"\xff\xd8\xff"

    # Verify FaceEmbedding and AttendanceRecord were untouched!
    with session_scope() as db:
        fe = db.query(FaceEmbedding).filter(FaceEmbedding.user_id == team_photo_env["emp_a1_id"]).one()
        att = db.query(AttendanceRecord).filter(AttendanceRecord.user_id == team_photo_env["emp_a1_id"]).one()
        assert fe.embedding_encrypted == team_photo_env["orig_enc_vec"]
        assert att.status == "Checked_In"

    # 2. Company Admin updates their OWN profile photo (no duplicate account created!)
    admin_img = _make_test_image_bytes(color=(59, 130, 246), fmt="WEBP")
    r_adm_up = client.put("/auth/me/profile-image", headers=admin_hdr, files={"file": ("admin.webp", admin_img, "image/webp")})
    assert r_adm_up.status_code == 200
    adm_card = client.get("/dashboard/id-card", headers=admin_hdr).json()
    assert adm_card["profile_image_version"] == r_adm_up.json()["profile_image_version"]

    # Company team directory reflects both Company Admin & Employees for Company A ONLY
    team_a = client.get("/dashboard/team", headers=emp_hdr).json()
    names_a = {m["full_name"] for m in team_a["members"]}
    assert f"Admin Alpha {tag}" in names_a
    assert f"Aarav UserOne {tag}" in names_a
    assert f"Bianca UserTwo {tag}" in names_a
    assert f"Chirag Dev {tag}" in names_a
    assert f"Pending Hidden {tag}" not in names_a
    assert f"Exited Hidden {tag}" not in names_a
    assert f"OtherCorp User {tag}" not in names_a
    # Exactly 1 Company Admin account (no duplicate creator row)
    assert sum(1 for m in team_a["members"] if m["role"] == "Company_Admin") == 1
    for m in team_a["members"]:
        assert "email" not in m
        assert "phone_number" not in m

    # 3. Cross-company isolation checks
    assert client.get(f"/dashboard/team?company_id={team_photo_env['comp_b_id']}", headers=emp_hdr).status_code == 403
    assert client.get(f"/dashboard/users/{team_photo_env['emp_a1_id']}/profile-image", headers=admin_b_hdr).status_code == 403

    # Ordinary employee cannot overwrite another employee's photo; Company B admin cannot overwrite Company A's employee
    emp2_tok = _login(team_photo_env["emp_a2_email"], team_photo_env["pw"], "Individual")["access_token"]
    assert (
        client.put(
            f"/dashboard/employees/{team_photo_env['emp_a1_id']}/profile-image",
            headers={"Authorization": f"Bearer {emp2_tok}"},
            files={"file": ("x.png", img_v1, "image/png")},
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/dashboard/employees/{team_photo_env['emp_a1_id']}/profile-image",
            headers=admin_b_hdr,
            files={"file": ("x.png", img_v1, "image/png")},
        ).status_code
        == 403
    )

    # 4. Missing file on disk degrades cleanly (404 rather than 500)
    with session_scope() as db:
        u2 = db.query(User).filter(User.id == team_photo_env["emp_a2_id"]).one()
        u2.profile_image_path = "nonexistent_file_check.jpg"
    assert client.get(f"/dashboard/users/{team_photo_env['emp_a2_id']}/profile-image", headers=admin_hdr).status_code == 404
    with session_scope() as db:
        db.query(User).filter(User.id == team_photo_env["emp_a2_id"]).update({"profile_image_path": None})


def test_front_scan_consent_stores_or_discards_initial_profile_photo(team_photo_env):
    tag = secrets.token_hex(3)
    pw = f"Enroll@{tag}99!"

    for idx, consent_flag in enumerate((False, True)):
        sess = enrollment_store.create()
        front_jpeg = _make_test_image_bytes(color=(12 + idx * 40, 120, 210), fmt="JPEG", size=(200, 200))
        for p_idx, pose in enumerate(POSE_SEQUENCE):
            vec = np.zeros(512, dtype=np.float32)
            vec[(idx * 50) + p_idx + 1] = 1.0
            info = {"embedding": vec, "dim": 512, "blur_score": 88.0, "model_name": "insightface_buffalo_sc"}
            if pose == "front":
                info["front_photo_bytes"] = front_jpeg
            enrollment_store.record_pose(sess.token, pose, info)

        r = client.post(
            "/auth/register/individual",
            json={
                "full_name": f"EnrollUser{idx} {tag}",
                "country_code": "+91",
                "phone_number": f"98888000{idx}1",
                "company_id": team_photo_env["comp_a_id"],
                "email": f"eu_{idx}_{tag}@example.com",
                "password": pw,
                "confirm_password": pw,
                "terms_accepted": True,
                "biometric_consent": True,
                "profile_photo_consent": consent_flag,
                "enrollment_token": sess.token,
            },
        )
        assert r.status_code == 201, r.text
        uid = r.json()["user_id"]
        team_photo_env["extra_user_ids"].append(uid)

        with session_scope() as db:
            u = db.query(User).filter(User.id == uid).one()
            if consent_flag:
                assert u.profile_image_path is not None
                p = _resolve_safe_file(u.profile_image_path)
                assert p is not None and p.is_file()
            else:
                assert u.profile_image_path is None


def test_streamlit_authenticated_team_and_company_admin_id_card_sync(team_photo_env):
    tag = team_photo_env["tag"]
    admin_login = _login(team_photo_env["admin_a_email"], team_photo_env["pw"], "Company", company_id=team_photo_env["comp_a_id"])
    tok = admin_login["access_token"]
    adm_hdr = {"Authorization": f"Bearer {tok}"}

    # Give Admin Alpha and Aarav UserOne photos
    client.put("/auth/me/profile-image", headers=adm_hdr, files={"file": ("adm.png", _make_test_image_bytes((30, 80, 200)), "image/png")})
    emp_tok = _login(team_photo_env["emp_a1_email"], team_photo_env["pw"], "Individual")["access_token"]
    client.put(
        "/auth/me/profile-image",
        headers={"Authorization": f"Bearer {emp_tok}"},
        files={"file": ("emp.png", _make_test_image_bytes((20, 170, 90)), "image/png")},
    )
    fresh_admin = client.get("/auth/me", headers=adm_hdr).json()

    # 1. Verify Company-Authenticated Team Page shows right-side photos & fallback initials
    def _run_company_team():
        import streamlit as st
        from fastapi.testclient import TestClient
        from backend.main import app as _app
        import frontend.utils.api_client as _api_mod
        import frontend.views.team as _team_mod

        _tc = TestClient(_app)

        def _req(method, path, token=None, params=None, json=None, extra_headers=None, timeout=15):
            hdrs = {}
            if token:
                hdrs["Authorization"] = f"Bearer {token}"
            if extra_headers:
                hdrs.update(extra_headers)
            return _tc.request(method, path, headers=hdrs, params=params, json=json)

        def _api_get(path, token=None, params=None, timeout=15):
            r = _req("GET", path, token=token, params=params)
            if r.status_code >= 400:
                raise _team_mod.ApiError(r.status_code, r.text)
            return r.json()

        orig_rwr = _api_mod._request_with_refresh
        _api_mod._request_with_refresh = _req
        _team_mod.api_get = _api_get
        try:
            _team_mod.render_team_page()
        finally:
            _api_mod._request_with_refresh = orig_rwr

    at_team = AppTest.from_function(_run_company_team)
    at_team.session_state["user"] = fresh_admin
    at_team.session_state["token"] = tok
    at_team.run(timeout=20)
    assert not at_team.exception

    team_md = "\n".join(m.value for m in at_team.markdown)
    assert "team-role-members" in team_md
    assert "team-member-photo" in team_md
    assert "data:image/jpeg;base64," in team_md
    assert f"Admin Alpha {tag}" in team_md
    assert f"Aarav UserOne {tag}" in team_md
    assert f"Bianca UserTwo {tag}" in team_md
    assert "team-member-initials" in team_md
    assert f"OtherCorp User {tag}" not in team_md

    # 2. Verify Company Admin Digital ID Card renders synced photograph
    def _run_admin_id_card():
        import streamlit as st
        from fastapi.testclient import TestClient
        from backend.main import app as _app
        import frontend.utils.api_client as _api_mod
        import frontend.components.id_card as _id_mod

        _tc = TestClient(_app)

        def _req(method, path, token=None, params=None, json=None, extra_headers=None, timeout=15):
            hdrs = {}
            if token:
                hdrs["Authorization"] = f"Bearer {token}"
            return _tc.request(method, path, headers=hdrs, params=params, json=json)

        orig_rwr = _api_mod._request_with_refresh
        _api_mod._request_with_refresh = _req
        try:
            _id_mod.render_id_card(st.session_state["user"], today_status="Verified Admin", token=st.session_state["token"])
            _id_mod.render_profile_photo_updater(st.session_state["user"], token=st.session_state["token"], key_prefix="t_ca")
        finally:
            _api_mod._request_with_refresh = orig_rwr

    at_id = AppTest.from_function(_run_admin_id_card)
    at_id.session_state["user"] = fresh_admin
    at_id.session_state["token"] = tok
    at_id.run(timeout=20)
    assert not at_id.exception
    id_md = "\n".join(m.value for m in at_id.markdown)
    assert "id-avatar-img" in id_md
    assert "data:image/jpeg;base64," in id_md
    assert any("Update Profile Picture" in exp.label for exp in at_id.expander)
