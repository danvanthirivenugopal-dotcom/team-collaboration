# Face AI Attendance System

A secure, contactless, multi-company biometric attendance web application built with **FastAPI**, **Streamlit**, **MySQL (`sbsteqgf_faceai`)**, **OpenCV**, **YOLOv8-Face**, **MediaPipe**, and **InsightFace / ArcFace**.

---

## 1. How to Open in VS Code

1. Open **Visual Studio Code**.
2. Click **File → Open Folder…** (or press `Ctrl+K Ctrl+O`).
3. Select **`D:\FACE AI`** and click **Select Folder**.
4. When prompted, trust the workspace.
5. VS Code automatically selects `.venv\Scripts\python.exe` via `.vscode/settings.json`.
6. Open a terminal (`Ctrl+``) and verify `(.venv)` is active.
7. Run via **Run & Debug** (`Ctrl+Shift+D`) using the pre-configured launch profiles:
   - `FastAPI Backend (uvicorn)`
   - `Streamlit Frontend`
   Or double-click **`start_all.bat`** in `D:\FACE AI`.

---

## 2. Project Structure

```text
D:\FACE AI\
├── backend\
│   ├── config.py                  # Pydantic settings loaded from .env
│   ├── main.py                    # FastAPI app, CORS, rate limiting, security headers
│   ├── database\
│   │   ├── db.py                  # SQLAlchemy 2.0 MySQL engine & pool
│   │   ├── models.py              # Normalized ORM models (15 tables)
│   │   ├── migrate.py             # Idempotent SQL migration runner
│   │   └── migrations\001_initial_schema.sql
│   ├── security\
│   │   ├── auth.py                # bcrypt, JWT, RBAC, company isolation
│   │   ├── crypto.py              # Fernet AES+HMAC encryption for 512-D embeddings
│   │   └── rate_limit.py          # Sliding-window per-IP rate limiter
│   ├── schemas\schemas.py         # Pydantic v2 validation schemas
│   ├── services\
│   │   ├── attendance_service.py  # First-Scan Check-In / Second-Scan LEAVE-STAY / overnight shifts
│   │   ├── face_engine.py         # OpenCV + YOLOv8-Face + MediaPipe + InsightFace/ArcFace pipeline
│   │   ├── captcha_service.py     # DB-backed single-use math CAPTCHA
│   │   ├── audit_service.py       # Security & activity audit logger
│   │   ├── notification_service.py# In-app + optional SMTP email notifications
│   │   └── report_service.py      # PDF (fpdf2) & Excel (.xlsx) report exports
│   ├── routers\                   # public, auth, scanner, dashboard, admin, developer
│   └── scripts\
│       ├── create_super_admin.py  # Interactive CLI bootstrap (no hardcoded passwords!)
│       └── backup_db.py           # JSON backup export utility
├── frontend\
│   ├── app.py                     # Streamlit entry point
│   ├── assets\logo.svg            # Circular Face AI brand logo
│   ├── utils\                     # Design system CSS & FastAPI HTTP client
│   ├── components\                # Navbar (exact handwritten layout) & Digital ID Card
│   └── views\                     # home, features, tech_stack, comments, team, login, register, user_dashboard, admin_dashboard, developer_console
├── tests\test_e2e_api.py          # Full E2E API, RBAC, isolation & workflow tests
├── Dockerfile.backend / Dockerfile.frontend / docker-compose.yml / render.yaml
├── start_backend.bat / start_frontend.bat / start_all.bat
├── .env.example
└── requirements.txt / requirements-backend.txt / requirements-frontend.txt
```

---

## 3. Initial Local Setup

1. Ensure **WAMP MySQL** is running (`127.0.0.1:3306`) and database `sbsteqgf_faceai` exists.
2. Copy `.env.example` to `.env` (already generated locally with random secrets!).
3. Apply database migrations (idempotent, never drops existing tables):
   ```powershell
   .\.venv\Scripts\python -m backend.database.migrate
   ```
4. Create the first **Platform Super Admin** interactively (no hardcoded credentials):
   ```powershell
   .\.venv\Scripts\python -m backend.scripts.create_super_admin
   ```
5. Start the application:
   - Option A: Double-click **`start_all.bat`**
   - Option B: Two terminals:
     ```powershell
     .\.venv\Scripts\uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
     .\.venv\Scripts\streamlit run frontend\app.py --server.port 8501
     ```
6. Open **`http://localhost:8501`** in your browser. API docs (dev only): **`http://127.0.0.1:8000/docs`**.

---

## 4. Installing Optional Full AI Recognition Models

Core `opencv-python-headless` is installed by default. Per strict rules, **simulated face recognition is disabled**. To enable real 512-D ArcFace recognition & head-pose verification:

```powershell
.\.venv\Scripts\pip install insightface onnxruntime mediapipe ultralytics
```

Place optional model weights under `./models/`:
- `models/yolov8n-face.pt` (optional YOLOv8-Face detector)
- `models/face_landmarker.task` (optional MediaPipe Landmarker)
- InsightFace `buffalo_sc` downloads automatically to `./models/insightface` on first run.

Check live status anytime on the **Tech Stack** page or inside **Developer Console**.

---

## 5. Database Backup & Recovery

```powershell
# Export JSON snapshot to ./backups/
.\.venv\Scripts\python -m backend.scripts.backup_db

# Full MySQL dump (recommended for production backups)
mysqldump -u root -p sbsteqgf_faceai > backups\sbsteqgf_faceai_backup.sql

# Restore from SQL dump
mysql -u root -p sbsteqgf_faceai < backups\sbsteqgf_faceai_backup.sql
```

---

## 6. Deployment Strategy

### A. Free Development & Demo Configuration (₹0/month)
- **Backend**: Deploy `Dockerfile.backend` to Render (Free plan via `render.yaml`) or Hugging Face Spaces / Railway trial.
- **Frontend**: Deploy `frontend/app.py` to Streamlit Community Cloud (connect repo, set `BACKEND_API_URL` secret to the HTTPS backend URL).
- **Database**: External free-tier MySQL (e.g. Aiven / TiDB Serverless / Railway free trial) using `DATABASE_URL` or `DB_HOST`/`DB_PORT`/`DB_USER`/`DB_PASSWORD`/`DB_NAME` with SSL (`DB_SSL_CA`).
- **Important**: Free tiers sleep when idle, have limited CPU/RAM for InsightFace, and **do not guarantee production uptime**.

### B. Production Deployment Configuration
- **HTTPS Mandatory**: Browser camera access (`getUserMedia` / `st.camera_input`) requires HTTPS outside `localhost`.
- **Compute**: Dedicated VPS / cloud container with at least 2 vCPU & 4 GB RAM for fast CPU ArcFace inference (or GPU if scaling to many concurrent kiosks).
- **Database**: Managed persistent MySQL 8.0+ with automated daily snapshots, SSL required, and restricted IP allowlisting.
- **Environment**: Set `APP_ENV=production`, strong unique `JWT_SECRET_KEY` and `BIOMETRIC_ENCRYPTION_KEY`, and exact `ALLOWED_ORIGINS=https://your-domain.com`.
- Run with Docker Compose or behind Nginx/Caddy TLS reverse proxy.

---

## 7. Running Automated Tests

```powershell
.\.venv\Scripts\pytest -v
```
