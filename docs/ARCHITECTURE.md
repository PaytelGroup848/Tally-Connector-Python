# CtrlBooks — System Architecture Guide

*(Pure Cloud + Local JSON Desktop Connector with Tally Prime TDL XML over HTTP)*

**CtrlBooks** is a Windows accounting bridge connecting **Tally Prime / Tally ERP 9** to the CtrlBooks Cloud platform (`https://connector.cloudata.in/api/connector` and `https://ctrlbooks.com`). There are zero local databases (`sqlite3`, `sqlalchemy`, `pymongo`) or separate local microservice processes in the runtime architecture.

---

## 1. High-Level Architecture

```text
+-------------------------------------------------------------------------+
|                  Desktop Application (ctrlbooks.exe)                    |
|                           apps/desktop_app/                             |
|  - PySide6 GUI (Login, Probe, Dashboard, Profile, Settings, Activity)   |
|  - BackgroundSyncWorker (Tally -> Cloud incremental & full sync)        |
|  - RemoteCommandWorker  (Cloud -> Tally 2-way commands + offline queue) |
|  - OTAUpdater           (Version checks & installer updates)            |
+--------------------+---------------------------------+------------------+
                     |                                 |
      TDL XML / HTTP | (Port 9000 / configured)        | HTTPS REST API
                     v                                 v
+----------------------------------+     +--------------------------------+
|      Tally Prime / ERP 9         |     |  CtrlBooks Cloud Platform      |
|  Local HTTP/XML Server           |     |  connector.cloudata.in         |
|  (apps/backend/adapters/tally &  |     |  - OTP Auth & JWT Refresh      |
|   apps/backend/services)         |     |  - Companies, Sync Batch,      |
+----------------------------------+     |    Commands, Heartbeat         |
                                         +--------------------------------+
                     |
      Local JSON +   | (data/ + Windows Credential Manager DPAPI)
      DPAPI Vault    v
+-------------------------------------------------------------------------+
|                         Shared Core (shared/)                           |
|  - auth/ (CloudAuthService, WinCredentialStore)                         |
|  - cloud/ (CloudSyncClient, CloudCommandClient, helpers, group resolver)|
|  - repositories/ (Company, VoucherQueue, ActivityHistory JSON repos)    |
|  - updater.py, connection_config.py, memory_trim.py, config.py          |
+-------------------------------------------------------------------------+

Standalone OTA / Distribution Server (Port 8000):
  apps/backend/gateway/main.py  ->  GET /version, /api/version,
                                    /downloads/{filename}, /health, /api/health
```

---

## 2. Repository Directory Structure

```text
LR_Analyst_Connector/
├── apps/
│   ├── desktop_app/                 # PySide6 Desktop GUI & Background Workers
│   │   ├── main.py                  # Desktop entry point (ctrlbooks.exe)
│   │   ├── ctrlbooks.spec           # PyInstaller bundle specification
│   │   ├── assets/                  # App icons & UI graphics
│   │   ├── styles/                  # Color tokens & spacing
│   │   └── ui/
│   │       ├── main_window.py       # Navigation shell, Web View launcher, OTA hooks
│   │       ├── tray_icon.py         # System tray integration
│   │       ├── screens/             # Login, Probe, Dashboard, Settings, Profile, History, SysReq
│   │       ├── threads/             # BackgroundSyncWorker, RemoteCommandWorker, handlers/
│   │       └── widgets/             # Header, Footer, Toasts, Dialogs
│   └── backend/
│       ├── requirements.txt         # Gateway & backend-only dependencies
│       ├── adapters/tally/          # TallyClient, TallyImporter, RequestBuilder, ResponseParser, xml_builders/
│       ├── services/
│       │   └── importer_service.py  # Voucher/Ledger/Item payload validation & idempotency
│       ├── gateway/
│       │   └── main.py              # FastAPI OTA & health distribution gateway (Port 8000)
│       └── static/                  # Gateway HTML assets
├── shared/
│   ├── config.py                    # Settings & environment configuration
│   ├── constants.py                 # APP_NAME, APP_VERSION, Environment, ErrorCode
│   ├── connection_config.py         # Tally host/port, AUTO port probe, sync interval config
│   ├── cloud_client.py              # Requests retry client used by updater
│   ├── updater.py                   # OTA update check, download, SHA-256 verification
│   ├── tally_lock.py                # Re-entrant lock serializing Tally HTTP XML calls
│   ├── memory_trim.py               # Working-set & GC memory trimming helpers
│   ├── system_startup.py            # Windows Run registry auto-launch management
│   ├── logging_config.py            # Rotating UTF-8 logs + secret masking filter
│   ├── auth/
│   │   ├── cloud_auth_service.py    # Cloud OTP login, JWT refresh, company/command delegates
│   │   └── win_credential_store.py  # Native advapi32 Windows Credential Manager (15-day TTL)
│   ├── cloud/
│   │   ├── cloud_sync_client.py     # /sync/start, /sync/batch, /sync/complete payload builders
│   │   ├── cloud_command_client.py  # /commands, /commands/:id/result, /config, /heartbeat, /version
│   │   ├── helpers.py               # Writable data path resolution, atomic JSON checkpoints
│   │   └── voucher_group_resolver.py# Tally P&L ledger group & voucher group resolution
│   └── repositories/
│       ├── company_repository.py    # Local checkpoint-backed company config & visibility flags
│       ├── voucher_queue_repository.py # Offline Priority+FIFO pending voucher JSON queue
│       └── activity_history_repository.py # Tenant-isolated command activity JSON history
├── scripts/
│   ├── build_desktop.py             # Runs PyInstaller with apps/desktop_app/ctrlbooks.spec
│   ├── build_installer.py           # Runs Inno Setup Compiler (ISCC.exe)
│   └── build_release.py             # End-to-end EXE + Setup installer release pipeline
├── installer/
│   ├── ctrlbooks_setup.iss          # Inno Setup Windows installer script
│   └── terms_and_conditions.txt     # License text bundled in setup wizard
├── data/                            # Local JSON runtime state (gitignored except .gitkeep)
├── docs/                            # Project architecture & module documentation
├── tests/                           # Pytest isolated unit regression suite
├── requirements.txt                 # Desktop application runtime dependencies
├── requirements-dev.txt             # Development, PyInstaller build, and pytest dependencies
└── version.json                     # Current OTA release version, download URL & SHA-256 metadata
```

---

## 3. Build Outputs

- **Standalone Desktop Executable:** `python scripts/build_desktop.py` -> `dist/ctrlbooks/ctrlbooks.exe`
- **Windows Setup Installer:** `python scripts/build_installer.py` -> `dist/CtrlBooks_Setup_v<version>.exe`
- **Full Release Pipeline:** `python scripts/build_release.py`
