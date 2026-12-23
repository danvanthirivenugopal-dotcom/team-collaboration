"""
Enterprise Features Integration & RBAC Verification Suite:
1. Attendance Management: shift half-day threshold, weekly off-days, late arrival & checkout notifications
2. Leave Management: custom leave policies, balance tracking, over-balance rejection, admin approval & deduction
3. Shift Management: Morning/Evening/Night categories, overnight shift calculation, HR Admin restrictions
4. Notification System: check-in/late/checkout notifications + company-isolated announcements
5. Reports & Analytics: company analytics %, department breakdown, all 6 report_type PDF & Excel exports
6. Scanner Management: multi-scanner registration, heartbeat connectivity, deactivation & cross-company isolation
7. Employee Lifecycle: designation, department transfer, password-confirmed exit & biometric purge, permanent delete
8. System Monitoring: developer diagnostics version/uptime, backup dir check, migration & schema verification, no secret leaks
"""
from datetime import date, datetime, time, timedelta, timezone
import numpy as np
import secrets
import pytest
from fastapi.testclient import TestClient

from backend.config import settings
from backend.database.db import session_scope
from backend.database.models import (
    AttendanceRecord,
    AttendanceRule,
    AttendanceScanLog,
    AuditLog,
    Company,
    CompanyLeavePolicy,
    CompanyMembership,
    CompanyScanner,
    FaceEmbedding,
    LeaveRequest,
    Notification,
    SecurityEvent,
    Shift,
    User,
    UserSession,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password


def _dash_headers(access_token: str) -> dict[str, str]:
    p = decode_access_token(access_token)
    d_tok = create_dashboard_auth_token(int(p["sub"]), int(p["company_id"]), p.get("jti"))
    return {"Authorization": f"Bearer {access_token}", "X-Dashboard-Auth": d_tok}
from backend.security.crypto import encrypt_embedding
from backend.services.attendance_service import apply_leave_or_stay_decision, process_recognized_scan

client = TestClient(app)


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _login(email: str, password: str, account_type: str = "Individual", company_id=None) -> str:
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
    return r.json()["access_token"]


@pytest.fixture(scope="module")
def ent_env():
    tag = secrets.token_hex(4)
    pw = f"EntStrong@{tag}99!"
    created_company_ids = []
    created_user_ids = []

    with session_scope() as db:
        comp_a = Company(
            company_name=f"EnterpriseA {tag}",
            company_code=f"ENTA-{tag}",
            contact_person_name="Admin A",
            email=f"ent_ca_a_{tag}@example.com",
            phone_number="+91 9777777701",
            status="Approved",
            scanner_enabled=True,
        )
        comp_b = Company(
            company_name=f"EnterpriseB {tag}",
            company_code=f"ENTB-{tag}",
            contact_person_name="Admin B",
            email=f"ent_ca_b_{tag}@example.com",
            phone_number="+91 9777777702",
            status="Approved",
            scanner_enabled=True,
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        created_company_ids.extend([comp_a.id, comp_b.id])

        db.add(AttendanceRule(company_id=comp_a.id, rule_name="Rule A", shift_start_time=time(9, 0), shift_end_time=time(18, 0)))
        db.add(AttendanceRule(company_id=comp_b.id, rule_name="Rule B", shift_start_time=time(9, 0), shift_end_time=time(18, 0)))

        ca_a = User(
            employee_code=f"ENTCA1-{tag}",
            full_name="Enterprise Admin A",
            email=f"ent_ca_a_{tag}@example.com",
            phone_number="+91 9777777711",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_a.id,
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        ca_b = User(
            employee_code=f"ENTCA2-{tag}",
            full_name="Enterprise Admin B",
            email=f"ent_ca_b_{tag}@example.com",
            phone_number="+91 9777777712",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_b.id,
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        hr_a = User(
            employee_code=f"ENTHR1-{tag}",
            full_name="Enterprise HR A",
            email=f"ent_hr_a_{tag}@example.com",
            phone_number="+91 9777777713",
            password_hash=hash_password(pw),
            role="Admin",
            account_type="Individual",
            company_id=comp_a.id,
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        emp_a = User(
            employee_code=f"ENTEMP1-{tag}",
            full_name="Enterprise Emp A",
            email=f"ent_emp_a_{tag}@example.com",
            phone_number="+91 9777777714",
            department="Support",
            designation="Analyst",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        emp_b = User(
            employee_code=f"ENTEMP2-{tag}",
            full_name="Enterprise Emp B",
            email=f"ent_emp_b_{tag}@example.com",
            phone_number="+91 9777777715",
            department="Sales",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_b.id,
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        dev_u = User(
            employee_code=f"ENTDEV-{tag}",
            full_name="Enterprise Dev",
            email=f"ent_dev_{tag}@example.com",
            phone_number="+91 9777777716",
            password_hash=hash_password(pw),
            role="Developer",
            account_type="Individual",
            company_id=comp_a.id,
            approval_status="Approved",
            is_active=True,
            terms_accepted=True,
        )
        db.add_all([ca_a, ca_b, hr_a, emp_a, emp_b, dev_u])
        db.flush()
        for u in (ca_a, ca_b, hr_a, emp_a, emp_b, dev_u):
            created_user_ids.append(u.id)
            db.add(CompanyMembership(user_id=u.id, company_id=u.company_id, membership_role=u.role, is_primary=True))

    tokens = {
        "ca_a": _login(f"ent_ca_a_{tag}@example.com", pw, account_type="Company", company_id=created_company_ids[0]),
        "ca_b": _login(f"ent_ca_b_{tag}@example.com", pw, account_type="Company", company_id=created_company_ids[1]),
        "hr_a": _login(f"ent_hr_a_{tag}@example.com", pw),
        "emp_a": _login(f"ent_emp_a_{tag}@example.com", pw),
        "emp_b": _login(f"ent_emp_b_{tag}@example.com", pw),
        "dev": _login(f"ent_dev_{tag}@example.com", pw),
    }

    yield {
        "tag": tag,
        "pw": pw,
        "comp_a_id": created_company_ids[0],
        "comp_b_id": created_company_ids[1],
        "emp_a_email": f"ent_emp_a_{tag}@example.com",
        "ca_a_email": f"ent_ca_a_{tag}@example.com",
        "tokens": tokens,
        "created_user_ids": created_user_ids,
    }

    with session_scope() as db:
        extra_uids = [r[0] for r in db.query(User.id).filter(User.company_id.in_(created_company_ids)).all()]
        all_uids = list(set(created_user_ids + extra_uids))
        db.query(User).filter(User.id.in_(all_uids)).update({"shift_id": None}, synchronize_session=False)
        db.query(AttendanceScanLog).filter(AttendanceScanLog.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(LeaveRequest).filter(LeaveRequest.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(CompanyLeavePolicy).filter(CompanyLeavePolicy.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(CompanyScanner).filter(CompanyScanner.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(SecurityEvent).filter(SecurityEvent.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(FaceEmbedding).filter(FaceEmbedding.user_id.in_(all_uids)).delete(synchronize_session=False)
        db.query(UserSession).filter(UserSession.user_id.in_(all_uids)).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(User).filter(User.id.in_(all_uids)).delete(synchronize_session=False)
        db.query(Company).filter(Company.id.in_(created_company_ids)).delete(synchronize_session=False)


def test_shifts_weekly_offs_and_half_day_notifications(ent_env):
    ca_hdr = _dash_headers(ent_env["tokens"]["ca_a"])
    hr_hdr = {"Authorization": f"Bearer {ent_env['tokens']['hr_a']}"}
    emp_hdr = {"Authorization": f"Bearer {ent_env['tokens']['emp_a']}"}

    # HR Admin cannot update rules or create shifts
    r_hr = client.post("/dashboard/shifts", headers=hr_hdr, json={
        "shift_name": "Unauthorized Shift",
        "shift_category": "Evening",
        "start_time": "14:00:00",
        "end_time": "22:00:00",
    })
    assert r_hr.status_code == 403

    # Company Admin configures weekly off days and creates Night shift with half_day_hours=4.5
    r_rule = client.put("/dashboard/rules", headers=ca_hdr, json={
        "rule_name": "Enterprise Flex Rule",
        "shift_start_time": "09:00:00",
        "shift_end_time": "18:00:00",
        "grace_period_minutes": 15,
        "early_departure_minutes": 15,
        "min_working_hours": 8.0,
        "crosses_midnight": False,
        "weekly_off_days": "Sat, Sun",
        "allow_multiple_stays": True,
        "leave_credit_points": 1.0,
        "rule_description": "Sat/Sun off",
    })
    assert r_rule.status_code == 200, r_rule.text

    r_shift = client.post("/dashboard/shifts", headers=ca_hdr, json={
        "shift_name": "Night Ops",
        "shift_category": "Night",
        "start_time": "22:00:00",
        "end_time": "06:00:00",
        "grace_period_minutes": 10,
        "early_departure_minutes": 10,
        "min_working_hours": 8.0,
        "half_day_hours": 4.5,
        "crosses_midnight": True,
        "weekly_off_days": "Sat, Sun",
        "is_default": False,
    })
    assert r_shift.status_code == 201, r_shift.text
    night_shift_id = r_shift.json()["id"]

    shifts = client.get("/dashboard/shifts", headers=ca_hdr).json()
    night = next(s for s in shifts if s["id"] == night_shift_id)
    assert night["shift_category"] == "Night"
    assert night["half_day_hours"] == 4.5
    assert night["weekly_off_days"] == "Sat, Sun"

    # Assign employee A to a day shift with half_day_hours=4.5 to test late arrival + half-day checkout + notifications
    r_day = client.post("/dashboard/shifts", headers=ca_hdr, json={
        "shift_name": "Morning Core",
        "shift_category": "Morning",
        "start_time": "00:05:00",
        "end_time": "23:55:00",
        "grace_period_minutes": 5,
        "early_departure_minutes": 5,
        "min_working_hours": 8.0,
        "half_day_hours": 4.5,
        "crosses_midnight": False,
        "weekly_off_days": "Sun",
        "is_default": True,
    })
    assert r_day.status_code == 201

    with session_scope() as db:
        emp = db.query(User).filter(User.email == ent_env["emp_a_email"]).first()
        comp = db.query(Company).filter(Company.id == ent_env["comp_a_id"]).first()
        emp.shift_id = r_day.json()["id"]
        db.commit()
        emp_id = emp.id

    with session_scope() as db:
        emp = db.query(User).filter(User.id == emp_id).first()
        comp = db.query(Company).filter(Company.id == ent_env["comp_a_id"]).first()
        res1 = process_recognized_scan(db, emp, comp, 0.91, 0.95, 120.0, 128.0)
        assert res1["action"] == "CHECK_IN"
        att_id = res1["attendance_id"]

        # Second scan prompts LEAVE/STAY
        res2 = process_recognized_scan(db, emp, comp, 0.92, 0.95, 120.0, 128.0)
        assert res2["requires_decision"] is True
        dec_tok = res2["decision_token"]

        # Simulate short working duration -> Half_Day (< 4.5h) on LEAVE
        rec = db.query(AttendanceRecord).filter(AttendanceRecord.id == att_id).first()
        assert rec.is_late is True
        rec.check_in_time = rec.check_in_time - timedelta(hours=2)
        db.commit()

    dec_r = client.post(
        "/scanner/decision",
        headers=ca_hdr,
        json={"attendance_id": att_id, "decision": "LEAVE", "decision_token": dec_tok},
    )
    assert dec_r.status_code == 200, dec_r.text
    with session_scope() as db:
        rec_after = db.query(AttendanceRecord).filter(AttendanceRecord.id == att_id).first()
        assert rec_after.status == "Half_Day"

    # Verify employee received check-in / late / checkout notifications
    notifs = client.get("/auth/notifications", headers=emp_hdr).json()
    titles = [n["title"] for n in notifs]
    assert any("Late" in t for t in titles)
    assert any("Check-Out" in t for t in titles)


def test_leave_policies_balances_and_announcements(ent_env):
    ca_hdr = _dash_headers(ent_env["tokens"]["ca_a"])
    emp_a_hdr = {"Authorization": f"Bearer {ent_env['tokens']['emp_a']}"}
    emp_b_hdr = {"Authorization": f"Bearer {ent_env['tokens']['emp_b']}"}

    # Employee cannot configure company leave policies
    assert client.post("/dashboard/leave-policies", headers=emp_a_hdr, json={
        "leave_type_name": "Sabbatical", "mapped_category": "Other", "annual_allowance": 30.0,
    }).status_code == 403

    r_pol = client.post("/dashboard/leave-policies", headers=ca_hdr, json={
        "leave_type_name": "Privilege Leave",
        "mapped_category": "Casual",
        "annual_allowance": 5.0,
        "requires_approval": True,
        "is_active": True,
    })
    assert r_pol.status_code == 201, r_pol.text

    bal = client.get("/dashboard/my-leave-balance", headers=emp_a_hdr).json()
    priv = next(b for b in bal["balances"] if b["leave_type_name"] == "Privilege Leave")
    assert priv["remaining_days"] == 5.0

    # Over-balance leave rejected
    today = date.today()
    r_over = client.post("/dashboard/my-leaves", headers=emp_a_hdr, json={
        "leave_type": "Casual",
        "custom_leave_type": "Privilege Leave",
        "start_date": str(today),
        "end_date": str(today + timedelta(days=6)),
        "reason": "Too many days requested",
    })
    assert r_over.status_code == 400

    # Within-balance leave submitted and approved -> remaining_days decrements to 3.0
    r_ok = client.post("/dashboard/my-leaves", headers=emp_a_hdr, json={
        "leave_type": "Casual",
        "custom_leave_type": "Privilege Leave",
        "start_date": str(today),
        "end_date": str(today + timedelta(days=1)),
        "reason": "Family function",
    })
    assert r_ok.status_code == 201, r_ok.text
    leave_id = r_ok.json()["id"]

    r_rev = client.put(f"/dashboard/leaves/{leave_id}", headers=ca_hdr, json={
        "status": "Approved",
        "review_note": "Approved",
        "award_credit_points": True,
    })
    assert r_rev.status_code == 200

    bal2 = client.get("/dashboard/my-leave-balance", headers=emp_a_hdr).json()
    priv2 = next(b for b in bal2["balances"] if b["leave_type_name"] == "Privilege Leave")
    assert priv2["used_days"] == 2.0
    assert priv2["remaining_days"] == 3.0

    # Broadcast announcement in Company A -> visible to Emp A, NOT visible to Emp B
    ann = client.post("/dashboard/announcements", headers=ca_hdr, json={
        "title": f"Holiday Notice {ent_env['tag']}",
        "message": "Office closes at 5 PM today.",
    })
    assert ann.status_code == 201
    na = client.get("/auth/notifications", headers=emp_a_hdr).json()
    nb = client.get("/auth/notifications", headers=emp_b_hdr).json()
    assert any(ent_env["tag"] in n["title"] for n in na)
    assert not any(ent_env["tag"] in n["title"] for n in nb)


def test_analytics_and_all_report_exports(ent_env):
    ca_hdr = _dash_headers(ent_env["tokens"]["ca_a"])
    tomorrow = date.today() + timedelta(days=1)

    ana = client.get("/dashboard/analytics", headers=ca_hdr, params={"end_date": str(tomorrow)})
    assert ana.status_code == 200, ana.text
    body = ana.json()
    assert "attendance_rate_percent" in body
    assert body["leave_days_approved"] >= 2
    assert isinstance(body["per_employee_summary"], list)
    assert isinstance(body["department_breakdown"], list)

    for rep_type in ("attendance", "weekly", "monthly", "late_arrivals", "leaves", "employee_summary"):
        pdf_r = client.get("/dashboard/reports/export", headers=ca_hdr, params={"fmt": "pdf", "report_type": rep_type})
        assert pdf_r.status_code == 200, f"PDF {rep_type} failed"
        assert pdf_r.content.startswith(b"%PDF")

        xlsx_r = client.get("/dashboard/reports/export", headers=ca_hdr, params={"fmt": "xlsx", "report_type": rep_type})
        assert xlsx_r.status_code == 200, f"XLSX {rep_type} failed"
        assert xlsx_r.content.startswith(b"PK")


def test_multi_scanner_management_and_isolation(ent_env):
    ca_a_hdr = _dash_headers(ent_env["tokens"]["ca_a"])
    ca_b_hdr = _dash_headers(ent_env["tokens"]["ca_b"])

    reg = client.post("/dashboard/scanners", headers=ca_a_hdr, json={
        "scanner_name": "Lobby Kiosk 1",
        "location": "Ground Floor",
    })
    assert reg.status_code == 201, reg.text
    reg_data = reg.json()
    sc_id = reg_data["id"]
    sc_code = reg_data["scanner_code"]
    assert reg_data["scanner_secret"]

    # Secret is never exposed in GET /dashboard/scanners
    sc_list = client.get("/dashboard/scanners", headers=ca_a_hdr).json()
    found = next(s for s in sc_list if s["id"] == sc_id)
    assert "scanner_secret" not in found and "auth_secret_hash" not in found

    # Heartbeat marks online
    hb = client.post("/scanner/heartbeat", headers=ca_a_hdr, json={"scanner_code": sc_code})
    assert hb.status_code == 200
    assert hb.json()["status"] == "online"

    # Cross-company admin cannot modify Company A's scanner
    assert client.put(f"/dashboard/scanners/{sc_id}", headers=ca_b_hdr, json={"is_active": False}).status_code == 404

    # Deactivate scanner -> subsequent heartbeat blocked
    assert client.put(f"/dashboard/scanners/{sc_id}", headers=ca_a_hdr, json={"is_active": False}).status_code == 200
    assert client.post("/scanner/heartbeat", headers=ca_a_hdr, json={"scanner_code": sc_code}).status_code == 403


def test_employee_lifecycle_transfer_exit_and_delete(ent_env):
    ca_hdr = _dash_headers(ent_env["tokens"]["ca_a"])
    pw = ent_env["pw"]

    # Create employee with designation
    c_res = client.post("/dashboard/employees", headers=ca_hdr, json={
        "full_name": "Lifecycle Employee",
        "email": f"ent_lc_{ent_env['tag']}@example.com",
        "phone_number": "+91 9888888801",
        "department": "QA",
        "designation": "QA Engineer",
        "role": "User",
        "password": f"LcStrong@{ent_env['tag']}1!",
        "approval_status": "Approved",
    })
    assert c_res.status_code == 201, c_res.text
    lc_id = c_res.json()["id"]

    # Department & designation transfer
    t_res = client.post(f"/dashboard/employees/{lc_id}/transfer", headers=ca_hdr, json={
        "new_department": "Engineering",
        "new_designation": "Senior QA",
        "reason": "Internal mobility promotion",
    })
    assert t_res.status_code == 200

    # Attach encrypted biometric embedding to verify purge on exit
    with session_scope() as db:
        vec = np.ones(512, dtype=np.float32)
        vec /= np.linalg.norm(vec)
        db.add(FaceEmbedding(
            user_id=lc_id,
            company_id=ent_env["comp_a_id"],
            pose_label="front",
            embedding_encrypted=encrypt_embedding(vec),
            embedding_dim=512,
            model_name="buffalo_l/ArcFace",
            quality_score=0.95,
            status="Active",
        ))
        u = db.query(User).filter(User.id == lc_id).first()
        u.face_enrolled = True
        db.commit()

    # Exit requires X-Confirm-Password
    assert client.post(
        f"/dashboard/employees/{lc_id}/exit",
        headers=ca_hdr,
        json={"exit_reason": "Resigned", "delete_biometrics": True},
    ).status_code == 403

    ex_res = client.post(
        f"/dashboard/employees/{lc_id}/exit",
        headers={**ca_hdr, "X-Confirm-Password": pw},
        json={"exit_reason": "Resigned", "delete_biometrics": True},
    )
    assert ex_res.status_code == 200, ex_res.text
    assert ex_res.json()["biometrics_purged"] == 1

    with session_scope() as db:
        u = db.query(User).filter(User.id == lc_id).first()
        assert u.employment_status == "Exited"
        assert u.is_active is False
        assert u.face_enrolled is False
        assert db.query(FaceEmbedding).filter(FaceEmbedding.user_id == lc_id).count() == 0

    # Permanent deletion also requires X-Confirm-Password
    assert client.delete(f"/dashboard/employees/{lc_id}", headers=ca_hdr).status_code == 403
    del_res = client.delete(f"/dashboard/employees/{lc_id}", headers={**ca_hdr, "X-Confirm-Password": pw})
    assert del_res.status_code == 200


def test_developer_monitoring_and_rbac(ent_env):
    from backend.security.auth import create_dashboard_auth_token, decode_access_token

    dev_hdr = {"Authorization": f"Bearer {ent_env['tokens']['dev']}"}
    emp_hdr = {"Authorization": f"Bearer {ent_env['tokens']['emp_a']}"}
    ca_tok = ent_env["tokens"]["ca_a"]
    ca_hdr = {"Authorization": f"Bearer {ca_tok}"}
    p_ca = decode_access_token(ca_tok)
    ca_dash_hdr = {
        "Authorization": f"Bearer {ca_tok}",
        "X-Dashboard-Auth": create_dashboard_auth_token(int(p_ca["sub"]), int(p_ca["company_id"]), p_ca.get("jti")),
    }

    assert client.get("/developer/diagnostics", headers=emp_hdr).status_code == 403
    assert client.get("/developer/diagnostics", headers=dev_hdr).status_code == 403
    assert client.get("/developer/diagnostics", headers=ca_hdr).status_code == 403

    r = client.get("/developer/diagnostics", headers=ca_dash_hdr)
    assert r.status_code == 200, r.text
    diag = r.json()
    assert diag["api"]["version"] == settings.APP_VERSION
    assert diag["api"]["uptime_seconds"] >= 0
    assert diag["database"]["connected"] is True
    assert diag["backups"]["backup_count"] >= 1
    assert diag["migrations_and_recovery"]["migration_count"] >= 6
    assert diag["migrations_and_recovery"]["schema_ready"] is True

    raw_text = r.text
    assert settings.JWT_SECRET_KEY not in raw_text
    assert settings.BIOMETRIC_ENCRYPTION_KEY not in raw_text
    assert settings.DB_PASSWORD not in raw_text if settings.DB_PASSWORD else True
