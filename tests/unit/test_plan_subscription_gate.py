from unittest.mock import MagicMock, patch


def test_01_verify_otp_with_null_plan_and_subscription_blocks_sync():
    from shared.auth.cloud_auth_service import CloudAuthService

    svc = CloudAuthService.__new__(CloudAuthService)
    svc.base_url = "https://connector.cloudata.in/api/connector"
    svc._device_id = "TEST-DEVICE-001"
    svc.access_token = None
    svc.refresh_token_val = None
    svc.current_user = {}

    sample_response = {
        "statusCode": 200,
        "success": True,
        "message": "Connector authenticated",
        "data": {
            "connector": {
                "id": "6b0ab3adf17c0c8566f1ce24",
                "organizationId": "6b0ab3adf17c0c8566f1ce1f",
                "deviceId": "TEST-DEVICE-001",
                "deviceName": "Himanshu-PC",
                "connectorVersion": "1.0.0",
                "status": "ONLINE",
            },
            "plan": None,
            "permissions": [],
            "subscription": None,
            "accessToken": "tok-access",
            "refreshToken": "tok-refresh",
        },
    }

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.text = "ok"
    fake_resp.json.return_value = sample_response

    fake_client = MagicMock()
    fake_client.post.return_value = fake_resp

    with (
        patch.object(svc, "_get_client", return_value=fake_client),
        patch.object(svc, "save_session") as mock_save,
    ):
        svc.save_session.side_effect = lambda at, rt, u: (
            setattr(svc, "access_token", at),
            setattr(svc, "refresh_token_val", rt),
            setattr(svc, "current_user", u),
        )
        ok, msg, user = svc.verify_otp("test@ctrlbooks.com", "123456")

    assert ok is True
    assert mock_save.called
    assert "plan" in svc.current_user and svc.current_user["plan"] is None
    assert "subscription" in svc.current_user and svc.current_user["subscription"] is None
    assert svc.has_active_plan(refresh_from_api=False) is False


def test_02_active_plan_and_live_refresh_after_purchase():
    from shared.auth.cloud_auth_service import CloudAuthService

    svc = CloudAuthService.__new__(CloudAuthService)
    svc.access_token = "tok-access"
    svc.refresh_token_val = "tok-refresh"
    svc.current_user = {"plan": None, "subscription": None, "email": "test@ctrlbooks.com"}

    assert svc.has_active_plan(refresh_from_api=False) is False

    # Simulate user buying a plan on https://ctrlbooks.com/ and /me returning active plan
    def fake_get_me():
        svc.current_user["plan"] = {"name": "Pro"}
        svc.current_user["subscription"] = {"status": "ACTIVE", "active": True}
        return True, svc.current_user

    with (
        patch.object(svc, "get_me", side_effect=fake_get_me),
        patch.object(svc, "save_session"),
    ):
        assert svc.has_active_plan(refresh_from_api=True) is True


def test_03_legacy_session_without_plan_keys_does_not_lock_out_live_clients():
    from shared.auth.cloud_auth_service import CloudAuthService

    svc = CloudAuthService.__new__(CloudAuthService)
    svc.access_token = "tok-legacy"
    svc.refresh_token_val = "tok-refresh"
    svc.current_user = {"email": "paying@client.com", "organizationId": "org-1"}

    # Even if /me transiently fails, legacy session fails open
    with patch.object(svc, "get_me", return_value=(False, {})):
        assert svc.has_active_plan(refresh_from_api=True) is True


def test_04_expired_or_cancelled_subscription_blocks_sync():
    from shared.auth.cloud_auth_service import CloudAuthService

    svc = CloudAuthService.__new__(CloudAuthService)
    svc.access_token = "tok"
    svc.current_user = {"plan": {"name": "Starter"}, "subscription": {"status": "EXPIRED", "active": False}}
    assert svc.has_active_plan(refresh_from_api=False) is False


def test_05_plan_required_dialog_english_ui_and_url():
    from PySide6.QtWidgets import QApplication
    from apps.desktop_app.ui.widgets.plan_required_dialog import PlanRequiredDialog, PLAN_PURCHASE_URL

    _ = QApplication.instance() or QApplication([])
    dlg = PlanRequiredDialog()
    assert PLAN_PURCHASE_URL == "https://ctrlbooks.com/"
    assert "https://ctrlbooks.com/" in dlg.url_link.text()
    assert "Buy Plan Now" in dlg.btn_buy_plan.text()

    with patch("PySide6.QtGui.QDesktopServices.openUrl") as mock_open:
        dlg.open_purchase_portal()
        assert mock_open.called
        opened_url = mock_open.call_args.args[0].toString()
        assert opened_url == "https://ctrlbooks.com/"


def test_06_login_and_dashboard_block_sync_and_open_popup_when_no_plan():
    from PySide6.QtWidgets import QApplication
    from apps.desktop_app.ui.screens.login_screen import LoginScreen
    from apps.desktop_app.ui.screens.connected_dashboard_screen import ConnectedDashboardScreen
    from apps.desktop_app.ui.threads.sync_worker import BackgroundSyncWorker

    _ = QApplication.instance() or QApplication([])

    # 1. LoginScreen shows PlanRequiredDialog when verify-otp has no plan
    login_sc = LoginScreen()
    with (
        patch("apps.desktop_app.ui.screens.login_screen.cloud_auth_service.has_active_plan", return_value=False),
        patch("apps.desktop_app.ui.widgets.plan_required_dialog.show_plan_required_dialog") as mock_dlg_login,
    ):
        login_sc._on_otp_verified(True, "ok", "test@ctrlbooks.com", {})
        assert mock_dlg_login.call_count == 1

    # 2. ConnectedDashboardScreen blocks manual sync with popup and skips periodic sync silently
    with patch("apps.desktop_app.ui.threads.command_worker.cloud_auth_service") as mock_cw_auth:
        mock_cw_auth.access_token = None
        dash = ConnectedDashboardScreen()
        try:
            with (
                patch("shared.auth.cloud_auth_service.cloud_auth_service.has_active_plan", return_value=False),
                patch("apps.desktop_app.ui.widgets.plan_required_dialog.show_plan_required_dialog") as mock_dlg_dash,
            ):
                dash.on_company_sync_clicked("Demo Co", "TALLY")
                assert mock_dlg_dash.call_count == 1
                assert len(dash._active_workers) == 0

                dash.start_qthread_sync("", "TALLY", is_periodic=True)
                assert mock_dlg_dash.call_count == 1  # not called again for periodic background tick
                assert len(dash._active_workers) == 0
        finally:
            dash.cleanup()

    # 3. BackgroundSyncWorker.run emits sync_failed and exits immediately without touching Tally
    worker = BackgroundSyncWorker(target_company="Demo Co", source="TALLY")
    failed_msgs = []
    worker.sync_failed.connect(lambda m: failed_msgs.append(m))
    with (
        patch("shared.auth.cloud_auth_service.cloud_auth_service.has_active_plan", return_value=False),
        patch.object(worker, "_discover_tally_ports") as mock_disc,
    ):
        worker.run()
        mock_disc.assert_not_called()
    assert len(failed_msgs) == 1
    assert "https://ctrlbooks.com/" in failed_msgs[0]
