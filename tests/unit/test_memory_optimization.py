"""Tests verifying low-memory lazy-loading and safe working-set trimming."""

import subprocess
import sys


def test_desktop_startup_skips_heavy_backend_packages():
    code = """
import sys
import PySide6.QtWidgets
app = PySide6.QtWidgets.QApplication([])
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
        "psutil",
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

    assert hasattr(repos, "UserRepository")
    assert hasattr(repos, "ConnectorRepository")


def test_trim_process_memory_runs_safely():
    from shared.memory_trim import trim_process_memory

    trim_process_memory(empty_working_set=True)
    trim_process_memory(empty_working_set=False)
