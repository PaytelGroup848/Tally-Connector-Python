"""Global pytest isolation fixtures preventing tests from touching real data/ files or Windows Credential Manager."""

import importlib
import pytest


@pytest.fixture(autouse=True)
def _isolate_user_storage_and_wincred(tmp_path, monkeypatch):
    """
    Redirects persistent JSON config/checkpoint/queue/history paths to pytest's tmp_path
    and replaces native advapi32 Windows Credential Manager calls with an in-memory store
    so running the unit suite never mutates real user data or saved Windows credentials.
    """
    helpers_mod = importlib.import_module("shared.cloud.helpers")
    conn_mod = importlib.import_module("shared.connection_config")
    auth_mod = importlib.import_module("shared.auth.cloud_auth_service")
    cred_mod = importlib.import_module("shared.auth.win_credential_store")
    queue_mod = importlib.import_module("shared.repositories.voucher_queue_repository")
    hist_mod = importlib.import_module("shared.repositories.activity_history_repository")

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(helpers_mod, "AUTH_SESSION_FILE", data_dir / "auth_session.json")
    monkeypatch.setattr(helpers_mod, "DEVICE_CONFIG_FILE", data_dir / "device_id.json")
    monkeypatch.setattr(helpers_mod, "SYNC_CHECKPOINTS_FILE", data_dir / "sync_checkpoints.json")

    monkeypatch.setattr(auth_mod, "AUTH_SESSION_FILE", data_dir / "auth_session.json")
    monkeypatch.setattr(auth_mod, "DEVICE_CONFIG_FILE", data_dir / "device_id.json")

    monkeypatch.setattr(conn_mod, "CONFIG_FILE", data_dir / "connection_config.json")
    monkeypatch.setattr(queue_mod, "QUEUE_CACHE_FILE", data_dir / "pending_vouchers.json")
    monkeypatch.setattr(hist_mod, "LOCAL_HISTORY_FILE", tmp_path / "activity_history.json")

    in_memory_creds: dict[str, tuple[str, str]] = {}

    def _mock_write(target_name: str, username: str, secret: str) -> bool:
        in_memory_creds[target_name] = (username, secret)
        return True

    def _mock_read(target_name: str):
        return in_memory_creds.get(target_name)

    def _mock_delete(target_name: str) -> bool:
        return in_memory_creds.pop(target_name, None) is not None

    monkeypatch.setattr(cred_mod, "win_cred_write", _mock_write)
    monkeypatch.setattr(cred_mod, "win_cred_read", _mock_read)
    monkeypatch.setattr(cred_mod, "win_cred_delete", _mock_delete)

    svc = auth_mod.cloud_auth_service
    saved_state = (svc.access_token, svc.refresh_token_val, dict(svc.current_user), svc._device_id)
    # Prevent live Windows Credential Manager tokens loaded at import time from leaking into offline tests
    svc.access_token = None
    svc.refresh_token_val = None
    svc.current_user = {}
    try:
        yield
    finally:
        svc.access_token, svc.refresh_token_val, svc.current_user, svc._device_id = saved_state
