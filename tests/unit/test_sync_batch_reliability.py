"""Unit tests verifying 90s write/read timeout and retry backoff in CloudSyncClient.sync_batch."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx

from shared.cloud.cloud_sync_client import CloudSyncClient


def _make_sync_client(mock_http_client):
    mock_auth = MagicMock()
    mock_auth.base_url = "https://connector.cloudata.in/api/connector"
    mock_auth.access_token = "tok_123"
    mock_auth.refresh_token_val = "ref_123"
    mock_auth._device_id = "dev-1"
    mock_auth._get_client.return_value = mock_http_client
    mock_auth._extract_error_message.side_effect = (
        lambda res, data, default_msg: (data or {}).get("message") or default_msg
    )
    return CloudSyncClient(mock_auth)


def test_01_sync_batch_uses_90s_write_read_timeout():
    captured_timeouts = []

    class _FakeClient:
        def post(self, url, json=None, headers=None, timeout=None):
            captured_timeouts.append(timeout)
            return SimpleNamespace(
                status_code=200,
                text='{"success": true, "data": {"upserted": 1, "failed": 0}}',
                json=lambda: {"success": True, "data": {"upserted": 1, "failed": 0}},
            )

    sc = _make_sync_client(_FakeClient())
    ok, _, _ = sc.sync_batch(
        "sync-1",
        "Jhargram Agro Industries",
        "VOUCHER",
        [{"voucherNumber": "1", "amount": 100.0}],
        batch_number=1,
        is_last_batch=True,
        company_id="507f1f77bcf86cd799439011",
    )

    assert ok is True
    assert len(captured_timeouts) == 1
    t = captured_timeouts[0]
    assert isinstance(t, httpx.Timeout)
    assert t.write == 90.0
    assert t.read == 90.0
    assert t.connect == 15.0


def test_02_sync_batch_retries_write_and_read_timeout_then_succeeds(monkeypatch):
    import time

    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    attempts = 0

    class _FlakyTimeoutClient:
        def post(self, url, json=None, headers=None, timeout=None):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise httpx.WriteTimeout("The write operation timed out")
            if attempts == 2:
                raise httpx.ReadTimeout("The read operation timed out")
            return SimpleNamespace(
                status_code=200,
                text='{"success": true, "data": {"upserted": 1, "failed": 0}}',
                json=lambda: {"success": True, "data": {"upserted": 1, "failed": 0}},
            )

    sc = _make_sync_client(_FlakyTimeoutClient())
    ok, _, data = sc.sync_batch(
        "sync-2",
        "Jhargram Agro Industries",
        "VOUCHER",
        [{"voucherNumber": "5", "amount": 500.0}],
        batch_number=5,
        company_id="507f1f77bcf86cd799439011",
    )

    assert ok is True
    assert attempts == 3
    assert sleeps == [1.5, 3.0]
    assert data["upserted"] == 1


def test_03_sync_batch_retries_transient_5xx_then_succeeds(monkeypatch):
    import time

    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    attempts = 0

    class _Flaky5xxClient:
        def post(self, url, json=None, headers=None, timeout=None):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return SimpleNamespace(
                    status_code=502,
                    text='{"message": "Bad Gateway"}',
                    json=lambda: {"message": "Bad Gateway"},
                )
            return SimpleNamespace(
                status_code=200,
                text='{"success": true, "data": {"upserted": 1, "failed": 0}}',
                json=lambda: {"success": True, "data": {"upserted": 1, "failed": 0}},
            )

    sc = _make_sync_client(_Flaky5xxClient())
    ok, _, _ = sc.sync_batch(
        "sync-3",
        "Jhargram Agro Industries",
        "VOUCHER",
        [{"voucherNumber": "39", "amount": 390.0}],
        batch_number=39,
        company_id="507f1f77bcf86cd799439011",
    )

    assert ok is True
    assert attempts == 2
    assert sleeps == [1.5]


def test_04_sync_batch_does_not_retry_400_validation_error(monkeypatch):
    import time

    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    attempts = 0

    class _Client400:
        def post(self, url, json=None, headers=None, timeout=None):
            nonlocal attempts
            attempts += 1
            return SimpleNamespace(
                status_code=400,
                text='{"success": false, "message": "Invalid companyId"}',
                json=lambda: {"success": False, "message": "Invalid companyId"},
            )

    sc = _make_sync_client(_Client400())
    ok, msg, _ = sc.sync_batch(
        "sync-4",
        "Jhargram Agro Industries",
        "VOUCHER",
        [{"voucherNumber": "10", "amount": 100.0}],
        batch_number=10,
        company_id="507f1f77bcf86cd799439011",
    )

    assert ok is False
    assert attempts == 1
    assert sleeps == []
    assert "Invalid companyId" in msg


def test_05_sync_batch_fails_after_3_timeout_attempts(monkeypatch):
    import time

    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    attempts = 0

    class _AlwaysTimeoutClient:
        def post(self, url, json=None, headers=None, timeout=None):
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout("The read operation timed out")

    sc = _make_sync_client(_AlwaysTimeoutClient())
    ok, msg, _ = sc.sync_batch(
        "sync-5",
        "Jhargram Agro Industries",
        "VOUCHER",
        [{"voucherNumber": "99", "amount": 900.0}],
        batch_number=39,
        company_id="507f1f77bcf86cd799439011",
    )

    assert ok is False
    assert attempts == 3
    assert sleeps == [1.5, 3.0]
    assert "timed out" in msg
