# CtrlBooks - Pure Cloud Desktop Connector Architecture

A lightweight Windows accounting connector for **CtrlBooks**, built with **PySide6 Desktop GUI**, direct **Tally Prime TDL XML over HTTP**, **Cloud Sync / Command Clients**, and local atomic **JSON** state/queue storage (with zero local MongoDB, SQLite, or SQLAlchemy runtime dependencies).

Supports:
1. **Tally Prime / Tally ERP 9** (via TDL XML over HTTP)
2. **Central Cloud Sync & 2-Way Command API** (via `httpx` + DPAPI Windows Credential Manager)

---

## 🏗️ Directory Structure

```text
CtrlBooks/
├── apps/                        # Application Components
│   ├── desktop_app/             # Desktop GUI (ctrlbooks.exe)
│   └── backend/                 # Tally Adapter, Importer Service & OTA Gateway
├── shared/                      # Shared Cloud Clients, Config & JSON Repositories
├── scripts/                     # Desktop & Installer Build Scripts
├── installer/                   # Inno Setup Installer Specification
├── docs/                        # Architecture Documentation
└── data/                        # Local JSON Persistence (checkpoints, queue, config)
```

---

## 🚀 How to Run & Verify

### 1. Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Desktop app runtime only:
pip install -r requirements.txt

# Or full dev / build / test environment (includes backend gateway, pytest, pyinstaller):
pip install -r requirements-dev.txt
```

### 2. Run Unit Test Suite
```powershell
python -u -m pytest -v
```

### 3. Launch Desktop GUI Dashboard
```powershell
python apps/desktop_app/main.py
```

---

## 📦 Building Standalone Executables (`.exe`)

### Build `ctrlbooks.exe` + Windows Setup Installer
```powershell
python scripts/build_release.py
```

Gateway OTA / Health API Docs: **[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)**
