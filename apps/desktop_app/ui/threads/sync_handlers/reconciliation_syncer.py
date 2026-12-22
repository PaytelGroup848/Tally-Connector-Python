"""Pure Cloud + JSON queue pending-command reconciliation."""

from typing import Any, Dict, List, Optional

from shared.auth.cloud_auth_service import cloud_auth_service
from shared.logging_config import get_logger
from shared.repositories.voucher_queue_repository import voucher_queue_repo

logger = get_logger("app.threads.sync_handlers.reconciliation")

_PARTY_CMDS = frozenset({
    "CREATE_PARTY", "CREATE_LEDGER", "CREATE_CUSTOMER", "CREATE_SUPPLIER", "CREATE_VENDOR", "CREATE_BANK",
    "UPDATE_PARTY", "UPDATE_LEDGER", "UPDATE_CUSTOMER", "UPDATE_SUPPLIER", "UPDATE_VENDOR", "UPDATE_BANK", "ALTER_LEDGER",
})
_ITEM_CMDS = frozenset({
    "CREATE_STOCK_ITEM", "CREATE_ITEM", "UPDATE_STOCK_ITEM", "UPDATE_ITEM", "ALTER_STOCK_ITEM",
})
_VOUCHER_CMDS = frozenset({
    "CREATE_VOUCHER", "UPDATE_VOUCHER", "CREATE_RECEIPT", "PAYMENT_RECEIVED",
    "CREATE_PAYMENT", "PAYMENT_MADE", "CREATE_PURCHASE", "CREATE_DEBIT_NOTE",
    "CREATE_CREDIT_NOTE", "CREATE_JOURNAL", "CREATE_CONTRA",
    "CREATE_SALES_ORDER", "CREATE_PURCHASE_ORDER",
})


def _match_command_in_tally(
    cmd_type: str,
    payload: Dict[str, Any],
    ledger_names: set[str],
    stock_names: set[str],
    voucher_nums: set[str],
) -> tuple[bool, Dict[str, Any], str]:
    c_type = str(cmd_type or "").strip().upper()
    if c_type in _PARTY_CMDS:
        p_name = str(
            payload.get("name") or payload.get("partyName") or payload.get("party_name") or payload.get("party_ledger") or ""
        ).strip()
        if p_name and p_name.lower() in ledger_names:
            return True, {"ledgerName": p_name, "partyName": p_name, "status": "SUCCESS", "reconciled": True}, p_name
    elif c_type in _ITEM_CMDS:
        s_name = str(payload.get("itemName") or payload.get("name") or payload.get("item_name") or "").strip()
        if s_name and s_name.lower() in stock_names:
            return True, {"itemName": s_name, "status": "SUCCESS", "reconciled": True}, s_name
    elif c_type in _VOUCHER_CMDS:
        v_num = str(payload.get("voucher_number") or payload.get("voucherNumber") or payload.get("invoiceNumber") or "").strip()
        if v_num and v_num.lower() in voucher_nums:
            return True, {"tallyVoucherNumber": v_num, "status": "SUCCESS", "reconciled": True}, v_num
    return False, {}, ""


def reconcile_pending_commands(
    worker,
    c_name: str,
    org_oid,
    c_oid,
    extracted_ledgers: list,
    extracted_stock_items: list,
    extracted_vouchers: list,
    extracted_voucher_nums: Optional[set[str]] = None,
):
    """
    Inspects local JSON queue and pending Cloud commands. If a queued item or command
    is confirmed as already synced/created in Tally Prime, marks it completed locally
    and notifies Cloud API (/commands/:id/result -> DONE).
    """
    if not (extracted_ledgers or extracted_stock_items or extracted_vouchers or extracted_voucher_nums):
        return None

    try:
        ledger_names = {
            str(l.get("name") if isinstance(l, dict) else l or "").strip().lower()
            for l in extracted_ledgers
            if (l.get("name") if isinstance(l, dict) else l)
        }
        stock_names = {
            str((s.get("name") or s.get("itemName")) if isinstance(s, dict) else s or "").strip().lower()
            for s in extracted_stock_items
            if (isinstance(s, dict) and (s.get("name") or s.get("itemName"))) or (isinstance(s, str) and s.strip())
        }
        voucher_nums = {
            str(v.get("voucher_number") or v.get("voucherNumber") or "").strip().lower()
            for v in extracted_vouchers
            if isinstance(v, dict) and (v.get("voucher_number") or v.get("voucherNumber"))
        }
        if extracted_voucher_nums:
            voucher_nums.update(str(vn).strip().lower() for vn in extracted_voucher_nums if str(vn).strip())

        reconciled_ids: set[str] = set()
        org_str = str(org_oid or "") or getattr(cloud_auth_service, "organization_id", None)

        # 1. Reconcile local JSON pending queue items for this company
        local_pending = voucher_queue_repo.get_pending_vouchers(
            organization_id=org_str,
            company_name=c_name,
        )
        for item in local_pending:
            cmd_id = str(item.get("cmd_id") or "").strip()
            if not cmd_id or cmd_id in reconciled_ids:
                continue
            cmd_type = str(item.get("cmd_type") or "").upper()
            payload = item.get("payload") or {}
            matched, res_payload, ref_val = _match_command_in_tally(
                cmd_type, payload, ledger_names, stock_names, voucher_nums
            )
            if not matched:
                continue

            reconciled_ids.add(cmd_id)
            voucher_queue_repo.mark_voucher_completed(cmd_id, ref_val or None)
            if cloud_auth_service.access_token:
                try:
                    cloud_auth_service.send_command_result(
                        command_id=cmd_id,
                        status="DONE",
                        result=res_payload,
                        error_message=None,
                    )
                except Exception as c_err:
                    logger.debug(f"Cloud command result notification notice: {c_err}")
            logger.info(f"Reconciled queued command #{cmd_id} [{cmd_type}] -> DONE (confirmed in Tally)")

        # 2. Reconcile any un-pulled pending Cloud commands matching this company
        if cloud_auth_service.access_token:
            ok_cmd, _, cloud_cmds = cloud_auth_service.get_pending_commands()
            if ok_cmd and isinstance(cloud_cmds, list):
                c_name_low = str(c_name or "").strip().lower()
                c_oid_str = str(c_oid or "").strip()
                for cmd in cloud_cmds:
                    if not isinstance(cmd, dict):
                        continue
                    cmd_id = str(cmd.get("id") or cmd.get("_id") or cmd.get("commandId") or cmd.get("command_id") or "").strip()
                    if not cmd_id or cmd_id in reconciled_ids:
                        continue
                    payload = cmd.get("payload") or {}
                    cmd_comp = str(
                        cmd.get("companyName") or cmd.get("company_name") or payload.get("companyName") or payload.get("company_name") or ""
                    ).strip().lower()
                    cmd_cid = str(cmd.get("companyId") or cmd.get("company_id") or payload.get("companyId") or payload.get("company_id") or "").strip()
                    if (cmd_comp and c_name_low and cmd_comp != c_name_low) and (not c_oid_str or cmd_cid != c_oid_str):
                        continue
                    if not cmd_comp and c_oid_str and cmd_cid and cmd_cid != c_oid_str:
                        continue

                    cmd_type = str(cmd.get("type") or "").upper()
                    matched, res_payload, ref_val = _match_command_in_tally(
                        cmd_type, payload, ledger_names, stock_names, voucher_nums
                    )
                    if not matched:
                        continue

                    reconciled_ids.add(cmd_id)
                    voucher_queue_repo.mark_voucher_completed(cmd_id, ref_val or None)
                    try:
                        cloud_auth_service.send_command_result(
                            command_id=cmd_id,
                            status="DONE",
                            result=res_payload,
                            error_message=None,
                        )
                    except Exception as c_err:
                        logger.debug(f"Cloud command result notification notice: {c_err}")
                    logger.info(f"Reconciled cloud command #{cmd_id} [{cmd_type}] -> DONE (confirmed in Tally)")
    except Exception as r_err:
        logger.debug(f"Command reconciliation notice: {r_err}")
    return None
