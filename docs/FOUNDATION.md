# CtrlBooks — Foundation & Stack Overview

This document describes the active foundation, configuration, authentication, cloud communication, and release workflow of **CtrlBooks**.

---

## 1. Current Technology Stack

| Layer | Technologies |
|---|---|
| **Desktop GUI & Workers** | Python 3.14, PySide6 (`QtCore`, `QtGui`, `QtWidgets`, `QtNetwork`, `QtSvg`), `psutil` |
| **Tally Prime Integration** | Direct HTTP/TDL XML (`httpx` + `xml.etree.ElementTree`) serialized via `shared/tally_lock.py` |
| **Cloud Communication** | `httpx` (thread-local client pooling in `CloudAuthService`) & `requests` (`OTAUpdater`, `CloudClient`) |
| **Local Persistence** | Atomic JSON files in `data/` & `~/.ctrlbooks/` + Windows Credential Manager (`advapi32.dll` DPAPI) |
| **OTA Distribution Gateway** | FastAPI + Uvicorn ASGI server (`apps/backend/gateway/main.py`, Port `8000`) |
| **Packaging & Installer** | PyInstaller (`apps/desktop_app/ctrlbooks.spec`) + Inno Setup (`installer/ctrlbooks_setup.iss`) |
| **Automated Testing** | `pytest` with temp-path and in-memory WinCred isolation (`tests/conftest.py`) |

---

## 2. Dependency Structure

Dependencies are separated into three files:

- **`requirements.txt`**: Desktop runtime dependencies (`httpx`, `psutil`, `requests`, `PySide6`).
- **`apps/backend/requirements.txt`**: Backend OTA Gateway dependencies (`fastapi`, `uvicorn[standard]`, `httpx`, `pydantic`).
- **`requirements-dev.txt`**: Development, build, and test dependencies (`-r requirements.txt`, `-r apps/backend/requirements.txt`, `pytest`, `pyinstaller`).

Install commands:

```powershell
# Desktop app runtime only
pip install -r requirements.txt

# OTA Gateway server only
pip install -r apps/backend/requirements.txt

# Full development, testing, and EXE release build environment
pip install -r requirements-dev.txt
```

---

## 3. Core Shared & Desktop Architecture

- **Desktop Entry (`apps/desktop_app/main.py`)**: Initializes PySide6 `QApplication`, Fusion light palette protection, global crash handler (`app.crash_handler`), and `ConnectorMainWindow`.
- **Main Window (`apps/desktop_app/ui/main_window.py`)**: Manages screen navigation (`LoginScreen`, `ConnectionProbeScreen`, `ConnectedDashboardScreen`, `ProfileScreen`, `ConnectionSettingsScreen`, `SystemRequirementScreen`, `ActivityHistoryScreen`), tray icon actions, web portal launch, and scheduled OTA checks.
- **Sync Pipeline (`apps/desktop_app/ui/threads/sync_worker.py` & `sync_handlers/`)**:
  - `BackgroundSyncWorker` extracts open company ledgers (`ledger_syncer.py`), stock items (`stock_syncer.py`), P&L accounts (`pl_syncer.py`), and vouchers (`voucher_syncer.py`), pushes batched records (`cloud_push_syncer.py`), reconciles pending commands (`reconciliation_syncer.py`), and trims working-set memory (`shared/memory_trim.py`).
- **2-Way Command Execution (`apps/desktop_app/ui/threads/command_worker.py`)**:
  - `RemoteCommandWorker` maintains a background heartbeat (`_heartbeat_loop`) and polls Cloud `/commands`, executes Party/Item/Voucher commands in `Priority + FIFO` order via `command_handlers/` -> `ImporterService` -> `TallyImporter`, and queues offline Tally commands to `pending_vouchers.json`.
- **Backend OTA Gateway (`apps/backend/gateway/main.py`)**:
  - Serves `GET /version`, `GET /api/version`, `GET /downloads/{filename}` (allowlisted `.exe`, `.msi`, `.zip` installers with GZip bypass to preserve `Content-Length`), `GET /health`, `GET /api/health`, and `GET /api/app/info`.

---

## 4. Authentication & Session Flow

1. User enters email on `LoginScreen`; desktop calls `POST {cloud_api_base_url}/auth/send-otp` via `CloudAuthService`.
2. User submits OTP; desktop calls `POST {cloud_api_base_url}/auth/verify-otp` with `deviceId` (persisted in `device_id.json`).
3. Cloud returns `accessToken`, `refreshToken`, and user/subscription metadata.
4. `CloudAuthService` persists the session for 15 days (`SESSION_LIFETIME_SECONDS`) in **Windows Credential Manager** (`shared/auth/win_credential_store.py`, target `CtrlBooks:UserSession`), with automatic JWT refresh on HTTP 401 (`POST /auth/refresh`).

---

## 5. Configuration & Environment Variables

Settings are loaded in `shared/config.py` (`Settings.load_from_env()`):

```ini
APP_NAME="CtrlBooks"
APP_ENVIRONMENT=development   # 'development', 'production', or 'testing'
DEBUG=true                    # Forced false in production
LOG_LEVEL=INFO

HOST=127.0.0.1
PORT=8000                     # OTA Gateway port

CTRLBOOKS_TALLY_HOST=127.0.0.1
CTRLBOOKS_TALLY_PORT=9000
CTRLBOOKS_CLOUD_API_URL=https://connector.cloudata.in/api/connector
CTRLBOOKS_WEB_PORTAL_URL=https://ctrlbooks.com
```

*(Note: `.env` is intentionally excluded from `apps/desktop_app/ctrlbooks.spec` so server secrets are never bundled into `ctrlbooks.exe`.)*

---

## 6. Build, Release & Test Workflow

```powershell
# Run full unit test suite (isolated from real user data & WinCred)
python -u -m pytest -v

# Build standalone ctrlbooks.exe only
python -u scripts/build_desktop.py

# Build full EXE + Windows Setup Installer (dist/CtrlBooks_Setup_v<version>.exe)
python -u scripts/build_release.py
```
