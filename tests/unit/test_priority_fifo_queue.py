"""Unit tests for Priority (Party -> Item -> Voucher) + FIFO offline queueing."""

import asyncio
from unittest.mock import AsyncMock, MagicMock


def _isolate_queue_file(monkeypatch, tmp_path):
    import shared.repositories.voucher_queue_repository as vqr

    q_file = tmp_path / "pending_vouchers.json"
    monkeypatch.setattr(vqr, "QUEUE_CACHE_FILE", q_file)
    return vqr.voucher_queue_repo


def test_01_priority_and_fifo_queue_sorting(monkeypatch, tmp_path):
    repo = _isolate_queue_file(monkeypatch, tmp_path)

    # Enqueue out of order: Voucher -> Item -> Party -> Item -> Party -> Voucher
    repo.enqueue_pending_voucher("c1", "CREATE_VOUCHER", {"voucher_type": "Sales", "voucher_number": "V-1"}, "Acme Co")
    repo.enqueue_pending_voucher("c2", "CREATE_STOCK_ITEM", {"name": "Item-1"}, "Acme Co")
    repo.enqueue_pending_voucher("c3", "CREATE_PARTY", {"name": "Party-1"}, "Acme Co")
    repo.enqueue_pending_voucher("c4", "UPDATE_STOCK_ITEM", {"name": "Item-2"}, "Acme Co")
    repo.enqueue_pending_voucher("c5", "CREATE_LEDGER", {"name": "Party-2"}, "Acme Co")
    repo.enqueue_pending_voucher("c6", "CREATE_RECEIPT", {"voucher_type": "Receipt", "voucher_number": "R-2"}, "Acme Co")

    pending = repo.get_pending_vouchers(company_name="Acme Co")
    assert [it["cmd_id"] for it in pending] == ["c3", "c5", "c2", "c4", "c1", "c6"]
    assert [it["priority"] for it in pending] == [1, 1, 2, 2, 3, 3]


def test_02_party_and_item_offline_commands_enqueue_instead_of_failing(monkeypatch, tmp_path):
    import apps.desktop_app.ui.threads.command_worker as cw_mod
    from apps.backend.adapters.tally.tally_importer import TallyImporter

    repo = _isolate_queue_file(monkeypatch, tmp_path)

    mock_client = MagicMock()
    mock_client.send_xml_request_async = AsyncMock(return_value=(False, 0, "", "Connection refused"))

    worker = cw_mod.RemoteCommandWorker()
    worker.importer_service.tally_importer = TallyImporter(client=mock_client)

    cloud_reports = []
    monkeypatch.setattr(cw_mod.cloud_auth_service, "access_token", "tok")
    monkeypatch.setattr(cw_mod.cloud_auth_service, "current_user", {"organizationId": "org-1", "email": "user@example.com"})
    monkeypatch.setattr(cw_mod.cloud_auth_service, "device_id", "")
    monkeypatch.setattr(
        cw_mod.cloud_auth_service,
        "get_pending_commands",
        lambda: (
            True,
            "ok",
            [
                {"id": "v1", "type": "CREATE_VOUCHER", "createdAt": "2026-12-02T10:00:01Z", "payload": {"companyName": "Acme Co", "partyName": "Party A", "amount": 100}},
                {"id": "i1", "type": "CREATE_STOCK_ITEM", "createdAt": "2026-12-02T10:00:02Z", "payload": {"companyName": "Acme Co", "name": "Item A", "unit": "Pcs"}},
                {"id": "i2", "type": "UPDATE_STOCK_ITEM", "createdAt": "2026-12-02T10:00:03Z", "payload": {"companyName": "Acme Co", "itemName": "Item B", "unit": "Pcs"}},
                {"id": "p1", "type": "CREATE_PARTY", "createdAt": "2026-12-02T10:00:04Z", "payload": {"companyName": "Acme Co", "partyName": "Party A"}},
            ],
        ),
    )
    monkeypatch.setattr(
        cw_mod.cloud_auth_service,
        "send_command_result",
        lambda **kwargs: (cloud_reports.append(kwargs) or True, "ok", {}),
    )
    monkeypatch.setattr(cw_mod.activity_history_repo, "record_activity", lambda *_a, **_k: None)

    worker._poll_and_execute_commands_locked()

    # None should be reported FAILED — all 4 queued as WAITING_FOR_TALLY
    assert len(cloud_reports) == 4
    assert all(r["status"] == "WAITING_FOR_TALLY" for r in cloud_reports)

    # Stored in strict Priority + FIFO order (Party -> Item1 -> Item2 -> Voucher)
    pending = repo.get_pending_vouchers(organization_id="org-1", user_email="user@example.com")
    assert [it["cmd_id"] for it in pending] == ["p1", "i1", "i2", "v1"]


def test_03_queue_drain_executes_party_then_item_then_voucher_fifo(monkeypatch, tmp_path):
    import apps.desktop_app.ui.threads.command_worker as cw_mod

    repo = _isolate_queue_file(monkeypatch, tmp_path)

    repo.enqueue_pending_voucher("v1", "CREATE_VOUCHER", {"company_name": "Acme Co", "voucher_type": "Sales", "amount": 500}, "Acme Co")
    repo.enqueue_pending_voucher("i1", "CREATE_STOCK_ITEM", {"company_name": "Acme Co", "name": "Pen"}, "Acme Co")
    repo.enqueue_pending_voucher("p1", "CREATE_PARTY", {"company_name": "Acme Co", "name": "Ramesh"}, "Acme Co")
    repo.enqueue_pending_voucher("p2", "CREATE_LEDGER", {"company_name": "Acme Co", "name": "Suresh"}, "Acme Co")
    repo.enqueue_pending_voucher("i2", "UPDATE_STOCK_ITEM", {"company_name": "Acme Co", "name": "Book"}, "Acme Co")
    repo.enqueue_pending_voucher("v2", "CREATE_RECEIPT", {"company_name": "Acme Co", "voucher_type": "Receipt", "amount": 200}, "Acme Co")

    execution_log = []
    cloud_reports = []

    worker = cw_mod.RemoteCommandWorker()
    worker.importer_service = MagicMock()
    worker.importer_service.tally_importer = MagicMock()
    worker.importer_service.tally_importer.check_tally_company_status = AsyncMock(
        return_value=(True, True, ["Acme Co"])
    )

    async def _mock_create_ledger(payload):
        execution_log.append(("PARTY", payload.get("name")))
        return {"status": "SUCCESS", "tallyExternalId": f"GUID-{payload.get('name')}"}

    async def _mock_create_item(payload):
        execution_log.append(("ITEM_CREATE", payload.get("name")))
        return {"status": "SUCCESS", "tallyExternalId": f"GUID-{payload.get('name')}"}

    async def _mock_update_item(payload):
        execution_log.append(("ITEM_UPDATE", payload.get("name")))
        return {"status": "SUCCESS", "tallyExternalId": f"GUID-{payload.get('name')}"}

    async def _mock_import_voucher(payload):
        execution_log.append(("VOUCHER", payload.get("voucher_type")))
        return {"status": "SUCCESS", "voucher_number": "101", "tallyExternalId": "GUID-VCH"}

    worker.importer_service.create_ledger = _mock_create_ledger
    worker.importer_service.create_stock_item = _mock_create_item
    worker.importer_service.update_stock_item = _mock_update_item
    worker.importer_service.import_voucher = _mock_import_voucher

    monkeypatch.setattr(cw_mod.cloud_auth_service, "current_user", {})
    monkeypatch.setattr(cw_mod.cloud_auth_service, "device_id", "")
    monkeypatch.setattr(
        cw_mod.cloud_auth_service,
        "send_command_result",
        lambda **kwargs: (cloud_reports.append(kwargs) or True, "ok", {}),
    )
    monkeypatch.setattr(cw_mod.activity_history_repo, "record_activity", lambda *_a, **_k: None)

    worker._drain_pending_voucher_queue_locked()

    assert execution_log == [
        ("PARTY", "Ramesh"),
        ("PARTY", "Suresh"),
        ("ITEM_CREATE", "Pen"),
        ("ITEM_UPDATE", "Book"),
        ("VOUCHER", "Sales"),
        ("VOUCHER", "Receipt"),
    ]
    assert repo.get_pending_vouchers() == []
    assert len(cloud_reports) == 6
    assert all(r["status"] == "DONE" for r in cloud_reports)


def test_04_drain_blocks_lower_priority_when_party_retries_for_same_company(monkeypatch, tmp_path):
    import apps.desktop_app.ui.threads.command_worker as cw_mod

    repo = _isolate_queue_file(monkeypatch, tmp_path)
    repo.enqueue_pending_voucher("pA", "CREATE_PARTY", {"company_name": "Comp A", "name": "Party A"}, "Comp A")
    repo.enqueue_pending_voucher("vA", "CREATE_VOUCHER", {"company_name": "Comp A", "voucher_type": "Sales", "amount": 100}, "Comp A")
    repo.enqueue_pending_voucher("vB", "CREATE_VOUCHER", {"company_name": "Comp B", "voucher_type": "Sales", "amount": 200}, "Comp B")

    executed = []
    worker = cw_mod.RemoteCommandWorker()
    worker.importer_service = MagicMock()
    worker.importer_service.tally_importer = MagicMock()
    worker.importer_service.tally_importer.check_tally_company_status = AsyncMock(
        return_value=(True, True, ["Comp A", "Comp B"])
    )

    async def _mock_create_ledger(payload):
        executed.append(("PARTY", payload.get("company_name")))
        return {"status": "QUEUED", "should_queue": True, "reason": "Temporary Tally busy"}

    async def _mock_import_voucher(payload):
        executed.append(("VOUCHER", payload.get("company_name")))
        return {"status": "SUCCESS", "voucher_number": "202"}

    worker.importer_service.create_ledger = _mock_create_ledger
    worker.importer_service.import_voucher = _mock_import_voucher

    monkeypatch.setattr(cw_mod.cloud_auth_service, "current_user", {})
    monkeypatch.setattr(cw_mod.cloud_auth_service, "send_command_result", lambda **_k: (True, "ok", {}))
    monkeypatch.setattr(cw_mod.activity_history_repo, "record_activity", lambda *_a, **_k: None)

    worker._drain_pending_voucher_queue_locked()

    # Comp A's voucher waited behind retrying Party A; Comp B succeeded independently
    assert ("VOUCHER", "Comp A") not in executed
    assert ("VOUCHER", "Comp B") in executed
    remaining_ids = [it["cmd_id"] for it in repo.get_pending_vouchers()]
    assert remaining_ids == ["pA", "vA"]


def test_05_incoming_voucher_defers_behind_pending_party_in_queue(monkeypatch, tmp_path):
    import apps.desktop_app.ui.threads.command_worker as cw_mod

    repo = _isolate_queue_file(monkeypatch, tmp_path)
    repo.enqueue_pending_voucher("p1", "CREATE_PARTY", {"company_name": "Acme Co", "name": "Late Party"}, "Acme Co")

    worker = cw_mod.RemoteCommandWorker()
    worker.importer_service = MagicMock()

    cloud_reports = []
    monkeypatch.setattr(cw_mod.cloud_auth_service, "access_token", "tok")
    monkeypatch.setattr(cw_mod.cloud_auth_service, "current_user", {})
    monkeypatch.setattr(cw_mod.cloud_auth_service, "device_id", "")
    monkeypatch.setattr(
        cw_mod.cloud_auth_service,
        "get_pending_commands",
        lambda: (
            True,
            "ok",
            [
                {"id": "v99", "type": "CREATE_VOUCHER", "payload": {"companyName": "Acme Co", "partyName": "Late Party", "amount": 500}},
            ],
        ),
    )
    monkeypatch.setattr(
        cw_mod.cloud_auth_service,
        "send_command_result",
        lambda **kwargs: (cloud_reports.append(kwargs) or True, "ok", {}),
    )

    worker._poll_and_execute_commands_locked()

    assert worker.importer_service.import_voucher.called is False
    assert cloud_reports[0]["status"] == "WAITING_FOR_TALLY"
    assert [it["cmd_id"] for it in repo.get_pending_vouchers()] == ["p1", "v99"]


def test_06_reconcile_pending_commands_pure_cloud_json(monkeypatch, tmp_path):
    import apps.desktop_app.ui.threads.sync_handlers.reconciliation_syncer as rec_mod

    repo = _isolate_queue_file(monkeypatch, tmp_path)
    repo.enqueue_pending_voucher("cmd_p1", "CREATE_PARTY", {"name": "Alpha Traders"}, "Acme Co")
    repo.enqueue_pending_voucher("cmd_v1", "CREATE_VOUCHER", {"voucherNumber": "INV-77"}, "Acme Co")
    repo.enqueue_pending_voucher("cmd_keep", "CREATE_VOUCHER", {"voucherNumber": "INV-999"}, "Acme Co")

    sent_results = []
    monkeypatch.setattr(rec_mod.cloud_auth_service, "access_token", "tok")
    monkeypatch.setattr(rec_mod.cloud_auth_service, "current_user", {})
    monkeypatch.setattr(rec_mod.cloud_auth_service, "get_pending_commands", lambda: (True, "ok", []))
    monkeypatch.setattr(
        rec_mod.cloud_auth_service,
        "send_command_result",
        lambda **kwargs: (sent_results.append(kwargs) or True, "ok", {}),
    )

    rec_mod.reconcile_pending_commands(
        worker=MagicMock(),
        c_name="Acme Co",
        org_oid="",
        c_oid="",
        extracted_ledgers=[{"name": "Alpha Traders"}],
        extracted_stock_items=[],
        extracted_vouchers=[{"voucherNumber": "INV-77"}],
    )

    assert [r["command_id"] for r in sent_results] == ["cmd_p1", "cmd_v1"]
    assert all(r["status"] == "DONE" for r in sent_results)
    remaining = repo.get_pending_vouchers(company_name="Acme Co")
    assert [it["cmd_id"] for it in remaining] == ["cmd_keep"]
