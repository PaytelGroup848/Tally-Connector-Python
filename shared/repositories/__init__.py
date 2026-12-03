"""
CtrlBooks - Repository Data Access Layer Package Index
-------------------------------------------------------------------
Exports all entity repositories lazily via PEP 562 so pure cloud desktop startup
does not eagerly import SQLAlchemy, greenlet, and all ORM models.
"""

from importlib import import_module
from typing import Dict, Tuple

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    "BaseRepository": ("shared.repositories.base", "BaseRepository"),
    "UserRepository": ("shared.repositories.user_repo", "UserRepository"),
    "RoleRepository": ("shared.repositories.user_repo", "RoleRepository"),
    "PermissionRepository": ("shared.repositories.permission_repo", "PermissionRepository"),
    "RolePermissionRepository": ("shared.repositories.permission_repo", "RolePermissionRepository"),
    "DataSourceRepository": ("shared.repositories.connector_repo", "DataSourceRepository"),
    "DestinationRepository": ("shared.repositories.connector_repo", "DestinationRepository"),
    "ConnectorRepository": ("shared.repositories.connector_repo", "ConnectorRepository"),
    "FieldMappingRepository": ("shared.repositories.connector_repo", "FieldMappingRepository"),
    "mask_config_dict": ("shared.repositories.connector_repo", "mask_config_dict"),
    "SyncJobRepository": ("shared.repositories.sync_repo", "SyncJobRepository"),
    "SyncErrorRepository": ("shared.repositories.sync_repo", "SyncErrorRepository"),
    "SyncCheckpointRepository": ("shared.repositories.sync_repo", "SyncCheckpointRepository"),
    "ActivityLogRepository": ("shared.repositories.system_repo", "ActivityLogRepository"),
    "NotificationRepository": ("shared.repositories.system_repo", "NotificationRepository"),
    "SettingsRepository": ("shared.repositories.system_repo", "SettingsRepository"),
    "HealthHistoryRepository": ("shared.repositories.system_repo", "HealthHistoryRepository"),
    "MappingRepository": ("shared.repositories.mapping_repo", "MappingRepository"),
    "mapping_repository": ("shared.repositories.mapping_repo", "mapping_repository"),
    "ExtractionRunRepository": ("shared.repositories.extraction_repo", "ExtractionRunRepository"),
    "extraction_run_repository": ("shared.repositories.extraction_repo", "extraction_run_repository"),
    "ExtractedRecordRepository": ("shared.repositories.storage_repo", "ExtractedRecordRepository"),
    "extracted_record_repository": ("shared.repositories.storage_repo", "extracted_record_repository"),
}

__all__ = list(_LAZY_EXPORTS.keys())


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        mod_path, attr_name = _LAZY_EXPORTS[name]
        mod = import_module(mod_path)
        val = getattr(mod, attr_name)
        globals()[name] = val
        return val
    raise AttributeError(f"module 'shared.repositories' has no attribute {name!r}")
