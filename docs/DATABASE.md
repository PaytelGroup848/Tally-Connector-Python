# CtrlBooks — Storage & Persistence Architecture (Pure Cloud + Atomic JSON)

CtrlBooks operates with **zero local SQL or MongoDB databases** (`sqlite3`, `sqlalchemy`, `alembic`, and `pymongo` are not used at runtime). All durable client state lives in local JSON files and Windows Credential Manager, synchronized with the CtrlBooks Cloud backend (`https://connector.cloudata.in/api/connector`).

---

## 1. Local Storage Map

| Data Store | Default Location (`frozen` EXE / Dev) | Module | Purpose |
|---|---|---|---|
| **Sync Checkpoints** | `<app_dir>/data/sync_checkpoints.json` | `shared/cloud/helpers.py` | Stores `last_alter_id`, `last_voucher_alter_id`, sync date ranges (`sync_from_date`, `sync_to_date`), `cloud_company_id`, `is_sync_enabled`, `hidden_from_dashboard`, and cached stats per company. |
| **Connection Config** | `<app_dir>/data/connection_config.json` | `shared/connection_config.py` | Stores Tally `tally_host`, `tally_port`, `auto_connect`, and `sync_interval_minutes`. |
| **Device Identity** | `<app_dir>/data/device_id.json` | `shared/cloud/helpers.py` | Stores persistent connector `device_id` UUID sent during auth, heartbeats, and syncs. |
| **Offline Command Queue** | `<app_dir>/data/pending_vouchers.json` | `shared/repositories/voucher_queue_repository.py` | Stores incoming Cloud commands (`PENDING_TALLY`, `COMPLETED`, `FAILED`) when Tally is offline or the target company is closed; drained in Priority (`Party=1 -> Item=2 -> Voucher=3`) + FIFO order. Completed records are capped at the 100 most recent entries. |
| **Activity History** | `~/.ctrlbooks/activity_history.json` | `shared/repositories/activity_history_repository.py` | Stores the most recent 200 command execution records, filtered by `organization_id` and `user_email`. |
| **Auth Session Vault** | Windows Credential Manager (`CtrlBooks:UserSession`) | `shared/auth/win_credential_store.py` | DPAPI-encrypted Windows credential blob storing access/refresh tokens and user profile with a 15-day TTL (`SESSION_LIFETIME_SECONDS`). |

---

## 2. Executable-Relative Path Resolution & Legacy Compatibility

In packaged Windows builds (`getattr(sys, "frozen", False)`), manual launches run with `CWD={app}` while Windows Startup auto-launches start with `CWD=C:\Windows\System32`. To guarantee both modes read the exact same state:

1. `_get_writable_data_file(filename)` in `shared/cloud/helpers.py` resolves `<exe_dir>/data/<filename>` first (falling back to `%LOCALAPPDATA%\CtrlBooks\data\<filename>` if install dir is read-only).
2. **Legacy Migration:** If only the legacy `%LOCALAPPDATA%\CtrlBooks\data\<filename>` exists, it is copied once non-destructively via `shutil.copy2()`.
3. **Split-Directory Conflict Protection:** If both paths exist with differing contents, CtrlBooks never overwrites or merges them automatically — it keeps the active file intact and records the conflict in `DATA_PATH_CONFLICTS` (`get_data_path_conflicts()`).

---

## 3. Repository Layer (`shared/repositories/`)

- **`company_repository.py`**: Reads/writes company sync configuration (`is_sync_enabled`, `hidden_from_dashboard`, `last_alter_id`) backed directly by `sync_checkpoints.json` and live Cloud company lists (`cloud_auth_service.get_cloud_companies()`). Uses `_CHECKPOINT_LOCK` + temp-file `os.replace()` atomic writes (`_write_checkpoints_atomic`).
- **`voucher_queue_repository.py`**: Manages `pending_vouchers.json` for queued Tally commands, idempotent by `cmd_id`, sorted by `_queue_sort_key` (`priority`, `created_at`, `seq`).
- **`activity_history_repository.py`**: Manages tenant-isolated command execution logs in `~/.ctrlbooks/activity_history.json`.

---

## 4. Cloud Synchronization & Backup / Recovery Considerations

- **Authoritative Cloud Data:** Ledgers, Stock Items, P&L Accounts, and Vouchers are pushed in batches to `POST /api/connector/:companyId/sync/batch` and stored on the CtrlBooks Cloud backend.
- **Checkpoint Recovery:** Deleting or resetting a company's checkpoint triggers a safe full sync (`INITIAL`) from Tally Prime on the next run without data loss.
- **Safe Client Backups:** Backing up `<app_dir>/data/` preserves all local sync checkpoints, date configurations, pending offline commands, and connection preferences (`connection_config.json`, `sync_checkpoints.json`, `pending_vouchers.json`, `device_id.json`).
- **Test Isolation:** `tests/conftest.py` redirects all JSON paths to pytest's `tmp_path`, mocks Windows Credential Manager functions in memory, and clears in-memory session tokens during tests so real `data/` files and user credentials are never modified.
