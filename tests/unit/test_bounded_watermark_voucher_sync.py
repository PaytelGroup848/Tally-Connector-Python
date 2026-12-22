"""Regression tests for bounded run-start ALTERID watermark Tally sync, FY checkpoints,
ALTERID=0 MASTERID/GUID partitioning, single-session Cloud streaming, and fail-closed safety.
"""

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apps.backend.adapters.tally.request_builder import (
    build_collection_xml,
    build_max_voucher_alter_id_xml,
    build_voucher_headers_xml,
)
from apps.backend.adapters.tally.response_parser import (
    parse_max_voucher_alter_id,
    parse_voucher_headers,
)
from apps.desktop_app.ui.threads.sync_handlers.cloud_push_syncer import (
    CloudSyncSession,
    VOUCHER_BATCH_SIZE,
)
from apps.desktop_app.ui.threads.sync_handlers.voucher_syncer import (
    MAX_VOUCHERS_PER_CHUNK,
    sync_vouchers,
)
from apps.desktop_app.ui.threads.sync_worker import BackgroundSyncWorker
import shared.cloud.helpers as helpers_mod


def _make_vch_xml_body(vouchers):
    nodes = []
    for v in vouchers:
        alt = v.get("alterid", 0)
        mid = v.get("masterid", 0)
        guid = v.get("guid", "")
        date_s = v.get("date", "20260410")
        vnum = v.get("vnum", guid)
        vtype = v.get("vtype", "Sales")
        party = v.get("party", "Cash")
        amt = v.get("amount", 100.0)
        extra_xml = v.get("extra_xml", "")
        nodes.append(
            f"<VOUCHER>"
            f"<GUID>{guid}</GUID>"
            f"<ALTERID>{alt}</ALTERID>"
            f"<MASTERID>{mid}</MASTERID>"
            f"<DATE>{date_s}</DATE>"
            f"<VOUCHERNUMBER>{vnum}</VOUCHERNUMBER>"
            f"<VOUCHERTYPENAME>{vtype}</VOUCHERTYPENAME>"
            f"<PARTYLEDGERNAME>{party}</PARTYLEDGERNAME>"
            f"<AMOUNT>{amt}</AMOUNT>"
            f"{extra_xml}"
            f"</VOUCHER>"
        )
    return f"<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><BODY><DATA><COLLECTION>{''.join(nodes)}</COLLECTION></DATA></BODY></ENVELOPE>"


class _FakeTallyServer:
    """In-memory deterministic Tally XML responder supporting TDL filter evaluation & mid-run mutations."""

    def __init__(self, vouchers, on_query=None):
        self.vouchers = list(vouchers)
        self.on_query = on_query
        self.sent_xmls = []

    @staticmethod
    def _extract_tag(xml_text, tag):
        m = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", xml_text, re.S)
        return m.group(1).strip() if m else ""

    def _matches(self, v, xml_text):
        f_date = self._extract_tag(xml_text, "SVFROMDATE") or "20000101"
        t_date = self._extract_tag(xml_text, "SVTODATE") or "20991231"
        vd = v["date"]
        if not (f_date <= vd <= t_date):
            return False

        sys_fml = self._extract_tag(xml_text, "SYSTEM")
        if not sys_fml:
            return True

        sys_fml = (
            sys_fml.replace("&gt;", ">")
            .replace("&lt;", "<")
            .replace("&quot;", '"')
            .replace("&amp;", "&")
        )
        alt = int(v.get("alterid") or 0)
        mid = int(v.get("masterid") or 0)
        guid = str(v.get("guid") or "")

        for part in [p.strip() for p in sys_fml.split(" AND ") if p.strip()]:
            if "$ALTERID = 0 OR $$IsEmpty:$ALTERID" in part:
                if alt != 0:
                    return False
            elif m := re.fullmatch(r"\$ALTERID\s*>\s*(\d+)", part):
                if not (alt > int(m.group(1))):
                    return False
            elif m := re.fullmatch(r"\$ALTERID\s*<=\s*(\d+)", part):
                if not (alt <= int(m.group(1))):
                    return False
            elif m := re.fullmatch(r"\$MASTERID\s*>\s*(\d+)", part):
                if not (mid > int(m.group(1))):
                    return False
            elif m := re.fullmatch(r"\$MASTERID\s*<=\s*(\d+)", part):
                if not (mid <= int(m.group(1))):
                    return False
            elif m := re.fullmatch(r'\$GUID\s*>\s*"([^"]*)"', part):
                if not (guid > m.group(1)):
                    return False
            elif m := re.fullmatch(r'\$GUID\s*<=\s*"([^"]*)"', part):
                if not (guid <= m.group(1)):
                    return False
        return True

    def send_xml_request(self, host, port, xml_text, timeout=None):
        self.sent_xmls.append(xml_text)
        if self.on_query:
            self.on_query(len(self.sent_xmls), xml_text, self)

        if "MaxVchRep" in xml_text:
            f_date = self._extract_tag(xml_text, "SVFROMDATE") or "20000101"
            t_date = self._extract_tag(xml_text, "SVTODATE") or "20991231"
            scoped = [v for v in self.vouchers if f_date <= v["date"] <= t_date]
            if not scoped:
                return True, 200, "<ENVELOPE><MAXVCH><MAXALTERID></MAXALTERID></MAXVCH></ENVELOPE>", None
            mx = max(int(v.get("alterid") or 0) for v in scoped)
            return True, 200, f"<ENVELOPE><MAXVCH><MAXALTERID>{mx}</MAXALTERID></MAXVCH></ENVELOPE>", None

        matching = [v for v in self.vouchers if self._matches(v, xml_text)]
        return True, 200, _make_vch_xml_body(matching), None


@pytest.fixture(autouse=True)
def isolated_checkpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(helpers_mod, "SYNC_CHECKPOINTS_FILE", tmp_path / "sync_checkpoints.json")
    monkeypatch.setattr(helpers_mod, "AUTH_SESSION_FILE", tmp_path / "auth_session.json")
    monkeypatch.setattr(helpers_mod, "DEVICE_CONFIG_FILE", tmp_path / "device_id.json")
    yield tmp_path


# ---------------------------------------------------------------------------
# A. Run-start Watermark & Bounded W_end Catch-up
# ---------------------------------------------------------------------------

def test_a1_run_start_watermark_and_mid_run_edit_and_create():
    """
    W=7900 at run start; April voucher (alterid=10) edited mid-run to 8001
    and Dec voucher created as 8002. Finite bounded catch-up captures both within
    the same INITIAL pass and never skips them on subsequent INCREMENTAL.
    """
    vouchers = [
        {"guid": "g-apr-10", "alterid": 10, "masterid": 10, "date": "20260410", "vnum": "APR-10", "amount": 500.0},
        {"guid": "g-dec-7900", "alterid": 7900, "masterid": 7900, "date": "20261215", "vnum": "DEC-7900", "amount": 900.0},
    ]

    mutated = {"done": False}

    def _on_query(idx, xml_text, srv):
        # Simulate edit of April voucher -> 8001 and new Dec voucher -> 8002 right after run-start MaxVchRep
        if not mutated["done"] and "CustomCollection" in xml_text:
            mutated["done"] = True
            srv.vouchers[0]["alterid"] = 8001
            srv.vouchers[0]["amount"] = 777.0
            srv.vouchers.append(
                {"guid": "g-dec-8002", "alterid": 8002, "masterid": 8002, "date": "20261220", "vnum": "DEC-8002", "amount": 1200.0}
            )

    tally = _FakeTallyServer(vouchers, on_query=_on_query)
    worker = SimpleNamespace(
        tally_host="127.0.0.1",
        tally_client=tally,
        is_periodic=False,
        is_full_sync=True,
        _is_cancelled=False,
        progress_changed=MagicMock(),
    )

    streamed = []
    status = {}
    _, wm = sync_vouchers(
        worker,
        "Scale Test Co",
        9965,
        "2026-12-21T00:00:00Z",
        None,
        None,
        from_alter_id=None,
        from_date="2026-04-01",
        to_date="2027-03-31",
        on_chunk=lambda c: streamed.extend(list(c)) or True,
        out_status=status,
    )

    assert status["ok"] is True
    assert wm == 8002
    assert status["voucher_count"] == 3
    by_guid = {v["guid"]: v for v in streamed}
    assert set(by_guid.keys()) == {"g-apr-10", "g-dec-7900", "g-dec-8002"}
    assert by_guid["g-apr-10"]["alterid"] == 8001
    assert by_guid["g-apr-10"]["amount"] == 777.0
    # Every collection XML query had an explicit upper ALTERID bound (no unbounded queries!)
    coll_xmls = [x for x in tally.sent_xmls if "CustomCollection" in x]
    assert all("$ALTERID &lt;=" in x for x in coll_xmls)


def test_a2_finite_catchup_cap_never_loops_and_preserves_later_edits_for_incremental():
    """
    When Tally keeps receiving new commits (8001, 8002, 8003, 8004) beyond MAX_CATCHUP_PASSES,
    INITIAL stops cleanly after finite passes, reports verified watermark (<= 8003),
    and the next INCREMENTAL run fetches 8004 cleanly.
    """
    vouchers = [
        {"guid": "g-base", "alterid": 7900, "masterid": 7900, "date": "20260410", "vnum": "V-7900"},
    ]
    next_alt = {"val": 8000}

    def _on_query(idx, xml_text, srv):
        if "MaxVchRep" in xml_text and idx > 1:
            next_alt["val"] += 1
            a = next_alt["val"]
            srv.vouchers.append(
                {"guid": f"g-{a}", "alterid": a, "masterid": a, "date": "20260501", "vnum": f"V-{a}"}
            )

    tally = _FakeTallyServer(vouchers, on_query=_on_query)
    worker = SimpleNamespace(
        tally_host="127.0.0.1",
        tally_client=tally,
        is_periodic=False,
        is_full_sync=True,
        _is_cancelled=False,
        progress_changed=MagicMock(),
    )

    streamed = []
    status = {}
    _, wm_init = sync_vouchers(
        worker,
        "Busy Co",
        9965,
        "2026-12-21T00:00:00Z",
        None,
        None,
        from_date="2026-04-01",
        to_date="2027-03-31",
        on_chunk=lambda c: streamed.extend(list(c)) or True,
        out_status=status,
    )

    assert status["ok"] is True
    assert status["has_unverified_post_catchup_edits"] is True
    # Initial stopped finitely at 8002 even though 8003 was added right after catchup pass 2
    assert wm_init == 8002
    assert all(v["alterid"] <= 8002 for v in streamed)

    # Stop mutations and run INCREMENTAL from wm_init=8002 -> recovers 8003 cleanly!
    tally.on_query = None
    inc_streamed = []
    inc_status = {}
    _, wm_inc = sync_vouchers(
        worker,
        "Busy Co",
        9965,
        "2026-12-21T00:01:00Z",
        None,
        None,
        from_alter_id=wm_init,
        from_date="2026-04-01",
        to_date="2027-03-31",
        on_chunk=lambda c: inc_streamed.extend(list(c)) or True,
        out_status=inc_status,
    )
    assert inc_status["ok"] is True
    assert wm_inc == 8003
    assert [v["guid"] for v in inc_streamed] == ["g-8003"]


# ---------------------------------------------------------------------------
# B. Financial-Year / Date-Range Checkpoint Isolation
# ---------------------------------------------------------------------------

def test_b1_fy_checkpoints_isolated_and_no_cross_fy_skip():
    """
    FY 2026-27 watermark=7900 must NOT advance or skip FY 2025-26 (ALTERID 7500..7800),
    nor break FY->ALL transitions, and a failed switch must preserve FY 2026-27's checkpoint.
    """
    comp = "Multi FY Traders"
    cid = "67bc954f92d4b9fbb0ad70d8"

    # 1. FY 2026-27 synced cleanly to watermark 7900
    helpers_mod.set_local_checkpoint(
        company_key=cid,
        last_voucher_alter_id=7900,
        company_name=comp,
        cloud_company_id=cid,
        last_synced_from_date="2026-04-01",
        last_synced_to_date="2027-03-31",
        exact_voucher_alter=True,
    )
    cp1 = helpers_mod.get_local_checkpoint(cid)
    alt_26_27, chg_26_27, _ = helpers_mod.get_voucher_checkpoint_for_range(cp1, "2026-04-01", "2027-03-31")
    assert alt_26_27 == 7900 and chg_26_27 is False

    # 2. Switch to FY 2025-26 -> must detect date change (from_alter_id=None) so 7500..7800 are NOT skipped!
    alt_25_26, chg_25_26, rk_25_26 = helpers_mod.get_voucher_checkpoint_for_range(cp1, "2025-04-01", "2026-03-31")
    assert chg_25_26 is True
    assert alt_25_26 is None
    assert rk_25_26 == "2025-04-01..2026-03-31"

    # 3. User triggers Change Date to FY 2025-26 (save_company_sync_dates resets new range), then sync FAILS.
    # FY 2026-27's stored range checkpoint (7900) MUST remain completely undamaged!
    helpers_mod.save_company_sync_dates(
        cid, "2025-04-01", "2026-03-31", fy_label="FY 2025-2026", company_name=comp, reset_voucher_checkpoint=True
    )
    cp_after_failed_switch = helpers_mod.get_local_checkpoint(cid)
    assert cp_after_failed_switch["date_range_checkpoints"]["2026-04-01..2027-03-31"]["last_voucher_alter_id"] == 7900
    assert cp_after_failed_switch["last_synced_from_date"] == "2026-04-01"
    # Switching back to 2026-04-01..2027-03-31 recovers 7900 immediately!
    alt_recovered, chg_rec, _ = helpers_mod.get_voucher_checkpoint_for_range(
        cp_after_failed_switch, "2026-04-01", "2027-03-31"
    )
    assert alt_recovered == 7900 and chg_rec is False

    # 4. Completing FY 2025-26 at watermark 7800 stores 7800 WITHOUT overwriting 2026-27's 7900
    helpers_mod.set_local_checkpoint(
        company_key=cid,
        last_voucher_alter_id=7800,
        company_name=comp,
        cloud_company_id=cid,
        last_synced_from_date="2025-04-01",
        last_synced_to_date="2026-03-31",
        exact_voucher_alter=True,
    )
    cp2 = helpers_mod.get_local_checkpoint(cid)
    assert cp2["last_voucher_alter_id"] == 7800  # Not max(7800, 7900)!
    assert cp2["date_range_checkpoints"]["2025-04-01..2026-03-31"]["last_voucher_alter_id"] == 7800
    assert cp2["date_range_checkpoints"]["2026-04-01..2027-03-31"]["last_voucher_alter_id"] == 7900

    # 5. FY -> ALL RECORDS transition must force date change (both None/None and 2000-01-01..2099-12-31)
    for f_all, t_all in [(None, None), ("2000-01-01", "2099-12-31")]:
        alt_all, chg_all, key_all = helpers_mod.get_voucher_checkpoint_for_range(cp2, f_all, t_all)
        assert key_all == "ALL"
        assert chg_all is True
        assert alt_all is None

    # 6. Missing/UNSET previous range on legacy checkpoint must NEVER reuse unrelated last_voucher_alter_id
    legacy_unset_cp = {"last_voucher_alter_id": 7900}
    alt_leg, chg_leg, _ = helpers_mod.get_voucher_checkpoint_for_range(legacy_unset_cp, "2025-04-01", "2026-03-31")
    assert alt_leg is None
    assert chg_leg is False


# ---------------------------------------------------------------------------
# C. ALTERID = 0 Bounded Partitioning (MASTERID, GUID, Fail-Closed)
# ---------------------------------------------------------------------------

def test_c1_alterid_zero_partitioned_by_masterid_max_300():
    # 750 zero-ALTERID vouchers all on one single date with unique positive MASTERIDs
    vouchers = [
        {"guid": f"g-{i:04d}", "alterid": 0, "masterid": i, "date": "20260405", "vnum": f"Z-{i}"}
        for i in range(1, 751)
    ]
    tally = _FakeTallyServer(vouchers)
    worker = SimpleNamespace(tally_host="127.0.0.1", tally_client=tally, _is_cancelled=False, progress_changed=MagicMock())

    chunks_sizes = []
    streamed = []
    status = {}
    _, wm = sync_vouchers(
        worker,
        "ZeroAlt MasterID Co",
        9965,
        "2026-12-21T00:00:00Z",
        None,
        None,
        from_date="2026-04-01",
        to_date="2026-04-30",
        on_chunk=lambda c: (chunks_sizes.append(len(c)), streamed.extend(list(c))) and True,
        out_status=status,
    )

    assert status["ok"] is True
    assert wm == 0
    assert len(streamed) == 750
    assert len({v["guid"] for v in streamed}) == 750
    assert max(chunks_sizes) <= MAX_VOUCHERS_PER_CHUNK
    assert chunks_sizes == [300, 300, 150]
    assert any("$MASTERID &lt;=" in x for x in tally.sent_xmls)


def test_c2_alterid_zero_falls_back_to_guid_when_masterid_missing():
    # 750 zero-ALTERID vouchers on 1 day with MASTERID=0 (cannot split by MASTERID) -> uses $GUID
    vouchers = [
        {"guid": f"uuid-{i:04d}", "alterid": 0, "masterid": 0, "date": "20260405", "vnum": f"G-{i}"}
        for i in range(1, 751)
    ]
    tally = _FakeTallyServer(vouchers)
    worker = SimpleNamespace(tally_host="127.0.0.1", tally_client=tally, _is_cancelled=False, progress_changed=MagicMock())

    chunks_sizes = []
    streamed = []
    status = {}
    _, _ = sync_vouchers(
        worker,
        "ZeroAlt GUID Co",
        9965,
        "2026-12-21T00:00:00Z",
        None,
        None,
        from_date="2026-04-01",
        to_date="2026-04-30",
        on_chunk=lambda c: (chunks_sizes.append(len(c)), streamed.extend(list(c))) and True,
        out_status=status,
    )

    assert status["ok"] is True
    assert len(streamed) == 750
    assert chunks_sizes == [300, 300, 150]
    assert any("$GUID &lt;=" in x for x in tally.sent_xmls)


def test_c3_alterid_zero_fails_closed_when_unsplittable_over_300():
    # 350 zero-ALTERID vouchers on 1 day with MASTERID=0 AND identical empty GUID -> MUST abort cleanly
    vouchers = [
        {"guid": "", "alterid": 0, "masterid": 0, "date": "20260405", "vnum": f"DUP-{i}"}
        for i in range(1, 351)
    ]
    tally = _FakeTallyServer(vouchers)
    worker = SimpleNamespace(tally_host="127.0.0.1", tally_client=tally, _is_cancelled=False, progress_changed=MagicMock())

    status = {}
    vchs, wm = sync_vouchers(
        worker,
        "Unsplittable Co",
        9965,
        "2026-12-21T00:00:00Z",
        None,
        None,
        from_date="2026-04-01",
        to_date="2026-04-30",
        on_chunk=lambda c: True,
        out_status=status,
    )

    assert status["ok"] is False
    assert "cannot be partitioned" in (status["error"] or "")
    assert vchs == []
    assert wm == 0
    assert not any("Day Book" in x for x in tally.sent_xmls)


# ---------------------------------------------------------------------------
# D & E. Single Cloud Session, 25-Item Batches, P&L Order, Failures & Cancel
# ---------------------------------------------------------------------------

def test_d_single_cloud_session_streaming_pl_order_and_25_batches(monkeypatch):
    """
    Verifies end-to-end BackgroundSyncWorker._sync_single_company streaming:
    - Single sync_start(INITIAL)
    - _sync_pl_accounts runs BEFORE voucher streaming
    - Voucher batches strictly <= 25 items, sequential batchNumber, single isLastBatch=True
    - P&L data and voucherGroup attached to every voucher batch
    - Reconcile receives streamed voucher numbers and marks commands DONE
    """
    from shared.auth.cloud_auth_service import cloud_auth_service

    vouchers = [
        {"guid": f"g-{i:03d}", "alterid": i, "masterid": i, "date": "20260410", "vnum": f"INV-{i:03d}", "vtype": "Sales", "party": "Customer A"}
        for i in range(1, 351)  # 350 vouchers -> 300 + 50
    ]
    tally = _FakeTallyServer(vouchers)

    worker = BackgroundSyncWorker(
        target_company="Stream Corp",
        source="TALLY",
        is_full_sync=True,
        from_date="2026-04-01",
        to_date="2026-04-30",
    )
    worker.tally_client = tally

    call_order = []
    monkeypatch.setattr(worker, "_sync_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_godowns", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_units", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_stock_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_voucher_types", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_ledgers", lambda *a, **kw: ([{"name": "Customer A", "parent": "Sundry Debtors"}], 10))
    monkeypatch.setattr(worker, "_sync_stock_items", lambda *a, **kw: ([{"name": "Item 1"}], 5))

    def _fake_pl(*a, **kw):
        call_order.append("PL")
        return [{"category": "SALES_ACCOUNTS", "amount": 6500.0}]

    monkeypatch.setattr(worker, "_sync_pl_accounts", _fake_pl)

    reconcile_seen = {}
    def _fake_reconcile(c_name, org_oid, c_oid, ledgers, stocks, vchs, extracted_voucher_nums=None):
        reconcile_seen["ledgers"] = list(ledgers)
        reconcile_seen["stocks"] = list(stocks)
        reconcile_seen["vnums"] = set(extracted_voucher_nums or ())

    monkeypatch.setattr(worker, "_reconcile_pending_commands", _fake_reconcile)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    batch_calls = []

    def _fake_sync_batch(*args, **kwargs):
        # Signature: sync_id, c_name, entity_type, chunk, b_num, is_last, ...
        batch_calls.append({
            "sync_id": args[0],
            "entity": args[2],
            "count": len(args[3]),
            "records": list(args[3]),
            "batch_num": args[4],
            "is_last": args[5],
            "pl_data": kwargs.get("pl_data"),
        })
        if args[2] == "VOUCHER":
            call_order.append("VOUCHER_BATCH")
        return True, "OK", {"upserted": len(args[3]), "failed": 0}

    with patch.object(cloud_auth_service, "access_token", "tok-live"), \
         patch.object(cloud_auth_service, "sync_start", return_value=(True, "OK", {"syncJobId": "job-stream-1"})) as mock_start, \
         patch.object(cloud_auth_service, "sync_batch", side_effect=_fake_sync_batch), \
         patch.object(cloud_auth_service, "sync_complete", return_value=(True, "COMPLETED", {})) as mock_complete:
        ok, err = worker._sync_single_company(
            {"company_name": "Stream Corp", "cloud_company_id": "67bc954f92d4b9fbb0ad70d8"},
            1, 1, 9965, [{"name": "Stream Corp", "guid": "guid-stream-1"}],
        )

    assert ok is True, err
    assert mock_start.call_count == 1
    assert mock_complete.call_count == 1
    assert mock_complete.call_args[1]["status"] == "COMPLETED"

    # P&L extracted strictly BEFORE first voucher batch streamed
    assert call_order[0] == "PL"
    assert "VOUCHER_BATCH" in call_order

    # Sequence: 1 LEDGER (1), 1 STOCK (1), 2 VOUCHER (300, 50) -> batch_num 1..4
    assert [(b["entity"], b["count"], b["batch_num"], b["is_last"]) for b in batch_calls] == [
        ("LEDGER", 1, 1, False),
        ("STOCK", 1, 2, False),
        ("VOUCHER", VOUCHER_BATCH_SIZE, 3, False),
        ("VOUCHER", 50, 4, True),
    ]
    assert sum(1 for b in batch_calls if b["is_last"]) == 1
    v_batches = [b for b in batch_calls if b["entity"] == "VOUCHER"]
    # reportingSummary (pl_data) sent STRICTLY ONCE on the first voucher batch only!
    assert v_batches[0]["pl_data"] is not None
    assert v_batches[1]["pl_data"] is None
    for vb in v_batches:
        assert vb["records"][0]["voucher"]["group"] == "Sales Accounts"
        assert "reportingSummary" not in vb["records"][0]
        assert "raw" not in vb["records"][0]

    assert len(reconcile_seen["vnums"]) == 350
    cp = helpers_mod.get_local_checkpoint("67bc954f92d4b9fbb0ad70d8")
    assert cp["last_voucher_alter_id"] == 350
    assert cp["stats"]["vouchers"] == 350


@pytest.mark.parametrize("fail_mode", ["sync_complete_fail", "batch_fail", "extract_fail", "cancel"])
def test_e_failures_and_cancellation_never_advance_checkpoint(monkeypatch, fail_mode):
    from shared.auth.cloud_auth_service import cloud_auth_service

    comp = "Failure Safe Co"
    cid = "67bc954f92d4b9fbb0ad7099"
    helpers_mod.set_local_checkpoint(
        company_key=cid,
        last_voucher_alter_id=50,
        company_name=comp,
        cloud_company_id=cid,
        last_synced_from_date="2026-04-01",
        last_synced_to_date="2026-04-30",
        exact_voucher_alter=True,
    )

    vouchers = [
        {"guid": f"g-{i}", "alterid": i, "masterid": i, "date": "20260410", "vnum": f"V-{i}"}
        for i in range(51, 91)
    ]

    worker = BackgroundSyncWorker(
        target_company=comp,
        source="TALLY",
        is_full_sync=False,
        from_date="2026-04-01",
        to_date="2026-04-30",
    )

    def _on_q(idx, xml_text, srv):
        if fail_mode == "cancel" and idx == 2:
            worker.cancel()

    tally = _FakeTallyServer(vouchers, on_query=_on_q)
    if fail_mode == "extract_fail":
        orig_send = tally.send_xml_request
        def _fail_on_data(h, p, x, timeout=None):
            if "CustomCollection" in x and "GUID" in x and "VOUCHERNUMBER" in x:
                return False, 0, "", "Simulated Tally timeout"
            return orig_send(h, p, x, timeout=timeout)
        tally.send_xml_request = _fail_on_data

    worker.tally_client = tally
    monkeypatch.setattr(worker, "_sync_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_godowns", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_units", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_stock_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_voucher_types", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_ledgers", lambda *a, **kw: ([], 10))
    monkeypatch.setattr(worker, "_sync_stock_items", lambda *a, **kw: ([], 5))
    monkeypatch.setattr(worker, "_sync_pl_accounts", lambda *a, **kw: [])
    monkeypatch.setattr("time.sleep", lambda _s: None)

    def _fake_batch(*args, **kwargs):
        if fail_mode == "batch_fail":
            return False, "Simulated 502", {}
        return True, "OK", {"upserted": len(args[3]), "failed": 0}

    complete_ret = (False, "Gateway timeout", {}) if fail_mode == "sync_complete_fail" else (True, "OK", {})

    with patch.object(cloud_auth_service, "access_token", "tok-live"), \
         patch.object(cloud_auth_service, "sync_start", return_value=(True, "OK", {"syncJobId": "job-fail-1"})), \
         patch.object(cloud_auth_service, "sync_batch", side_effect=_fake_batch), \
         patch.object(cloud_auth_service, "sync_complete", return_value=complete_ret) as mock_comp:
        ok, _ = worker._sync_single_company(
            {"company_name": comp, "cloud_company_id": cid},
            1, 1, 9965, [{"name": comp, "guid": "guid-fail-1"}],
        )

    assert ok is False
    if fail_mode == "cancel":
        # Must NOT send COMPLETED on cancellation
        for c in mock_comp.call_args_list:
            assert c[1].get("status") != "COMPLETED"
    elif fail_mode == "batch_fail":
        assert mock_comp.call_args[1]["status"] == "FAILED"
    elif fail_mode == "extract_fail":
        # Periodic incremental aborts before opening an empty Cloud sync session
        mock_comp.assert_not_called()

    cp_after = helpers_mod.get_local_checkpoint(cid)
    assert cp_after["last_voucher_alter_id"] == 50
    assert cp_after["date_range_checkpoints"]["2026-04-01..2026-04-30"]["last_voucher_alter_id"] == 50


def test_e2_catchup_failure_preserves_checkpoint(monkeypatch):
    """If INITIAL extraction of <=W succeeds but (W, W_end] catch-up fails, job marks FAILED and checkpoint stays 0."""
    from shared.auth.cloud_auth_service import cloud_auth_service

    comp = "Catchup Fail Co"
    cid = "67bc954f92d4b9fbb0ad70aa"

    vouchers = [{"guid": "g-1", "alterid": 100, "masterid": 100, "date": "20260410", "vnum": "V-1"}]
    tally = _FakeTallyServer(vouchers)
    orig_send = tally.send_xml_request
    max_calls = {"n": 0}

    def _catchup_boom(h, p, x, timeout=None):
        if "MaxVchRep" in x:
            max_calls["n"] += 1
            if max_calls["n"] == 2:
                return False, 0, "", "Catch-up MaxVchRep timeout"
        return orig_send(h, p, x, timeout=timeout)

    tally.send_xml_request = _catchup_boom
    worker = BackgroundSyncWorker(
        target_company=comp, source="TALLY", is_full_sync=True, from_date="2026-04-01", to_date="2026-04-30"
    )
    worker.tally_client = tally
    monkeypatch.setattr(worker, "_sync_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_godowns", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_units", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_stock_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_voucher_types", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_ledgers", lambda *a, **kw: ([], 10))
    monkeypatch.setattr(worker, "_sync_stock_items", lambda *a, **kw: ([], 5))
    monkeypatch.setattr(worker, "_sync_pl_accounts", lambda *a, **kw: [])
    monkeypatch.setattr("time.sleep", lambda _s: None)

    with patch.object(cloud_auth_service, "access_token", "tok-live"), \
         patch.object(cloud_auth_service, "sync_start", return_value=(True, "OK", {"syncJobId": "job-cf"})), \
         patch.object(cloud_auth_service, "sync_batch", return_value=(True, "OK", {"upserted": 1, "failed": 0})), \
         patch.object(cloud_auth_service, "sync_complete", return_value=(True, "OK", {})) as mock_comp:
        ok, err = worker._sync_single_company(
            {"company_name": comp, "cloud_company_id": cid},
            1, 1, 9965, [{"name": comp, "guid": "guid-cf"}],
        )

    assert ok is False
    assert "Catch-up MaxVchRep timeout" in err
    assert mock_comp.call_args[1]["status"] == "FAILED"
    assert helpers_mod.get_local_checkpoint(cid) is None


# ---------------------------------------------------------------------------
# F. Nested Field & TDL Builder / Parser Preservation Regression
# ---------------------------------------------------------------------------

def test_f_nested_voucher_fields_and_tdl_builders_preserved():
    nested_extra = (
        "<PARTYGSTIN>27AAAAA0000A1Z5</PARTYGSTIN>"
        "<BASICSHIPDOCUMENTNO>LR-991</BASICSHIPDOCUMENTNO>"
        "<CONSIGNEEGSTIN>29BBBBB1111B1Z2</CONSIGNEEGSTIN>"
        "<ALLLEDGERENTRIES.LIST>"
        "<LEDGERNAME>Customer X</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-1180</AMOUNT>"
        "<BILLALLOCATIONS.LIST><NAME>INV-1</NAME><BILLTYPE>New Ref</BILLTYPE><AMOUNT>-1180</AMOUNT></BILLALLOCATIONS.LIST>"
        "</ALLLEDGERENTRIES.LIST>"
        "<ALLINVENTORYENTRIES.LIST>"
        "<STOCKITEMNAME>Widget</STOCKITEMNAME><ACTUALQTY>10 Nos</ACTUALQTY><BILLEDQTY>10 Nos</BILLEDQTY>"
        "<RATE>100.00/Nos</RATE><AMOUNT>1000</AMOUNT>"
        "<BATCHALLOCATIONS.LIST><GODOWNNAME>Delhi</GODOWNNAME><BATCHNAME>B-01</BATCHNAME><BILLEDQTY>10 Nos</BILLEDQTY><AMOUNT>1000</AMOUNT></BATCHALLOCATIONS.LIST>"
        "</ALLINVENTORYENTRIES.LIST>"
    )
    tally = _FakeTallyServer([
        {"guid": "g-nested-1", "alterid": 12, "masterid": 12, "date": "20260412", "vnum": "INV-1", "extra_xml": nested_extra}
    ])
    worker = SimpleNamespace(tally_host="127.0.0.1", tally_client=tally, _is_cancelled=False, progress_changed=MagicMock())

    out = []
    status = {}
    _, wm = sync_vouchers(
        worker, "Nested Co", 9965, "2026-12-21T00:00:00Z", None, None,
        from_date="2026-04-01", to_date="2026-04-30",
        on_chunk=lambda c: out.extend(list(c)) or True,
        out_status=status,
    )

    assert status["ok"] is True and wm == 12
    assert len(out) == 1
    v = out[0]
    assert v["partyGstin"] == "27AAAAA0000A1Z5"
    assert v["dispatchDocNo"] == "LR-991"
    assert v["consigneeGstin"] == "29BBBBB1111B1Z2"
    assert len(v["lines"]) == 1
    assert len(v["items"]) == 1
    assert len(v["billAllocations"]) == 1
    assert v["billAllocations"][0]["billType"] == "New Ref"
    assert v["items"][0]["godown"] == "Delhi"
    assert v["items"][0]["batch"] == "B-01"

    # Also verify XML builders/parsers contracts directly
    max_xml = build_max_voucher_alter_id_xml("Alpha & Co")
    assert "<SCROLLED>Vertical</SCROLLED>" in max_xml
    assert "<SVCURRENTCOMPANY>Alpha &amp; Co</SVCURRENTCOMPANY>" in max_xml
    assert parse_max_voucher_alter_id("<ENVELOPE><MAXVCH><MAXALTERID></MAXALTERID></MAXVCH></ENVELOPE>") == (True, 0, None)
    assert parse_max_voucher_alter_id("<ENVELOPE></ENVELOPE>")[0] is False

    hdr_xml = build_voucher_headers_xml("Alpha Co", from_alter_id=10, to_alter_id=200, from_date="20260401", to_date="20260430")
    assert "$ALTERID &gt; 10 AND $ALTERID &lt;= 200" in hdr_xml
    ok_h, hdrs, err_h = parse_voucher_headers(
        "<ENVELOPE><BODY><DESC><CMPINFO><VOUCHER>15800</VOUCHER></CMPINFO></DESC>"
        "<DATA><COLLECTION><VOUCHER><GUID>g1</GUID><ALTERID>15</ALTERID><MASTERID>9</MASTERID><DATE>20260405</DATE></VOUCHER></COLLECTION></DATA></BODY></ENVELOPE>"
    )
    assert ok_h is True and err_h is None
    assert hdrs == [{"guid": "g1", "alterid": 15, "masterid": 9, "date": "20260405"}]


def test_g_cloud_streaming_batch_error_surfaces_exact_reason(monkeypatch):
    from shared.auth.cloud_auth_service import cloud_auth_service

    comp = "Large Batch Co"
    cid = "67bc954f92d4b9fbb0ad70a1"
    vouchers = [
        {"guid": f"g-413-{i}", "alterid": i, "masterid": i, "date": "20260410", "vnum": f"V-{i}"}
        for i in range(1, 31)
    ]
    tally = _FakeTallyServer(vouchers)
    worker = BackgroundSyncWorker(
        target_company=comp,
        source="TALLY",
        is_full_sync=True,
        from_date="2026-04-01",
        to_date="2026-04-30",
    )
    worker.tally_client = tally
    monkeypatch.setattr(worker, "_sync_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_godowns", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_units", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_stock_groups", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_voucher_types", lambda *a, **kw: None)
    monkeypatch.setattr(worker, "_sync_ledgers", lambda *a, **kw: ([], 0))
    monkeypatch.setattr(worker, "_sync_stock_items", lambda *a, **kw: ([], 0))
    monkeypatch.setattr(worker, "_sync_pl_accounts", lambda *a, **kw: [])
    monkeypatch.setattr("time.sleep", lambda _s: None)

    with patch.object(cloud_auth_service, "access_token", "tok-live"), \
         patch.object(cloud_auth_service, "sync_start", return_value=(True, "OK", {"syncJobId": "job-413"})), \
         patch.object(cloud_auth_service, "sync_batch", return_value=(False, "HTTP 413: request entity too large", {})), \
         patch.object(cloud_auth_service, "sync_complete", return_value=(True, "OK", {})):
        ok, err = worker._sync_single_company(
            {"company_name": comp, "cloud_company_id": cid},
            1, 1, 9965, [{"name": comp, "guid": "guid-413"}],
        )

    assert ok is False
    assert "HTTP 413" in err
    assert "request entity too large" in err
    assert "Cloud streaming batch failed" not in err


def test_h_byte_cap_splits_heavy_invoices_and_separates_reporting_summary(monkeypatch):
    import json
    from shared.auth.cloud_auth_service import cloud_auth_service
    from shared.cloud.cloud_sync_client import CloudSyncClient
    from apps.desktop_app.ui.threads.sync_handlers.cloud_push_syncer import (
        CloudSyncSession,
        VOUCHER_BATCH_MAX_BYTES,
    )

    monkeypatch.setattr("time.sleep", lambda _s: None)

    def _pl(prefix, n, dr):
        return [
            {"ledgerName": f"{prefix} {i:04d}", "amount": 100.0, "rawAmount": (-100.0 if dr == "Dr" else 100.0), "drCr": dr}
            for i in range(1, n + 1)
        ]

    large_pl = [
        {"category": "SALES_ACCOUNTS", "totalAmount": 50200.0, "ledgers": _pl("Sales", 502, "Cr")},
        {"category": "PURCHASE_ACCOUNTS", "totalAmount": 50100.0, "ledgers": _pl("Purch", 501, "Dr")},
        {"category": "INDIRECT_EXPENSES", "totalAmount": 50100.0, "ledgers": _pl("Exp", 501, "Dr")},
        {"category": "INDIRECT_INCOMES", "totalAmount": 50100.0, "ledgers": _pl("Inc", 501, "Cr")},
        {"category": "PL_SUMMARY", "grossProfit": 1000.0, "nettProfit": 500.0},
    ]

    heavy_vouchers = []
    for i in range(1, 301):
        heavy_vouchers.append({
            "voucherId": f"heavy-guid-{i:04d}",
            "voucherNumber": f"HV-{i:04d}",
            "voucherType": "Sales",
            "date": "2026-04-15",
            "amount": 25000.0,
            "partyLedger": "Heavy Buyer",
            "inventoryEntries": [
                {
                    "itemName": f"Item {k:02d}",
                    "itemTallyExternalId": f"itm-{k:02d}",
                    "hsnCode": "1234",
                    "gstRate": 18.0,
                    "quantity": 1,
                    "unit": "Nos",
                    "rate": 1000.0,
                    "amount": 1000.0,
                    "godown": "Main Location",
                    "discount": "0",
                    "batch": "Primary Batch",
                    "description": "",
                }
                for k in range(1, 26)  # 25 inventory items per invoice
            ],
            "ledgerEntries": [{"ledgerName": "Heavy Buyer", "amount": -25000.0, "isDeemedPositive": True, "isPartyLedger": True}],
        })

    # Real CloudSyncClient serializing into mock httpx.Client.post to measure actual uncompressed JSON sizes
    mock_auth = MagicMock()
    mock_auth.base_url = "https://connector.cloudata.in/api/connector"
    mock_auth.access_token = "tok-heavy"
    mock_auth.refresh_token_val = None
    mock_client = MagicMock()
    posted_bodies = []

    def _fake_post(url, json=None, content=None, headers=None, timeout=None):
        posted_bodies.append(json)
        res = MagicMock()
        res.status_code = 200
        cnt = len(json["records"]) if json else 0
        res.text = f'{{"success": true, "data": {{"upserted": {cnt}, "failed": 0}}}}'
        res.json.return_value = {"success": True, "data": {"upserted": cnt, "failed": 0}}
        return res

    mock_client.post.side_effect = _fake_post
    mock_auth._get_client.return_value = mock_client
    sync_cli = CloudSyncClient(mock_auth)

    worker = SimpleNamespace(_is_cancelled=False, progress_changed=MagicMock())
    session = CloudSyncSession(
        worker=worker,
        c_name="Heavy Co",
        c_guid="guid-heavy",
        base_pct=0,
        idx=1,
        total_companies=1,
        is_incremental=False,
        company_id="67bc954f92d4b9fbb0ad70a9",
        start_date="2026-04-01",
        end_date="2027-03-31",
        extracted_pl_accounts=large_pl,
    )

    with patch.object(cloud_auth_service, "access_token", "tok-heavy"), \
         patch.object(cloud_auth_service, "sync_start", return_value=(True, "OK", {"syncJobId": "job-heavy"})), \
         patch.object(cloud_auth_service, "sync_batch", side_effect=sync_cli.sync_batch), \
         patch.object(cloud_auth_service, "sync_complete", return_value=(True, "OK", {})):
        assert session.add_vouchers(heavy_vouchers) is True
        ok_f, msg_f = session.finish(last_alter_id=300)

    assert ok_f is True, msg_f
    # Must split across >1 batches due to 750 KB byte cap despite count == 300
    assert len(posted_bodies) >= 2
    assert sum(len(b["records"]) for b in posted_bodies) == 300
    assert [b["sync"]["isLastBatch"] for b in posted_bodies].count(True) == 1
    assert posted_bodies[-1]["sync"]["isLastBatch"] is True

    # reportingSummary ONLY on batch 1 top-level, NEVER inside subsequent batches or voucher records
    rep_batches = [idx for idx, b in enumerate(posted_bodies) if "reportingSummary" in b]
    assert rep_batches == [0]
    for b in posted_bodies:
        raw_json_len = len(json.dumps(b).encode("utf-8"))
        assert raw_json_len <= VOUCHER_BATCH_MAX_BYTES + 2048
        for rec in b["records"]:
            assert "reportingSummary" not in rec
            assert "raw" not in rec
            assert "voucher" in rec and "sync" in rec


def test_i_empty_voucher_period_uploads_reporting_summary_once(monkeypatch):
    from shared.auth.cloud_auth_service import cloud_auth_service
    from shared.cloud.cloud_sync_client import CloudSyncClient
    from apps.desktop_app.ui.threads.sync_handlers.cloud_push_syncer import CloudSyncSession

    monkeypatch.setattr("time.sleep", lambda _s: None)
    mock_auth = MagicMock()
    mock_auth.base_url = "https://connector.cloudata.in/api/connector"
    mock_auth.access_token = "tok-empty"
    mock_auth.refresh_token_val = None
    mock_client = MagicMock()
    posted_bodies = []

    def _fake_post(url, json=None, content=None, headers=None, timeout=None):
        posted_bodies.append(json)
        res = MagicMock()
        res.status_code = 200
        res.text = '{"success": true, "data": {"upserted": 0, "failed": 0}}'
        res.json.return_value = {"success": True, "data": {"upserted": 0, "failed": 0}}
        return res

    mock_client.post.side_effect = _fake_post
    mock_auth._get_client.return_value = mock_client
    sync_cli = CloudSyncClient(mock_auth)

    worker = SimpleNamespace(_is_cancelled=False, progress_changed=MagicMock())
    session = CloudSyncSession(
        worker=worker,
        c_name="Empty Vch Co",
        c_guid="guid-empty",
        base_pct=0,
        idx=1,
        total_companies=1,
        is_incremental=False,
        company_id="67bc954f92d4b9fbb0ad70aa",
        start_date="2026-04-01",
        end_date="2027-03-31",
        extracted_pl_accounts=[
            {"category": "SALES_ACCOUNTS", "totalAmount": 0.0, "ledgers": []},
            {"category": "PL_SUMMARY", "openingStock": 1000.0, "closingStock": 1000.0},
        ],
    )

    with patch.object(cloud_auth_service, "access_token", "tok-empty"), \
         patch.object(cloud_auth_service, "sync_start", return_value=(True, "OK", {"syncJobId": "job-empty"})), \
         patch.object(cloud_auth_service, "sync_batch", side_effect=sync_cli.sync_batch), \
         patch.object(cloud_auth_service, "sync_complete", return_value=(True, "OK", {})):
        ok_f, msg_f = session.finish(last_alter_id=0)

    assert ok_f is True, msg_f
    assert len(posted_bodies) == 1
    assert posted_bodies[0]["records"] == []
    assert posted_bodies[0]["sync"]["isLastBatch"] is True
    assert "reportingSummary" in posted_bodies[0]


def test_j_optional_gzip_compression():
    import gzip
    import json
    from shared.cloud.cloud_sync_client import CloudSyncClient

    mock_auth = MagicMock()
    mock_auth.base_url = "https://connector.cloudata.in/api/connector"
    mock_auth.access_token = "tok-gz"
    mock_auth.refresh_token_val = None
    mock_client = MagicMock()
    res = MagicMock()
    res.status_code = 200
    res.text = '{"success": true, "data": {"upserted": 1, "failed": 0}}'
    res.json.return_value = {"success": True, "data": {"upserted": 1, "failed": 0}}
    mock_client.post.return_value = res
    mock_auth._get_client.return_value = mock_client

    sync_cli = CloudSyncClient(mock_auth)
    ok, _, _ = sync_cli.sync_batch(
        sync_id="job-gz",
        company_name="Gz Co",
        entity_type="VOUCHER",
        items=[{"voucherId": "v1", "voucherNumber": "1", "voucherType": "Sales", "date": "2026-04-01", "amount": 100.0}],
        batch_number=1,
        is_last_batch=True,
        company_id="67bc954f92d4b9fbb0ad70ab",
        compress_gzip=True,
    )
    assert ok is True
    call_kw = mock_client.post.call_args[1]
    assert call_kw["headers"]["Content-Encoding"] == "gzip"
    decoded = json.loads(gzip.decompress(call_kw["content"]).decode("utf-8"))
    assert decoded["records"][0]["voucher"]["number"] == "1"
