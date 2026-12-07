import os
import json
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from shared.auth.cloud_auth_service import cloud_auth_service, AUTH_SESSION_FILE
from shared.cloud.helpers import (
    SYNC_CHECKPOINTS_FILE,
    set_local_checkpoint,
    get_all_local_checkpoints,
    clear_all_local_checkpoints,
    _get_writable_data_file,
)
from apps.desktop_app.ui.threads.company_fetch_worker import _FETCHED_COMPANIES_CACHE
from apps.backend.adapters.tally.response_parser import _ITEM_MASTER_LOOKUP_CACHE


def test_fetched_companies_cache_export():
    """Verify _FETCHED_COMPANIES_CACHE is properly defined and can be imported."""
    assert isinstance(_FETCHED_COMPANIES_CACHE, dict)
    _FETCHED_COMPANIES_CACHE["test_company"] = {"name": "Test"}
    assert len(_FETCHED_COMPANIES_CACHE) == 1
    _FETCHED_COMPANIES_CACHE.clear()
    assert len(_FETCHED_COMPANIES_CACHE) == 0


def test_complete_logout_cache_and_checkpoint_wipe(tmp_path, monkeypatch):
    """Verify that logout() clears cookies, session, profile, pending vouchers, checkpoints, and memory caches."""
    import importlib
    auth_mod = importlib.import_module("shared.auth.cloud_auth_service")
    helpers_mod = importlib.import_module("shared.cloud.helpers")

    monkeypatch.chdir(tmp_path)
    test_data_dir = tmp_path / "data"
    test_data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(auth_mod, "AUTH_SESSION_FILE", test_data_dir / "auth_session.json")
    monkeypatch.setattr(helpers_mod, "SYNC_CHECKPOINTS_FILE", test_data_dir / "sync_checkpoints.json")
    monkeypatch.setattr(helpers_mod, "_get_writable_data_file", lambda fname: test_data_dir / fname)

    # Setup dummy data in all cache locations (strictly inside tmp_path)
    cloud_auth_service.access_token = "dummy_token"
    cloud_auth_service.refresh_token_val = "dummy_refresh"
    cloud_auth_service.current_user = {"email": "test@ctrlbooks.com", "organizationId": "org_123"}

    # In-memory caches
    _FETCHED_COMPANIES_CACHE["cached_comp"] = {"name": "Cached Company"}
    _ITEM_MASTER_LOOKUP_CACHE[("", "item_1")] = {"guid": "guid-123"}

    # Disk caches inside tmp_path only
    for fname in ("auth_session.json", "profile.json", "pending_vouchers.json", "sync_checkpoints.json"):
        p_data = test_data_dir / fname
        p_data.write_text(json.dumps({"test": "data"}), encoding="utf-8")

    assert len(_FETCHED_COMPANIES_CACHE) > 0
    assert len(_ITEM_MASTER_LOOKUP_CACHE) > 0

    with patch("shared.auth.win_credential_store.clear_persisted_session", return_value=True) as mock_clear_cred:
        ok, msg = cloud_auth_service.logout()
        assert mock_clear_cred.called
    assert ok is True
    assert cloud_auth_service.access_token is None
    assert cloud_auth_service.refresh_token_val is None
    assert cloud_auth_service.current_user == {}

    # Verify memory caches wiped
    assert len(_FETCHED_COMPANIES_CACHE) == 0
    assert len(_ITEM_MASTER_LOOKUP_CACHE) == 0

    # Verify temp disk files removed
    for fname in ("auth_session.json", "profile.json", "pending_vouchers.json", "sync_checkpoints.json"):
        p_data = test_data_dir / fname
        assert not p_data.exists(), f"File {p_data} should have been unlinked on logout"


def test_real_project_data_files_remain_untouched(tmp_path):
    """Proves isolated test runs never create, modify, or delete real project data/*.json files."""
    from shared.connection_config import save_connection_config
    from shared.auth.win_credential_store import save_persisted_session, load_persisted_session

    repo_root = Path(__file__).resolve().parents[2]
    real_data_dir = repo_root / "data"
    before = {
        p.name: (p.stat().st_mtime_ns, p.stat().st_size)
        for p in real_data_dir.iterdir()
        if p.is_file()
    } if real_data_dir.exists() else {}

    save_connection_config(host="127.0.0.99", port=9876, sync_interval_minutes="15 mins", auto_connect=False)
    save_persisted_session("isolated@ctrlbooks.com", "tok-isolated", ttl_seconds=3600)
    assert load_persisted_session()["username"] == "isolated@ctrlbooks.com"

    after = {
        p.name: (p.stat().st_mtime_ns, p.stat().st_size)
        for p in real_data_dir.iterdir()
        if p.is_file()
    } if real_data_dir.exists() else {}
    assert after == before
