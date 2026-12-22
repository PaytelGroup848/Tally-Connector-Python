import pytest
from unittest.mock import MagicMock, patch
from shared.cloud.helpers import set_local_checkpoint, get_local_checkpoint
from apps.desktop_app.ui.threads.sync_handlers.voucher_syncer import sync_vouchers

def test_voucher_alter_id_decoupled_from_master_alter(tmp_path, monkeypatch):
    import shared.cloud.helpers as helpers
    monkeypatch.setattr(helpers, "SYNC_CHECKPOINTS_FILE", tmp_path / "sync_checkpoints.json")
    comp = "Unit Test Decouple Co"
    # Given a company checkpoint where masters (ledgers/items) alter ID is 215,
    # but vouchers have never synced (last_voucher_alter_id = 0)
    set_local_checkpoint(
        comp,
        last_alter_id=215,
        last_voucher_alter_id=0,
        company_name=comp,
        force_voucher_alter_reset=True
    )
    
    cp = get_local_checkpoint(comp)
    assert cp["last_alter_id"] == 215
    assert cp["last_voucher_alter_id"] == 0

    # In sync_worker logic, raw_alt should only read last_voucher_alter_id
    raw_alt = cp.get("last_voucher_alter_id")
    # Must NOT fall back to 215
    assert raw_alt == 0

def test_bounded_incremental_does_not_trigger_unbounded_fallback_when_checkpoint_exceeds_tally():
    """
    When Tally's company-wide MaxVchRep ALTERID (2) is below stored checkpoint (210),
    bounded sync_vouchers must NOT trigger any unbounded full-period scan or Day Book fallback
    and must preserve the checkpoint cleanly without hanging Tally.
    """
    mock_worker = MagicMock()
    mock_worker.tally_host = "127.0.0.1"
    mock_worker.tally_client = MagicMock()
    mock_worker.is_periodic = False

    max_rep_xml = "<ENVELOPE><MAXVCH><MAXALTERID>2</MAXALTERID></MAXVCH></ENVELOPE>"
    mock_worker.tally_client.send_xml_request.return_value = (True, 200, max_rep_xml, "")

    out_status = {}
    extracted, max_alter = sync_vouchers(
        mock_worker,
        "Self Healing Co",
        9000,
        "2026-10-29T00:00:00Z",
        None,
        None,
        from_alter_id=210,
        out_status=out_status,
    )

    assert out_status["ok"] is True
    assert extracted == []
    assert max_alter == 210
    assert mock_worker.tally_client.send_xml_request.call_count == 1
    sent_xml = mock_worker.tally_client.send_xml_request.call_args[0][2]
    assert "MaxVchRep" in sent_xml
    assert "Day Book" not in sent_xml

