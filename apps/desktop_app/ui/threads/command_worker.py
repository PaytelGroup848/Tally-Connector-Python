

# pyright: reportGeneralTypeIssues=false
import time
import threading
import os
import platform
from typing import Dict, Any, Optional, List
from datetime import datetime, timezone
from PyQt5.QtCore import QThread, pyqtSignal as Signal
from shared.auth.cloud_auth_service import cloud_auth_service
from shared.logging_config import get_logger
from shared.repositories.activity_history_repository import activity_history_repo
from shared.repositories.voucher_queue_repository import (
    COMMAND_PRIORITY_ITEM,
    COMMAND_PRIORITY_PARTY,
    COMMAND_PRIORITY_VOUCHER,
    get_command_priority,
    voucher_queue_repo,
)
from apps.backend.services.importer_service import ImporterService
from apps.desktop_app.ui.threads.command_handlers import (
    run_async_tally_task,
    execute_voucher_command,
    execute_party_command,
    execute_create_stock_item_command,
    execute_update_stock_item_command,
)

logger = get_logger("app.threads.command_worker")

def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


class RemoteCommandWorker(QThread):
    command_received = Signal(str, str)
    command_processed = Signal(str, str, bool, str, dict)
    config_updated = Signal(dict)

    def __init__(self, poll_interval_seconds: int = 15, parent=None):
        super().__init__(parent)
        from shared.config import get_settings
        self.settings = get_settings()
        self.poll_interval = poll_interval_seconds
        self._is_running = True
        self._stop_event = threading.Event()
        self._exec_lock = threading.Lock()
        self._heartbeat_thread: Optional[threading.Thread] = None
        self.importer_service = ImporterService()
        self.last_heartbeat_time: float = 0.0
        self.heartbeat_interval_seconds: float = 15.0

    def stop(self):
        self._is_running = False
        self._stop_event.set()

    def _heartbeat_loop(self):
        """Dedicated non-blocking heartbeat loop so heavy Tally syncs/commands never push status OFFLINE."""
        logger.info(f"Connector Heartbeat Thread started (Interval: {self.heartbeat_interval_seconds}s)")
        while self._is_running and not self._stop_event.is_set():
            if cloud_auth_service.access_token:
                try:
                    self.last_heartbeat_time = time.time()
                    ok, hb_msg, hb_data = cloud_auth_service.send_heartbeat()
                    if ok:
                        logger.debug(f"Heartbeat sent to cloud: {hb_msg} (Tally: {hb_data.get('tallyConnected')})")
                    else:
                        logger.warning(f"Heartbeat warning: {hb_msg}")
                except Exception as exc:
                    logger.warning(f"Heartbeat cycle error: {exc}")
            self._stop_event.wait(timeout=self.heartbeat_interval_seconds)

    def run(self):
        if not self._is_running or self._stop_event.is_set():
            return
        logger.info(f"Remote Command Worker started (Polling every {self.poll_interval}s)...")

        # Launch dedicated heartbeat thread immediately so cloud never sees transient OFFLINE gaps
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            daemon=True,
            name="CtrlBooksHeartbeatThread",
        )
        self._heartbeat_thread.start()

        if self._is_running and cloud_auth_service.access_token:
            try:
                ok, _, cfg = cloud_auth_service.get_remote_config()
                if ok and isinstance(cfg, dict):
                    self.config_updated.emit(cfg)
            except Exception as exc:
                logger.debug(f"Config fetch error: {exc}")

        while self._is_running and not self._stop_event.is_set():
            if cloud_auth_service.access_token:
                # 1. Remote command polling
                try:
                    self._poll_and_execute_commands()
                except Exception as exc:
                    logger.warning(f"Error in remote command cycle: {exc}")

                # 2. Drain pending voucher queue
                try:
                    self._drain_pending_voucher_queue()
                except Exception as exc:
                    logger.debug(f"Error draining pending queue: {exc}")

            self._stop_event.wait(timeout=self.poll_interval)

        if self._heartbeat_thread and self._heartbeat_thread.is_alive():
            self._heartbeat_thread.join(timeout=1.0)

    def _poll_and_execute_commands(self):
        with self._exec_lock:
            self._poll_and_execute_commands_locked()

    def _poll_and_execute_commands_locked(self):
        ok, msg, commands = cloud_auth_service.get_pending_commands()
        if not ok:
            logger.warning(f"Failed to poll remote commands from Cloud: {msg}")
            return
        if not commands:
            return

        logger.info(f"Received {len(commands)} remote commands from Cloud.")
        curr_org = getattr(cloud_auth_service, "organization_id", None) or (cloud_auth_service.current_user or {}).get("organizationId")
        curr_email = getattr(cloud_auth_service, "email", None) or (cloud_auth_service.current_user or {}).get("email")
        curr_dev = getattr(cloud_auth_service, "device_id", None)
        local_hostname = (os.getenv("COMPUTERNAME", platform.node()) or "").strip().lower()

        # Execute each polled batch in Priority (1=Party -> 2=Item -> 3=Voucher) + FIFO order
        ordered_commands = [
            cmd for _, cmd in sorted(
                enumerate(commands),
                key=lambda pair: (
                    get_command_priority((pair[1] or {}).get("type", "")),
                    str((pair[1] or {}).get("createdAt") or (pair[1] or {}).get("created_at") or ""),
                    pair[0],
                ),
            )
        ]

        for cmd in ordered_commands:
            if not self._is_running:
                break
            raw_cmd_id = cmd.get("id") or cmd.get("_id") or cmd.get("commandId") or cmd.get("command_id")
            if not raw_cmd_id:
                logger.warning("Skipping remote command with missing command ID.")
                continue
            cmd_id = str(raw_cmd_id)
            cmd_type = cmd.get("type", "UNKNOWN")
            payload = cmd.get("payload") or {}

            # Strict Multi-Tenant Isolation
            cmd_org = cmd.get("organizationId") or cmd.get("organization_id") or payload.get("organizationId") or payload.get("organization_id")
            if cmd_org and curr_org and str(cmd_org) != str(curr_org):
                logger.warning(f"Skipping command #{cmd_id}: organizationId mismatch (cmd={cmd_org}, active={curr_org})")
                continue

            cmd_dev = cmd.get("deviceId") or cmd.get("device_id") or payload.get("deviceId") or payload.get("device_id")
            if cmd_dev and curr_dev and str(cmd_dev) != str(curr_dev):
                # Accept web-originated commands, same-host commands, and same-org commands lacking explicit target host
                cmd_dev_name = str(
                    cmd.get("deviceName") or cmd.get("device_name")
                    or payload.get("deviceName") or payload.get("device_name") or ""
                ).strip().lower()
                is_same_host = bool(local_hostname and cmd_dev_name and cmd_dev_name == local_hostname)
                is_web_origin = str(cmd_dev).strip().lower() in ("web", "browser", "portal", "cloud", "all", "none", "", "null", "undefined")
                if not is_same_host and not is_web_origin:
                    if cmd_dev_name:
                        logger.warning(
                            f"Skipping command #{cmd_id}: targeted at different host '{cmd_dev_name}' (local='{local_hostname}', cmd_dev={cmd_dev})"
                        )
                        continue
                    same_org = bool(not cmd_org or not curr_org or str(cmd_org) == str(curr_org))
                    if not same_org:
                        logger.warning(f"Skipping command #{cmd_id}: deviceId mismatch (cmd={cmd_dev}, active={curr_dev})")
                        continue
                    logger.info(
                        f"Accepting same-org command #{cmd_id} with legacy/unlabeled deviceId={cmd_dev} on active device={curr_dev}"
                    )

            cmd_email = cmd.get("email") or cmd.get("userEmail") or payload.get("email") or payload.get("userEmail")
            if cmd_email and curr_email and str(cmd_email).strip().lower() != str(curr_email).strip().lower():
                # Commands returned by GET /commands are already org-scoped on the server;
                # allow web portal teammates / different login emails unless organizationId explicitly mismatched above.
                logger.info(
                    f"Accepting org-scoped command #{cmd_id} from web user '{cmd_email}' on connector '{curr_email}'"
                )

            self.command_received.emit(cmd_id, cmd_type)
            logger.info(f"Processing command #{cmd_id} [{cmd_type}]...")

            success = False
            result_data = {}
            error_msg = None
            error_details = {}
            resolved_company: str = ""
            active_host: str = str(getattr(self.settings, "tally_host", "localhost") or "localhost")
            active_port: int = int(getattr(self.settings, "tally_port", 9000) or 9000)
            amt: float = 0.0
            norm_payload: Dict[str, Any] = dict(payload)

            try:
                comp_id = cmd.get("companyId") or cmd.get("company_id") or payload.get("companyId") or payload.get("company_id")
                raw_comp = (
                    cmd.get("companyName")
                    or cmd.get("company_name")
                    or cmd.get("company")
                    or payload.get("companyName")
                    or payload.get("company_name")
                    or payload.get("company")
                    or payload.get("current_company")
                )
                if raw_comp and str(raw_comp).strip().lower() not in ("none", "null", "undefined", ""):
                    resolved_company = str(raw_comp).strip()

                if not resolved_company and comp_id:
                    try:
                        from shared.cloud.helpers import get_all_local_checkpoints
                        all_cps = get_all_local_checkpoints()
                        for c_key, c_info in all_cps.items():
                            if isinstance(c_info, dict):
                                cand_cid = c_info.get("cloud_company_id") or c_info.get("company_id")
                                if cand_cid and str(cand_cid).strip().lower() == str(comp_id).strip().lower():
                                    resolved_company = str(c_info.get("company_name") or c_key).strip()
                                    break
                    except Exception as exc:
                        logger.debug(f"Local checkpoint company lookup error: {exc}")

                    if not resolved_company and cloud_auth_service.access_token:
                        try:
                            ok_c, c_list = cloud_auth_service.get_cloud_companies()
                            if ok_c and c_list:
                                for item in c_list:
                                    cand_cid = item.get("id") or item.get("_id")
                                    if cand_cid and str(cand_cid).strip().lower() == str(comp_id).strip().lower():
                                        resolved_company = str(item.get("tallyCompanyName") or item.get("companyName") or item.get("name") or "").strip()
                                        break
                        except Exception as exc:
                            logger.debug(f"Cloud companies API lookup error: {exc}")

                if not resolved_company:
                    try:
                        from shared.repositories.company_repository import get_all_company_configs
                        tenant_companies = get_all_company_configs(
                            organization_id=curr_org,
                            device_id=curr_dev,
                            email=curr_email
                        )
                        if tenant_companies:
                            active_comp_found = False
                            try:
                                from shared.connection_config import test_tally_port
                                from shared.tally_lock import is_tally_in_cooldown
                                if not is_tally_in_cooldown(active_host, active_port):
                                    _, open_names, _ = test_tally_port(active_host, active_port)
                                else:
                                    open_names = []
                                if open_names:
                                    open_lower = {str(o).strip().lower() for o in open_names if o}
                                    for tc_item in tenant_companies:
                                        tc_name = str(tc_item.get("company_name") or tc_item.get("name", "")).strip()
                                        if tc_name.lower() in open_lower:
                                            resolved_company = tc_name
                                            active_comp_found = True
                                            break
                            except Exception:
                                pass
                            if not active_comp_found:
                                resolved_company = str(tenant_companies[0].get("company_name") or tenant_companies[0].get("name", "")).strip()
                    except Exception:
                        pass

                raw_amt = (
                    payload.get("amount")
                    if payload.get("amount") is not None
                    else (
                        payload.get("total_amount")
                        if payload.get("total_amount") is not None
                        else (
                            payload.get("totalAmount")
                            if payload.get("totalAmount") is not None
                            else (
                                payload.get("grand_total")
                                if payload.get("grand_total") is not None
                                else (
                                    payload.get("grandTotal")
                                    if payload.get("grandTotal") is not None
                                    else (
                                        payload.get("net_amount")
                                        if payload.get("net_amount") is not None
                                        else payload.get("netAmount")
                                    )
                                )
                            )
                        )
                    )
                )
                try:
                    amt = float(raw_amt) if raw_amt is not None else 0.0
                except (ValueError, TypeError):
                    amt = 0.0

                raw_items_val = (
                    payload.get("items")
                    or payload.get("inventory_entries")
                    or payload.get("inventoryEntries")
                    or payload.get("stock_items")
                    or []
                )
                if isinstance(raw_items_val, dict):
                    items_preview = []
                    for subk in ("source", "destination", "consumption", "production", "items_out", "items_in", "outward", "inward", "items", "rows"):
                        subval = raw_items_val.get(subk)
                        if isinstance(subval, list):
                            items_preview.extend(subval)
                elif isinstance(raw_items_val, list):
                    items_preview = list(raw_items_val)
                else:
                    items_preview = []

                is_pure_inventory = (
                    cmd_type in ("CREATE_STOCK_JOURNAL", "CREATE_PHYSICAL_STOCK", "STOCK_JOURNAL", "PHYSICAL_STOCK")
                    or any(k in str(payload.get("voucher_type") or payload.get("voucherType") or "").lower() for k in ("stock journal", "physical stock"))
                )

                if is_pure_inventory and not items_preview:
                    inv_items = []
                    for extra_key in (
                        "source_items", "sourceItems",
                        "destination_items", "destinationItems",
                        "consumption_items", "consumptionItems",
                        "production_items", "productionItems",
                        "items_out", "itemsOut",
                        "items_in", "itemsIn",
                        "outward_items", "outwardItems",
                        "inward_items", "inwardItems",
                    ):
                        ex_list = payload.get(extra_key)
                        if isinstance(ex_list, list):
                            inv_items.extend(ex_list)
                    if inv_items:
                        items_preview = inv_items

                if is_pure_inventory and amt <= 0.0:
                    raw_items_dict: dict = {}
                    raw_items_v = payload.get("items")
                    if isinstance(raw_items_v, dict):
                        raw_items_dict = dict(raw_items_v)
                    src_calc = 0.0
                    for it_k in ("source_items", "sourceItems", "consumption_items", "consumptionItems", "items_out", "itemsOut", "outward_items", "outwardItems"):
                        for it in (payload.get(it_k) or []):
                            if isinstance(it, dict):
                                try:
                                    q = _safe_float(it.get("quantity") if it.get("quantity") is not None else it.get("qty"))
                                    r = _safe_float(it.get("rate") if it.get("rate") is not None else it.get("price"))
                                    src_calc += _safe_float(it.get("amount") or it.get("taxableValue") or (q * r))
                                except (ValueError, TypeError):
                                    pass
                    for it in (raw_items_dict.get("source") or raw_items_dict.get("consumption") or raw_items_dict.get("items_out") or []):
                        if isinstance(it, dict):
                            try:
                                q = _safe_float(it.get("quantity") if it.get("quantity") is not None else it.get("qty"))
                                r = _safe_float(it.get("rate") if it.get("rate") is not None else it.get("price"))
                                src_calc += _safe_float(it.get("amount") or it.get("taxableValue") or (q * r))
                            except (ValueError, TypeError):
                                pass

                    dest_calc = 0.0
                    for it_k in ("destination_items", "destinationItems", "production_items", "productionItems", "items_in", "itemsIn", "inward_items", "inwardItems"):
                        for it in (payload.get(it_k) or []):
                            if isinstance(it, dict):
                                try:
                                    q = _safe_float(it.get("quantity") if it.get("quantity") is not None else it.get("qty"))
                                    r = _safe_float(it.get("rate") if it.get("rate") is not None else it.get("price"))
                                    dest_calc += _safe_float(it.get("amount") or it.get("taxableValue") or (q * r))
                                except (ValueError, TypeError):
                                    pass
                    for it in (raw_items_dict.get("destination") or raw_items_dict.get("production") or raw_items_dict.get("items_in") or []):
                        if isinstance(it, dict):
                            try:
                                q = _safe_float(it.get("quantity") if it.get("quantity") is not None else it.get("qty"))
                                r = _safe_float(it.get("rate") if it.get("rate") is not None else it.get("price"))
                                dest_calc += _safe_float(it.get("amount") or it.get("taxableValue") or (q * r))
                            except (ValueError, TypeError):
                                pass

                    transfer_amt = max(src_calc, dest_calc)
                    if transfer_amt > 0:
                        amt = round(transfer_amt, 2)

                is_journal_or_contra = not is_pure_inventory and (
                    cmd_type in ("CREATE_JOURNAL", "CREATE_CONTRA")
                    or any(k in str(payload.get("voucher_type") or payload.get("voucherType") or "").lower() for k in ("journal", "contra"))
                )

                if is_journal_or_contra:
                    particulars_check = (
                        payload.get("particulars")
                        or payload.get("ledger_entries")
                        or payload.get("ledgerEntries")
                        or payload.get("debit_particulars")
                        or payload.get("debitParticulars")
                        or payload.get("items")
                    )
                    if isinstance(particulars_check, list) and len(particulars_check) > 0:
                        deb_sum = 0.0
                        cred_sum = 0.0
                        has_leg = False
                        for p in particulars_check:
                            if isinstance(p, dict):
                                try:
                                    p_val = abs(_safe_float(p.get("amount") or p.get("amt")))
                                    p_typ = str(p.get("type") or p.get("entry_type") or "").strip().lower()
                                    if p_typ in ("debit", "dr", "by") or p.get("isDebit") is True or p.get("is_debit") is True:
                                        deb_sum += p_val
                                        has_leg = True
                                    elif p_typ in ("credit", "cr", "to") or p.get("isDebit") is False or p.get("is_debit") is False:
                                        cred_sum += p_val
                                        has_leg = True
                                except (ValueError, TypeError):
                                    pass
                        if has_leg:
                            if deb_sum > 0:
                                amt = round(deb_sum, 2)
                            elif cred_sum > 0:
                                amt = round(cred_sum, 2)

                if not is_journal_or_contra and not is_pure_inventory and amt <= 0.0 and isinstance(items_preview, list):
                    calc_total = 0.0
                    for it in items_preview:
                        if isinstance(it, dict):
                            it_amt = it.get("amount") or it.get("net_amount") or it.get("netAmount") or it.get("total")
                            disc = 0.0
                            raw_disc = it.get("discount") or it.get("discount_pct")
                            if raw_disc is not None:
                                try:
                                    disc = _safe_float(raw_disc)
                                except (ValueError, TypeError):
                                    disc = 0.0
                            if it_amt is not None:
                                try:
                                    val = _safe_float(it_amt)
                                    raw_qty = it.get("quantity") if it.get("quantity") is not None else it.get("qty")
                                    raw_rate = it.get("rate") if it.get("rate") is not None else it.get("price")
                                    q = _safe_float(raw_qty, 0.0)
                                    r = _safe_float(raw_rate, 0.0)
                                    # Only apply discount if it_amt still equals undiscounted gross (q * r); avoid double-discounting Web net amounts
                                    if disc > 0 and not it.get("taxInclusive") and q > 0 and r > 0 and abs(val - round(q * r, 2)) <= 0.05:
                                        val = val - (val * disc / 100.0)
                                    calc_total += val
                                    continue
                                except (ValueError, TypeError):
                                    pass
                            try:
                                raw_qty = it.get("quantity") if it.get("quantity") is not None else it.get("qty")
                                q = _safe_float(raw_qty, 1.0)
                                raw_rate = it.get("rate") if it.get("rate") is not None else it.get("price")
                                r = _safe_float(raw_rate, 0.0)
                                gross = q * r
                                net = gross - (gross * disc / 100.0) if disc > 0 else gross
                                calc_total += net
                            except (ValueError, TypeError):
                                pass
                    if calc_total > 0:
                        amt = round(calc_total, 2)

                if amt <= 0.0:
                    particulars_check = (
                        payload.get("particulars")
                        or payload.get("ledger_entries")
                        or payload.get("ledgerEntries")
                        or payload.get("debit_particulars")
                        or payload.get("debitParticulars")
                    )
                    if isinstance(particulars_check, list):
                        deb_sum = 0.0
                        cred_sum = 0.0
                        for p in particulars_check:
                            if isinstance(p, dict):
                                try:
                                    p_val = abs(_safe_float(p.get("amount") or p.get("amt")))
                                    p_typ = str(p.get("type") or p.get("entry_type") or "").strip().lower()
                                    if p_typ in ("debit", "dr", "by") or p.get("isDebit") is True or p.get("is_debit") is True:
                                        deb_sum += p_val
                                    else:
                                        cred_sum += p_val
                                except (ValueError, TypeError):
                                    pass
                        if deb_sum > 0:
                            amt = round(deb_sum, 2)
                        elif cred_sum > 0:
                            amt = round(cred_sum, 2)

                from shared.connection_config import resolve_active_tally_port
                from shared.tally_lock import is_tally_in_cooldown
                cmd_host = payload.get("host") or payload.get("tally_host") or cmd.get("host") or cmd.get("tally_host")
                cmd_port = payload.get("port") or payload.get("tally_port") or cmd.get("port") or cmd.get("tally_port")
                active_host, active_port = resolve_active_tally_port(preferred_port=cmd_port, preferred_host=cmd_host)

                if cmd_type != "DELETE_VOUCHER" and is_tally_in_cooldown(active_host, active_port):
                    q_payload = dict(payload or {})
                    if resolved_company and not q_payload.get("company_name"):
                        q_payload["company_name"] = resolved_company
                    self._enqueue_command_for_tally(
                        cmd_id=cmd_id,
                        cmd_type=cmd_type,
                        payload=q_payload,
                        target_company=resolved_company,
                        curr_email=curr_email,
                        curr_org=curr_org,
                        reason=f"Tally Prime ({active_host}:{active_port}) is cooling down after a timeout; queued for safe retry.",
                        label=str(q_payload.get("name") or q_payload.get("itemName") or q_payload.get("voucherNumber") or cmd_type),
                    )
                    continue

                if cmd_type in (
                    "CREATE_VOUCHER",
                    "UPDATE_VOUCHER",
                    "CREATE_RECEIPT",
                    "PAYMENT_RECEIVED",
                    "CREATE_PAYMENT",
                    "PAYMENT_MADE",
                    "CREATE_PURCHASE",
                    "CREATE_DEBIT_NOTE",
                    "CREATE_CREDIT_NOTE",
                    "CREATE_JOURNAL",
                    "CREATE_CONTRA",
                    "CREATE_SALES_ORDER",
                    "CREATE_PURCHASE_ORDER",
                    "CREATE_STOCK_JOURNAL",
                    "CREATE_PHYSICAL_STOCK",
                    "STOCK_JOURNAL",
                    "PHYSICAL_STOCK",
                ):
                    if self._defer_if_higher_priority_pending(
                        cmd_id, cmd_type, payload, resolved_company, curr_email, curr_org
                    ):
                        continue
                    norm_payload, success, result_data, error_msg, error_details, should_continue = execute_voucher_command(
                        worker=self,
                        payload=payload,
                        cmd=cmd,
                        cmd_id=cmd_id,
                        cmd_type=cmd_type,
                        comp_id=comp_id,
                        resolved_company=resolved_company,
                        active_host=active_host,
                        active_port=active_port,
                        amt=amt,
                        curr_email=curr_email,
                        curr_org=curr_org,
                    )
                    if should_continue:
                        continue

                elif cmd_type in (
                    "CREATE_LEDGER", "CREATE_PARTY", "CREATE_CUSTOMER", "CREATE_SUPPLIER", "CREATE_VENDOR", "CREATE_BANK",
                    "UPDATE_LEDGER", "UPDATE_PARTY", "UPDATE_CUSTOMER", "UPDATE_SUPPLIER", "UPDATE_VENDOR", "UPDATE_BANK", "ALTER_LEDGER"
                ):
                    norm_payload, success, result_data, error_msg, error_details = execute_party_command(
                        payload=payload,
                        cmd=cmd,
                        cmd_id=cmd_id,
                        cmd_type=cmd_type,
                        comp_id=comp_id,
                        resolved_company=resolved_company,
                        active_host=active_host,
                        active_port=active_port,
                        importer_service=self.importer_service,
                    )
                    if not success and isinstance(result_data, dict) and result_data.get("should_queue"):
                        self._enqueue_command_for_tally(
                            cmd_id=cmd_id,
                            cmd_type=cmd_type,
                            payload=norm_payload,
                            target_company=result_data.get("company") or norm_payload.get("company_name") or resolved_company,
                            curr_email=curr_email,
                            curr_org=curr_org,
                            reason=result_data.get("reason") or error_msg,
                            label=f"Party '{result_data.get('label') or norm_payload.get('name') or 'Ledger'}'",
                        )
                        continue

                elif cmd_type in ("CREATE_STOCK_ITEM", "CREATE_ITEM"):
                    if self._defer_if_higher_priority_pending(
                        cmd_id, cmd_type, payload, resolved_company, curr_email, curr_org
                    ):
                        continue
                    norm_payload, success, result_data, error_msg = execute_create_stock_item_command(
                        payload=payload,
                        cmd=cmd,
                        comp_id=comp_id,
                        resolved_company=resolved_company,
                        active_host=active_host,
                        active_port=active_port,
                        importer_service=self.importer_service,
                    )
                    if not success and isinstance(result_data, dict) and result_data.get("should_queue"):
                        self._enqueue_command_for_tally(
                            cmd_id=cmd_id,
                            cmd_type=cmd_type,
                            payload=norm_payload,
                            target_company=result_data.get("company") or norm_payload.get("company_name") or resolved_company,
                            curr_email=curr_email,
                            curr_org=curr_org,
                            reason=result_data.get("reason") or error_msg,
                            label=f"Item '{result_data.get('label') or norm_payload.get('name') or 'Stock Item'}'",
                        )
                        continue

                elif cmd_type in ("UPDATE_STOCK_ITEM", "UPDATE_ITEM", "ALTER_STOCK_ITEM"):
                    if self._defer_if_higher_priority_pending(
                        cmd_id, cmd_type, payload, resolved_company, curr_email, curr_org
                    ):
                        continue
                    norm_payload, success, result_data, error_msg = execute_update_stock_item_command(
                        payload=payload,
                        comp_id=comp_id,
                        resolved_company=resolved_company,
                        importer_service=self.importer_service,
                        active_host=active_host,
                        active_port=active_port,
                    )
                    if not success and isinstance(result_data, dict) and result_data.get("should_queue"):
                        self._enqueue_command_for_tally(
                            cmd_id=cmd_id,
                            cmd_type=cmd_type,
                            payload=norm_payload,
                            target_company=result_data.get("company") or norm_payload.get("company_name") or resolved_company,
                            curr_email=curr_email,
                            curr_org=curr_org,
                            reason=result_data.get("reason") or error_msg,
                            label=f"Item '{result_data.get('label') or norm_payload.get('name') or 'Stock Item'}'",
                        )
                        continue

                elif cmd_type == "DELETE_VOUCHER":
                    norm_payload = dict(payload)
                    norm_payload["company_name"] = resolved_company
                    success = True
                    result_data = {"status": "DELETED", "voucherNumber": payload.get("voucherNumber")}

                else:
                    norm_payload = dict(payload)
                    norm_payload["company_name"] = resolved_company
                    success = False
                    error_msg = f"Unsupported command type: {cmd_type}"

            except Exception as e:
                success = False
                error_msg = str(e)
                logger.error(f"Failed to execute command #{cmd_id}: {e}")
                if not error_details:
                    err_card_amt: float = 0.0
                    try:
                        if "amt" in locals() and amt is not None:
                            err_card_amt = float(amt)
                    except (ValueError, TypeError):
                        err_card_amt = 0.0

                    error_details = {
                        "voucher_type": cmd_type,
                        "voucher_number": "N/A",
                        "company": resolved_company or "Active Company",
                        "party": "N/A",
                        "amount": err_card_amt,
                        "date": "N/A",
                        "reason": f"Execution Error: {e}",
                        "action": f"Verify that Tally Prime is running on port {active_port if 'active_port' in locals() else 'configured port'} and accessible.",
                        "technical_error": str(e),
                        "cmd_id": cmd_id,
                        "cmd_type": cmd_type
                    }

            try:
                v_type = norm_payload.get("voucher_type", "Sales")
                if "Master" in str(v_type):
                    label_type = str(v_type)
                elif "sale" in str(v_type).lower():
                    label_type = "Sales Bill"
                else:
                    label_type = f"{v_type} Voucher"

                raw_card_amt = norm_payload.get("amount") if norm_payload.get("amount") is not None else (amt if "amt" in locals() and amt is not None else 0.0)
                try:
                    card_amt = float(raw_card_amt) if raw_card_amt is not None else 0.0
                except (ValueError, TypeError):
                    card_amt = 0.0

                activity_history_repo.record_activity({
                    "command_id": cmd_id,
                    "voucher_type": label_type,
                    "party": norm_payload.get("party_ledger") or norm_payload.get("name", "Cash"),
                    "amount": card_amt,
                    "company": norm_payload.get("company_name") or resolved_company,
                    "voucher_date": norm_payload.get("date") or norm_payload.get("voucherDate"),
                    "status": "SUCCESS" if success else "FAILED",
                    "voucher_number": result_data.get("tallyVoucherNumber"),
                    "error": error_msg if not success else None,
                    "organization_id": curr_org or cmd.get("organizationId") or cmd.get("organization_id") or getattr(self.settings, "organization_id", "") or cloud_auth_service.organization_id or "",
                    "user_email": (curr_email or cmd.get("email") or getattr(self.settings, "user_email", "") or cloud_auth_service.email or "").strip().lower(),
                    "device_id": curr_dev or cmd.get("deviceId") or getattr(self.settings, "device_id", "") or cloud_auth_service.device_id or "",
                })
            except Exception as act_err:
                logger.warning(f"Failed to record activity log: {act_err}")

            if not success and error_details:
                reason_str = error_details.get("reason")
                action_str = error_details.get("action")
                if reason_str and action_str:
                    error_msg = f"{reason_str} -> Action: {action_str}"
                elif reason_str:
                    error_msg = reason_str

            status_str = "DONE" if success else "FAILED"
            result_payload = result_data if success else {
                "failed": True,
                "reason": error_details.get("reason"),
                "action": error_details.get("action"),
                "voucherDetails": {
                    "company": error_details.get("company"),
                    "voucherType": error_details.get("voucher_type"),
                    "voucherNumber": error_details.get("voucher_number"),
                    "party": error_details.get("party"),
                    "amount": error_details.get("amount"),
                    "date": error_details.get("date")
                }
            }

            ok_res, res_msg, _ = cloud_auth_service.send_command_result(
                command_id=cmd_id,
                status=status_str,
                result=result_payload,
                error_message=error_msg
            )
            if not ok_res:
                logger.error(f"Failed to report command #{cmd_id} ({status_str}) result to Cloud: {res_msg}")

            self.command_processed.emit(cmd_id, cmd_type, success, error_msg or "Executed successfully", error_details if not success else {})

    def _enqueue_command_for_tally(
        self,
        cmd_id: str,
        cmd_type: str,
        payload: Dict[str, Any],
        target_company: str,
        curr_email: Optional[str],
        curr_org: Optional[str],
        reason: Optional[str],
        label: str = "Command",
    ) -> None:
        q_comp = str(target_company or "").strip()
        q_reason = str(reason or "Tally Prime is offline or company is not opened.")
        voucher_queue_repo.enqueue_pending_voucher(
            cmd_id=cmd_id,
            cmd_type=cmd_type,
            payload=payload,
            target_company=q_comp,
            user_email=curr_email,
            organization_id=str(curr_org or ""),
            reason=q_reason,
        )
        ok_res, res_msg, _ = cloud_auth_service.send_command_result(
            command_id=cmd_id,
            status="WAITING_FOR_TALLY",
            result={
                "status": "QUEUED",
                "company": q_comp,
                "priority": get_command_priority(cmd_type),
                "message": q_reason,
            },
            error_message=q_reason,
        )
        if not ok_res:
            logger.warning(f"Cloud rejected WAITING_FOR_TALLY status for #{cmd_id}: {res_msg}")
        self.command_processed.emit(
            cmd_id,
            cmd_type,
            True,
            f"⏳ {label} queued for '{q_comp}'. Auto-posts in Priority+FIFO order once company opens in Tally.",
            {"should_queue": True, "status": "QUEUED"},
        )

    def _defer_if_higher_priority_pending(
        self,
        cmd_id: str,
        cmd_type: str,
        payload: Dict[str, Any],
        resolved_company: str,
        curr_email: Optional[str],
        curr_org: Optional[str],
    ) -> bool:
        my_prio = get_command_priority(cmd_type)
        if my_prio <= COMMAND_PRIORITY_PARTY:
            return False
        try:
            pending_items = voucher_queue_repo.get_pending_vouchers(
                organization_id=curr_org,
                user_email=curr_email,
            )
        except Exception:
            return False
        if not pending_items:
            return False

        target_lower = str(resolved_company or "").strip().lower()
        blocker = None
        for it in pending_items:
            it_prio = get_command_priority(it.get("cmd_type", ""))
            if it_prio >= my_prio:
                continue
            it_comp = str(it.get("target_company") or "").strip().lower()
            if not it_comp or not target_lower or it_comp == target_lower:
                blocker = it
                break
        if blocker is None:
            return False

        deferred_payload = dict(payload or {})
        if resolved_company and not deferred_payload.get("company_name"):
            deferred_payload["company_name"] = resolved_company
        if not deferred_payload.get("voucher_type") and deferred_payload.get("voucherType"):
            deferred_payload["voucher_type"] = deferred_payload["voucherType"]
        label_name = (
            deferred_payload.get("name")
            or deferred_payload.get("itemName")
            or deferred_payload.get("voucher_number")
            or deferred_payload.get("voucherNumber")
            or cmd_type
        )
        self._enqueue_command_for_tally(
            cmd_id=cmd_id,
            cmd_type=cmd_type,
            payload=deferred_payload,
            target_company=resolved_company,
            curr_email=curr_email,
            curr_org=curr_org,
            reason=f"Waiting behind queued higher-priority command #{blocker.get('cmd_id')}",
            label=str(label_name),
        )
        return True

    def _drain_pending_voucher_queue(self):
        """
        Periodically inspects open companies in Tally Prime and executes any
        queued Party, Stock Item, and Voucher commands in Priority (1->2->3) + FIFO order.
        """
        if not self._exec_lock.acquire(blocking=False):
            return
        try:
            self._drain_pending_voucher_queue_locked()
        finally:
            self._exec_lock.release()

    def _drain_pending_voucher_queue_locked(self):
        curr_org = getattr(cloud_auth_service, "organization_id", None) or (cloud_auth_service.current_user or {}).get("organizationId")
        curr_email = getattr(cloud_auth_service, "email", None) or (cloud_auth_service.current_user or {}).get("email")
        curr_dev = getattr(cloud_auth_service, "device_id", None) or getattr(self.settings, "device_id", "")

        pending_items = voucher_queue_repo.get_pending_vouchers(organization_id=curr_org, user_email=curr_email)
        if not pending_items:
            return

        from shared.connection_config import resolve_active_tally_port
        from shared.tally_lock import is_tally_in_cooldown
        drain_host, drain_port = resolve_active_tally_port()
        if is_tally_in_cooldown(drain_host, drain_port):
            logger.info(
                f"Skipping queued command drain on {drain_host}:{drain_port}: Tally is in post-timeout cooldown."
            )
            return

        try:
            is_online, _, open_companies = run_async_tally_task(
                lambda: self.importer_service.tally_importer.check_tally_company_status(drain_host, drain_port, ""),
                importer_service=self.importer_service,
            )
            if not is_online or not open_companies:
                return

            open_clean = [c.strip().lower() for c in open_companies]
            blocked_companies_lower: set[str] = set()

            for item in pending_items:
                if not self._is_running:
                    break
                target_comp = str(item.get("target_company") or "").strip()
                target_lower = target_comp.lower()
                comp_block_key = target_lower or "__default__"

                if "__default__" in blocked_companies_lower or comp_block_key in blocked_companies_lower:
                    continue

                is_open = not target_comp or any(target_lower == oc or target_lower in oc or oc in target_lower for oc in open_clean)
                if not is_open:
                    continue

                cmd_id = str(item.get("cmd_id") or "")
                if not cmd_id:
                    continue
                payload: dict = dict(item.get("payload") or {})
                payload["host"] = drain_host
                payload["port"] = drain_port
                payload["tally_host"] = drain_host
                payload["tally_port"] = drain_port
                cmd_type = str(item.get("cmd_type", "CREATE_VOUCHER"))
                prio = get_command_priority(cmd_type)
                logger.info(
                    f"Draining queued command #{cmd_id} [{cmd_type}, priority={prio}] for company '{target_comp}' on {drain_host}:{drain_port}..."
                )

                drain_success = False
                should_queue_retry = False
                result_payload: Dict[str, Any] = {}
                err_reason: Optional[str] = None
                err_message: Optional[str] = None
                diag_payload: Dict[str, Any] = {}
                done_ref: str = "SUCCESS"
                toast_msg: str = ""
                act_vtype: str = str(payload.get("voucher_type", "Sales Bill"))
                act_party: str = str(payload.get("party_ledger") or payload.get("name") or "Cash")
                act_payload: Dict[str, Any] = payload

                if prio == COMMAND_PRIORITY_PARTY:
                    act_payload, drain_success, p_res, p_err, p_diag = execute_party_command(
                        payload=payload,
                        cmd=item,
                        cmd_id=cmd_id,
                        cmd_type=cmd_type,
                        comp_id=payload.get("companyId"),
                        resolved_company=target_comp,
                        active_host=drain_host,
                        active_port=drain_port,
                        importer_service=self.importer_service,
                    )
                    act_vtype = str(act_payload.get("voucher_type", "Party Master"))
                    act_party = str(act_payload.get("name") or act_party)
                    if drain_success:
                        result_payload = p_res
                        done_ref = str(p_res.get("tallyExternalId") or act_party or "SUCCESS")
                        toast_msg = f"✅ Party '{act_party}' for '{target_comp}' successfully auto-created in Tally!"
                    elif isinstance(p_res, dict) and p_res.get("should_queue"):
                        should_queue_retry = True
                        err_reason = str(p_res.get("reason") or p_err or "Company not ready")
                    else:
                        err_reason = str(p_err or "Tally rejected party command")
                        err_message = p_err
                        diag_payload = p_diag or {}

                elif prio == COMMAND_PRIORITY_ITEM:
                    if "UPDATE" in cmd_type.upper() or "ALTER" in cmd_type.upper():
                        act_payload, drain_success, s_res, s_err = execute_update_stock_item_command(
                            payload=payload,
                            comp_id=payload.get("companyId"),
                            resolved_company=target_comp,
                            importer_service=self.importer_service,
                            active_host=drain_host,
                            active_port=drain_port,
                        )
                    else:
                        act_payload, drain_success, s_res, s_err = execute_create_stock_item_command(
                            payload=payload,
                            cmd=item,
                            comp_id=payload.get("companyId"),
                            resolved_company=target_comp,
                            active_host=drain_host,
                            active_port=drain_port,
                            importer_service=self.importer_service,
                        )
                    act_vtype = "Stock Item Master"
                    act_party = str(act_payload.get("name") or act_party)
                    if drain_success:
                        result_payload = s_res
                        done_ref = str(s_res.get("tallyExternalId") or act_party or "SUCCESS")
                        toast_msg = f"✅ Item '{act_party}' for '{target_comp}' successfully synced to Tally!"
                    elif isinstance(s_res, dict) and s_res.get("should_queue"):
                        should_queue_retry = True
                        err_reason = str(s_res.get("reason") or s_err or "Company not ready")
                    else:
                        err_reason = str(s_err or "Tally rejected stock item command")
                        err_message = s_err

                else:
                    res = run_async_tally_task(
                        lambda p=payload: self.importer_service.import_voucher(p),
                        importer_service=self.importer_service,
                    )
                    if res.get("status") == "SUCCESS":
                        drain_success = True
                        v_num = str(res.get("voucher_number") or "SUCCESS")
                        v_ext = res.get("tallyExternalId") or res.get("guid") or v_num
                        done_ref = v_num
                        result_payload = {
                            "status": "SUCCESS",
                            "tallyVoucherNumber": v_num,
                            "tallyExternalId": v_ext,
                            "guid": v_ext,
                        }
                        toast_msg = f"✅ Voucher #{v_num} for '{target_comp}' successfully auto-created in Tally!"
                    elif res.get("should_queue"):
                        should_queue_retry = True
                        err_reason = str(res.get("reason", "Company not ready"))
                    else:
                        err_reason = str(res.get("reason", "Tally rejected"))
                        err_message = res.get("error")
                        diag_payload = res.get("diagnostic") or {}

                d_amt: float = 0.0
                try:
                    raw_d_amt = act_payload.get("amount")
                    if raw_d_amt is not None:
                        d_amt = float(raw_d_amt)
                except (ValueError, TypeError):
                    d_amt = 0.0

                if drain_success:
                    voucher_queue_repo.mark_voucher_completed(cmd_id, done_ref)
                    ok_res, res_msg, _ = cloud_auth_service.send_command_result(
                        command_id=cmd_id,
                        status="DONE",
                        result=result_payload,
                        error_message=None,
                    )
                    if not ok_res:
                        logger.error(f"Failed to report drained command #{cmd_id} DONE result to Cloud: {res_msg}")
                    try:
                        activity_history_repo.record_activity({
                            "command_id": cmd_id,
                            "voucher_type": act_vtype,
                            "party": act_party,
                            "amount": d_amt,
                            "company": target_comp,
                            "voucher_date": act_payload.get("date") or act_payload.get("voucherDate"),
                            "status": "SUCCESS",
                            "voucher_number": done_ref,
                            "organization_id": curr_org or getattr(self.settings, "organization_id", "") or cloud_auth_service.organization_id or "",
                            "user_email": (curr_email or getattr(self.settings, "user_email", "") or cloud_auth_service.email or "").strip().lower(),
                            "device_id": curr_dev or getattr(self.settings, "device_id", "") or cloud_auth_service.device_id or "",
                        })
                    except Exception as act_err:
                        logger.warning(f"Drain success activity log failed: {act_err}")

                    self.command_processed.emit(cmd_id, cmd_type, True, toast_msg, {})

                elif should_queue_retry:
                    voucher_queue_repo.mark_voucher_attempt(cmd_id, err_reason or "Company not ready")
                    # Pause lower-priority queued items for this company until this item succeeds
                    blocked_companies_lower.add(comp_block_key)

                else:
                    voucher_queue_repo.mark_voucher_failed(cmd_id, err_reason or "Tally rejected")
                    ok_res, res_msg, _ = cloud_auth_service.send_command_result(
                        command_id=cmd_id,
                        status="FAILED",
                        result={"failed": True, "reason": err_reason},
                        error_message=err_message or err_reason,
                    )
                    if not ok_res:
                        logger.error(f"Failed to report drained command #{cmd_id} FAILED result to Cloud: {res_msg}")
                    try:
                        activity_history_repo.record_activity({
                            "command_id": cmd_id,
                            "voucher_type": act_vtype,
                            "party": act_party,
                            "amount": d_amt,
                            "company": target_comp,
                            "voucher_date": act_payload.get("date") or act_payload.get("voucherDate"),
                            "status": "FAILED",
                            "error": err_reason,
                            "organization_id": curr_org or getattr(self.settings, "organization_id", "") or cloud_auth_service.organization_id or "",
                            "user_email": (curr_email or getattr(self.settings, "user_email", "") or cloud_auth_service.email or "").strip().lower(),
                            "device_id": curr_dev or getattr(self.settings, "device_id", "") or cloud_auth_service.device_id or "",
                        })
                    except Exception as act_err:
                        logger.warning(f"Drain failure activity log failed: {act_err}")

                    self.command_processed.emit(
                        cmd_id,
                        cmd_type,
                        False,
                        f"Tally rejected command for {target_comp}: {err_reason}",
                        diag_payload,
                    )
        except Exception as drain_err:
            logger.warning(f"Queue drain error: {drain_err}")

