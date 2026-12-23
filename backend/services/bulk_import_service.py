"""
Bulk employee CSV / Excel validation and import service.
Validates format, emails, duplicate employee codes/emails/memberships, permissible roles,
and valid shifts WITHOUT ever generating fake biometric templates or unauthorized roles.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timezone
from typing import Optional

from fastapi import UploadFile
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from backend.security.auth import hash_password, validate_password_strength
from backend.database.models import Company, CompanyMembership, Shift, User
from backend.services.audit_service import log_audit
from backend.services.notification_service import create_notification

ALLOWED_BULK_ROLES = {"Guest", "User", "Premium_User", "Developer", "Admin", "Company_Admin"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def _parse_optional_date(raw: object) -> Optional[date]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    txt = str(raw).strip()
    if not txt:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(txt, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid date '{txt}' (expected YYYY-MM-DD)")


def _normalize_header(h: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(h or "").strip().lower()).strip("_")


def parse_employee_upload(filename: str, content: bytes) -> list[dict]:
    """Parse CSV or XLSX employee upload into normalized row dicts."""
    lower = (filename or "").lower()
    rows: list[dict] = []

    if lower.endswith(".xlsx") or lower.endswith(".xlsm"):
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
        if not raw_rows:
            return []
        headers = [_normalize_header(c) for c in raw_rows[0]]
        for idx, vals in enumerate(raw_rows[1:], start=2):
            if vals is None or all(v is None or str(v).strip() == "" for v in vals):
                continue
            item = {"_row_number": idx}
            for col_i, key in enumerate(headers):
                if key:
                    item[key] = vals[col_i] if col_i < len(vals) else None
            rows.append(item)
        return rows

    if lower.endswith(".csv"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            return []
        header_map = {orig: _normalize_header(orig) for orig in reader.fieldnames if orig is not None}
        for idx, rec in enumerate(reader, start=2):
            if not rec or all(v is None or str(v).strip() == "" for v in rec.values()):
                continue
            item = {"_row_number": idx}
            for orig, norm in header_map.items():
                if norm:
                    item[norm] = rec.get(orig)
            rows.append(item)
        return rows

    raise ValueError("Unsupported file format. Please upload a .csv or .xlsx file.")


def validate_bulk_rows(db: Session, company_id: int, raw_rows: list[dict]) -> dict:
    """Validate parsed employee rows against company constraints and existing DB records."""
    existing_emails = {e[0].strip().lower() for e in db.query(User.email).all() if e[0]}
    existing_codes = {
        c[0].strip().upper()
        for c in db.query(User.employee_code).filter(User.employee_code.isnot(None)).all()
        if c[0]
    }
    shifts = db.query(Shift).filter(Shift.company_id == company_id).all()
    shift_by_name = {s.shift_name.strip().lower(): s.id for s in shifts}
    shift_by_id = {s.id: s.id for s in shifts}

    seen_emails: set[str] = set()
    seen_codes: set[str] = set()
    valid_rows: list[dict] = []
    errors: list[dict] = []

    for r in raw_rows:
        row_num = int(r.get("_row_number") or 0)
        full_name = str(r.get("full_name") or r.get("name") or "").strip()
        email = str(r.get("email") or r.get("email_id") or "").strip().lower()
        phone = str(r.get("phone_number") or r.get("phone") or "").strip()
        department = str(r.get("department") or "").strip() or None
        designation = str(r.get("designation") or "").strip() or None
        role_raw = str(r.get("role") or "User").strip()
        emp_code = str(r.get("employee_code") or r.get("employee_id") or "").strip().upper() or None
        temp_password = str(r.get("password") or r.get("temporary_password") or "TempPass@123").strip()
        shift_raw = str(r.get("shift") or r.get("shift_name") or r.get("shift_id") or "").strip()

        row_errs: list[str] = []
        if len(full_name) < 2:
            row_errs.append("Full name must be at least 2 characters.")
        if not email or not EMAIL_RE.match(email):
            row_errs.append("Invalid or missing email address.")
        elif email in existing_emails:
            row_errs.append(f"Email '{email}' is already registered.")
        elif email in seen_emails:
            row_errs.append(f"Duplicate email '{email}' inside uploaded file.")

        if len(phone) < 6:
            row_errs.append("Phone number must be at least 6 characters.")

        if role_raw not in ALLOWED_BULK_ROLES:
            row_errs.append(f"Role '{role_raw}' is not permitted for bulk import.")

        if emp_code:
            if emp_code in existing_codes:
                row_errs.append(f"Employee ID '{emp_code}' already exists.")
            elif emp_code in seen_codes:
                row_errs.append(f"Duplicate Employee ID '{emp_code}' inside uploaded file.")

        pw_ok, _, pw_issues = validate_password_strength(temp_password)
        if not pw_ok:
            row_errs.append(f"Weak password: {' '.join(pw_issues)}")

        resolved_shift_id: Optional[int] = None
        if shift_raw:
            if shift_raw.isdigit() and int(shift_raw) in shift_by_id:
                resolved_shift_id = int(shift_raw)
            elif shift_raw.lower() in shift_by_name:
                resolved_shift_id = shift_by_name[shift_raw.lower()]
            else:
                row_errs.append(f"Shift '{shift_raw}' not found in this company.")

        joining_dt: Optional[date] = None
        try:
            joining_dt = _parse_optional_date(r.get("joining_date"))
        except ValueError as exc:
            row_errs.append(str(exc))

        if row_errs:
            errors.append(
                {
                    "row": row_num,
                    "email": email or "-",
                    "full_name": full_name or "-",
                    "errors": row_errs,
                }
            )
            continue

        seen_emails.add(email)
        if emp_code:
            seen_codes.add(emp_code)

        valid_rows.append(
            {
                "row": row_num,
                "full_name": full_name,
                "email": email,
                "phone_number": phone,
                "department": department,
                "designation": designation,
                "role": role_raw,
                "employee_code": emp_code,
                "shift_id": resolved_shift_id,
                "joining_date": joining_dt.isoformat() if joining_dt else None,
                "password": temp_password,
            }
        )

    return {
        "total_rows": len(raw_rows),
        "valid_count": len(valid_rows),
        "error_count": len(errors),
        "valid_rows": valid_rows,
        "errors": errors,
    }


def execute_bulk_import(
    db: Session,
    company: Company,
    actor: User,
    raw_rows: list[dict],
    ip_address: Optional[str] = None,
) -> dict:
    """Persist validated employee records without creating any biometric embeddings."""
    validation = validate_bulk_rows(db, company.id, raw_rows)
    valid_rows = validation["valid_rows"]
    created: list[dict] = []

    next_seq = db.query(User).count() + 1
    for item in valid_rows:
        emp_code = item["employee_code"] or f"EMP-{company.id:03d}-{next_seq:04d}"
        next_seq += 1
        while db.query(User.id).filter(User.employee_code == emp_code).first() is not None:
            emp_code = f"EMP-{company.id:03d}-{next_seq:04d}"
            next_seq += 1

        j_date = date.fromisoformat(item["joining_date"]) if item["joining_date"] else None
        user = User(
            employee_code=emp_code,
            full_name=item["full_name"],
            email=item["email"],
            phone_number=item["phone_number"],
            password_hash=hash_password(item["password"]),
            role=item["role"],
            account_type="Individual",
            company_id=company.id,
            shift_id=item["shift_id"],
            department=item["department"],
            designation=item["designation"],
            employment_status="Active",
            joining_date=j_date,
            approval_status="Approved",
            approved_by=actor.id,
            approved_at=datetime.now(timezone.utc).replace(tzinfo=None),
            is_active=True,
            email_verified=True,
            terms_accepted=True,
            biometric_consent=False,
        )
        db.add(user)
        db.flush()
        db.add(
            CompanyMembership(
                user_id=user.id,
                company_id=company.id,
                membership_role=item["role"],
                is_primary=True,
            )
        )
        create_notification(
            db,
            title="Account Provisioned",
            message=(
                f"Welcome to {company.company_name}! Your account ({emp_code}) was created. "
                "Please complete live face enrollment before using the attendance scanner."
            ),
            notification_type="SYSTEM",
            user_id=user.id,
            company_id=company.id,
        )
        created.append(
            {
                "id": user.id,
                "employee_code": user.employee_code,
                "full_name": user.full_name,
                "email": user.email,
                "role": user.role,
                "department": user.department,
                "face_enrolled": False,
            }
        )

    if created:
        log_audit(
            db,
            action="BULK_EMPLOYEE_IMPORT",
            details=f"Imported {len(created)} employee(s); skipped {validation['error_count']} invalid row(s).",
            actor_user_id=actor.id,
            company_id=company.id,
            ip_address=ip_address,
        )
        db.commit()

    return {
        "imported_count": len(created),
        "error_count": validation["error_count"],
        "created_employees": created,
        "errors": validation["errors"],
    }
