import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch, MagicMock
import shared.connection_config as conn_mod
from shared.connection_config import (
    load_connection_config,
    save_connection_config,
    get_configured_port,
    get_configured_host,
    test_tally_port as check_tally_port,
)


class TestConnectionConfig(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self._cfg_patcher = patch.object(conn_mod, "CONFIG_FILE", Path(self._tmp_dir.name) / "connection_config.json")
        self._cfg_patcher.start()

    def tearDown(self):
        self._cfg_patcher.stop()
        self._tmp_dir.cleanup()

    def test_save_and_load_config(self):
        # Save a custom port (e.g. 9025 for shared cloud server)
        ok = save_connection_config(host="127.0.0.1", port=9025, sync_interval_minutes="15 mins", auto_connect=False)
        self.assertTrue(ok)

        self.assertEqual(get_configured_port(), 9025)
        self.assertEqual(get_configured_host(), "127.0.0.1")

        cfg = load_connection_config()
        self.assertEqual(cfg.get("tally_port"), 9025)
        self.assertEqual(cfg.get("sync_interval_minutes"), "15 mins")
        self.assertFalse(cfg.get("auto_connect"))

    def test_default_is_manual_mode(self):
        import json
        from shared.connection_config import CONFIG_FILE

        # Backup existing config if present
        backup = CONFIG_FILE.read_text(encoding="utf-8") if CONFIG_FILE.exists() else None
        try:
            if CONFIG_FILE.exists():
                CONFIG_FILE.unlink()

            cfg = load_connection_config()
            self.assertFalse(cfg.get("auto_connect"))
            self.assertEqual(cfg.get("tally_port"), 9000)

            # Simulate legacy config without migration flag (auto_connect was True by old default)
            CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_FILE.write_text(
                json.dumps({"tally_host": "127.0.0.1", "tally_port": 9047, "auto_connect": True}),
                encoding="utf-8",
            )
            migrated = load_connection_config()
            self.assertFalse(migrated.get("auto_connect"))
            self.assertEqual(migrated.get("tally_port"), 9047)
            self.assertTrue(migrated.get("manual_port_default_migrated"))

            # Subsequent explicit opt-in to AUTO must persist
            save_connection_config(auto_connect=True)
            opted_in = load_connection_config()
            self.assertTrue(opted_in.get("auto_connect"))
        finally:
            if backup is not None:
                CONFIG_FILE.write_text(backup, encoding="utf-8")
            elif CONFIG_FILE.exists():
                CONFIG_FILE.unlink()

    def test_manual_mode_skips_auto_discovery_and_respects_user_port(self):
        from shared.connection_config import resolve_active_tally_port

        save_connection_config(host="127.0.0.1", port=9033, auto_connect=False)
        with patch("psutil.process_iter") as mock_proc:
            h, p = resolve_active_tally_port()
            self.assertEqual(h, "127.0.0.1")
            self.assertEqual(p, 9033)
            mock_proc.assert_not_called()

    def test_company_fetch_worker_manual_mode_only_probes_configured_port(self):
        from apps.desktop_app.ui.threads.company_fetch_worker import fetch_real_tally_companies

        save_connection_config(host="127.0.0.1", port=9055, auto_connect=False)
        probed_ports = []

        class FakeSock:
            def settimeout(self, t):
                pass

            def connect_ex(self, addr):
                probed_ports.append(addr[1])
                return 1  # connection refused

            def close(self):
                pass

        with patch("socket.socket", return_value=FakeSock()), patch("httpx.get") as mock_get:
            comps, ok = fetch_real_tally_companies()
            self.assertFalse(ok)
            self.assertEqual(comps, [])
            self.assertEqual(probed_ports, [9055])
            mock_get.assert_not_called()

    def test_reset_to_default(self):
        # Reset back to standard 9000
        ok = save_connection_config(host="127.0.0.1", port=9000, auto_connect=False)
        self.assertTrue(ok)
        self.assertEqual(get_configured_port(), 9000)

    @patch("shared.connection_config.test_tally_port", return_value=(True, ["Test Co"], ""))
    @patch("shared.connection_config.is_socket_open", return_value=True)
    def test_resolve_active_tally_port_with_open_port(self, mock_socket_open, mock_test_port):
        from shared.connection_config import resolve_active_tally_port

        save_connection_config(host="127.0.0.1", port=9047, auto_connect=True)
        h, p = resolve_active_tally_port()
        self.assertEqual(h, "127.0.0.1")
        self.assertEqual(p, 9047)

    @patch("shared.connection_config.test_tally_port", return_value=(True, ["Test Co"], ""))
    @patch("shared.connection_config.is_socket_open", return_value=True)
    def test_resolve_active_tally_port_with_preferred(self, mock_socket_open, mock_test_port):
        from shared.connection_config import resolve_active_tally_port

        h, p = resolve_active_tally_port(preferred_port=9088, preferred_host="127.0.0.1")
        self.assertEqual(h, "127.0.0.1")
        self.assertEqual(p, 9088)


if __name__ == "__main__":
    unittest.main()

