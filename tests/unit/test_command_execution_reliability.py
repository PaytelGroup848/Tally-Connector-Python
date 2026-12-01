import os
import platform
import threading
import time
from unittest.mock import MagicMock, patch

import httpx

from apps.backend.adapters.tally.tally_client import TallyClient
from apps.desktop_app.ui.threads.command_handlers.async_runner import run_async_tally_task


_RealAsyncClient = httpx.AsyncClient


def _make_mock_async_client_factory(calls_log: list):
    """Creates per-call httpx.AsyncClient backed by a MockTransport bound to the active loop."""

    def _factory(*args, **kwargs):
        async def handler(request: httpx.Request) -> httpx.Response:
            body = request.content.decode("utf-8", errors="ignore")
            calls_log.append(body)
            if "List of Companies" in body or "COMPANY" in body and "ENVELOPE" in body and "TALLYREQUEST" in body and "Export" in body:
                xml_resp = (
                    "<ENVELOPE><BODY><DATA><COLLECTION>"
                    "<COMPANY><NAME>DRA Marketing LLP</NAME></COMPANY>"
                    "</COLLECTION></DATA></BODY></ENVELOPE>"
                )
            else:
                xml_resp = "<RESPONSE><CREATED>1</CREATED><ALTERED>0</ALTERED><ERRORS>0</ERRORS><VOUCHERNUMBER>INV-901</VOUCHERNUMBER></RESPONSE>"
            return httpx.Response(200, text=xml_resp)

        transport = httpx.MockTransport(handler)
        return _RealAsyncClient(transport=transport, timeout=kwargs.get("timeout"))

    return _factory


def test_01_tally_client_survives_multiple_closed_event_loops():
    calls = []
    client = TallyClient()

    with patch("apps.backend.adapters.tally.tally_client.httpx.AsyncClient", side_effect=_make_mock_async_client_factory(calls)):
        # Cycle 1..4: Each cycle creates and closes a brand-new event loop (WITHOUT calling aclose explicitly)
        for i in range(4):
            import asyncio
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                ok, status, text, err = loop.run_until_complete(
                    client.send_xml_request_async(
                        host="127.0.0.1",
                        port=9000,
                        xml_content=f"<ENVELOPE>REQ-{i}</ENVELOPE>",
                        serialize_company="DRA Marketing LLP",
                    )
                )
            finally:
                loop.close()

            assert ok is True, f"Cycle {i} failed: {err}"
            assert status == 200
            assert "CREATED" in text or "RESPONSE" in text

    assert len(calls) == 4


def test_02_consecutive_party_item_and_voucher_commands_use_isolated_loops_cleanly():
    from apps.desktop_app.ui.threads.command_worker import RemoteCommandWorker

    calls = []
    worker = RemoteCommandWorker(poll_interval_seconds=15)

    commands = [
        {
            "id": "cmd-party-1",
            "type": "CREATE_PARTY",
            "organizationId": "org-1",
            "companyName": "DRA Marketing LLP",
            "payload": {"partyName": "Test Party A", "parent": "Sundry Debtors"},
        },
        {
            "id": "cmd-item-2",
            "type": "CREATE_STOCK_ITEM",
            "organizationId": "org-1",
            "companyName": "DRA Marketing LLP",
            "payload": {"itemName": "Test Widget B", "unit": "Pcs"},
        },
        {
            "id": "cmd-voucher-3",
            "type": "CREATE_VOUCHER",
            "organizationId": "org-1",
            "companyName": "DRA Marketing LLP",
            "payload": {
                "voucherType": "Sales",
                "partyName": "Test Party A",
                "amount": 1500.0,
                "date": "2026-12-01",
                "items": [{"itemName": "Test Widget B", "quantity": 1, "rate": 1500.0, "amount": 1500.0}],
            },
        },
    ]

    reported = []
    with (
        patch("apps.desktop_app.ui.threads.command_worker.cloud_auth_service") as mock_auth,
        patch("apps.desktop_app.ui.threads.command_handlers.voucher_command_handler.cloud_auth_service", new=mock_auth),
        patch("shared.connection_config.resolve_active_tally_port", return_value=("127.0.0.1", 9000)),
        patch("apps.backend.adapters.tally.tally_client.httpx.AsyncClient", side_effect=_make_mock_async_client_factory(calls)),
        patch.object(
            worker.importer_service.tally_importer,
            "check_tally_company_status",
            return_value=(True, True, ["DRA Marketing LLP"]),
        ),
        patch.object(worker.importer_service.tally_importer, "ensure_group", return_value=True),
        patch.object(worker.importer_service.tally_importer, "ensure_unit", return_value=True),
        patch.object(worker.importer_service.tally_importer, "ensure_stock_item", return_value=True),
        patch.object(worker.importer_service.tally_importer, "ensure_ledger", return_value=True),
        patch.object(worker.importer_service.tally_importer, "ensure_voucher_type", return_value=(True, "Sales")),
        patch.object(worker.importer_service.tally_importer, "fetch_ledger_guid", return_value="GUID-P1"),
        patch.object(worker.importer_service.tally_importer, "fetch_stock_item_guid", return_value="GUID-I2"),
        patch("apps.desktop_app.ui.threads.command_worker.activity_history_repo.record_activity"),
    ):
        mock_auth.organization_id = "org-1"
        mock_auth.email = "testing@ctrlbooks.com"
        mock_auth.device_id = "new-machine-guid"
        mock_auth.current_user = {"organizationId": "org-1", "email": "testing@ctrlbooks.com"}
        mock_auth.get_pending_commands.return_value = (True, "ok", commands)
        mock_auth.send_command_result.side_effect = lambda **kw: (reported.append((kw["command_id"], kw["status"])) or (True, "ok", {}))

        worker._poll_and_execute_commands()

    assert reported == [
        ("cmd-party-1", "DONE"),
        ("cmd-item-2", "DONE"),
        ("cmd-voucher-3", "DONE"),
    ]
    assert len(calls) >= 2


def test_03_stale_device_id_same_org_without_device_name_executes_while_other_host_or_org_skips():
    from apps.desktop_app.ui.threads.command_worker import RemoteCommandWorker

    worker = RemoteCommandWorker(poll_interval_seconds=15)
    local_host = (os.getenv("COMPUTERNAME", platform.node()) or "LOCAL-PC").strip()

    cmds = [
        {
            "id": "cmd-stale-dev-same-org",
            "type": "CREATE_PARTY",
            "organizationId": "org-1",
            "deviceId": "legacy-old-device-uuid",
            "payload": {"partyName": "Legacy Linked Party"},
        },
        {
            "id": "cmd-other-pc",
            "type": "CREATE_PARTY",
            "organizationId": "org-1",
            "deviceId": "other-pc-uuid",
            "deviceName": f"{local_host}-DIFFERENT-PC",
            "payload": {"partyName": "Other PC Party"},
        },
        {
            "id": "cmd-other-org",
            "type": "CREATE_PARTY",
            "organizationId": "org-999",
            "deviceId": "new-machine-guid",
            "payload": {"partyName": "Foreign Org Party"},
        },
    ]

    executed = []
    with (
        patch("apps.desktop_app.ui.threads.command_worker.cloud_auth_service") as mock_auth,
        patch("shared.connection_config.resolve_active_tally_port", return_value=("127.0.0.1", 9000)),
        patch(
            "apps.desktop_app.ui.threads.command_worker.execute_party_command",
            side_effect=lambda **kw: (
                executed.append(kw["cmd_id"]) or (kw["payload"], True, {"status": "SUCCESS"}, None, {})
            ),
        ),
        patch("apps.desktop_app.ui.threads.command_worker.activity_history_repo.record_activity"),
    ):
        mock_auth.organization_id = "org-1"
        mock_auth.email = "testing@ctrlbooks.com"
        mock_auth.device_id = "new-machine-guid"
        mock_auth.current_user = {"organizationId": "org-1", "email": "testing@ctrlbooks.com"}
        mock_auth.get_pending_commands.return_value = (True, "ok", cmds)
        mock_auth.send_command_result.return_value = (True, "ok", {})

        worker._poll_and_execute_commands()

    assert executed == ["cmd-stale-dev-same-org"]


def test_04_send_command_result_retries_transient_5xx_and_fails_cleanly_on_4xx():
    from shared.cloud.cloud_command_client import CloudCommandClient

    fake_auth = MagicMock()
    fake_auth.base_url = "https://example.test/api/connector"
    fake_auth.access_token = "tok-123"
    fake_auth.refresh_token_val = None
    fake_auth._extract_error_message.side_effect = lambda res, data, d: data.get("message", d)

    client = CloudCommandClient(fake_auth)

    resp_502 = MagicMock(status_code=502, text='{"message":"Bad Gateway"}')
    resp_502.json.return_value = {"message": "Bad Gateway"}
    resp_200 = MagicMock(status_code=200, text='{"success":true,"message":"Saved"}')
    resp_200.json.return_value = {"success": True, "message": "Saved", "data": {}}

    mock_http = MagicMock()
    mock_http.post.side_effect = [resp_502, resp_200]
    fake_auth._get_client.return_value = mock_http

    with patch("shared.cloud.cloud_command_client.time.sleep"):
        ok, msg, _ = client.send_command_result("cmd-1", status="DONE", result={"status": "SUCCESS"})

    assert ok is True
    assert mock_http.post.call_count == 2

    resp_400 = MagicMock(status_code=400, text='{"message":"Invalid status"}')
    resp_400.json.return_value = {"message": "Invalid status"}
    mock_http.post.reset_mock()
    mock_http.post.side_effect = [resp_400]

    ok2, err2, _ = client.send_command_result("cmd-2", status="WAITING_FOR_TALLY", result={})
    assert ok2 is False
    assert "Invalid status" in err2
    assert mock_http.post.call_count == 1


def test_05_concurrent_drain_does_not_overlap_poll_execution():
    from apps.desktop_app.ui.threads.command_worker import RemoteCommandWorker

    worker = RemoteCommandWorker(poll_interval_seconds=15)
    drain_entered = []

    with (
        patch.object(worker, "_drain_pending_voucher_queue_locked", side_effect=lambda: drain_entered.append(True)),
        worker._exec_lock,
    ):
        t = threading.Thread(target=worker._drain_pending_voucher_queue)
        t.start()
        t.join(timeout=1.0)

    assert drain_entered == []


def test_06_run_async_tally_task_closes_loop_client_before_closing_loop():
    client = TallyClient()
    fake_importer = MagicMock()
    fake_importer.tally_importer.client = client
    calls = []

    with patch("apps.backend.adapters.tally.tally_client.httpx.AsyncClient", side_effect=_make_mock_async_client_factory(calls)):
        async def _op():
            return await client.send_xml_request_async("127.0.0.1", 9000, "<ENVELOPE>OK</ENVELOPE>")

        ok, status, _, _ = run_async_tally_task(_op, importer_service=fake_importer)

    assert ok is True
    assert status == 200
    assert client._loop_clients == {}


def test_07_teammate_or_different_web_email_without_org_id_is_executed():
    from apps.desktop_app.ui.threads.command_worker import RemoteCommandWorker

    worker = RemoteCommandWorker(poll_interval_seconds=15)
    cmds = [
        {
            "id": "cmd-staff-1",
            "type": "CREATE_PARTY",
            "email": "ctrlbooks.services@gmail.com",
            "companyName": "DRA Marketing LLP",
            "payload": {"partyName": "Staff Created Party"},
        },
        {
            "id": "cmd-staff-2",
            "type": "CREATE_STOCK_ITEM",
            "email": "niccck@gmail.com",
            "companyName": "DRA Marketing LLP",
            "payload": {"itemName": "Staff Created Item"},
        },
    ]

    executed = []
    with (
        patch("apps.desktop_app.ui.threads.command_worker.cloud_auth_service") as mock_auth,
        patch("shared.connection_config.resolve_active_tally_port", return_value=("127.0.0.1", 9000)),
        patch(
            "apps.desktop_app.ui.threads.command_worker.execute_party_command",
            side_effect=lambda **kw: (
                executed.append(("PARTY", kw["cmd_id"])) or (kw["payload"], True, {"status": "SUCCESS"}, None, {})
            ),
        ),
        patch(
            "apps.desktop_app.ui.threads.command_worker.execute_create_stock_item_command",
            side_effect=lambda **kw: (
                executed.append(("ITEM", kw["cmd"]["id"])) or (kw["payload"], True, {"status": "SUCCESS"}, None)
            ),
        ),
        patch("apps.desktop_app.ui.threads.command_worker.activity_history_repo.record_activity"),
    ):
        mock_auth.organization_id = "6aec644442b83c1b7d3c0d43"
        mock_auth.email = "testing@ctrlbooks.com"
        mock_auth.device_id = "7cd1d6d7-d0b8-5ce2-a9bf-cdd2a6382907"
        mock_auth.current_user = {"organizationId": "6aec644442b83c1b7d3c0d43", "email": "testing@ctrlbooks.com"}
        mock_auth.get_pending_commands.return_value = (True, "ok", cmds)
        mock_auth.send_command_result.return_value = (True, "ok", {})

        worker._poll_and_execute_commands()

    assert executed == [("PARTY", "cmd-staff-1"), ("ITEM", "cmd-staff-2")]

