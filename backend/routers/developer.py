"""Restricted Developer Console API — diagnostics without exposing secrets or biometrics."""
from datetime import datetime, timezone
from pathlib import Path
import platform
import sys
import time
import psutil
from fastapi import APIRouter, Depends
from sqlalchemy import func, inspect
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.db import check_db_health_timed, engine, get_db
from backend.database.models import AttendanceScanLog, AuditLog, User
from backend.security.auth import get_active_company_id, require_verified_company_dashboard
from backend.services.face_engine import face_engine

router = APIRouter(prefix="/developer", tags=["System Diagnostics"])

DEV_ROLES = ("Company_Admin",)
_APP_STARTED_AT = time.monotonic()
_APP_STARTED_UTC = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@router.get("/diagnostics")
def get_diagnostics(
    current_user: User = Depends(require_verified_company_dashboard(DEV_ROLES)),
    db: Session = Depends(get_db),
):
    cid = get_active_company_id(current_user)
    db_ok, db_msg, db_latency_ms = check_db_health_timed()
    cv_status = face_engine.get_status()
    vm = psutil.virtual_memory()
    proc = psutil.Process()
    cpu_pct = round(float(psutil.cpu_percent(interval=0.05)), 1)
    ram_total_mb = round(vm.total / (1024 * 1024), 1)
    ram_used_mb = round(vm.used / (1024 * 1024), 1)
    proc_rss_mb = round(proc.memory_info().rss / (1024 * 1024), 1)

    # Backup monitoring (non-sensitive summary only; no raw credentials or host secrets)
    backup_dir = _PROJECT_ROOT / "backups"
    backup_files = []
    if backup_dir.exists():
        backup_files = sorted(
            [p for p in backup_dir.iterdir() if p.is_file() and p.suffix.lower() in (".json", ".enc", ".sql", ".gz")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    latest_backup = None
    if backup_files:
        lb = backup_files[0]
        latest_backup = {
            "filename": lb.name,
            "size_kb": round(lb.stat().st_size / 1024.0, 2),
            "modified_utc": datetime.fromtimestamp(lb.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        }

    # Migration & schema recovery status
    migrations_dir = _PROJECT_ROOT / "backend" / "database" / "migrations"
    migration_scripts = sorted(p.name for p in migrations_dir.glob("*.sql")) if migrations_dir.exists() else []
    table_names = set()
    try:
        table_names = set(inspect(engine).get_table_names())
    except Exception:
        table_names = set()
    enterprise_tables = [
        "company_leave_policies",
        "company_scanners",
        "security_events",
        "shifts",
        "audit_logs",
        "company_holidays",
        "attendance_correction_requests",
        "company_announcements",
        "department_transfer_logs",
    ]
    missing_tables = [t for t in enterprise_tables if t not in table_names]

    return {
        "api": {
            "status": "online",
            "version": settings.APP_VERSION,
            "started_at_utc": _APP_STARTED_UTC,
            "uptime_seconds": int(max(0.0, time.monotonic() - _APP_STARTED_AT)),
            "environment": settings.APP_ENV,
            "python_version": sys.version.split()[0],
            "platform": platform.system(),
            "timezone": settings.TIMEZONE,
        },
        "resources": {
            "cpu_percent": cpu_pct,
            "memory_percent": round(float(vm.percent), 1),
            "memory_used_mb": ram_used_mb,
            "memory_total_mb": ram_total_mb,
            "process_memory_mb": proc_rss_mb,
        },
        "database": {
            "connected": db_ok,
            "status": db_msg,
            "latency_ms": db_latency_ms,
            "dialect": "mysql+pymysql",
        },
        "face_recognition": cv_status,
        "services": {
            "smtp_configured": settings.smtp_configured,
            "jwt_configured": bool(settings.JWT_SECRET_KEY and not settings.JWT_SECRET_KEY.startswith("REPLACE_")),
            "biometric_encryption_configured": bool(
                settings.BIOMETRIC_ENCRYPTION_KEY and not settings.BIOMETRIC_ENCRYPTION_KEY.startswith("REPLACE_")
            ),
        },
        "backups": {
            "directory_present": backup_dir.exists(),
            "backup_count": len(backup_files),
            "latest_backup": latest_backup,
        },
        "migrations_and_recovery": {
            "migration_count": len(migration_scripts),
            "latest_migration": migration_scripts[-1] if migration_scripts else None,
            "active_table_count": len(table_names),
            "schema_ready": len(missing_tables) == 0,
            "missing_core_tables": missing_tables,
        },
        "metrics": {
            "total_scan_logs": db.query(func.count(AttendanceScanLog.id)).filter(AttendanceScanLog.company_id == cid).scalar() or 0,
            "error_audit_events": db.query(func.count(AuditLog.id)).filter(AuditLog.company_id == cid, AuditLog.severity.in_(["ERROR", "SECURITY"])).scalar() or 0,
        },
    }


@router.get("/logs")
def get_error_logs(
    current_user: User = Depends(require_verified_company_dashboard(DEV_ROLES)),
    db: Session = Depends(get_db),
):
    cid = get_active_company_id(current_user)
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.company_id == cid, AuditLog.severity.in_(["WARNING", "ERROR", "SECURITY"]))
        .order_by(AuditLog.created_at.desc())
        .limit(100)
        .all()
    )
    scan_errors = (
        db.query(AttendanceScanLog)
        .filter(
            AttendanceScanLog.company_id == cid,
            AttendanceScanLog.event_type.in_([
                "LOW_QUALITY",
                "LIVENESS_FAILED",
                "POSSIBLE_PRESENTATION_ATTACK",
                "MULTIPLE_FACES",
                "VERIFICATION_UNCERTAIN",
                "UNKNOWN_FACE",
                "ERROR",
            ]),
        )
        .order_by(AttendanceScanLog.created_at.desc())
        .limit(50)
        .all()
    )
    return {
        "security_and_error_logs": [
            {
                "id": l.id,
                "action": l.action,
                "severity": l.severity,
                "details": l.details,
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in logs
        ],
        "scanner_events": [
            {
                "id": s.id,
                "event_type": s.event_type,
                "message": s.message,
                "liveness_score": s.liveness_score,
                "blur_score": s.blur_score,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in scan_errors
        ],
    }
