# Scanner Concurrency & Simultaneous Operation Test Report

**Date:** 2026-12-22  
**Project Root:** `D:\FACE AI`

## 1. Architecture Separation
- **Browser Scanner Component (`frontend/components/live_scanner_component/index.html`)**: Runs its own JS `getUserMedia` + `setInterval` (`260 ms` with `state.inFlight` backpressure) loop sending frames directly to FastAPI `POST /scanner/analyze-multi` — never runs an infinite camera loop inside Streamlit's Python render thread.
- **FastAPI Backend (`backend/routers/scanner.py` & `backend/routers/dashboard.py`)**: Serves `/scanner/*` and `/dashboard/*` concurrently across worker threads. `_infer_lock` protects shared CV model inference without blocking read-only dashboard SQL queries.
- **Scanner Session Wiring**:
  - `scanner_session_id` started by `POST /scanner/session/start` in [home.py](file:///D:/FACE%20AI/frontend/views/home.py) is now passed into [live_scanner_component/__init__.py](file:///D:/FACE%20AI/frontend/components/live_scanner_component/__init__.py) and sent on every `POST /scanner/analyze-multi` request in [index.html](file:///D:/FACE%20AI/frontend/components/live_scanner_component/index.html).
  - Bounded reconnection backoff (up to 4 retries, `1s..6s`) notifies `POST /scanner/session/stop` with `reason="camera_disconnected"` when a camera disconnects permanently.
- **Non-Blocking Live Feed**: Added **`GET /scanner/recent-updates`** in [scanner.py](file:///D:/FACE%20AI/backend/routers/scanner.py) (zero CV inference, company-scoped) so open dashboards can poll recent attendance events without touching the scanner.
- **Heartbeat Write Throttling**: `CompanyScanner` `last_heartbeat_at` / `last_scan_at` commits throttled to once per `10.0s` (or immediately when attendance events occur).

## 2. Executed Concurrency & Regression Test Results
| Test Suite | Executed Tests | Result |
| --- | ---: | --- |
| `tests/test_perf_concurrency_and_isolation.py` | 1 (includes 6-worker `ThreadPoolExecutor` hitting `/dashboard/overview` as A1, A2, CA A + `/dashboard/my-context` + `/scanner/recent-updates` concurrently, plus cross-company session stop rejection) | **PASS** |
| `tests/test_frontend_dashboards.py` | 1 (all 6 roles render dashboards cleanly) | **PASS** |
| `tests/test_multi_face_scanner.py` | 4 (single-face cache, 2-face simultaneous check-in + Leave/Stay, 5+ mixed faces, concurrent multi-face requests) | **PASS** |
| `tests/test_anti_spoofing.py` | 4 (ONNX PAD, static photo/replay, planar 2D motion, live match) | **PASS** |
| `tests/test_twin_and_similar_face_verification.py` | 5 (ambiguity scoring, secondary PIN, front-pose admin verify) | **PASS** |
| `tests/test_company_dashboard_face_auth.py` | 4 (unlock, unauthorized faces, expiry, simultaneous attendance) | **PASS** |
| `tests/test_six_role_rbac.py` | 4 (all 6 roles, Guest/User/Premium/Dev/Admin/CA isolation) | **PASS** |
| `tests/test_audit_fixes.py` | 3 (ENUM persistence, backup glob/path, admin bypass guard, 400 corrupt frame) | **PASS** |
| **Total Executed** | **26 tests** | **26 PASSED, 0 FAILED** |

## 3. Not Tested / Environmental Limitations
- Physical webcam streaming, real-world simultaneous multi-person standing scan, and OS camera disconnect unplug tests were **NOT TESTED** in this headless environment.
- Multi-worker Uvicorn scaling requires moving process-local in-memory stores (`scanner_session_store`, `multi_face_tracker`, `enrollment_store`, `challenge_store`, `rate_limiter`) to Redis.
