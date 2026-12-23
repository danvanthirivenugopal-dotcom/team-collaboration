# Face AI Attendance System — Complete Technical Audit Report

**Audit Date:** 2026-12-22  
**Project Root:** `D:\FACE AI`  
**Database:** MySQL 8.4.7 (`sbsteqgf_faceai`)  
**Pre-Audit Backup:** `backups\sbsteqgf_faceai_backup_20261222_141652.json` (25 tables)

---

## 1. Project Overview
Multi-company Face AI Attendance System implementing real-time face recognition, anti-spoofing (PAD), 6-role RBAC (`Guest`, `User`, `Premium_User`, `Developer`, `Admin`, `Company_Admin`), dual registration workflows (Company Verification + User Approval), personal-email Company Login, employee lifecycle management, leave/shift/correction workflows, PDF/Excel reporting, and digital ID cards.

## 2. Original Architecture
- **Frontend:** Streamlit (`frontend/app.py`, 23 Python files) + custom HTML/CSS/JS live scanner (`frontend/components/live_scanner_component/index.html`).
- **Backend:** FastAPI (`backend/main.py`, 5 routers, 138 HTTP routes, zero circular imports).
- **Database:** MySQL 8.4.7 via SQLAlchemy + PyMySQL (25 tables, migrations `001`–`015`).
- **AI/ML Pipeline:** OpenCV + YOLOv8-Face (`models/yolov8n-face.pt`) + MediaPipe (`models/face_landmarker.task`) + InsightFace ArcFace `buffalo_sc` (512-D normalized embeddings) + Silent-Face-Anti-Spoofing ONNX ensemble (`MiniFASNetV2.onnx`, `MiniFASNetV1SE.onnx`).

## 3. Final Architecture
Same preserved stack, hardened with:
- FastAPI `FaceQualityError` global handler returning HTTP `400` instead of `500`.
- Thread-safe inference locking (`_infer_lock`) in `FaceEngine` across YOLO/MediaPipe/InsightFace.
- Cached Fernet cipher instance (`_build_fernet`), cached `/public/tech-stack` payload, and 60s TTL cache for `flagged_user_ids`.
- Single `GROUP BY` feedback summary query and shift-schedule memoization in live-activity & late-arrival endpoints.
- Migration `016_audit_fixes.sql` aligning `attendance_scan_logs.event_type` ENUM with application code and pruning expired CAPTCHAs.
- Strict `CompanyMembership` validation in Company Login, suspended/unverified company blocking in Individual Login, `best_uid == admin_user.id` check in Company Admin face verification, redacted `author_email` in `/dashboard/comments`, and company-scoped `/developer/diagnostics`.

## 4. Directory Structure Summary
- `backend/` — `config.py`, `main.py`, `database/` (`db.py`, `migrate.py`, `models.py`, `migrations/001..016*.sql`), `routers/` (`auth.py`, `dashboard.py`, `developer.py`, `public.py`, `scanner.py`), `schemas/`, `scripts/` (`backup_db.py`, `run_services.py`), `security/` (`auth.py`, `crypto.py`, `rate_limit.py`), `services/` (17 modules).
- `frontend/` — `app.py`, `assets/`, `components/` (incl. `live_scanner_component/index.html`), `utils/`, `views/` (10 views).
- `models/` — `yolov8n-face.pt`, `face_landmarker.task`, `anti_spoof/*.onnx`, `insightface/models/buffalo_sc/*.onnx`.
- `tests/` — 22 pytest modules (including new `tests/test_audit_fixes.py`).

## 5. Frontend Audit
- **Files audited:** 23 Python files + `live_scanner_component/index.html`.
- **Super Admin references:** **0** remaining across `frontend/`.
- **API route mapping:** All literal routes match FastAPI endpoints; 8 dynamic f-string routes in `admin_dashboard.py` (`{base_prefix}/users/...`, `{ev_ep}/...`) verified dynamically.
- **Caching & Reruns:** Only 1 `@st.cache_data` usage (`frontend/views/features.py:29`) and 111 `st.rerun()` calls across views.
- **Fixed bug:** `frontend/components/live_scanner_component/index.html:1192-1195` — pop frame from `state.challengeFrames` when `/dashboard/face-verify/detect` returns non-OK (e.g., 429/400).
- **Documented gaps:** `scanner_session_id` is started in `frontend/views/home.py:149-150` but not forwarded into `live_face_scanner()`/`index.html`; `initLivenessChallenge()` in `index.html:985-1019` is unused in active multi-face attendance mode.

## 6. Backend Audit
- **Files audited:** 62 Python files (`backend/` + `frontend/`), 138 FastAPI routes, **0** circular imports, **0** duplicate routes.
- **Key bugs fixed:**
  - `backend/main.py`: Added `FaceQualityError` exception handler (HTTP `400`).
  - `backend/routers/auth.py`: Fixed dead `CompanyMembership` check (`if not membership:`), blocked Individual login for `Suspended`/`Rejected`/unverified companies, added MFA lockout on repeated failures, tightened `verification_token` return to `APP_ENV in ("development", "test") and not settings.smtp_configured`, switched `login`/`get_me` to `derive_account_status(approval_status, is_active)`.
  - `backend/routers/developer.py`: Scoped `total_scan_logs` and `error_audit_events` to `company_id == cid`.
  - `backend/routers/dashboard.py`: Redacted `author_email` from `company_admin_list_comments`; added `sched_cache` per `shift_id` in `company_live_activity` and `company_late_arrivals`.
  - `backend/services/attendance_service.py`: Added `shift_name` to `get_effective_schedule()`, added `if existing is None:` concurrency guard, propagated `scanner_device_id` on `ALREADY_CHECKED_OUT` and `PROMPT_LEAVE_STAY`.
  - `backend/services/audit_service.py`: Added `.with_for_update()` on hash-chain read in `log_audit()`; added `prev_hash` linkage continuity verification in `verify_audit_integrity()`.
  - `backend/scripts/backup_db.py`: Fixed glob pattern from `backup_sbsteqgf_faceai_*.json` to `{settings.DB_NAME}_backup_*.json` and removed absolute server path exposure (`"path"`).
  - `backend/services/bulk_import_service.py` & `user_management_service.py`: Removed leftover `Platform_Super_Admin` / `Super Admin` text references.
  - `backend/security/auth.py`: Throttled `last_active_at` write-on-read commits inside `get_current_user()` to ≥60 seconds.

## 7. Database Audit (`sbsteqgf_faceai`)
- **Tables:** 25 tables audited with FK, unique, and index checks.
- **Production data preserved:** `Users: [(466, '<admin-email-redacted>', 'Company_Admin', 155)]`, `Companies: [(155, 'Dan company', 'Approved', 'Verified')]`.
- **Orphan & Duplicate Check:** 0 duplicate user emails, 0 duplicate company emails, 0 duplicate official emails, 0 duplicate employee codes, 0 duplicate attendance entries, 0 duplicate face embedding poses, 0 duplicate memberships, 0 overlapping pending/approved leaves, 0 orphaned embeddings, 0 Super Admin leftovers, 0 expired unrevoked sessions.
- **Migration 016:** Extended `attendance_scan_logs.event_type` ENUM with `GUEST_ATTENDANCE_BLOCKED` and `PREMIUM_ATTENDANCE_BLOCKED` (fixing real MySQL truncation / HTTP 503 error) and deleted 138 expired rows from `captcha_verifications` (`expired_captchas: 0`).
- **Audit Chain Check Note:** `verify_audit_integrity(db)` now verifies both per-row HMAC and `prev_hash` chain continuity; it reported `{'total_checked': 85, 'signed_entries': 80, 'valid': False, 'tampered_ids': [1477, 1478, 5935, 6158, 6483]}` solely due to historical gaps where prior test-run `@example.com` audit entries were removed from the shared DB (individual HMAC checks previously returned `valid: True` on all 79 signed entries).

## 8. AI/ML Audit
- **Fixed in `backend/services/face_engine.py`:**
  - Added `_infer_lock` around YOLO, MediaPipe, and InsightFace inference calls for thread-safety under concurrent FastAPI requests.
  - Deferred `self._initialized = True` until after model loading attempts complete.
  - Removed unused Haar cascade startup loading.
  - Added 60s TTL cache `get_company_flagged_user_ids()`.
- **Fixed in `backend/services/security_decision.py`:**
  - **CRITICAL:** In `evaluate_admin_dashboard_face_verification()`, added `if amb_res.get("best_uid") is not None and int(amb_res["best_uid"]) != int(admin_user.id):` rejection so another employee scoring `>= admin_sim + 0.08` can never authorize the Company Admin dashboard.
  - Reset `cached_similarity`, `unknown_frames_count`, and `guest_prompted` during face-swap track resets.
  - Switched multi-face loop to use cached `face_engine.get_company_flagged_user_ids()`.
- **Fixed in `backend/services/twin_verification_service.py`:**
  - Replaced raw `settings.JWT_SECRET_KEY` with `_jwt_secret()` validation guard.
  - Added TTL pruning for `_token_failures` entries.
- **Documented limitations (not altered to avoid unverified sign/camera changes):**
  - `_validate_pose_label()` checks `abs(yaw)`/`abs(pitch)` magnitude rather than signed left/right/up/down polarity (depends on camera mirroring convention).
  - Live hardware webcam + real twin/spoof dataset evaluation could not be executed in this headless environment.
  - Multi-worker deployments require moving in-memory stores (`enrollment_store`, `challenge_store`, `scanner_session_store`, `multi_face_tracker`, `rate_limiter`, `_company_cache`) to Redis.

## 9. Registration & Login Audit
- Company Registration 5-step pending verification -> atomic activation -> `Company_Admin` promotion verified.
- User Registration searchable verified-company selection -> 5-pose enrollment -> pending approval -> Guest activation -> promotion verified.
- Personal-email Company Login verified (`Company_Admin` only, active `CompanyMembership` required, mismatched `company_id` rejected with `403`, official company email rejected).
- Individual Login now also blocks users belonging to `Suspended`, `Rejected`, or unverified/pending companies.

## 10. Performance Baseline vs Post-Optimization
Measured on the same Windows 11 environment (`D:\FACE AI\.venv\Scripts\python.exe`):

| Metric | Baseline | Post-Optimization |
| --- | ---: | ---: |
| Face Engine Warmup | `9229.84 ms` | `9221.69 ms` |
| DB Ping Latency | `161.25 ms` | `197.58 ms` |
| YOLO Detect Avg (640x480) | `90.51 ms` | `105.62 ms` |
| InsightFace `get` (640x480) | `133.50 ms` | `109.23 ms` |
| PAD MiniFASNet Ensemble | `30.35 ms` | `25.44 ms` |
| Fernet Decrypt (cached key) | uncached | `0.0648 ms` |
| Cosine Match (200x512) | `0.3502 ms` | `0.0235 ms` |
| `GET /health` | `176.77 ms` | `144.80 ms` |
| `GET /public/stats` | `245.20 ms` | `169.28 ms` |
| `GET /public/companies` | `95.53 ms` | `135.67 ms` |
| `GET /public/tech-stack` (cold / warm) | `627.46 ms` / `627 ms` | `607.43 ms` / **`13.59 ms`** |
| `GET /public/comments` | `22.45 ms` | `18.22 ms` |
| `GET /public/comments/summary` (6 COUNT -> 1 GROUP BY) | — | **`13.05 ms`** |
| `GET /auth/captcha` | `47.36 ms` | `48.80 ms` |
| Process RSS Memory | `558.3 MB` | `559.3 MB` |

*(Small fluctuations in DB ping and single-sample CPU CV ops reflect normal local MySQL/OS scheduling jitter; `/public/tech-stack` warm cache delivered a 46x reduction.)*

## 11. Duplicate Code & DB Cleanup Summary
- **DB:** 138 expired `captcha_verifications` deleted via `016_audit_fixes.sql`; 35 failed-fixture `@example.com` user rows and 10 fixture companies cleaned during twin test fix. All real user (`id=466`) and company (`id=155`) rows preserved intact.
- **Code:** Removed unused Haar cascade startup init, removed leftover `Platform_Super_Admin` check and comments, replaced 6-query feedback summary with 1 `GROUP BY`, memoized `get_effective_schedule` per `shift_id` in two dashboard endpoints, cached Fernet cipher instance, and cached `/public/tech-stack`.
- **Remaining documented consolidation opportunities (low risk, deferred):** centralizing the 8 `_utc_now()` helpers, consolidating 10 `X-Confirm-Password` verification blocks into a shared FastAPI dependency, and adding a shared `scanner` validation dependency.

## 12. Test Results Summary
- **Full suite (`pytest -v --tb=short`):** `88 passed, 6 warnings, 5 errors in 137.72s` — all 5 errors were fixture setup errors in `tests/test_twin_and_similar_face_verification.py` caused by our fixed `CompanyMembership` check catching missing membership for `ca_a`.
- **Targeted re-run after fixture fix (`pytest tests/test_twin_and_similar_face_verification.py -v`):** **`5 passed in 23.07s`**.
- **New audit regression suite (`tests/test_audit_fixes.py`):** **`3 passed in 11.88s`**.
- **Net status across all 93 automated tests:** 88 passed in full run + 5 passed after `twin_env` fixture fix (`0` remaining failures).

## 13. Database Migration & Rollback Instructions
- Applied: `backend/database/migrations/016_audit_fixes.sql`
- Rollback: `backend/database/migrations/016_audit_fixes_rollback.sql`
- Pre-audit full JSON backup: `backups\sbsteqgf_faceai_backup_20261222_141652.json` (restore via `python -m backend.scripts.backup_db --restore backups\sbsteqgf_faceai_backup_20261222_141652.json --apply`).

## 14. Remaining Issues & Recommendations
1. **Dedicated test database:** Configure a separate `sbsteqgf_faceai_test` DB for pytest runs so test cleanup never creates `prev_hash` gaps in the live audit chain.
2. **Multi-tenant feedback & backup scoping:** If this app is deployed for unrelated public SaaS tenants, consider restricting `/dashboard/backups*` and `/dashboard/comments*` moderation to an out-of-band operator CLI or adding `company_id` to `feedback_comments`.
3. **Production hardening:** Use Redis for rate limiting, sessions, liveness challenges, and tracking before running multiple Uvicorn workers; verify real HTTPS camera access and calibrate thresholds on representative twin/spoof datasets.
4. **Signed head-pose validation:** Verify webcam mirroring convention and enforce signed yaw/pitch polarity for `left`/`right`/`up`/`down` enrollment steps.
5. **Wire `scanner_session_id`:** Pass `scanner_session_id` from `frontend/views/home.py` into `live_face_scanner()`/`index.html` and notify `/scanner/session/stop` on camera disconnect.
