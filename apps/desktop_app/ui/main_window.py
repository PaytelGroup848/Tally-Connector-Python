

from pathlib import Path
from PyQt5.QtWidgets import QMainWindow, QStackedWidget, QSystemTrayIcon, QApplication, QMessageBox
from PyQt5.QtCore import QEvent, QTimer, QUrl, QThread, pyqtSignal as Signal, Qt
from PyQt5.QtGui import QDesktopServices, QIcon

from apps.desktop_app.ui.screens.login_screen import LoginScreen
from apps.desktop_app.ui.screens.connection_probe_screen import ConnectionProbeScreen
from apps.desktop_app.ui.screens.connected_dashboard_screen import ConnectedDashboardScreen
from apps.desktop_app.ui.tray_icon import ConnectorSystemTray
from shared.logging_config import get_logger
from shared.memory_trim import trim_process_memory

logger = get_logger("apps.desktop_app.ui.main_window")


class BackgroundUpdateCheckThread(QThread):
    update_result_signal = Signal(dict)

    def __init__(self, current_version=None, parent=None):
        super().__init__(parent)
        self.current_version = current_version

    def run(self):
        try:
            from shared.updater import updater_service
            res = updater_service.check_for_updates(self.current_version)
            self.update_result_signal.emit(res)
        except Exception as exc:
            self.update_result_signal.emit({"update_available": False, "error": str(exc)})


class ConnectorMainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CtrlBooks")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self.setMinimumSize(620, 580)
        self.resize(650, 610)
        self.is_force_exit = False
        self.update_dialog = None
        self.update_check_thread = None
        self._update_prompt_shown_this_session = False
        self._pending_update_info = None

        from apps.desktop_app.ui.asset_helper import get_asset_path
        icon_path = get_asset_path("app_icon.ico")
        if not icon_path.exists():
            icon_path = get_asset_path("app_icon.png")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self.init_ui()
        self.setup_tray_icon()

        # Automatic update check on launch (runs in background after 4s)
        QTimer.singleShot(4000, self.check_for_updates_background)

        # Periodic background check every 2 hours
        self.periodic_update_timer = QTimer(self)
        self.periodic_update_timer.timeout.connect(self.check_for_updates_background)
        self.periodic_update_timer.start(2 * 60 * 60 * 1000)

    def init_ui(self):
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)

        self.sc_login = LoginScreen()
        self.sc_login.login_successful.connect(self.on_login_successful)

        self.sc_probe = ConnectionProbeScreen()
        self.sc_probe.connection_established.connect(lambda: self.stack.setCurrentWidget(self.sc_dash))
        self.sc_probe.connection_established_for_source.connect(self.on_probe_source_selected)
        self.sc_probe.nav_requested.connect(self.handle_nav)

        self.sc_dash = ConnectedDashboardScreen()
        self.sc_dash.nav_requested.connect(self.handle_nav)
        self.sc_dash.web_view_clicked.connect(self.open_web_view)

        self._sc_profile = None
        self._sc_settings = None
        self._sc_system = None
        self._sc_activity = None

        self.stack.addWidget(self.sc_login)
        self.stack.addWidget(self.sc_probe)
        self.stack.addWidget(self.sc_dash)

        for sc in [self.sc_login, self.sc_probe, self.sc_dash]:
            self._wire_screen_header(sc)

        # Check for active 24-hour session from Windows Credential Manager
        from shared.auth.cloud_auth_service import cloud_auth_service
        cloud_auth_service.load_session()
        if cloud_auth_service.is_authenticated:
            self.stack.setCurrentWidget(self.sc_probe)
            QTimer.singleShot(400, self.sc_probe.check_connection)
        else:
            self.stack.setCurrentWidget(self.sc_login)

    def _wire_screen_header(self, sc):
        if hasattr(sc, "header"):
            if hasattr(sc.header, "minimize_clicked"):
                sc.header.minimize_clicked.connect(self._minimize_to_tray)
            if hasattr(sc.header, "close_clicked"):
                sc.header.close_clicked.connect(self.close)

    def _minimize_to_tray(self):
        self.hide()
        trim_process_memory(empty_working_set=True)

    @property
    def sc_profile(self):
        if self._sc_profile is None:
            from apps.desktop_app.ui.screens.profile_screen import ProfileScreen
            sc = ProfileScreen()
            sc.back_requested.connect(lambda: self.stack.setCurrentWidget(self.sc_dash))
            sc.nav_requested.connect(self.handle_nav)
            self._wire_screen_header(sc)
            self.stack.addWidget(sc)
            self._sc_profile = sc
        return self._sc_profile

    @property
    def sc_settings(self):
        if self._sc_settings is None:
            from apps.desktop_app.ui.screens.connection_settings_screen import ConnectionSettingsScreen
            sc = ConnectionSettingsScreen()
            sc.back_requested.connect(self.on_settings_back)
            sc.nav_requested.connect(self.handle_nav)
            sc.settings_saved.connect(self.on_settings_saved)
            self._wire_screen_header(sc)
            self.stack.addWidget(sc)
            self._sc_settings = sc
        return self._sc_settings

    @property
    def sc_system(self):
        if self._sc_system is None:
            from apps.desktop_app.ui.screens.system_requirement_screen import SystemRequirementScreen
            sc = SystemRequirementScreen()
            sc.back_requested.connect(lambda: self.stack.setCurrentWidget(self.sc_dash))
            sc.nav_requested.connect(self.handle_nav)
            self._wire_screen_header(sc)
            self.stack.addWidget(sc)
            self._sc_system = sc
        return self._sc_system

    @property
    def sc_activity(self):
        if self._sc_activity is None:
            from apps.desktop_app.ui.screens.activity_history_screen import ActivityHistoryScreen
            sc = ActivityHistoryScreen()
            sc.back_requested.connect(lambda: self.stack.setCurrentWidget(self.sc_dash))
            sc.nav_requested.connect(self.handle_nav)
            self._wire_screen_header(sc)
            self.stack.addWidget(sc)
            self._sc_activity = sc
        return self._sc_activity

    def on_login_successful(self, mobile: str):
        if hasattr(self, "sc_dash") and self.sc_dash:
            self.sc_dash.ensure_background_workers_running()
        self.stack.setCurrentWidget(self.sc_probe)
        QTimer.singleShot(500, self.sc_probe.check_connection)

    def on_settings_saved(self, settings_dict: dict):
        interval = settings_dict.get("sync_interval_minutes", "1 min")
        logger.info(f"Connection settings updated by user: interval='{interval}'")
        if hasattr(self, "sc_dash") and self.sc_dash:
            self.sc_dash.refresh_sync_interval(interval)

    def on_settings_back(self):
        if hasattr(self, "sc_dash") and self.sc_dash:
            self.sc_dash.refresh_sync_interval()
        self.stack.setCurrentWidget(self.sc_dash)

    def on_probe_source_selected(self, source_type: str):
        self.sc_dash.restore_hidden_companies_for_reconnect()
        self.sc_dash.ensure_background_workers_running()
        self.sc_dash.set_source_filter(source_type)
        self.stack.setCurrentWidget(self.sc_dash)

    def handle_nav(self, target: str):
        if target == "probe":
            self.stack.setCurrentWidget(self.sc_probe)
            self.sc_probe.check_connection()
        elif target == "profile":
            self.stack.setCurrentWidget(self.sc_profile)
        elif target == "settings":
            self.stack.setCurrentWidget(self.sc_settings)
        elif target == "system":
            self.sc_system.run_system_checks()
            self.stack.setCurrentWidget(self.sc_system)
        elif target == "activity":
            self.sc_activity.load_activities()
            self.stack.setCurrentWidget(self.sc_activity)
        elif target in ("logout", "login"):
            from shared.auth.cloud_auth_service import cloud_auth_service
            cloud_auth_service.logout()
            if hasattr(self, "sc_dash") and self.sc_dash:
                try:
                    self.sc_dash.cleanup()
                except Exception:
                    pass
            profile_screen = self._sc_profile
            if profile_screen is not None:
                try:
                    profile_screen.reset_fields()
                except Exception:
                    pass
            if hasattr(self, "sc_login") and self.sc_login:
                try:
                    self.sc_login.reset_form()
                except Exception:
                    pass
            self.stack.setCurrentWidget(self.sc_login)

    def open_web_view(self, company_name: str):
        from urllib.parse import urlencode
        import re
        from shared.config import get_settings
        from shared.auth.cloud_auth_service import cloud_auth_service
        from shared.logging_config import get_logger

        logger = get_logger("app.desktop.main_window")
        settings = get_settings()
        web_base = (settings.web_portal_url or "https://ctrlbooks.com").rstrip("/")

        company_id = None
        c_name = (company_name or "").strip()

        # 1. Look up company_id from persistent local checkpoint (pure cloud mode)
        from shared.cloud.helpers import get_local_checkpoint, set_local_checkpoint
        try:
            cp = get_local_checkpoint(c_name)
            if cp:
                cand_id = cp.get("cloud_company_id") or cp.get("company_id") or cp.get("id")
                if cand_id and re.match(r"^[0-9a-fA-F]{24}$", str(cand_id).strip()):
                    company_id = str(cand_id).strip()
        except Exception as exc:
            logger.debug(f"Local checkpoint lookup notice for '{c_name}': {exc}")

        # 2. Fallback: Query Cloud companies API live if not found locally
        if not company_id and c_name and cloud_auth_service.access_token:
            try:
                ok_c, c_list = cloud_auth_service.get_cloud_companies()
                if ok_c and c_list:
                    for item in c_list:
                        item_name = str(item.get("tallyCompanyName") or item.get("companyName") or item.get("name") or "").strip().lower()
                        if item_name == c_name.lower():
                            c_cand = item.get("id") or item.get("_id")
                            if c_cand and re.match(r"^[0-9a-fA-F]{24}$", str(c_cand).strip()):
                                company_id = str(c_cand).strip()
                                set_local_checkpoint(company_key=c_name, company_name=c_name, cloud_company_id=company_id)
                                break
            except Exception as exc:
                logger.warning(f"Error querying cloud companies endpoint for '{c_name}': {exc}")

        # Construct target route: ONLY open company-details if company_id is a valid 24-character ObjectId!
        if company_id and re.match(r"^[0-9a-fA-F]{24}$", str(company_id).strip()):
            route = f"{web_base}/company-details/{company_id}"
        else:
            route = f"{web_base}/dashboard"

        # Construct query parameters for auto-authentication & company pre-selection
        import time
        params = {}
        token = cloud_auth_service.access_token or ""
        if token:
            params["token"] = token
            params["accessToken"] = token
        if company_id:
            params["companyId"] = company_id
            params["company"] = company_id
        if c_name:
            params["companyName"] = c_name
        params["_t"] = str(int(time.time()))

        email = (
            cloud_auth_service.current_user.get("email")
            or getattr(cloud_auth_service, "email", "")
            or cloud_auth_service.get_email()
            or ""
        )
        if email:
            params["email"] = email

        if params:
            full_url = f"{route}?{urlencode(params)}"
        else:
            full_url = route

        logger.info(f"Opening Web Access URL: {full_url}")
        QDesktopServices.openUrl(QUrl(full_url))

    def setup_tray_icon(self):
        self.tray_icon = ConnectorSystemTray(self)
        self.tray_icon.open_dashboard_requested.connect(self.restore_window)
        self.tray_icon.sync_now_requested.connect(self.trigger_sync_now)
        self.tray_icon.toggle_pause_requested.connect(self.on_toggle_pause_sync)
        self.tray_icon.check_updates_requested.connect(self.check_for_updates_interactive)
        self.tray_icon.exit_requested.connect(self.force_exit_app)
        self.tray_icon.messageClicked.connect(self.on_tray_message_clicked)

    def on_tray_message_clicked(self):
        if self._pending_update_info and self._pending_update_info.get("update_available"):
            self.show_update_dialog(self._pending_update_info)
        else:
            self.restore_window()

    def check_for_updates_background(self):
        self._trigger_update_check(interactive=False)

    def check_for_updates_interactive(self):
        self.restore_window()
        self._trigger_update_check(interactive=True)

    def _trigger_update_check(self, interactive: bool = False):
        if self.update_check_thread and self.update_check_thread.isRunning():
            return

        self.update_check_thread = BackgroundUpdateCheckThread(parent=self)
        self.update_check_thread.update_result_signal.connect(
            lambda res: self.on_update_check_completed(res, interactive)
        )
        self.update_check_thread.start()

    def on_update_check_completed(self, result: dict, interactive: bool):
        if result.get("update_available"):
            self._pending_update_info = result
            latest = result.get("latest_version")
            mandatory = bool(result.get("mandatory", False))

            if interactive:
                # Explicit user-requested check -> always display dialog
                self._update_prompt_shown_this_session = True
                self.show_update_dialog(result)
            elif not self._update_prompt_shown_this_session:
                # First time detected in background -> non-intrusive notification, no aggressive popup
                self._update_prompt_shown_this_session = True
                if hasattr(self, "tray_icon"):
                    self.tray_icon.show_toast(
                        "CtrlBooks Update Available",
                        f"Version v{latest} is available. Click here or check tray menu to install.",
                        QSystemTrayIcon.MessageIcon.Information
                    )
                # Only pop modal if vendor explicitly marked release as mandatory
                if mandatory:
                    self.show_update_dialog(result)
            # If already shown this session and background check, suppress repeated popups
        elif interactive:
            curr = result.get("current_version", "1.0.0")
            err = result.get("error")
            if err:
                QMessageBox.warning(
                    self,
                    "Update Check Failed",
                    f"Could not connect to update server:\n{err}"
                )
            else:
                QMessageBox.information(
                    self,
                    "No Updates Available",
                    f"You are running the latest version (v{curr}) of CtrlBooks."
                )

    def show_update_dialog(self, update_info: dict):
        if self.update_dialog and self.update_dialog.isVisible():
            self.update_dialog.raise_()
            self.update_dialog.activateWindow()
            return

        from apps.desktop_app.ui.widgets.update_dialog import UpdateAvailableDialog
        self.restore_window()
        self.update_dialog = UpdateAvailableDialog(update_info, parent=self)
        try:
            self.update_dialog.exec()
        finally:
            self.update_dialog = None

    def changeEvent(self, event):
        super().changeEvent(event)
        if event is not None and event.type() == QEvent.Type.WindowStateChange:
            was_minimized = bool(event.oldState() & Qt.WindowState.WindowMinimized)
            if was_minimized and not self.isMinimized():
                if (
                    hasattr(self, "stack")
                    and hasattr(self, "sc_dash")
                    and self.stack.currentWidget() is self.sc_dash
                ):
                    self.sc_dash.load_live_companies()

    def restore_window(self):
        self.showNormal()
        self.activateWindow()
        if (
            hasattr(self, "stack")
            and hasattr(self, "sc_dash")
            and self.stack.currentWidget() is self.sc_dash
        ):
            self.sc_dash.load_live_companies()

    def trigger_sync_now(self):
        from shared.auth.cloud_auth_service import cloud_auth_service
        if not cloud_auth_service.has_active_plan(refresh_from_api=True):
            self.restore_window()
            if hasattr(self, "sc_dash") and self.sc_dash:
                self.sc_dash.start_qthread_sync("", "TALLY")
            return
        self.tray_icon.show_toast("Syncing", "Manual background sync started...")
        if hasattr(self, "sc_dash") and self.sc_dash:
            self.sc_dash.start_qthread_sync("", "TALLY")

    def on_toggle_pause_sync(self):
        if hasattr(self, "sc_dash") and self.sc_dash:
            timer = getattr(self.sc_dash, "periodic_sync_timer", None)
            if timer:
                if self.tray_icon.is_paused:
                    timer.stop()
                    logger.info("System Tray: Background periodic sync paused.")
                else:
                    self.sc_dash.refresh_sync_interval()
                    logger.info("System Tray: Background periodic sync resumed.")

    def closeEvent(self, event):
        if not self.is_force_exit:
            event.ignore()
            self._minimize_to_tray()
            self.tray_icon.show_toast(
                "CtrlBooks",
                "App is running in background system tray.",
                QSystemTrayIcon.MessageIcon.Information,
            )

    def force_exit_app(self):
        self.is_force_exit = True
        try:
            if hasattr(self, "sc_dash") and self.sc_dash:
                self.sc_dash.cleanup()
        except Exception:
            pass
        try:
            if hasattr(self, "periodic_update_timer") and self.periodic_update_timer:
                self.periodic_update_timer.stop()
        except Exception:
            pass
        QApplication.quit()
        import os
        os._exit(0)
