import os
import platform
import time
from unittest.mock import MagicMock, patch


def test_01_send_heartbeat_includes_device_identity_and_status():
    from shared.cloud.cloud_command_client import CloudCommandClient

    auth = MagicMock()
    auth.base_url = "https://connector.cloudata.in/api/connector"
    auth.access_token = "tok-123"
    auth.refresh_token_val = None
    auth.device_id = "dev-uuid-001"
    auth._device_id = "dev-uuid-001"

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.text = '{"success": true, "message": "ok", "data": {"tallyConnected": true}}'
    fake_resp.json.return_value = {"success": True, "message": "ok", "data": {"tallyConnected": True}}

    fake_client = MagicMock()
    fake_client.post.return_value = fake_resp
    auth._get_client.return_value = fake_client

    cmd_client = CloudCommandClient(auth)
    ok, msg, data = cmd_client.send_heartbeat(tally_connected=True)

    assert ok is True
    assert fake_client.post.called
    sent_payload = fake_client.post.call_args.kwargs["json"]
    assert sent_payload["status"] == "ONLINE"
    assert sent_payload["tallyConnected"] is True
    assert sent_payload["deviceId"] == "dev-uuid-001"
    assert sent_payload["deviceName"]
    assert fake_client.post.call_args.kwargs["timeout"] == 10.0


def test_02_thread_local_http_clients_are_isolated_per_thread():
    import threading
    from shared.auth.cloud_auth_service import CloudAuthService

    svc = CloudAuthService.__new__(CloudAuthService)
    svc._limits = MagicMock()
    svc._client = None
    svc._thread_local = threading.local()
    svc._all_clients = []
    svc._client_lock = threading.Lock()
    svc._refresh_lock = threading.Lock()

    clients = []

    def grab():
        clients.append(svc._get_client(10.0))

    with patch("httpx.Client", side_effect=[MagicMock(is_closed=False), MagicMock(is_closed=False)]):
        t1 = threading.Thread(target=grab)
        t2 = threading.Thread(target=grab)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

    assert len(clients) == 2
    assert clients[0] is not clients[1]
    svc.close()


def test_03_remote_command_worker_accepts_same_host_duplicate_device_id():
    from apps.desktop_app.ui.threads.command_worker import RemoteCommandWorker

    worker = RemoteCommandWorker(poll_interval_seconds=15)
    local_host = (os.getenv("COMPUTERNAME", platform.node()) or "TEST-HOST").strip()

    fake_cmd = {
        "id": "cmd-party-1",
        "type": "CREATE_PARTY",
        "organizationId": "org-1",
        "deviceId": "old-duplicate-device-uuid",
        "deviceName": local_host,
        "payload": {"partyName": "Test Debtor Ltd"},
    }

    executed = []
    with (
        patch("apps.desktop_app.ui.threads.command_worker.cloud_auth_service") as mock_auth,
        patch("apps.desktop_app.ui.threads.command_worker.activity_history_repo.record_activity"),
        patch("apps.desktop_app.ui.threads.command_worker.resolve_active_tally_port", create=True, return_value=("127.0.0.1", 9000)),
        patch("shared.connection_config.resolve_active_tally_port", return_value=("127.0.0.1", 9000)),
        patch(
            "apps.desktop_app.ui.threads.command_worker.execute_party_command",
            side_effect=lambda **kw: (
                executed.append(kw["cmd_id"]) or (kw["payload"], True, {"status": "SUCCESS"}, None, {})
            ),
        ),
    ):
        mock_auth.organization_id = "org-1"
        mock_auth.email = "user@test.com"
        mock_auth.device_id = "new-device-uuid"
        mock_auth.current_user = {"organizationId": "org-1", "email": "user@test.com"}
        mock_auth.get_pending_commands.return_value = (True, "ok", [fake_cmd])
        mock_auth.send_command_result.return_value = (True, "ok", {})

        worker._poll_and_execute_commands()

    assert executed == ["cmd-party-1"]


def test_04_dedicated_heartbeat_thread_runs_independently_and_stops_fast():
    from apps.desktop_app.ui.threads.command_worker import RemoteCommandWorker

    worker = RemoteCommandWorker(poll_interval_seconds=15)
    worker.heartbeat_interval_seconds = 0.2

    hb_calls = []
    with patch("apps.desktop_app.ui.threads.command_worker.cloud_auth_service") as mock_auth:
        mock_auth.access_token = "tok-xyz"
        mock_auth.send_heartbeat.side_effect = lambda: (hb_calls.append(time.time()) or (True, "ok", {"tallyConnected": True}))

        import threading
        t = threading.Thread(target=worker._heartbeat_loop, daemon=True)
        t.start()
        time.sleep(0.35)
        t0 = time.perf_counter()
        worker.stop()
        t.join(timeout=1.0)
        stop_elapsed = time.perf_counter() - t0

    assert len(hb_calls) >= 1
    assert stop_elapsed < 0.5


def test_05_dashboard_restarts_workers_after_logout_cleanup():
    from PySide6.QtWidgets import QApplication
    from apps.desktop_app.ui.screens.connected_dashboard_screen import ConnectedDashboardScreen

    _ = QApplication.instance() or QApplication([])
    with (
        patch("apps.desktop_app.ui.threads.command_worker.cloud_auth_service") as mock_worker_auth,
        patch("shared.auth.cloud_auth_service.cloud_auth_service") as mock_shared_auth,
        patch.object(ConnectedDashboardScreen, "load_live_companies", lambda self: None),
    ):
        mock_worker_auth.access_token = None
        mock_shared_auth.is_authenticated = True
        dash = ConnectedDashboardScreen()
        try:
            assert dash.command_worker.isRunning()
            dash.cleanup()
            assert not dash.command_worker._is_running
            assert not dash.command_worker.isRunning()
            assert not dash.auto_timer.isActive()

            dash.ensure_background_workers_running()

            assert dash.command_worker._is_running
            assert dash.command_worker.isRunning()
            assert dash.auto_timer.isActive()
        finally:
            dash.cleanup()


def test_06_machine_guid_device_id_is_deterministic():
    from shared.cloud.helpers import _get_machine_guid_device_id

    id1 = _get_machine_guid_device_id()
    id2 = _get_machine_guid_device_id()
    if id1 is not None:
        assert id1 == id2
        assert len(id1) == 36
