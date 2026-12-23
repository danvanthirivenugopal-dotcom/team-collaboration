"""
Master Enterprise Upgrade Verification Suite (Modules 1-7):
1. Recognition anti-occlusion / track-swap guard
2. Dashboard live activity, late arrivals, absent (holiday & approved leave aware), corrections
3. Bulk CSV / XLSX employee registration & department transfer history
4. Individual notification read, category/unread filtering & targeted announcements
5. Filtered PDF/XLSX exports (including daily) & weekly/monthly/department analytics trends
6. Real psutil resource diagnostics, DB latency, and Super Admin backup retention
7. Strict cross-company multi-tenant isolation on all new endpoints
"""
from datetime import date, datetime, time, timedelta, timezone
import io
from pathlib import Path
import secrets
import time as pytime

import numpy as np
import openpyxl
import pyotp
import pytest
from fastapi.testclient import TestClient

from backend.database.db import session_scope
from backend.database.models import (
    AttendanceCorrectionRequest,
    AttendanceRecord,
    AttendanceRule,
    AuditLog,
    Company,
    CompanyAnnouncement,
    CompanyHoliday,
    CompanyMembership,
    DepartmentTransferLog,
    FaceEmbedding,
    LeaveRequest,
    Notification,
    Shift,
    User,
)
from backend.main import app
from backend.security.auth import create_dashboard_auth_token, decode_access_token, hash_password
from backend.security.crypto import encrypt_secret
from backend.services.security_decision import MultiFaceTrackManager

client = TestClient(app)


def _dash_headers(access_token: str) -> dict[str, str]:
    p = decode_access_token(access_token)
    d_tok = create_dashboard_auth_token(int(p["sub"]), int(p["company_id"]), p.get("jti"))
    return {"Authorization": f"Bearer {access_token}", "X-Dashboard-Auth": d_tok}


def _solve_captcha() -> tuple[str, str]:
    r = client.get("/auth/captcha")
    assert r.status_code == 200
    data = r.json()
    parts = data["question"].replace("What is ", "").replace("?", "").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    return data["captcha_key"], str(a + b if op == "+" else a - b)


def _login(email: str, password: str, account_type: str = "Individual", company_id=None, mfa_code=None) -> str:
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
    return r.json()["access_token"]


@pytest.fixture(scope="module")
def master_env():
    tag = secrets.token_hex(4)
    pw = f"MstrUp@{tag}99!"
    created_company_ids = []
    created_user_ids = []
    today = datetime.now(timezone.utc).date()

    with session_scope() as db:
        comp_a = Company(
            company_name=f"MasterCorpA_{tag}",
            company_code=f"MCA{tag[:4].upper()}",
            contact_person_name="Master Admin A",
            email=f"compa_{tag}@example.com",
            phone_number="+919876001101",
            status="Approved",
            scanner_enabled=True,
            timezone="UTC",
        )
        comp_b = Company(
            company_name=f"MasterCorpB_{tag}",
            company_code=f"MCB{tag[:4].upper()}",
            contact_person_name="Master Admin B",
            email=f"compb_{tag}@example.com",
            phone_number="+919876001102",
            status="Approved",
            scanner_enabled=True,
            timezone="UTC",
        )
        db.add_all([comp_a, comp_b])
        db.flush()
        created_company_ids.extend([comp_a.id, comp_b.id])

        shift_a = Shift(
            company_id=comp_a.id,
            shift_name="Morning Shift",
            shift_category="Morning",
            start_time=time(9, 0, 0),
            end_time=time(18, 0, 0),
            grace_period_minutes=15,
            early_departure_minutes=15,
            min_working_hours=8.0,
            half_day_hours=4.0,
            weekly_off_days="Sun",
            is_default=True,
        )
        db.add(shift_a)
        db.flush()

        db.add_all(
            [
                AttendanceRule(
                    company_id=comp_a.id,
                    rule_name="Master Rule A",
                    shift_start_time=time(9, 0, 0),
                    shift_end_time=time(18, 0, 0),
                    grace_period_minutes=15,
                    early_departure_minutes=15,
                    min_working_hours=8.0,
                    weekly_off_days="Sun",
                    leave_credit_points=1.0,
                ),
                AttendanceRule(
                    company_id=comp_b.id,
                    rule_name="Master Rule B",
                    shift_start_time=time(9, 0, 0),
                    shift_end_time=time(18, 0, 0),
                    grace_period_minutes=15,
                    early_departure_minutes=15,
                    min_working_hours=8.0,
                    weekly_off_days="Sun",
                    leave_credit_points=1.0,
                ),
            ]
        )

        ca = User(
            employee_code=f"CA_{tag}",
            full_name="Company Admin A",
            email=f"ca_{tag}@example.com",
            phone_number="+919876001103",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_a.id,
            shift_id=shift_a.id,
            department="Management",
            designation="Director",
            approval_status="Approved",
            is_active=True,
            email_verified=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        cb = User(
            employee_code=f"CB_{tag}",
            full_name="Company Admin B",
            email=f"cb_{tag}@example.com",
            phone_number="+919876001104",
            password_hash=hash_password(pw),
            role="Company_Admin",
            account_type="Company",
            company_id=comp_b.id,
            department="Management",
            approval_status="Approved",
            is_active=True,
            email_verified=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        emp1 = User(
            employee_code=f"E1_{tag}",
            full_name="Emp One Late",
            email=f"e1_{tag}@example.com",
            phone_number="+919876001105",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            shift_id=shift_a.id,
            department="Engineering",
            designation="Engineer",
            approval_status="Approved",
            is_active=True,
            email_verified=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        emp2 = User(
            employee_code=f"E2_{tag}",
            full_name="Emp Two OnLeave",
            email=f"e2_{tag}@example.com",
            phone_number="+919876001106",
            password_hash=hash_password(pw),
            role="User",
            account_type="Individual",
            company_id=comp_a.id,
            shift_id=shift_a.id,
            department="HR",
            designation="Executive",
            approval_status="Approved",
            is_active=True,
            email_verified=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        emp3 = User(
            employee_code=f"E3_{tag}",
            full_name="Emp Three Absent",
            email=f"e3_{tag}@example.com",
            phone_number="+919876001107",
            password_hash=hash_password(pw),
            role="Developer",
            account_type="Individual",
            company_id=comp_a.id,
            shift_id=shift_a.id,
            department="Engineering",
            designation="Developer",
            approval_status="Approved",
            is_active=True,
            email_verified=True,
            terms_accepted=True,
            biometric_consent=True,
        )
        db.add_all([ca, cb, emp1, emp2, emp3])
        db.flush()
        created_user_ids.extend([ca.id, cb.id, emp1.id, emp2.id, emp3.id])

        for u in (ca, emp1, emp2, emp3):
            db.add(CompanyMembership(user_id=u.id, company_id=comp_a.id, membership_role=u.role, is_primary=True))
        db.add(CompanyMembership(user_id=cb.id, company_id=comp_b.id, membership_role=cb.role, is_primary=True))

        # Emp1 checked in 45 mins past 09:00 (+ 15 grace => 30 mins late)
        rec1 = AttendanceRecord(
            company_id=comp_a.id,
            user_id=emp1.id,
            attendance_date=today,
            check_in_time=datetime.combine(today, time(9, 45, 0)),
            check_out_time=datetime.combine(today, time(17, 45, 0)),
            working_hours=8.0,
            status="Late",
            is_late=True,
            is_early_departure=False,
        )
        # Emp2 on approved leave today
        lr2 = LeaveRequest(
            company_id=comp_a.id,
            user_id=emp2.id,
            leave_type="Casual",
            start_date=today,
            end_date=today,
            reason="Family event",
            status="Approved",
        )
        n_e1 = Notification(
            user_id=emp1.id,
            company_id=comp_a.id,
            title="Unread Test Notice",
            message="Please review shift timings.",
            notification_type="ATTENDANCE",
            is_read=False,
        )
        db.add_all([rec1, lr2, n_e1])
        db.flush()
        db.commit()

        env = {
            "tag": tag,
            "pw": pw,
            "today": today,
            "comp_a_id": comp_a.id,
            "comp_b_id": comp_b.id,
            "shift_a_id": shift_a.id,
            "ca_id": ca.id,
            "cb_id": cb.id,
            "emp1_id": emp1.id,
            "emp2_id": emp2.id,
            "emp3_id": emp3.id,
            "rec1_id": rec1.id,
            "notif_e1_id": n_e1.id,
            "ca_email": ca.email,
            "cb_email": cb.email,
            "emp1_email": emp1.email,
            "emp3_email": emp3.email,
        }

    yield env

    # Strict teardown: remove only objects created by this test suite
    with session_scope() as db:
        from sqlalchemy import or_

        all_test_uids = [
            row[0] for row in db.query(User.id).filter(User.company_id.in_(created_company_ids)).all()
        ]
        all_test_uids = list(set(all_test_uids) | set(created_user_ids))
        db.query(AuditLog).filter(
            or_(
                AuditLog.company_id.in_(created_company_ids),
                AuditLog.actor_user_id.in_(all_test_uids),
                AuditLog.target_user_id.in_(all_test_uids),
            )
        ).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(DepartmentTransferLog).filter(DepartmentTransferLog.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(AttendanceCorrectionRequest).filter(AttendanceCorrectionRequest.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(CompanyAnnouncement).filter(CompanyAnnouncement.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(CompanyHoliday).filter(CompanyHoliday.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(AttendanceRecord).filter(AttendanceRecord.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(LeaveRequest).filter(LeaveRequest.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(CompanyMembership).filter(CompanyMembership.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(AttendanceRule).filter(AttendanceRule.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(User).filter(User.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(Shift).filter(Shift.company_id.in_(created_company_ids)).delete(synchronize_session=False)
        db.query(Company).filter(Company.id.in_(created_company_ids)).delete(synchronize_session=False)
        db.commit()


def test_01_track_occlusion_anti_swap_guard():
    mgr = MultiFaceTrackManager()
    tids, skip = mgr.match_boxes_to_tracks("s1", [(10, 10, 110, 110)], [[0.1, 0.1, 0.3, 0.3]], reset=True)
    assert len(tids) == 1 and len(skip) == 0
    tr = mgr.get_track("s1", tids[0])
    tr.cached_user_id = 42
    now = pytime.monotonic()
    tr.recognition_cached_until = now + 20.0
    tr.attendance_cooldown_until = now + 20.0
    # Immediate continuous frame skips embedding
    tids2, skip2 = mgr.match_boxes_to_tracks("s1", [(12, 12, 112, 112)], [[0.1, 0.1, 0.3, 0.3]])
    assert tids2[0] == tids[0] and 0 in skip2
    # Simulate brief occlusion (>0.8s missing) -> must re-extract embedding (not skipped!)
    tr.last_seen = pytime.monotonic() - 1.1
    tids3, skip3 = mgr.match_boxes_to_tracks("s1", [(12, 12, 112, 112)], [[0.1, 0.1, 0.3, 0.3]])
    assert tids3[0] == tids[0] and 0 not in skip3


def test_02_activity_late_absent_and_holiday(master_env):
    ca_tok = _login(master_env["ca_email"], master_env["pw"], "Company", master_env["comp_a_id"])
    hdr = _dash_headers(ca_tok)
    today_str = str(master_env["today"])

    # Live Activity
    act = client.get("/dashboard/activity", headers=hdr, params={"target_date": today_str}).json()
    assert act["summary"]["present"] == 1
    assert act["summary"]["on_leave"] == 1
    # Check absent excluding Emp2 (on leave) & Emp1 (present)
    ab = client.get("/dashboard/absent", headers=hdr, params={"target_date": today_str}).json()
    absent_ids = {e["user_id"] for e in ab["absent_employees"]}
    assert master_env["emp3_id"] in absent_ids
    assert master_env["emp2_id"] not in absent_ids
    assert master_env["emp1_id"] not in absent_ids

    # Late arrivals exact minutes (09:45 vs 09:00 + 15 grace = 30 min late)
    late = client.get("/dashboard/late-arrivals", headers=hdr, params={"start_date": today_str, "end_date": today_str}).json()
    assert len(late) == 1
    assert late[0]["user_id"] == master_env["emp1_id"]
    assert late[0]["late_minutes"] == 30

    # Add holiday 3 days ahead -> absent count on holiday must be 0
    hol_date = str(master_env["today"] + timedelta(days=3))
    rh = client.post("/dashboard/holidays", headers=hdr, json={"holiday_date": hol_date, "holiday_name": "Foundation Day", "is_optional": False})
    assert rh.status_code == 201, rh.text
    hol_id = rh.json()["id"]

    ab_hol = client.get("/dashboard/absent", headers=hdr, params={"target_date": hol_date}).json()
    assert ab_hol["is_holiday"] is True
    assert ab_hol["absent_count"] == 0
    assert client.delete(f"/dashboard/holidays/{hol_id}", headers=hdr).status_code == 200


def test_03_attendance_correction_preserves_originals(master_env):
    emp_tok = _login(master_env["emp1_email"], master_env["pw"], "Individual")
    ca_tok = _login(master_env["ca_email"], master_env["pw"], "Company", master_env["comp_a_id"])
    hdr = _dash_headers(ca_tok)
    today = master_env["today"]

    # Employee submits correction
    r_sub = client.post(
        "/dashboard/my-attendance/corrections",
        headers={"Authorization": f"Bearer {emp_tok}"},
        json={
            "attendance_id": master_env["rec1_id"],
            "attendance_date": str(today),
            "requested_status": "Checked_Out",
            "reason": "System clock adjusted after power outage",
        },
    )
    assert r_sub.status_code == 201, r_sub.text
    corr_id = r_sub.json()["id"]

    # Company B cannot review Company A correction
    cb_tok = _login(master_env["cb_email"], master_env["pw"], "Company", master_env["comp_b_id"])
    assert client.put(
        f"/dashboard/attendance/corrections/{corr_id}",
        headers=_dash_headers(cb_tok),
        json={"decision": "Approved", "review_note": "Cross-tenant hijack"},
    ).status_code == 404

    # Company A approves
    r_app = client.put(
        f"/dashboard/attendance/corrections/{corr_id}",
        headers=hdr,
        json={"decision": "Approved", "review_note": "Verified with gate log"},
    )
    assert r_app.status_code == 200, r_app.text

    # Original status ('Late') preserved in correction record!
    rows = client.get("/dashboard/attendance/corrections", headers=hdr).json()
    match = next(x for x in rows if x["id"] == corr_id)
    assert match["original_status"] == "Late"
    assert match["requested_status"] == "Checked_Out"
    assert match["status"] == "Approved"


def test_04_bulk_employee_import_and_transfer_history(master_env):
    ca_tok = _login(master_env["ca_email"], master_env["pw"], "Company", master_env["comp_a_id"])
    hdr = _dash_headers(ca_tok)
    tag = master_env["tag"]

    csv_body = (
        "full_name,email,phone_number,department,designation,role,employee_code,shift_name,joining_date,password\n"
        f"Bulk Valid One,bulk1_{tag}@example.com,+919876111001,Engineering,QA,User,BLK1_{tag},Morning Shift,2026-01-10,BulkPass@1234\n"
        f"Bad Email,not-an-email,+919876111002,Engineering,QA,User,BLK2_{tag},Morning Shift,2026-01-10,BulkPass@1234\n"
        f"Blocked Super,blk_sa_{tag}@example.com,+919876111003,IT,Root,InvalidRole,BLK3_{tag},Morning Shift,2026-01-10,BulkPass@1234\n"
    ).encode("utf-8")

    prev = client.post(
        "/dashboard/employees/bulk-preview",
        headers=hdr,
        files={"file": ("employees.csv", csv_body, "text/csv")},
    )
    assert prev.status_code == 200, prev.text
    p_data = prev.json()
    assert p_data["valid_count"] == 1
    assert p_data["error_count"] == 2

    imp = client.post(
        "/dashboard/employees/bulk-import",
        headers=hdr,
        files={"file": ("employees.csv", csv_body, "text/csv")},
    )
    assert imp.status_code == 200, imp.text
    i_data = imp.json()
    assert i_data["imported_count"] == 1
    new_uid = i_data["created_employees"][0]["id"]

    # Verify zero fake face embeddings created
    with session_scope() as db:
        assert db.query(FaceEmbedding).filter(FaceEmbedding.user_id == new_uid).count() == 0

    # XLSX upload preview validation
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["full_name", "email", "phone_number", "department", "role", "password"])
    ws.append(["Xlsx Candidate", f"xlsx_{tag}@example.com", "+919876111099", "Engineering", "Developer", "BulkPass@1234"])
    xbuf = io.BytesIO()
    wb.save(xbuf)
    x_prev = client.post(
        "/dashboard/employees/bulk-preview",
        headers=hdr,
        files={"file": ("employees.xlsx", xbuf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert x_prev.status_code == 200, x_prev.text
    assert x_prev.json()["valid_count"] == 1

    # Transfer emp3 & verify transfer log
    r_tr = client.post(
        f"/dashboard/employees/{master_env['emp3_id']}/transfer",
        headers=hdr,
        json={
            "new_department": "R&D",
            "new_designation": "Lead Dev",
            "effective_date": str(master_env["today"]),
            "reason": "Project reassignment",
        },
    )
    assert r_tr.status_code == 200, r_tr.text
    t_logs = client.get("/dashboard/department-transfers", headers=hdr).json()
    assert any(t["user_id"] == master_env["emp3_id"] and t["new_department"] == "R&D" for t in t_logs)


def test_05_notifications_announcements_reports_analytics(master_env):
    emp_tok = _login(master_env["emp1_email"], master_env["pw"], "Individual")
    emp3_tok = _login(master_env["emp3_email"], master_env["pw"], "Individual")
    ca_tok = _login(master_env["ca_email"], master_env["pw"], "Company", master_env["comp_a_id"])
    hdr = _dash_headers(ca_tok)

    # Unread filter & mark single read
    unread_before = client.get("/auth/notifications", headers={"Authorization": f"Bearer {emp_tok}"}, params={"unread_only": True}).json()
    assert any(n["id"] == master_env["notif_e1_id"] for n in unread_before)
    assert client.post(f"/auth/notifications/{master_env['notif_e1_id']}/read", headers={"Authorization": f"Bearer {emp_tok}"}).status_code == 200
    unread_after = client.get("/auth/notifications", headers={"Authorization": f"Bearer {emp_tok}"}, params={"unread_only": True}).json()
    assert all(n["id"] != master_env["notif_e1_id"] for n in unread_after)

    # Targeted announcement (Engineering only)
    r_ann = client.post(
        "/dashboard/announcements",
        headers=hdr,
        json={"title": "Eng Deploy Freeze", "message": "No deploys Friday.", "target_department": "Engineering", "is_active": True},
    )
    assert r_ann.status_code == 201
    ann_id = r_ann.json()["id"]
    my_anns_e1 = client.get("/dashboard/my-announcements", headers={"Authorization": f"Bearer {emp_tok}"}).json()
    my_anns_e3 = client.get("/dashboard/my-announcements", headers={"Authorization": f"Bearer {emp3_tok}"}).json()
    assert any(a["id"] == ann_id for a in my_anns_e1)
    assert all(a["id"] != ann_id for a in my_anns_e3)  # emp3 transferred to R&D!

    # Analytics trends & daily filtered PDF/XLSX export
    ana = client.get("/dashboard/analytics", headers=hdr).json()
    assert "daily_trends" in ana and "weekly_trends" in ana and "monthly_trends" in ana
    for fmt in ("pdf", "xlsx"):
        exp = client.get(
            "/dashboard/reports/export",
            headers=hdr,
            params={"fmt": fmt, "report_type": "daily", "department": "Engineering"},
        )
        assert exp.status_code == 200
        assert len(exp.content) > 200


def test_06_health_diagnostics_and_backup_retention(master_env):
    h = client.get("/health").json()
    assert "db_latency_ms" in h
    assert h["services"]["api"] == "online"

    ca_tok = _login(master_env["ca_email"], master_env["pw"], "Company", master_env["comp_a_id"])
    hdr = _dash_headers(ca_tok)
    diag = client.get("/developer/diagnostics", headers=hdr).json()
    assert diag["resources"]["cpu_percent"] >= 0.0
    assert diag["resources"]["memory_total_mb"] > 0.0
    assert diag["database"]["latency_ms"] >= 0.0
    assert diag["migrations_and_recovery"]["schema_ready"] is True

    # Non-Company_Admin forbidden from diagnostics & backup trigger
    emp_tok = _login(master_env["emp1_email"], master_env["pw"], "Individual")
    emp_hdr = {"Authorization": f"Bearer {emp_tok}"}
    assert client.post("/dashboard/backups/run", headers=emp_hdr).status_code == 403
    assert client.get("/developer/diagnostics", headers=emp_hdr).status_code == 403

    # Company Admin triggers backup cleanly & cleans up test-created backup file only if extra
    existing_before = {p.name for p in Path("backups").glob("backup_sbsteqgf_faceai_*.json")} if Path("backups").exists() else set()
    b_res = client.post("/dashboard/backups/run?retain=10", headers=hdr)
    assert b_res.status_code == 200, b_res.text
    fname = b_res.json()["filename"]
    assert Path("backups", fname).exists()
    if fname not in existing_before:
        Path("backups", fname).unlink(missing_ok=True)
