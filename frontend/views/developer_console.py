"""Restricted Developer Console — safe runtime diagnostics only."""
import pandas as pd
import streamlit as st
from frontend.components.ui_kit import render_empty_state
from frontend.utils.api_client import ApiError, api_get, api_post


def render_developer_console() -> None:
    token = st.session_state.get("token")
    if not token:
        st.warning("Authentication required.")
        return

    st.markdown("#### Developer Console — Technical Diagnostics")
    st.caption("Displays runtime health and error logs without exposing passwords, JWT secrets, database credentials, or biometric templates.")

    try:
        diag = api_get("/developer/diagnostics", token=token)
    except ApiError as exc:
        st.error(exc.message)
        return

    api_info = diag.get("api", {})
    res_info = diag.get("resources", {})
    db_info = diag.get("database", {})
    svcs = diag.get("services", {})
    cv = diag.get("face_recognition", {})

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("API Status", api_info.get("status", "unknown").upper())
    c2.metric("Version", api_info.get("version", "2.4.0"))
    c3.metric("MySQL", f"{'CONNECTED' if db_info.get('connected') else 'DISCONNECTED'} ({db_info.get('latency_ms', '—')} ms)")
    c4.metric("Recognition Engine", "READY" if cv.get("recognition_ready") else "MISSING MODEL")
    c5.metric("Error / Security Events", diag.get("metrics", {}).get("error_audit_events", 0))

    if res_info:
        r1, r2, r3 = st.columns(3)
        r1.metric("Host CPU Usage", f"{res_info.get('cpu_percent', 0):.1f}%")
        r2.metric("Host RAM Usage", f"{res_info.get('memory_percent', 0):.1f}% ({res_info.get('memory_used_mb', 0):.0f} / {res_info.get('memory_total_mb', 0):.0f} MB)")
        r3.metric("Backend Process RSS", f"{res_info.get('process_memory_mb', 0):.1f} MB")

    col_a, col_b = st.columns(2)
    with col_a:
        st.markdown("##### Computer Vision Services")
        cv_rows = [
            {"Component": "OpenCV", "Available": cv.get("opencv", {}).get("available"), "Detail": cv.get("opencv", {}).get("version")},
            {"Component": "YOLOv8-Face", "Available": cv.get("yolov8_face", {}).get("available"), "Detail": cv.get("yolov8_face", {}).get("detail")},
            {"Component": "MediaPipe", "Available": cv.get("mediapipe", {}).get("available"), "Detail": cv.get("mediapipe", {}).get("detail")},
            {"Component": "InsightFace / ArcFace", "Available": cv.get("insightface_arcface", {}).get("available"), "Detail": cv.get("insightface_arcface", {}).get("detail")},
            {"Component": "PAD Anti-Spoof (MiniFASNet ONNX)", "Available": cv.get("anti_spoofing_pad", {}).get("available"), "Detail": cv.get("anti_spoofing_pad", {}).get("detail")},
        ]
        st.dataframe(pd.DataFrame(cv_rows), use_container_width=True, hide_index=True)

    with col_b:
        st.markdown("##### Security, Backup & Deployment Checks")
        bkp = diag.get("backups", {})
        mig = diag.get("migrations_and_recovery", {})
        latest_bkp = bkp.get("latest_backup") or {}
        sec_rows = [
            {"Check": "Deployment Version", "Status": f"v{api_info.get('version', '2.4.0')} ({api_info.get('environment')})"},
            {"Check": "Service Started / Uptime", "Status": f"{api_info.get('started_at_utc', '—')} ({api_info.get('uptime_seconds', 0)}s)"},
            {"Check": "Python Version", "Status": api_info.get("python_version")},
            {"Check": "JWT Secret Configured", "Status": "Yes" if svcs.get("jwt_configured") else "Missing"},
            {"Check": "Biometric Key Configured", "Status": "Yes" if svcs.get("biometric_encryption_configured") else "Missing"},
            {"Check": "SMTP Notifications", "Status": "Configured" if svcs.get("smtp_configured") else "Disabled"},
            {"Check": "Database Backups", "Status": f"{bkp.get('backup_count', 0)} file(s) | Latest: {latest_bkp.get('filename', 'None')} ({latest_bkp.get('size_kb', 0)} KB)"},
            {"Check": "Migrations & Schema Recovery", "Status": f"{mig.get('migration_count', 0)} SQL scripts | Latest: {mig.get('latest_migration', '—')} | Ready: {'Yes' if mig.get('schema_ready') else 'Missing tables'}"},
        ]
        st.dataframe(pd.DataFrame(sec_rows), use_container_width=True, hide_index=True)

        cur_role = (st.session_state.get("user") or {}).get("role", "")
        if cur_role == "Company_Admin":
            rc1, rc2 = st.columns([1, 1])
            keep_n = rc1.number_input("Retention Count (Backups to Keep)", min_value=1, max_value=100, value=10, key="dev_bkp_keep")
            if rc2.button("Run Database Backup Now", key="btn_run_db_backup", type="primary", use_container_width=True):
                try:
                    bres = api_post("/dashboard/backups/run", {}, token=token) if int(keep_n) == 10 else api_post(f"/dashboard/backups/run?retain={int(keep_n)}", {}, token=token)
                    st.success(f"{bres.get('message')} ({bres.get('filename')})")
                    st.rerun()
                except ApiError as exc:
                    st.error(exc.message)

    try:
        logs = api_get("/developer/logs", token=token)
        with st.expander("Recent Security & Error Logs"):
            items = logs.get("security_and_error_logs", [])
            if items:
                st.dataframe(pd.DataFrame(items), use_container_width=True, hide_index=True)
            else:
                render_empty_state("No Error Logs", "No security errors or diagnostic exceptions have been recorded.")
        with st.expander("Recent Scanner Rejection / Quality Events"):
            sev = logs.get("scanner_events", [])
            if sev:
                st.dataframe(pd.DataFrame(sev), use_container_width=True, hide_index=True)
            else:
                render_empty_state("No Scanner Warnings", "No recent scanner rejection or quality warnings recorded.")
    except ApiError as exc:
        st.error(exc.message)
