import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx


def test_tally_timeout_cooldown_lifecycle():
    from shared.tally_lock import (
        clear_tally_cooldown,
        get_tally_cooldown_remaining,
        is_tally_in_cooldown,
        record_tally_timeout,
    )

    host, port = "127.0.0.1", 9977
    clear_tally_cooldown(host, port)
    assert not is_tally_in_cooldown(host, port)

    record_tally_timeout(host, port, cooldown_seconds=1.5)
    assert is_tally_in_cooldown(host, port)
    assert get_tally_cooldown_remaining(host, port) > 0.0

    clear_tally_cooldown(host, port)
    assert not is_tally_in_cooldown(host, port)


def test_tally_client_records_and_clears_cooldown_and_releases_lock_on_retry():
    from apps.backend.adapters.tally.tally_client import TallyClient
    from shared.tally_lock import clear_tally_cooldown, get_tally_lock, is_tally_in_cooldown

    client = TallyClient(connect_timeout=1.0, read_timeout=1.0)
    host, port = "127.0.0.1", 9978
    clear_tally_cooldown(host, port)

    # 1. Timeout records cooldown without retries
    mock_http = MagicMock()
    mock_http.is_closed = False
    mock_http.post.side_effect = httpx.ReadTimeout("timed out")
    client._client = mock_http
    ok, code, _, err = client.send_xml_request(host, port, "<ENVELOPE/>", timeout=1.0)
    assert not ok
    assert code == 0
    assert "timeout" in (err or "").lower()
    assert mock_http.post.call_count == 1
    assert is_tally_in_cooldown(host, port)

    # 2. Lightweight HTTP 200 (default clear_cooldown_on_success=False) MUST NOT clear cooldown;
    #    explicit recovery (clear_cooldown_on_success=True) DOES clear cooldown.
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.text = "<ENVELOPE/>"
    mock_http.post.side_effect = None
    mock_http.post.return_value = ok_resp
    ok2_light, code2_light, _, _ = client.send_xml_request(host, port, "<ENVELOPE/>", timeout=1.0)
    assert ok2_light and code2_light == 200
    assert is_tally_in_cooldown(host, port)
    assert is_tally_in_cooldown("localhost", port)

    ok2_rec, code2_rec, _, _ = client.send_xml_request(
        host, port, "<ENVELOPE/>", timeout=1.0, clear_cooldown_on_success=True
    )
    assert ok2_rec and code2_rec == 200
    assert not is_tally_in_cooldown(host, port)

    # 3. ConnectError retry sleep does NOT hold _TALLY_LOCK
    lock_probe_results = []

    def _probe_sleep(_sec):
        def _try():
            got = get_tally_lock().acquire(blocking=False)
            if got:
                get_tally_lock().release()
            lock_probe_results.append(got)
        t = threading.Thread(target=_try)
        t.start()
        t.join()

    mock_http.post.side_effect = httpx.ConnectError("refused")
    with patch("apps.backend.adapters.tally.tally_client.time.sleep", side_effect=_probe_sleep):
        ok3, _, _, _ = client.send_xml_request(host, port, "<ENVELOPE/>", timeout=1.0)
    assert not ok3
    assert lock_probe_results and all(lock_probe_results)
    client.close()


def test_test_tally_port_skips_when_tally_lock_held():
    from shared.connection_config import test_tally_port
    from shared.tally_lock import get_tally_lock

    held_ready = threading.Event()
    release_evt = threading.Event()

    def _hold():
        with get_tally_lock():
            held_ready.set()
            release_evt.wait(timeout=3.0)

    t = threading.Thread(target=_hold)
    t.start()
    held_ready.wait(timeout=1.0)
    try:
        with patch("socket.socket") as mock_sock, patch("httpx.Client") as mock_httpx_cls:
            mock_sock.return_value.connect_ex.return_value = 0
            ok, comps, msg = test_tally_port("127.0.0.1", 9000, timeout=0.2)
            assert not ok
            assert comps == []
            assert "busy" in msg.lower()
            mock_httpx_cls.assert_not_called()
    finally:
        release_evt.set()
        t.join(timeout=2.0)


def test_cloud_auth_service_prunes_dead_thread_clients_and_skips_redundant_checkpoint_writes():
    from shared.auth.cloud_auth_service import CloudAuthService

    with tempfile.TemporaryDirectory() as tmp:
        cp_file = Path(tmp) / "sync_checkpoints.json"
        with patch("shared.cloud.helpers.SYNC_CHECKPOINTS_FILE", cp_file):
            svc = CloudAuthService(base_url="https://mock.example.com/api/connector")
            svc.access_token = "tok-123"

            for _ in range(5):
                def _worker():
                    svc._get_client(5.0)
                t = threading.Thread(target=_worker)
                t.start()
                t.join()

            # Trigger prune from main thread
            svc._get_client(5.0)
            assert len(svc._all_clients) <= 2

            mock_res = MagicMock()
            mock_res.status_code = 200
            mock_res.text = "{}"
            mock_res.json.return_value = {
                "success": True,
                "data": [{"_id": "64a1f0b2c3d4e5f60718293a", "tallyCompanyName": "Alpha Co"}],
            }
            with patch.object(svc, "_get_client", return_value=MagicMock(get=MagicMock(return_value=mock_res))), \
                 patch("shared.cloud.helpers.set_local_checkpoint", wraps=__import__("shared.cloud.helpers", fromlist=["set_local_checkpoint"]).set_local_checkpoint) as spy_set:
                ok1, _ = svc.get_cloud_companies()
                ok2, _ = svc.get_cloud_companies()
                assert ok1 and ok2
                # Only written once when checkpoint didn't exist yet; second poll skips redundant disk write
                assert spy_set.call_count == 1
            svc.close()


def test_upsert_company_config_skips_redundant_disk_writes():
    from shared.repositories.company_repository import upsert_company_config

    with tempfile.TemporaryDirectory() as tmp:
        cp_file = Path(tmp) / "sync_checkpoints.json"
        with patch("shared.cloud.helpers.SYNC_CHECKPOINTS_FILE", cp_file), \
             patch("shared.repositories.company_repository._write_checkpoints_atomic", wraps=__import__("shared.cloud.helpers", fromlist=["_write_checkpoints_atomic"])._write_checkpoints_atomic) as spy_write:
            upsert_company_config("TALLY", "Beta Co", company_guid="guid-beta-1")
            upsert_company_config("TALLY", "Beta Co", company_guid="guid-beta-1")
            upsert_company_config("TALLY", "Beta Co", company_guid="guid-beta-1")
            assert spy_write.call_count == 1


def test_periodic_incremental_sync_skips_masters_inside_cooldown_and_preserves_stats(monkeypatch):
    from apps.desktop_app.ui.threads.sync_worker import (
        BackgroundSyncWorker,
        _LAST_FULL_MASTER_SYNC_AT,
        clear_periodic_master_sync_cache,
    )

    clear_periodic_master_sync_cache()
    _LAST_FULL_MASTER_SYNC_AT["delta co"] = time.monotonic()

    with tempfile.TemporaryDirectory() as tmp:
        cp_file = Path(tmp) / "sync_checkpoints.json"
        with patch("shared.cloud.helpers.SYNC_CHECKPOINTS_FILE", cp_file):
            from shared.cloud.helpers import set_local_checkpoint
            set_local_checkpoint(
                company_key="64a1f0b2c3d4e5f60718293b",
                company_name="Delta Co",
                cloud_company_id="64a1f0b2c3d4e5f60718293b",
                last_alter_id=50,
                last_voucher_alter_id=50,
                stats={"ledgers": 420, "vouchers": 1200, "items": 310},
                last_synced_from_date="2026-04-01",
                last_synced_to_date="2027-03-31",
                exact_voucher_alter=True,
            )

            worker = BackgroundSyncWorker(
                target_company="Delta Co",
                source="TALLY",
                is_periodic=True,
                from_date="2026-04-01",
                to_date="2027-03-31",
            )
            called = {"ledgers": 0, "stock": 0, "pl": 0}
            monkeypatch.setattr(worker, "_sync_ledgers", lambda *a, **k: (called.__setitem__("ledgers", 1) or ([], 0)))
            monkeypatch.setattr(worker, "_sync_stock_items", lambda *a, **k: (called.__setitem__("stock", 1) or ([], 0)))
            monkeypatch.setattr(worker, "_sync_pl_accounts", lambda *a, **k: (called.__setitem__("pl", 1) or []))

            def fake_sync_vouchers(self_w, *a, **kwargs):
                on_chunk = kwargs["on_chunk"]
                out_status = kwargs["out_status"]
                assert on_chunk([{"voucherNumber": "V-51", "amount": 100.0, "date": "2026-10-01", "alterid": 51}])
                out_status["ok"] = True
                out_status["voucher_count"] = 1
                out_status["voucher_nums"] = {"V-51"}
                out_status["watermark"] = 51
                return [], 51

            monkeypatch.setattr(worker, "_reconcile_pending_commands", lambda *a, **k: None)

            emitted_stats = []
            worker.company_synced.connect(lambda _n, st: emitted_stats.append(st))

            with patch.object(BackgroundSyncWorker, "_sync_vouchers", fake_sync_vouchers), \
                 patch("apps.desktop_app.ui.threads.sync_handlers.cloud_push_syncer.CloudSyncSession.ensure_started", return_value=(True, "")), \
                 patch("apps.desktop_app.ui.threads.sync_handlers.cloud_push_syncer.CloudSyncSession.add_vouchers", return_value=True), \
                 patch("apps.desktop_app.ui.threads.sync_handlers.cloud_push_syncer.CloudSyncSession.finish", return_value=(True, "ok")):
                ok, err = worker._sync_single_company(
                    {"company_name": "Delta Co", "cloud_company_id": "64a1f0b2c3d4e5f60718293b"},
                    1,
                    1,
                    9000,
                    [{"name": "Delta Co", "guid": "guid-delta-12345678"}],
                )

            assert ok, err
            assert called == {"ledgers": 0, "stock": 0, "pl": 0}
            assert emitted_stats and emitted_stats[0]["ledgers"] == 420 and emitted_stats[0]["items"] == 310
    clear_periodic_master_sync_cache()


def test_dashboard_skips_hidden_and_taskbar_minimized_polling_and_drains_workers_safely():
    from PyQt5.QtWidgets import QApplication
    from apps.desktop_app.ui.screens.connected_dashboard_screen import ConnectedDashboardScreen

    _ = QApplication.instance() or QApplication([])
    with patch.object(ConnectedDashboardScreen, "load_live_companies") as mock_load:
        dash = ConnectedDashboardScreen()
        try:
            assert dash.auto_timer.interval() == 300_000
            # 1. Hidden (tray) window -> auto_timer tick must skip Tally Statistics polling
            dash.hide()
            dash._on_auto_refresh_timer()
            mock_load.assert_not_called()

            # 2. Visible widget inside taskbar-minimized window -> must also skip polling
            fake_win = MagicMock()
            fake_win.isMinimized.return_value = True
            with patch.object(dash, "isVisible", return_value=True), \
                 patch.object(dash, "window", return_value=fake_win):
                dash._on_auto_refresh_timer()
                mock_load.assert_not_called()

            # 3. Unauthenticated -> periodic sync trigger must not start BackgroundSyncWorker
            with patch("shared.auth.cloud_auth_service.cloud_auth_service.access_token", None), \
                 patch.object(dash, "start_qthread_sync") as mock_start_sync:
                dash._on_periodic_sync_triggered()
                mock_start_sync.assert_not_called()

            # 4. Cleanup detaches still-running worker into _draining_workers without unsafe terminate()
            mock_worker = MagicMock()
            mock_worker.isRunning.return_value = True
            dash._active_workers.append(mock_worker)
            dash.cleanup()
            mock_worker.cancel.assert_called_once()
            mock_worker.terminate.assert_not_called()
            assert getattr(mock_worker, "_ui_detached", False) is True
            assert mock_worker in dash._draining_workers
            assert len(dash._active_workers) == 0

            # Periodic sync stays suppressed while cancelled worker drains
            with patch("shared.auth.cloud_auth_service.cloud_auth_service.access_token", "tok"), \
                 patch("apps.desktop_app.ui.screens.connected_dashboard_screen.ConnectedDashboardScreen._ensure_active_plan_for_sync", return_value=True):
                dash.start_qthread_sync("", "TALLY", is_periodic=True)
                assert len(dash._active_workers) == 0

            # Finishing a detached worker removes it from _draining_workers without restarting auto_timer
            mock_worker.isRunning.return_value = False
            dash._on_worker_finished(mock_worker)
            assert mock_worker not in dash._draining_workers
            assert not dash.auto_timer.isActive()
        finally:
            dash._draining_workers.clear()
            dash.cleanup()


def test_remote_command_worker_respects_tally_cooldown_and_auto_port_tracking():
    from apps.desktop_app.ui.threads.command_worker import RemoteCommandWorker
    from shared.tally_lock import (
        clear_tally_cooldown,
        is_any_target_in_cooldown,
        record_tally_timeout,
    )

    host, auto_port = "127.0.0.1", 9966
    clear_tally_cooldown(host, auto_port)
    record_tally_timeout(host, auto_port, cooldown_seconds=30.0)
    try:
        # Configured port 9000 still sees cooldown on auto-discovered port 9966
        assert is_any_target_in_cooldown("localhost", 9000)

        worker = RemoteCommandWorker(poll_interval_seconds=15)
        with patch("shared.connection_config.resolve_active_tally_port", return_value=(host, auto_port)), \
             patch("shared.repositories.voucher_queue_repository.voucher_queue_repo.get_pending_vouchers", return_value=[{"cmd_id": "c1", "cmd_type": "CREATE_VOUCHER", "payload": {}}]), \
             patch.object(worker.importer_service.tally_importer, "check_tally_company_status") as mock_check:
            worker._drain_pending_voucher_queue_locked()
            mock_check.assert_not_called()

        # Incoming remote command during cooldown is safely queued instead of hitting Tally
        cmd_payload = {
            "id": "cmd-cool-1",
            "type": "CREATE_VOUCHER",
            "payload": {"companyName": "Acme Co", "voucherType": "Sales", "amount": 500},
        }
        with patch("shared.auth.cloud_auth_service.cloud_auth_service.get_pending_commands", return_value=(True, "ok", [cmd_payload])), \
             patch("shared.connection_config.resolve_active_tally_port", return_value=(host, auto_port)), \
             patch.object(worker, "_enqueue_command_for_tally") as mock_enqueue, \
             patch("apps.desktop_app.ui.threads.command_worker.execute_voucher_command") as mock_exec:
            worker._poll_and_execute_commands_locked()
            mock_exec.assert_not_called()
            mock_enqueue.assert_called_once()
    finally:
        clear_tally_cooldown(host, auto_port)


def test_main_window_change_event_refreshes_dashboard_on_taskbar_unminimize():
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtWidgets import QApplication
    from apps.desktop_app.ui.main_window import ConnectorMainWindow

    class _DummyWindowStateChangeEvent(QEvent):
        def __init__(self):
            super().__init__(QEvent.Type.WindowStateChange)

        def oldState(self):
            return Qt.WindowState.WindowMinimized

    _ = QApplication.instance() or QApplication([])
    with patch("shared.auth.cloud_auth_service.cloud_auth_service.load_session"), \
         patch("shared.auth.cloud_auth_service.cloud_auth_service.access_token", None):
        win = ConnectorMainWindow()
        try:
            win.stack.setCurrentWidget(win.sc_dash)
            with patch.object(win.sc_dash, "load_live_companies") as mock_load, \
                 patch.object(win, "isMinimized", return_value=False):
                ev = _DummyWindowStateChangeEvent()
                win.changeEvent(ev)
                mock_load.assert_called_once()
        finally:
            win.sc_dash.cleanup()
            win.periodic_update_timer.stop()
            win.close()
