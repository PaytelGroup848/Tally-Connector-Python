"""Master-sync helpers safely disabled in Pure Cloud mode.

Cloud Backend Limitation:
    The Cloud API (`/api/connector/:id/sync/batch`) supports only LEDGER, STOCK,
    SUPPLIER, CUSTOMER, PL_ACCOUNTS, and VOUCHER records. Previously, these five
    functions wrote exclusively to local MongoDB collections (`groups`, `godowns`,
    `units`, `stock_groups`, `voucher_types`) when `direct_mongo_sync_enabled` was
    True. Until dedicated Cloud backend endpoints exist for these master entities,
    they remain safely disabled as no-op stubs.

Note:
    Outbound 2-way Tally creation (`tally_importer.ensure_group`, `ensure_unit`,
    `ensure_godown`) queries live Tally Prime directly and is unaffected.
"""

from shared.logging_config import get_logger

logger = get_logger("app.threads.sync_handlers.master")
_LOGGED_UNSUPPORTED_NOTICE = False


def _log_cloud_limitation_once(entity_label: str, company_name: str) -> None:
    global _LOGGED_UNSUPPORTED_NOTICE
    if not _LOGGED_UNSUPPORTED_NOTICE:
        _LOGGED_UNSUPPORTED_NOTICE = True
        logger.info(
            f"Master sync skipped for '{entity_label}' ({company_name}): "
            "Cloud /sync/batch API does not support GROUP, GODOWN, UNIT, STOCK_GROUP, or VOUCHER_TYPE entities."
        )


def sync_groups(worker, c_name: str, port: int, now_iso: str, org_oid=None, c_oid=None):
    _log_cloud_limitation_once("GROUP", c_name)
    return None


def sync_godowns(worker, c_name: str, port: int, now_iso: str, org_oid=None, c_oid=None):
    _log_cloud_limitation_once("GODOWN", c_name)
    return None


def sync_units(worker, c_name: str, port: int, now_iso: str, org_oid=None, c_oid=None):
    _log_cloud_limitation_once("UNIT", c_name)
    return None


def sync_stock_groups(worker, c_name: str, port: int, now_iso: str, org_oid=None, c_oid=None):
    _log_cloud_limitation_once("STOCK_GROUP", c_name)
    return None


def sync_voucher_types(worker, c_name: str, port: int, now_iso: str, org_oid=None, c_oid=None):
    _log_cloud_limitation_once("VOUCHER_TYPE", c_name)
    return None
