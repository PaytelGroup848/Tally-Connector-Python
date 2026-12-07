"""Tests verifying low-memory lazy-loading and safe working-set trimming."""

import subprocess
import sys


def test_desktop_startup_skips_heavy_backend_packages():
    code = """
import sys
import PySide6.QtWidgets
app = PySide6.QtWidgets.QApplication([])
from shared.auth.cloud_auth_service import cloud_auth_service
cloud_auth_service.load_session = lambda *a, **k: None
cloud_auth_service.access_token = None
from apps.desktop_app.ui.main_window import ConnectorMainWindow
w = ConnectorMainWindow()
assert w._sc_profile is None
assert w._sc_settings is None
assert w._sc_system is None
assert w._sc_activity is None
from apps.desktop_app.ui.threads.sync_worker import BackgroundSyncWorker
forbidden = [
    m for m in (
        "sqlalchemy",
        "pymongo",
        "bson",
        "fastapi",
        "starlette",
        "pydantic",
        "cryptography",
        "bcrypt",
        "requests",
        "uvicorn",
    )
    if m in sys.modules
]
assert not forbidden, f"Heavy modules unexpectedly loaded: {forbidden}"
# Verify lazy screens instantiate cleanly when accessed
assert w.sc_profile is not None
assert w.sc_settings is not None
assert w.sc_activity is not None
import os
os._exit(0)
"""
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"Subprocess failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


def test_shared_repositories_lazy_exports_still_work():
    import shared.repositories as repos

    assert hasattr(repos, "ActivityHistoryRepository")
    assert hasattr(repos, "VoucherQueueRepository")


def test_trim_process_memory_runs_safely():
    from shared.memory_trim import trim_process_memory

    trim_process_memory(empty_working_set=True)
    trim_process_memory(empty_working_set=False)


def test_streaming_xml_parser_handles_large_chunked_payloads_and_quirks():
    from apps.backend.adapters.tally.response_parser import parse_metadata_response

    voucher_block = (
        '<VOUCHER VCHTYPE="Sales" ACTION="Create">'
        '<GUID>guid-v-{idx}</GUID>'
        '<ALTERID>{idx}</ALTERID>'
        '<DATE>20250401</DATE>'
        '<VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>'
        '<VOUCHERNUMBER>INV-{idx}</VOUCHERNUMBER>'
        '<PARTYLEDGERNAME>Customer {idx}</PARTYLEDGERNAME>'
        '<NARRATION>Note&#4; with\x0b control</NARRATION>'
        '<UDF:USERDESCRIPTION>Desc {idx}</UDF:USERDESCRIPTION>'
        '<ALLLEDGERENTRIES.LIST>'
        '<LEDGERNAME>Customer {idx}</LEDGERNAME>'
        '<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>'
        '<AMOUNT>-100.00</AMOUNT>'
        '</ALLLEDGERENTRIES.LIST>'
        '<ALLLEDGERENTRIES.LIST>'
        '<LEDGERNAME>Sales Account</LEDGERNAME>'
        '<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>'
        '<AMOUNT>100.00</AMOUNT>'
        '</ALLLEDGERENTRIES.LIST>'
        '</VOUCHER>'
    )
    # Exceed 512 KB chunk boundary to verify multi-chunk streaming + sanitization
    count = 1400
    body = "".join(voucher_block.format(idx=i) for i in range(1, count + 1))
    xml_payload = f'<?xml version="1.0" encoding="UTF-16"?><ENVELOPE><BODY><DATA>{body}</DATA></BODY></ENVELOPE>'
    assert len(xml_payload) > 524288

    vouchers = parse_metadata_response(xml_payload, tag_name="Voucher")
    assert len(vouchers) == count
    assert vouchers[0]["voucherNumber"] == "INV-1"
    assert vouchers[0]["alterid"] == 1
    assert vouchers[-1]["voucherNumber"] == f"INV-{count}"
    assert vouchers[-1]["alterid"] == count


def test_streaming_xml_parser_aborts_on_lineerror_and_malformed():
    from apps.backend.adapters.tally.response_parser import parse_metadata_response

    xml_with_error = (
        '<ENVELOPE><BODY><DATA>'
        '<LEDGER NAME="Cash"><GUID>g1</GUID><ALTERID>1</ALTERID><PARENT>Cash-in-Hand</PARENT></LEDGER>'
        '<LINEERROR>Cannot open company</LINEERROR>'
        '</DATA></BODY></ENVELOPE>'
    )
    assert parse_metadata_response(xml_with_error, tag_name="Ledger") == []
    assert parse_metadata_response('<ENVELOPE><BROKEN>', tag_name="Ledger") == []
    assert parse_metadata_response('', tag_name="Ledger") == []
