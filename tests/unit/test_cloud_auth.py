"""
Unit tests for Central Cloud Authentication Client (send_otp, verify_otp, refresh, logout, me).
"""

import unittest
from unittest.mock import patch, MagicMock
from shared.auth.cloud_auth_service import CloudAuthService, get_or_create_device_id


class TestCloudAuthService(unittest.TestCase):

    def setUp(self):
        self.auth_svc = CloudAuthService(base_url="https://connector.cloudata.in/api/connector")
        def mock_save(access_token, refresh_token=None, user=None):
            self.auth_svc.access_token = access_token
            self.auth_svc.refresh_token_val = refresh_token
            if user:
                self.auth_svc.current_user = user
        self.auth_svc.save_session = mock_save

    def test_device_id_generation(self):
        """Verifies device ID is created and is non-empty."""
        dev_id = get_or_create_device_id()
        self.assertTrue(len(dev_id) > 10)

    @patch("httpx.Client.post")
    def test_send_otp_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "OTP sent successfully"}'
        mock_resp.json.return_value = {"success": True, "message": "OTP sent successfully"}
        mock_post.return_value = mock_resp

        ok, msg = self.auth_svc.send_otp("user@cloudata.in")
        self.assertTrue(ok)
        self.assertIn("OTP sent", msg)

    @patch("httpx.Client.post")
    def test_verify_otp_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "data": {"accessToken": "tok_123", "refreshToken": "ref_456", "user": {"email": "user@cloudata.in"}}}'
        mock_resp.json.return_value = {
            "success": True,
            "data": {
                "accessToken": "tok_123",
                "refreshToken": "ref_456",
                "user": {"email": "user@cloudata.in", "fullName": "Test User"}
            }
        }
        mock_post.return_value = mock_resp

        ok, msg, user = self.auth_svc.verify_otp("user@cloudata.in", "1234")
        self.assertTrue(ok)
        self.assertEqual(self.auth_svc.access_token, "tok_123")

    @patch("shared.auth.cloud_auth_service.AUTH_SESSION_FILE")
    @patch("httpx.Client.post")
    def test_logout(self, mock_post, mock_session_file):
        mock_session_file.exists.return_value = False
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true}'
        mock_resp.json.return_value = {"success": True}
        mock_post.return_value = mock_resp

        ok, msg = self.auth_svc.logout()
        self.assertTrue(ok)
        self.assertIsNone(self.auth_svc.access_token)

    @patch("httpx.Client.post")
    def test_link_company(self, mock_post):
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Company linked successfully", "data": {"id": "c1"}}'
        mock_resp.json.return_value = {"success": True, "message": "Company linked successfully", "data": {"id": "c1"}}
        mock_post.return_value = mock_resp

        ok, msg, data = self.auth_svc.link_company("Demo Company", "GUID-99", "2025-2026")
        self.assertTrue(ok)
        self.assertIn("Company linked", msg)

    @patch("httpx.Client.get")
    def test_get_cloud_companies(self, mock_get):
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "data": [{"companyName": "Demo Enterprise", "companyGuid": "G1"}]}'
        mock_resp.json.return_value = {"success": True, "data": [{"companyName": "Demo Enterprise", "companyGuid": "G1"}]}
        mock_get.return_value = mock_resp

        ok, companies = self.auth_svc.get_cloud_companies()
        self.assertTrue(ok)
        self.assertEqual(len(companies), 1)
        self.assertEqual(companies[0]["companyName"], "Demo Enterprise")

    @patch("httpx.Client.post")
    def test_sync_start(self, mock_post):
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Sync started", "data": {"syncId": "sync_101"}}'
        mock_resp.json.return_value = {"success": True, "message": "Sync started", "data": {"syncId": "sync_101"}}
        mock_post.return_value = mock_resp

        ok, msg, data = self.auth_svc.sync_start("Demo Company", "G1", "FULL", 100, company_id="6aa38f546cd43af3d64fbc0d")
        self.assertTrue(ok)
        self.assertEqual(data["syncId"], "sync_101")

    @patch("httpx.Client.post")
    def test_sync_batch(self, mock_post):
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Batch synced", "data": {"synced": 2}}'
        mock_resp.json.return_value = {"success": True, "message": "Batch synced", "data": {"synced": 2}}
        mock_post.return_value = mock_resp

        ok, msg, data = self.auth_svc.sync_batch("sync_101", "Demo Company", "LEDGERS", [{"name": "L1"}, {"name": "L2"}], 1, True)
        self.assertTrue(ok)
        self.assertEqual(data["synced"], 2)

    @patch("httpx.Client.post")
    def test_sync_complete(self, mock_post):
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Sync completed", "data": {"totalSynced": 100}}'
        mock_resp.json.return_value = {"success": True, "message": "Sync completed", "data": {"totalSynced": 100}}
        mock_post.return_value = mock_resp

        ok, msg, data = self.auth_svc.sync_complete("sync_101", "Demo Company", "COMPLETED", 100, 20205)
        self.assertTrue(ok)
        self.assertEqual(data["totalSynced"], 100)

    @patch("httpx.Client.post")
    def test_send_heartbeat_success(self, mock_post):
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Heartbeat recorded", "data": {"status": "ONLINE", "tallyConnected": true}}'
        mock_resp.json.return_value = {"success": True, "message": "Heartbeat recorded", "data": {"status": "ONLINE", "tallyConnected": True}}
        mock_post.return_value = mock_resp

        ok, msg, data = self.auth_svc.send_heartbeat(tally_connected=True)
        self.assertTrue(ok)
        self.assertEqual(data["status"], "ONLINE")
        self.assertTrue(data["tallyConnected"])
        mock_post.assert_called_once()

    @patch("socket.socket")
    def test_is_tally_online_check(self, mock_socket_cls):
        mock_sock = MagicMock()
        mock_sock.connect_ex.return_value = 0
        mock_socket_cls.return_value = mock_sock

        is_online = self.auth_svc.is_tally_online("127.0.0.1", 9000)
        self.assertTrue(is_online)

        mock_sock.connect_ex.return_value = 111
        is_online_fail = self.auth_svc.is_tally_online("127.0.0.1", 9000)
        self.assertFalse(is_online_fail)

    @patch("httpx.Client.post")
    def test_send_command_result_success_omits_null_error(self, mock_post):
        """Verifies that send_command_result omits errorMessage when None/empty to prevent 422 error."""
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Result recorded", "data": {"command": {"status": "DONE"}}}'
        mock_resp.json.return_value = {"success": True, "message": "Result recorded", "data": {"command": {"status": "DONE"}}}
        mock_post.return_value = mock_resp

        ok, msg, data = self.auth_svc.send_command_result("cmd_123", "DONE", {"status": "SUCCESS"}, error_message=None)
        self.assertTrue(ok)
        mock_post.assert_called_once()
        called_payload = mock_post.call_args[1]["json"]
        self.assertEqual(called_payload["status"], "DONE")
        self.assertNotIn("errorMessage", called_payload)

    @patch("httpx.Client.post")
    def test_send_command_result_failed_includes_error(self, mock_post):
        """Verifies that send_command_result includes errorMessage string when provided."""
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Result recorded"}'
        mock_resp.json.return_value = {"success": True, "message": "Result recorded"}
        mock_post.return_value = mock_resp

        ok, msg, data = self.auth_svc.send_command_result("cmd_123", "FAILED", {"failed": True}, error_message="Tally error")
        self.assertTrue(ok)
        called_payload = mock_post.call_args[1]["json"]
        self.assertEqual(called_payload["status"], "FAILED")
        self.assertEqual(called_payload["errorMessage"], "Tally error")

    @patch("httpx.Client.post")
    def test_sync_batch_voucher_includes_advanced_settings(self, mock_post):
        """Verifies that sync_batch formats VOUCHER records with advancedSettings, items, lines and enriched raw."""
        self.auth_svc.access_token = "tok_test_123"
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "message": "Batch synced"}'
        mock_resp.json.return_value = {"success": True, "message": "Batch synced"}
        mock_post.return_value = mock_resp

        voucher_item = {
            "voucherId": "74cd8431-00000034",
            "tallyExternalId": "74cd8431-00000034",
            "voucherNumber": "15",
            "voucherType": "Sales",
            "date": "2026-10-14",
            "amount": 226.93,
            "partyLedger": "Tarun Chaprana",
            "customerName": "Tarun Chaprana",
            "reference": "ADD-001",
            "placeOfSupply": "Delhi",
            "narration": "new Invoice with addvance",
            "items": [{"itemName": "laptop", "quantity": 1, "rate": 192.31}],
            "lines": [{"ledgerName": "Sales", "amount": 192.31}],
            "advancedSettings": {
                "dispatchDocNo": "DC-100",
                "dispatchedThrough": "Transport",
                "destination": "Delhi",
                "vehicleNo": "DL-01-AB-1234",
                "orderNo": "PO-100",
                "orderDate": "2026-10-14",
                "terms": "Net 30",
                "consigneeName": "Tarun Chaprana",
                "consigneeAddress": "Connaught Place",
                "consigneeGstin": "07AAAAA0000A1Z5"
            }
        }

        ok, msg, data = self.auth_svc.sync_batch("job-123", "Himanshu Pvt Ltd", "VOUCHER", [voucher_item], 1, True)
        self.assertTrue(ok)
        mock_post.assert_called_once()
        sent_body = mock_post.call_args[1]["json"]
        self.assertEqual(sent_body["entityType"], "VOUCHER")
        records = sent_body["records"]
        self.assertEqual(len(records), 1)
        r = records[0]

        # Verify nested {voucher, sync} schema (no duplicated raw or reportingSummary inside voucher records)
        self.assertIn("voucher", r)
        self.assertIn("sync", r)
        self.assertNotIn("raw", r)
        self.assertNotIn("reportingSummary", r)
        v = r["voucher"]
        self.assertEqual(v["number"], "15")
        self.assertEqual(v["party"]["name"], "Tarun Chaprana")
        self.assertEqual(v["reference"], "ADD-001")
        self.assertEqual(v["party"]["placeOfSupply"], "Delhi")
        self.assertEqual(len(v["inventoryEntries"]), 1)
        self.assertEqual(len(v["ledgerEntries"]), 1)
        self.assertEqual(v["dispatch"]["documentNo"], "DC-100")
        self.assertEqual(v["dispatch"]["vehicleNo"], "DL-01-AB-1234")
        self.assertEqual(v["order"]["number"], "PO-100")
        self.assertEqual(v["consignee"]["name"], "Tarun Chaprana")
        self.assertEqual(v["consignee"]["gstin"], "07AAAAA0000A1Z5")
        self.assertEqual(sent_body["sync"]["jobId"], "job-123")
        self.assertEqual(sent_body["sync"]["batchNumber"], 1)
        self.assertTrue(sent_body["sync"]["isLastBatch"])

    @patch("httpx.Client.get")
    def test_get_me_preserves_user_fields_pure_api(self, mock_get):
        """Verifies get_me merges API data without overwriting existing session user details and without DB."""
        self.auth_svc.access_token = "valid_tok"
        self.auth_svc.current_user = {
            "email": "himanshu@cloudata.in",
            "name": "Himanshu",
            "mobile": "9999999999"
        }

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = '{"success": true, "data": {"connector": {"status": "ONLINE"}, "plan": {"name": "Pro"}}}'
        mock_resp.json.return_value = {
            "success": True,
            "data": {
                "connector": {"status": "ONLINE"},
                "plan": {"name": "Pro"}
            }
        }
        mock_get.return_value = mock_resp

        ok, data = self.auth_svc.get_me()
        self.assertTrue(ok)
        # Verify current_user still has session fields
        self.assertEqual(self.auth_svc.current_user.get("email"), "himanshu@cloudata.in")
        self.assertEqual(self.auth_svc.current_user.get("name"), "Himanshu")
        self.assertEqual(self.auth_svc.current_user.get("connector", {}).get("status"), "ONLINE")

    def test_update_profile_api_driven(self):
        """Verifies update_profile updates in-memory profile and session cache without DB."""
        self.auth_svc.access_token = "valid_tok"
        ok, msg = self.auth_svc.update_profile(
            name="New Name",
            mobile="8888888888",
            email="test@test.com",
            postal_code="110001",
            country_code="IN +91"
        )
        self.assertTrue(ok)
        self.assertEqual(self.auth_svc.current_user.get("name"), "New Name")
        self.assertEqual(self.auth_svc.current_user.get("mobile"), "8888888888")
        self.assertEqual(self.auth_svc.current_user.get("email"), "test@test.com")


if __name__ == "__main__":
    unittest.main()




