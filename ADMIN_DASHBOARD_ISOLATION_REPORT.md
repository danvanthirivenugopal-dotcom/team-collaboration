# Individual Admin & Company Admin Dashboard Isolation Report

**Date:** 2026-12-22  
**Project Root:** `D:\FACE AI`

## 1. Isolation Architecture Implemented
Every authenticated `Admin` and `Company_Admin` now receives an isolated, server-verified dashboard context bound to:
- `user_id` (from authenticated JWT + active `UserSession`)
- `company_id` (from server-side JWT/DB session, never trusted from client input)
- `role` (`Admin` or `Company_Admin`; zero `Super_Admin` role exists)
- `session_id` (SHA-256 12-char prefix of the session's `jti`; raw tokens never exposed)
- `dashboard_scope` (`"admin_individual"` vs `"company_admin_individual"`)

## 2. Backend Enforcement
- [dashboard.py](file:///D:/FACE%20AI/backend/routers/dashboard.py):
  - Added **`GET /dashboard/my-context`** protected by `require_verified_company_dashboard(COMPANY_MGMT_ROLES)`.
  - Rejects any `target_user_id != current_user.id` or `company_id != active_cid` with **HTTP `403`** and logs `DASHBOARD_IMPERSONATION_DENIED` (`severity="SECURITY"`) to `audit_logs`.
  - Added the same `target_user_id` anti-impersonation guard to **`GET /dashboard/overview`**.
  - Existing `Company_Admin`-only routes (`/dashboard/rules`, `/dashboard/backups*`, `/developer/diagnostics`, `/dashboard/comments*`) remain blocked (`403`) for operational `Admin`.
- [auth.py](file:///D:/FACE%20AI/backend/routers/auth.py):
  - Fixed dead `CompanyMembership` authorization check in Company Login (`if not membership:`).
  - Individual Login now blocks `Suspended`, `Rejected`, or unverified/pending companies.
- [security_decision.py](file:///D:/FACE%20AI/backend/services/security_decision.py):
  - Company Admin face verification now verifies `amb_res["best_uid"] == admin_user.id`, preventing another employee scoring `>= admin_sim + 0.08` from unlocking the Company Admin dashboard.

## 3. Frontend Session Isolation
- [admin_dashboard.py](file:///D:/FACE%20AI/frontend/views/admin_dashboard.py):
  - Calls `GET /dashboard/my-context` before rendering any dashboard tab (never trusts `st.session_state["user"]` alone).
  - Clears cached dashboard UI state (`particip_filter`, `act_page_num`, `act_search_q`, `act_dept_q`, `admin_verify_error`) whenever `dashboard_owner_id` or `dashboard_session_ref` changes.
  - Displays the individual signed-in administrator name, role, scope (`Admin Session` vs `Company Admin Session`), and short `session_id` badge in the console header.
  - Reuses already-fetched `company_overview` inside the `Attendance Overview` tab (removing a duplicate `/dashboard/overview` request per render).

## 4. Verified Isolation Scenarios (`tests/test_perf_concurrency_and_isolation.py`)
| Scenario | Result |
| --- | --- |
| Admin A1 opens own dashboard (`user_id == A1`, `admin_individual`, `manage_admins == False`) | PASS |
| Admin A2 opens own dashboard (`user_id == A2`, distinct `session_id` from A1) | PASS |
| Company Admin A opens own dashboard (`company_admin_individual`, `manage_admins == True`) | PASS |
| Admin A1 attempts `?target_user_id=<A2>` on `/dashboard/my-context` | PASS (`403` + audit logged) |
| Admin A2 attempts `?target_user_id=<A1>` on `/dashboard/overview` | PASS (`403` + audit logged) |
| Admin A1 attempts `?target_user_id=<CA_A>` on `/dashboard/my-context` | PASS (`403` + audit logged) |
| Admin A1 attempts `/developer/diagnostics` and `/dashboard/backups` | PASS (`403`) |
| Company Admin A attempts `?company_id=<Company B>` | PASS (`403`) |
| Admin B1 (Company B) attempts `?company_id=<Company A>` | PASS (`403`) |
| Logout revokes session; reused token rejected | PASS (`401`) |
| Account suspension invalidates active session immediately | PASS (`403`) |
| Audit log recorded `>= 3` `DASHBOARD_IMPERSONATION_DENIED` entries | PASS |
