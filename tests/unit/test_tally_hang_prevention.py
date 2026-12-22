"""Unit tests verifying anti-hang fixes for Tally Prime port 9000 communication."""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest


class _LockSpy:
    def __init__(self):
        self.enter_count = 0
        self.exit_count = 0
        self.currently_held = False

    def __enter__(self):
        self.enter_count += 1
        self.currently_held = True
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.exit_count += 1
        self.currently_held = False
        return False


def test_send_xml_request_async_acquires_tally_lock(monkeypatch):
    from apps.backend.adapters.tally import tally_client as tc_mod
    import shared.tally_lock as tally_lock_mod

    lock_spy = _LockSpy()
    monkeypatch.setattr(tally_lock_mod, "get_tally_lock", lambda: lock_spy)

    async def _fake_sleep(_delay):
        return None

    monkeypatch.setattr(tc_mod.asyncio, "sleep", _fake_sleep)

    observed_held_inside_post = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.is_closed = False

        async def aclose(self):
            self.is_closed = True

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, content=None, headers=None, **kwargs):
            observed_held_inside_post.append(lock_spy.currently_held)
            return SimpleNamespace(status_code=200, text="<ENVELOPE><STATUS>1</STATUS></ENVELOPE>")

    monkeypatch.setattr(tc_mod.httpx, "AsyncClient", _FakeAsyncClient)

    client = tc_mod.TallyClient()
    ok, code, text, err = asyncio.run(
        client.send_xml_request_async("127.0.0.1", 9000, "<ENVELOPE/>")
    )

    assert ok is True
    assert code == 200
    assert err is None
    assert observed_held_inside_post == [True]
    assert lock_spy.enter_count == 1
    assert lock_spy.exit_count == 1
    assert lock_spy.currently_held is False


def test_send_xml_request_sync_and_async_do_not_retry_on_timeout(monkeypatch):
    from apps.backend.adapters.tally import tally_client as tc_mod
    import shared.tally_lock as tally_lock_mod

    lock_spy = _LockSpy()
    monkeypatch.setattr(tally_lock_mod, "get_tally_lock", lambda: lock_spy)
    monkeypatch.setattr(tc_mod.time, "sleep", lambda _s: None)

    sync_calls = 0
    async_calls = 0

    class _TimeoutSyncClient:
        def __init__(self, *args, **kwargs):
            self.is_closed = False

        def close(self):
            self.is_closed = True

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, content=None, headers=None, **kwargs):
            nonlocal sync_calls
            sync_calls += 1
            raise httpx.ReadTimeout("simulated Tally timeout")

    class _TimeoutAsyncClient:
        def __init__(self, *args, **kwargs):
            self.is_closed = False

        async def aclose(self):
            self.is_closed = True

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, content=None, headers=None, **kwargs):
            nonlocal async_calls
            async_calls += 1
            raise httpx.ReadTimeout("simulated Tally async timeout")

    monkeypatch.setattr(tc_mod.httpx, "Client", _TimeoutSyncClient)
    monkeypatch.setattr(tc_mod.httpx, "AsyncClient", _TimeoutAsyncClient)

    client = tc_mod.TallyClient()
    ok_sync, _, _, err_sync = client.send_xml_request("127.0.0.1", 9000, "<ENVELOPE/>")
    ok_async, _, _, err_async = asyncio.run(
        client.send_xml_request_async("127.0.0.1", 9000, "<ENVELOPE/>")
    )

    assert ok_sync is False
    assert sync_calls == 1
    assert "timeout" in (err_sync or "").lower()

    assert ok_async is False
    assert async_calls == 1
    assert "timeout" in (err_async or "").lower()


def test_sync_vouchers_skips_chk_xml_and_fallbacks_when_periodic_idle(monkeypatch):
    from apps.desktop_app.ui.threads.sync_handlers.voucher_syncer import sync_vouchers
    import shared.cloud.helpers as cloud_helpers

    monkeypatch.setattr(cloud_helpers, "get_company_sync_dates", lambda _name: (None, None, False))

    sent_xmls = []

    class _FakeTallyClient:
        def send_xml_request(self, host, port, xml_content, timeout=None):
            sent_xmls.append(xml_content)
            if "MaxVchRep" in xml_content:
                return True, 200, "<ENVELOPE><MAXVCH><MAXALTERID>100</MAXALTERID></MAXVCH></ENVELOPE>", None
            return True, 200, "<ENVELOPE></ENVELOPE>", None

    class _FakeWorker:
        tally_host = "127.0.0.1"
        is_periodic = True
        is_full_sync = False
        from_date = None
        to_date = None
        tally_client = _FakeTallyClient()
        progress_changed = SimpleNamespace(emit=lambda *a, **k: None)

    worker = _FakeWorker()
    extracted, max_alter = sync_vouchers(
        worker,
        "Demo Co",
        9000,
        "2026-12-01T00:00:00+00:00",
        None,
        None,
        from_alter_id=100,
    )

    assert extracted == []
    assert max_alter == 100
    assert len(sent_xmls) == 1
    assert "MaxVchRep" in sent_xmls[0]

    # Manual sync when W <= from_alter_id also must NOT issue unbounded chk_xml / Day Book scans
    sent_xmls.clear()
    worker.is_periodic = False
    extracted_m, max_alter_m = sync_vouchers(
        worker,
        "Demo Co",
        9000,
        "2026-12-01T00:00:00+00:00",
        None,
        None,
        from_alter_id=100,
    )

    assert extracted_m == []
    assert max_alter_m == 100
    assert len(sent_xmls) == 1
    assert not any("Day Book" in x for x in sent_xmls)


def test_periodic_sync_skips_heavy_masters_when_idle_and_runs_on_new_voucher(monkeypatch, tmp_path):
    from apps.desktop_app.ui.threads import sync_worker as sw_mod
    import shared.cloud.helpers as cloud_helpers
    sw_mod.clear_periodic_master_sync_cache()

    checkpoint_writes = []
    fake_cp = {
        "last_alter_id": 50,
        "stats": {"ledgers": 12, "vouchers": 34, "items": 8},
    }

    monkeypatch.setattr(cloud_helpers, "get_local_checkpoint", lambda _k: dict(fake_cp))
    monkeypatch.setattr(cloud_helpers, "get_company_sync_dates", lambda _k: (None, None, False))
    monkeypatch.setattr(cloud_helpers, "format_tally_date", lambda d: d)
    if hasattr(cloud_helpers, "save_local_checkpoint"):
        monkeypatch.setattr(
            cloud_helpers,
            "save_local_checkpoint",
            lambda *a, **k: checkpoint_writes.append((a, k)),
        )
    if hasattr(cloud_helpers, "update_local_checkpoint"):
        monkeypatch.setattr(
            cloud_helpers,
            "update_local_checkpoint",
            lambda *a, **k: checkpoint_writes.append((a, k)),
        )

    worker = sw_mod.BackgroundSyncWorker(
        target_company="Demo Co",
        source="TALLY",
        is_full_sync=False,
        is_periodic=True,
    )

    counts = {"vouchers": 0, "ledgers": 0, "stock": 0, "pl": 0, "push": 0}
    voucher_payload = []

    def _fake_vouchers(*args, **kwargs):
        counts["vouchers"] += 1
        return list(voucher_payload), 50 + len(voucher_payload)

    def _fake_ledgers(*args, **kwargs):
        counts["ledgers"] += 1
        return [{"name": "Cash"}], 10

    def _fake_stock(*args, **kwargs):
        counts["stock"] += 1
        return [{"name": "Item A"}], 20

    def _fake_pl(*args, **kwargs):
        counts["pl"] += 1
        return []

    def _fake_push(*args, **kwargs):
        counts["push"] += 1
        return True, "ok"

    monkeypatch.setattr(worker, "_sync_vouchers", _fake_vouchers)
    monkeypatch.setattr(worker, "_sync_ledgers", _fake_ledgers)
    monkeypatch.setattr(worker, "_sync_stock_items", _fake_stock)
    monkeypatch.setattr(worker, "_sync_pl_accounts", _fake_pl)
    monkeypatch.setattr(worker, "_sync_groups", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_sync_godowns", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_sync_units", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_sync_stock_groups", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_sync_voucher_types", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_push_cloud_sync", _fake_push)

    comp = {
        "company_name": "Demo Co",
        "company_guid": "guid-1",
        "cloud_company_id": "507f1f77bcf86cd799439011",
    }
    open_companies = [{"name": "Demo Co", "guid": "guid-1"}]

    # Tick 1: cache is cold -> full masters run
    ok1, _ = worker._sync_single_company(comp, 1, 1, 9000, open_companies)
    assert ok1 is True
    assert counts == {"vouchers": 1, "ledgers": 1, "stock": 1, "pl": 1, "push": 1}

    # Tick 2: within 300s cooldown and 0 new vouchers -> skips heavy masters & preserves checkpoint stats
    writes_before_idle = len(checkpoint_writes)
    ok2, _ = worker._sync_single_company(comp, 1, 1, 9000, open_companies)
    assert ok2 is True
    assert counts == {"vouchers": 2, "ledgers": 1, "stock": 1, "pl": 1, "push": 2}
    assert len(checkpoint_writes) == writes_before_idle

    # Tick 3: new voucher arrives -> heavy masters refresh immediately even within cooldown
    voucher_payload.append({"alterId": 51, "voucherNumber": "1"})
    ok3, _ = worker._sync_single_company(comp, 1, 1, 9000, open_companies)
    assert ok3 is True
    assert counts == {"vouchers": 3, "ledgers": 2, "stock": 2, "pl": 2, "push": 3}

    # Tick 4: manual sync (is_periodic=False) with 0 vouchers -> heavy masters run immediately
    voucher_payload.clear()
    worker.is_periodic = False
    ok4, _ = worker._sync_single_company(comp, 1, 1, 9000, open_companies)
    assert ok4 is True
    assert counts == {"vouchers": 4, "ledgers": 3, "stock": 3, "pl": 3, "push": 4}


def test_fetch_all_companies_skips_statistics_for_closed_registered_companies(monkeypatch):
    from apps.desktop_app.ui.threads import company_fetch_worker as cfw
    from shared.auth.cloud_auth_service import cloud_auth_service
    from shared import connection_config

    cfw.clear_fetched_companies_cache()

    monkeypatch.setattr(connection_config, "load_connection_config", lambda: {"tally_host": "127.0.0.1", "tally_port": 9000})
    monkeypatch.setattr(cloud_auth_service, "access_token", "tok-123")
    monkeypatch.setattr(cloud_auth_service, "get_organization_id", lambda: "org-1")
    monkeypatch.setattr(
        cloud_auth_service,
        "get_cloud_companies",
        lambda: (
            True,
            [
                {"name": "Open Co", "id": "c1"},
                {"name": "Closed Co", "id": "c2"},
            ],
        ),
    )

    monkeypatch.setattr(
        cfw,
        "fetch_real_tally_companies",
        lambda settings, return_port=True: ([{"name": "Open Co", "guid": "g1"}], True, 9000),
    )

    import threading
    test_tid = threading.get_ident()
    tally_stats_queried = []
    db_stats_queried = []

    def _fake_tally_stats(company_name, host="127.0.0.1", port=9000, timeout=5.0):
        if threading.get_ident() == test_tid:
            tally_stats_queried.append(company_name)
        return {"ledgers": 10, "vouchers": 20, "items": 5}

    def _fake_db_stats(company_name):
        if threading.get_ident() == test_tid:
            db_stats_queried.append(company_name)
        return {"ledgers": 3, "vouchers": 7, "items": 2}

    monkeypatch.setattr(cfw, "fetch_tally_company_statistics", _fake_tally_stats)
    monkeypatch.setattr(cfw, "fetch_db_company_statistics", _fake_db_stats)

    reg_comps, tally_comps, tally_ok, port = cfw.fetch_all_companies()

    assert tally_ok is True
    assert port == 9000
    assert tally_stats_queried == ["Open Co"]
    assert db_stats_queried == ["Closed Co"]
    assert reg_comps[0]["stats"] == {"ledgers": 10, "vouchers": 20, "items": 5}
    assert reg_comps[1]["stats"] == {"ledgers": 3, "vouchers": 7, "items": 2}
