# Face AI Attendance System — Workflow Test Checklist

**Date:** 2026-12-22  
**Statuses:** `PASS`, `FAIL`, `BLOCKED`, `NOT TESTED`

| # | Workflow | Verification Source | Status | Notes |
| --- | --- | --- | --- | --- |
| 1 | Company registration (5 poses -> Pending Verification) | `test_registration_and_company_login_workflow.py` | PASS | No `Company_Admin` privileges before activation |
| 2 | Company verification & atomic activation | `test_registration_and_company_login_workflow.py`, `test_company_auto_approval.py` | PASS | Sets `Approved`/`Verified`, promotes founder to `Company_Admin` |
| 3 | User registration (searchable verified company -> Pending Approval) | `test_registration_and_company_login_workflow.py` | PASS | Rejects missing/unverified/suspended companies |
| 4 | Personal-email Company Login & active membership enforcement | `test_registration_and_company_login_workflow.py`, `test_audit_fixes.py` | PASS | Dead `CompanyMembership` bug fixed; tampered `company_id` rejected (403) |
| 5 | Individual Login blocks suspended/rejected/unverified companies | `test_audit_fixes.py` | PASS | Verified HTTP 403 |
| 6 | 6-Role RBAC & zero Super Admin leftovers | `test_six_role_rbac.py`, static audit | PASS | 0 Super Admin refs in `frontend/`; leftovers cleaned in services |
| 7 | Guest promotion & Admin operational boundaries | `test_six_role_rbac.py`, `test_user_management_and_role_conversion.py` | PASS | Guest cannot mark attendance |
| 8 | Guest & Premium User scan log ENUM persistence | `test_audit_fixes.py` + migration `016` | PASS | Fixed missing `GUEST_ATTENDANCE_BLOCKED` & `PREMIUM_ATTENDANCE_BLOCKED` |
| 9 | Company Admin Dashboard Face Auth (employee higher-score bypass fix) | `test_audit_fixes.py`, `test_company_dashboard_face_auth.py` | PASS | Rejects probe when `amb_res["best_uid"] != admin_user.id` (403) |
| 10 | Attendance Check-In / Leave / Stay / No duplicate check-out | `test_e2e_api.py`, `test_master_enterprise_upgrade.py` | PASS | Transactional row locks verified |
| 11 | Anti-Spoofing / PAD (ONNX MiniFASNet ensemble + temporal check) | `test_anti_spoofing.py` | PASS | Synthetic/mocked tests pass; live physical spoof dataset NOT TESTED |
| 12 | Twin & similar-face ambiguity handling + secondary PIN | `test_twin_and_similar_face_verification.py` | PASS | 5/5 passed after `twin_env` `CompanyMembership` fixture fix |
| 13 | Multi-face scanner detection & tracking | `test_multi_face_scanner.py` | PASS | Track reset completeness bug fixed |
| 14 | Live webcam hardware streaming & disconnect callback | Hardware camera | NOT TESTED | Headless environment; `scanner_session_id` wiring gap noted |
| 15 | Public feedback submission, sentiment split & email redaction | `test_public_feedback_system.py`, `test_audit_fixes.py` | PASS | `author_email` redacted from `/dashboard/comments` |
| 16 | Developer diagnostics company-scoping & backup glob/path fix | `test_audit_fixes.py`, `test_enterprise_features.py` | PASS | `list_backups` glob fixed; no absolute server path exposed |
| 17 | Two-company employee transfer & attendance preservation | `test_enterprise_workflows_and_security.py` | PASS | Old company access revoked |
| 18 | Scanner session startup/shutdown/expiry & isolation | `test_enterprise_workflows_and_security.py` | PASS | Backend verified |
| 19 | Company Admin ownership transfer & password recovery revocation | `test_enterprise_workflows_and_security.py`, `test_password_recovery.py` | PASS | Last active `Company_Admin` protected |
| 20 | Shift, leave, holiday, correction & PDF/Excel exports | `test_enterprise_features.py`, `test_master_enterprise_upgrade.py` | PASS | `shift_name` populated in late arrivals |
| 21 | Corrupt frame handling (`FaceQualityError` -> HTTP 400) | `test_audit_fixes.py` | PASS | No longer returns unhandled HTTP 500 |
| 22 | Team page & ID card photo synchronization | `test_company_team_and_profile_photos.py` | PASS | Company-isolated |
| 23 | Light/Dark UI theme persistence & dashboards | `test_ui_theme.py`, `test_frontend_dashboards.py` | PASS | All role dashboards render cleanly |
| 24 | Live DB backup & pre-audit restoration safety | `backup_db.py` | PASS | `backups\sbsteqgf_faceai_backup_20261222_141652.json` |
| 25 | Separate test database isolation | Environment config | BLOCKED | Only `sbsteqgf_faceai` exists locally; recommend creating `sbsteqgf_faceai_test` |
