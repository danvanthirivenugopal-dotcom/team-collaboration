"""
Database backup and recovery utility.
Exports all tables cleanly (base64-encoding encrypted binary columns so encrypted
biometrics and MFA secrets remain restorable) and supports safe restoration.
"""
import argparse
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
from sqlalchemy import inspect, text

from backend.config import settings
from backend.database.db import engine


def backup_to_json(output_dir: str = "backups") -> Path:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_file = out_dir / f"{settings.DB_NAME}_backup_{ts}.json"

    inspector = inspect(engine)
    data: dict[str, list[dict]] = {}
    with engine.connect() as conn:
        for table in inspector.get_table_names():
            rows = conn.execute(text(f"SELECT * FROM `{table}`")).mappings().all()
            cleaned = []
            for row in rows:
                item = {}
                for k, v in row.items():
                    if isinstance(v, (bytes, bytearray)):
                        item[k] = "b64:" + base64.b64encode(bytes(v)).decode("ascii")
                    elif v is not None and not isinstance(v, (int, float, bool, str)):
                        item[k] = str(v)
                    else:
                        item[k] = v
                cleaned.append(item)
            data[table] = cleaned

    out_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Backup written to {out_file} ({len(data)} tables).")
    return out_file


def restore_from_json(backup_path: str, apply: bool = False) -> dict[str, int]:
    """
    Validate (dry-run) or restore rows from a JSON backup into existing tables
    using INSERT IGNORE (preserves existing records without dropping tables).
    """
    src = Path(backup_path)
    if not src.exists():
        raise FileNotFoundError(f"Backup file not found: {backup_path}")
    data = json.loads(src.read_text(encoding="utf-8"))
    counts = {table: len(rows) for table, rows in data.items()}
    if not apply:
        return counts

    ordered_tables = [
        "companies",
        "shifts",
        "users",
        "company_memberships",
        "attendance_rules",
        "company_leave_policies",
        "company_scanners",
        "company_holidays",
        "company_announcements",
        "face_embeddings",
        "attendance_records",
        "attendance_correction_requests",
        "attendance_scan_logs",
        "leave_requests",
        "feedback_comments",
        "captcha_verifications",
        "password_reset_tokens",
        "notifications",
        "audit_logs",
        "role_conversion_logs",
        "department_transfer_logs",
        "security_events",
        "system_settings",
        "user_sessions",
    ]
    with engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        try:
            for table in ordered_tables:
                rows = data.get(table, [])
                if not rows:
                    continue
                cols = list(rows[0].keys())
                col_list = ", ".join(f"`{c}`" for c in cols)
                param_list = ", ".join(f":{c}" for c in cols)
                stmt = text(f"INSERT IGNORE INTO `{table}` ({col_list}) VALUES ({param_list})")
                for r in rows:
                    params = {}
                    for k, v in r.items():
                        if isinstance(v, str) and v.startswith("b64:"):
                            params[k] = base64.b64decode(v[4:])
                        else:
                            params[k] = v
                    conn.execute(stmt, params)
        finally:
            conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    return counts


def list_backups(output_dir: str = "backups") -> list[dict]:
    """List existing backup JSON archives ordered newest first (no absolute server paths exposed)."""
    base = Path(output_dir)
    if not base.exists():
        return []
    pattern = f"{settings.DB_NAME}_backup_*.json"
    files = sorted(base.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return [
        {
            "filename": f.name,
            "size_kb": round(f.stat().st_size / 1024.0, 2),
            "modified_at": f.stat().st_mtime,
        }
        for f in files
    ]


def enforce_backup_retention(output_dir: str = "backups", keep: int = 10) -> int:
    """Keep at least the newest `keep` (>=1) backup archives; return count pruned."""
    keep_n = max(1, int(keep))
    base = Path(output_dir)
    if not base.exists():
        return 0
    pattern = f"{settings.DB_NAME}_backup_*.json"
    files = sorted(base.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    pruned = 0
    for stale in files[keep_n:]:
        stale.unlink(missing_ok=True)
        pruned += 1
    return pruned


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Face AI Database Backup & Recovery")
    parser.add_argument("--restore", help="Path to backup JSON file to restore")
    parser.add_argument("--apply", action="store_true", help="Actually execute restore (default is dry-run)")
    args = parser.parse_args()
    if args.restore:
        summary = restore_from_json(args.restore, apply=args.apply)
        print("Restore summary:" if args.apply else "Dry-run summary:", summary)
    else:
        backup_to_json()
