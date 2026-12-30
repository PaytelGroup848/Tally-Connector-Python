# -*- mode: python ; coding: utf-8 -*-

import os
import sys
from PyInstaller.building.build_main import Analysis, PYZ, EXE, COLLECT

block_cipher = None

if 'SPEC' in globals():
    spec_dir = os.path.dirname(os.path.abspath(SPEC))
else:
    spec_dir = os.path.abspath(os.path.join('apps', 'desktop_app'))

project_dir = os.path.abspath(os.path.join(spec_dir, '..', '..'))
assets_dir = os.path.join(project_dir, 'apps', 'desktop_app', 'assets')

datas = []
if os.path.exists(assets_dir):
    datas.append((assets_dir, os.path.join('apps', 'desktop_app', 'assets')))

# Bundle MSVC++ runtime DLLs alongside python3.dll in _internal root so clean Windows Server machines do not fail loading PyQt5/Qt5
binaries = []
try:
    import PyQt5 as _pyqt5_pkg
    _qt5_bin_dir = os.path.join(os.path.dirname(_pyqt5_pkg.__file__), 'Qt5', 'bin')
    for _crt_dll in (
        'msvcp140.dll',
        'msvcp140_1.dll',
        'msvcp140_2.dll',
        'msvcp140_codecvt_ids.dll',
        'concrt140.dll',
        'vcruntime140.dll',
        'vcruntime140_1.dll',
    ):
        _crt_path = os.path.join(_qt5_bin_dir, _crt_dll)
        if os.path.exists(_crt_path):
            binaries.append((_crt_path, '.'))
except Exception:
    pass

icon_file = os.path.join(assets_dir, 'app_icon.ico')
if not os.path.exists(icon_file):
    icon_file = os.path.join(assets_dir, 'app_icon.png')

a = Analysis(
    [os.path.join(project_dir, 'apps', 'desktop_app', 'main.py')],
    pathex=[project_dir],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        'requests',
        'httpx',
        'certifi',
        'psutil',
        'PyQt5',
        'PyQt5.sip',
        'PyQt5.QtCore',
        'PyQt5.QtGui',
        'PyQt5.QtWidgets',
        'PyQt5.QtNetwork',
        'PyQt5.QtSvg',
        'shared',
        'shared.config',
        'shared.constants',
        'shared.connection_config',
        'shared.exceptions',
        'shared.logging_config',
        'shared.memory_trim',
        'shared.system_startup',
        'shared.tally_lock',
        'shared.updater',
        'shared.cloud_client',
        'shared.auth',
        'shared.auth.cloud_auth_service',
        'shared.auth.win_credential_store',
        'shared.cloud',
        'shared.cloud.cloud_command_client',
        'shared.cloud.cloud_sync_client',
        'shared.cloud.helpers',
        'shared.cloud.voucher_group_resolver',
        'shared.repositories',
        'shared.repositories.company_repository',
        'shared.repositories.activity_history_repository',
        'shared.repositories.voucher_queue_repository',
        'apps',
        'apps.desktop_app',
        'apps.desktop_app.main',
        'apps.desktop_app.styles',
        'apps.desktop_app.styles.colors',
        'apps.desktop_app.ui',
        'apps.desktop_app.ui.asset_helper',
        'apps.desktop_app.ui.main_window',
        'apps.desktop_app.ui.tray_icon',
        'apps.desktop_app.ui.widgets',
        'apps.desktop_app.ui.widgets.confirm_dialog',
        'apps.desktop_app.ui.widgets.lk_header',
        'apps.desktop_app.ui.widgets.lk_footer',
        'apps.desktop_app.ui.widgets.plan_required_dialog',
        'apps.desktop_app.ui.widgets.sync_date_dialog',
        'apps.desktop_app.ui.widgets.sync_progress_dialog',
        'apps.desktop_app.ui.widgets.toast',
        'apps.desktop_app.ui.widgets.update_dialog',
        'apps.desktop_app.ui.widgets.voucher_error_dialog',
        'apps.desktop_app.ui.screens',
        'apps.desktop_app.ui.screens.login_screen',
        'apps.desktop_app.ui.screens.connection_probe_screen',
        'apps.desktop_app.ui.screens.connected_dashboard_screen',
        'apps.desktop_app.ui.screens.profile_screen',
        'apps.desktop_app.ui.screens.connection_settings_screen',
        'apps.desktop_app.ui.screens.system_requirement_screen',
        'apps.desktop_app.ui.screens.activity_history_screen',
        'apps.desktop_app.ui.threads',
        'apps.desktop_app.ui.threads.sync_worker',
        'apps.desktop_app.ui.threads.command_worker',
        'apps.desktop_app.ui.threads.company_fetch_worker',
        'apps.desktop_app.ui.threads.sync_handlers',
        'apps.desktop_app.ui.threads.sync_handlers.cloud_push_syncer',
        'apps.desktop_app.ui.threads.sync_handlers.common',
        'apps.desktop_app.ui.threads.sync_handlers.ledger_syncer',
        'apps.desktop_app.ui.threads.sync_handlers.master_syncer',
        'apps.desktop_app.ui.threads.sync_handlers.pl_syncer',
        'apps.desktop_app.ui.threads.sync_handlers.reconciliation_syncer',
        'apps.desktop_app.ui.threads.sync_handlers.stock_syncer',
        'apps.desktop_app.ui.threads.sync_handlers.voucher_syncer',
        'apps.desktop_app.ui.threads.command_handlers',
        'apps.desktop_app.ui.threads.command_handlers.async_runner',
        'apps.desktop_app.ui.threads.command_handlers.party_command_handler',
        'apps.desktop_app.ui.threads.command_handlers.stock_command_handler',
        'apps.desktop_app.ui.threads.command_handlers.voucher_command_handler',
        'apps.backend',
        'apps.backend.services',
        'apps.backend.services.importer_service',
        'apps.backend.adapters',
        'apps.backend.adapters.tally',
        'apps.backend.adapters.tally.request_builder',
        'apps.backend.adapters.tally.response_parser',
        'apps.backend.adapters.tally.tally_client',
        'apps.backend.adapters.tally.tally_importer',
        'apps.backend.adapters.tally.xml_builders',
        'apps.backend.adapters.tally.xml_builders.common',
        'apps.backend.adapters.tally.xml_builders.group_builder',
        'apps.backend.adapters.tally.xml_builders.ledger_builder',
        'apps.backend.adapters.tally.xml_builders.stock_builder',
        'apps.backend.adapters.tally.xml_builders.voucher_builder',
        'apps.backend.adapters.tally.xml_builders.voucher_type_builder',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        '_cbson',
        'numpy',
        'PIL',
        'Pillow',
        'psycopg2',
        'asyncpg',
        'fastapi',
        'uvicorn',
        'starlette',
        'alembic',
        'sqlalchemy',
        'pymongo',
        'bson',
        'sqlite3',
        'pydantic',
        'pydantic_core',
        'cryptography',
        'bcrypt',
        'nacl',
        'dns',
        'dnspython',
        'pytest',
        'apps.desktop_app.ui.widgets.live_log_viewer',
        'apps.backend.gateway',
        'apps.backend.adapters.tally_adapter',
        'apps.backend.adapters.base',
        'apps.backend.adapters.registry',
        'shared.auth.rate_limiter',
        'shared.auth.password',
        'shared.auth.tokens',
        'shared.response',
        'shared.schemas',
        'shared.mapping',
        'shared.extraction',
        'shared.metadata',
        'shared.health',
        'shared.lifecycle',
        'shared.middleware',
        'PySide6',
        'shiboken6',
        'PyQt5.QtWebEngineCore',
        'PyQt5.QtWebEngineWidgets',
        'PyQt5.QtWebEngine',
        'PyQt5.QtQml',
        'PyQt5.QtQuick',
        'PyQt5.QtQuick3D',
        'PyQt5.QtQuickWidgets',
        'PyQt5.Qt3DCore',
        'PyQt5.QtPdf',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# Strip _cbson and unused Qt binary extensions while preserving opengl32sw.dll for older Windows/RDP UI rendering
_UNUSED_QT_BINS = (
    '_cbson',
    'cbson',
    'qt5quick',
    'qt5qml',
    'qt5pdf',
    'qt5webengine',
    'qt53d',
    'qt6',
)
a.binaries = [
    x for x in a.binaries
    if not any(sub in x[0].lower() or sub in str(x[1]).lower() for sub in _UNUSED_QT_BINS)
]
a.datas = [
    x for x in a.datas
    if not any(
        sub in x[0].lower()
        for sub in ('pyqt5\\qt5\\qml', 'pyqt5/qt5/qml', 'pyside6\\qml', 'pyside6/qml', 'qtwebengine')
    )
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ctrlbooks',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  
    icon=icon_file if os.path.exists(icon_file) else None,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ctrlbooks',
)

