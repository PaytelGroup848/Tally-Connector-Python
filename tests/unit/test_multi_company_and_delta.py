"""
Unit tests for Multi-Company Selective Sync Toggle & ALTERID Incremental Sync (Pure Cloud JSON Mode).
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shared.cloud.helpers import get_local_checkpoint
from shared.repositories.company_repository import (
    upsert_company_config,
    set_company_sync_enabled,
    is_company_sync_enabled,
    update_company_last_alter_id,
    get_enabled_company_configs,
)
from shared.extraction.tally_extractor import TallyDataExtractor


class TestMultiCompanyAndDeltaUnit(unittest.TestCase):

    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.cp_file = Path(self._tmp_dir.name) / "sync_checkpoints.json"
        self.cp_patcher = patch("shared.cloud.helpers.SYNC_CHECKPOINTS_FILE", self.cp_file)
        self.cp_patcher.start()
        self.auth_patcher = patch("shared.auth.cloud_auth_service.cloud_auth_service.access_token", None)
        self.auth_patcher.start()

    def tearDown(self):
        self.auth_patcher.stop()
        self.cp_patcher.stop()
        self._tmp_dir.cleanup()

    def test_01_multi_company_sync_toggle(self):
        upsert_company_config("TALLY", "Acme Enterprises Pvt Ltd", "guid-101", "01-Apr-2025")
        self.assertTrue(is_company_sync_enabled("TALLY", "Acme Enterprises Pvt Ltd"))

        set_company_sync_enabled("TALLY", "Acme Enterprises Pvt Ltd", False)
        self.assertFalse(is_company_sync_enabled("TALLY", "Acme Enterprises Pvt Ltd"))

        set_company_sync_enabled("TALLY", "Acme Enterprises Pvt Ltd", True)
        self.assertTrue(is_company_sync_enabled("TALLY", "Acme Enterprises Pvt Ltd"))

    def test_02_get_enabled_company_configs(self):
        upsert_company_config("TALLY", "Company A", "guid-A")
        upsert_company_config("TALLY", "Company B", "guid-B")
        set_company_sync_enabled("TALLY", "Company B", False)

        enabled = get_enabled_company_configs("TALLY")
        self.assertEqual(len(enabled), 1)
        self.assertEqual(enabled[0]["company_name"], "Company A")

    def test_03_update_company_last_alter_id(self):
        upsert_company_config("TALLY", "Company A", "guid-A")
        update_company_last_alter_id("TALLY", "Company A", 1050)
        cp = get_local_checkpoint("Company A")
        self.assertEqual(cp["last_alter_id"], 1050)

        update_company_last_alter_id("TALLY", "Company A", 800)
        cp2 = get_local_checkpoint("Company A")
        self.assertEqual(cp2["last_alter_id"], 1050)

    @patch("shared.extraction.tally_extractor.is_company_sync_enabled", return_value=False)
    def test_04_tally_extractor_skips_disabled_company(self, mock_is_enabled):
        extractor = TallyDataExtractor()
        res = extractor.extract(
            connector_config={"host": "127.0.0.1", "port": 9000},
            company_identifier="Disabled Company",
            canonical_entity_type="LEDGER",
        )

        self.assertEqual(res["status"], "DISABLED")
        self.assertEqual(res["returned"], 0)
        self.assertIn("Sync is disabled for company", res["error"])

    def test_05_sync_worker_skips_disabled_open_company(self):
        from apps.desktop_app.ui.threads.sync_worker import BackgroundSyncWorker

        upsert_company_config("TALLY", "Enabled Co", "guid-en")
        upsert_company_config("TALLY", "Disabled Co", "guid-dis")
        set_company_sync_enabled("TALLY", "Disabled Co", False)

        synced_names = []
        worker = BackgroundSyncWorker(target_company="", source="TALLY", is_periodic=True)
        worker.progress_changed = type("Sig", (), {"emit": lambda *a, **k: None})()
        worker.sync_completed = type("Sig", (), {"emit": lambda *a, **k: None})()
        worker.sync_failed = type("Sig", (), {"emit": lambda *a, **k: None})()

        with patch("shared.auth.cloud_auth_service.cloud_auth_service.has_active_plan", return_value=True), \
             patch.object(worker, "_discover_tally_ports", return_value=9000), \
             patch.object(worker, "_get_open_tally_companies", return_value=[
                 {"name": "Enabled Co", "guid": "guid-en"},
                 {"name": "Disabled Co", "guid": "guid-dis"},
             ]), \
             patch.object(worker, "_sync_single_company", side_effect=lambda c, *a, **k: (synced_names.append(c["company_name"]) or True, "")):
            worker.run()

        self.assertEqual(synced_names, ["Enabled Co"])

    def test_06_frozen_data_path_consistent_across_cwds(self):
        import os
        import sys
        import shared.cloud.helpers as helpers

        exe_dir = Path(self._tmp_dir.name) / "ProgramFilesCtrlBooks"
        exe_dir.mkdir(parents=True)
        fake_exe = exe_dir / "ctrlbooks.exe"
        fake_exe.write_bytes(b"")
        other_cwd = Path(self._tmp_dir.name) / "System32"
        other_cwd.mkdir(parents=True)
        local_app = Path(self._tmp_dir.name) / "LocalAppData"

        old_cwd = os.getcwd()
        try:
            os.chdir(other_cwd)
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "executable", str(fake_exe)), \
                 patch.dict(os.environ, {"LOCALAPPDATA": str(local_app)}):
                p1 = helpers._get_writable_data_file("sync_checkpoints.json")
            os.chdir(exe_dir)
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "executable", str(fake_exe)), \
                 patch.dict(os.environ, {"LOCALAPPDATA": str(local_app)}):
                p2 = helpers._get_writable_data_file("sync_checkpoints.json")
            self.assertEqual(p1, exe_dir / "data" / "sync_checkpoints.json")
            self.assertEqual(p1, p2)
        finally:
            os.chdir(old_cwd)

    def test_07_split_directory_conflict_detected_without_overwrite(self):
        import os
        import sys
        import shared.cloud.helpers as helpers

        helpers.DATA_PATH_CONFLICTS.clear()
        exe_dir = Path(self._tmp_dir.name) / "ProgCtrlBooks"
        primary = exe_dir / "data" / "sync_checkpoints.json"
        primary.parent.mkdir(parents=True, exist_ok=True)
        primary_bytes = b'{"CompanyA": {"last_voucher_alter_id": 100}}'
        primary.write_bytes(primary_bytes)

        local_app = Path(self._tmp_dir.name) / "LocalApp"
        fallback = local_app / "CtrlBooks" / "data" / "sync_checkpoints.json"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        fallback_bytes = b'{"CompanyB": {"last_voucher_alter_id": 50}}'
        fallback.write_bytes(fallback_bytes)

        fake_exe = exe_dir / "ctrlbooks.exe"
        fake_exe.write_bytes(b"")

        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "executable", str(fake_exe)), \
             patch.dict(os.environ, {"LOCALAPPDATA": str(local_app)}):
            chosen = helpers._get_writable_data_file("sync_checkpoints.json")

        self.assertEqual(chosen, primary)
        self.assertEqual(primary.read_bytes(), primary_bytes)
        self.assertEqual(fallback.read_bytes(), fallback_bytes)
        conflicts = helpers.get_data_path_conflicts()
        self.assertTrue(any(c["filename"] == "sync_checkpoints.json" for c in conflicts))

    def test_08_single_legacy_localappdata_copied_to_canonical_dir(self):
        import os
        import sys
        import shared.cloud.helpers as helpers

        helpers.DATA_PATH_CONFLICTS.clear()
        exe_dir = Path(self._tmp_dir.name) / "FreshProg"
        exe_dir.mkdir(parents=True, exist_ok=True)
        fake_exe = exe_dir / "ctrlbooks.exe"
        fake_exe.write_bytes(b"")

        local_app = Path(self._tmp_dir.name) / "LegacyLocal"
        fallback = local_app / "CtrlBooks" / "data" / "sync_checkpoints.json"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        fallback.write_text('{"Legacy Co": {"last_voucher_alter_id": 42}}', encoding="utf-8")

        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "executable", str(fake_exe)), \
             patch.dict(os.environ, {"LOCALAPPDATA": str(local_app)}):
            chosen = helpers._get_writable_data_file("sync_checkpoints.json")

        self.assertEqual(chosen, exe_dir / "data" / "sync_checkpoints.json")
        self.assertTrue(chosen.exists())
        self.assertIn("Legacy Co", chosen.read_text(encoding="utf-8"))
        self.assertTrue(fallback.exists())
        self.assertEqual(helpers.get_data_path_conflicts(), [])

    def test_09_remove_company_stays_hidden_across_refresh_and_restores_on_reconnect(self):
        from PySide6.QtWidgets import QApplication
        from shared.repositories.company_repository import (
            get_all_company_configs,
            hide_company_from_dashboard,
            unhide_company_on_dashboard,
            is_company_hidden_from_dashboard,
        )
        from apps.desktop_app.ui.screens.connected_dashboard_screen import ConnectedDashboardScreen
        import importlib
        auth_mod = importlib.import_module("shared.auth.cloud_auth_service")

        _ = QApplication.instance() or QApplication([])
        cloud_list = [
            {"id": "650000000000000000000011", "tallyCompanyName": "Alpha Corp"},
            {"id": "650000000000000000000022", "tallyCompanyName": "Beta Corp"},
        ]

        upsert_company_config("TALLY", "Alpha Corp", "guid-a")
        upsert_company_config("TALLY", "Beta Corp", "guid-b")

        # Hide Alpha Corp locally
        hide_company_from_dashboard("Alpha Corp", company_name="Alpha Corp", cloud_company_id="650000000000000000000011")
        self.assertTrue(is_company_hidden_from_dashboard("Alpha Corp"))
        self.assertFalse(is_company_hidden_from_dashboard("Beta Corp"))

        with patch.object(auth_mod.cloud_auth_service, "access_token", "tok-live"), \
             patch.object(auth_mod.cloud_auth_service, "get_cloud_companies", return_value=(True, cloud_list)), \
             patch.object(ConnectedDashboardScreen, "load_live_companies", lambda self: None):
            # Cloud refresh must keep Alpha Corp hidden while keeping Beta Corp visible
            cfgs = get_all_company_configs()
            self.assertEqual([c["company_name"] for c in cfgs], ["Beta Corp"])

            dash = ConnectedDashboardScreen()
            try:
                # Simulate repeated 60-second refresh receiving both Cloud & open Tally lists
                dash._on_companies_fetched(
                    cloud_list,
                    [
                        {"name": "Alpha Corp", "path": "C:\\Tally", "guid": "guid-a"},
                        {"name": "Beta Corp", "path": "C:\\Tally", "guid": "guid-b"},
                    ],
                    True,
                    9000,
                )
                rendered_cards = []
                for i in range(dash.cards_layout.count()):
                    w = dash.cards_layout.itemAt(i).widget()
                    if getattr(w, "company_name", ""):
                        rendered_cards.append(w.company_name)
                self.assertEqual(rendered_cards, ["Beta Corp"])

                # Explicit reconnect restores visibility
                unhide_company_on_dashboard("Alpha Corp", company_name="Alpha Corp")
                dash._on_companies_fetched(cloud_list, [], True, 9000)
                restored_cards = [
                    dash.cards_layout.itemAt(i).widget().company_name
                    for i in range(dash.cards_layout.count())
                    if getattr(dash.cards_layout.itemAt(i).widget(), "company_name", "")
                ]
                self.assertEqual(restored_cards, ["Alpha Corp", "Beta Corp"])
            finally:
                dash.cleanup()


if __name__ == "__main__":
    unittest.main()
