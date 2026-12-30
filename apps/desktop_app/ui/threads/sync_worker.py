# pyright: reportArgumentType=false

import time

import uuid

from typing import List, Dict, Any, Tuple, Optional

from datetime import datetime, timezone

from PyQt5.QtCore import QThread, pyqtSignal as Signal

from shared.repositories.company_repository import (
    get_all_company_configs,
    upsert_company_config,
    is_company_sync_enabled,
    is_company_hidden_from_dashboard,
)

from shared.logging_config import get_logger

from shared.auth.cloud_auth_service import cloud_auth_service

from apps.backend.adapters.tally.tally_client import TallyClient

from apps.backend.adapters.tally.request_builder import build_company_list_xml

from apps.backend.adapters.tally.response_parser import parse_company_list

from apps.desktop_app.ui.threads.sync_handlers import (

    chunk_list,

    safe_bulk_write,

    sync_groups,

    sync_godowns,

    sync_units,

    sync_stock_groups,

    sync_voucher_types,

    sync_ledgers,

    sync_stock_items,

    sync_vouchers,

    push_cloud_sync,

    CloudSyncSession,

    reconcile_pending_commands,

)



logger = get_logger("app.threads.sync_worker")


# Per-company monotonic timestamp of last full Master/Ledger/Stock/P&L extraction
# so idle periodic auto-sync ticks do not hammer Tally with redundant heavy XML reports every 60s.
_LAST_FULL_MASTER_SYNC_AT: Dict[str, float] = {}
PERIODIC_MASTER_REFRESH_SECONDS = 1800.0
LOW_RAM_PERIODIC_MASTER_REFRESH_SECONDS = 3600.0


def _get_periodic_master_refresh_seconds() -> float:
    try:
        from shared.connection_config import is_low_ram_system
        if is_low_ram_system():
            return max(PERIODIC_MASTER_REFRESH_SECONDS, LOW_RAM_PERIODIC_MASTER_REFRESH_SECONDS)
    except Exception:
        pass
    return PERIODIC_MASTER_REFRESH_SECONDS


def clear_periodic_master_sync_cache() -> None:
    """Clears periodic master-sync throttle cache (e.g. on logout)."""
    _LAST_FULL_MASTER_SYNC_AT.clear()


__all__ = ["chunk_list", "safe_bulk_write", "BackgroundSyncWorker", "clear_periodic_master_sync_cache"]



def find_matching_tally_company(

    target_name: str,

    open_companies: List[Dict[str, Any]]

) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:

    """

    Identifies the open Tally company matching target_name.

    1. Exact match (case-insensitive & stripped).

    2. If no exact match, normalized match (ignoring whitespace and punctuation).

    Returns (matched_company_dict, error_message).

    If ambiguous (multiple open companies match under normalization), returns (None, error_message).

    If no match, returns (None, None).

    """

    if not open_companies:

        return None, "No companies are currently open in Tally Prime."



    clean_target = (target_name or "").strip()

    target_lower = clean_target.lower()



    # 1. Exact match (case-insensitive & whitespace-trimmed)

    exact_matches = [

        oc for oc in open_companies

        if str(oc.get("name") or "").strip().lower() == target_lower

    ]

    if len(exact_matches) == 1:

        return exact_matches[0], None

    elif len(exact_matches) > 1:

        names = [str(oc.get("name") or "") for oc in exact_matches]

        return None, f"Ambiguous company match: Multiple exact open companies in Tally match '{clean_target}': {names}"



    # 2. Normalized match (punctuation and whitespace tolerant)

    import re

    def _norm(s: str) -> str:

        return re.sub(r'[\s\.\(\)\-_]+', '', s or "").lower()



    norm_target = _norm(clean_target)

    if not norm_target:

        return None, f"Invalid target company name: '{clean_target}'"



    norm_matches = [

        oc for oc in open_companies

        if _norm(str(oc.get("name") or "")) == norm_target

    ]

    if len(norm_matches) == 1:

        return norm_matches[0], None

    elif len(norm_matches) > 1:

        names = [str(oc.get("name") or "") for oc in norm_matches]

        return None, f"Ambiguous company match: Multiple open companies in Tally match '{clean_target}': {names}"



    return None, None





class BackgroundSyncWorker(QThread):

    progress_changed = Signal(int, str)

    company_synced = Signal(str, dict)

    sync_completed = Signal(str)

    sync_failed = Signal(str)



    def __init__(self, target_company: str = "", source: str = "TALLY", is_full_sync: bool = False, is_periodic: bool = False, from_date: Optional[str] = None, to_date: Optional[str] = None, parent=None):

        super().__init__(parent)

        self.target_company = target_company

        self.source = source.upper()

        self.is_full_sync = is_full_sync

        self.is_periodic = is_periodic

        self.from_date = from_date

        self.to_date = to_date

        self._is_cancelled = False

        self.tally_client = TallyClient(connect_timeout=5.0, read_timeout=120.0)

        self.tally_host = "127.0.0.1"

        self.tally_port = 9000



    def cancel(self):

        self._is_cancelled = True



    def _discover_tally_ports(self) -> int:

        from shared.connection_config import resolve_active_tally_port
        from shared.tally_lock import record_active_tally_target

        active_host, active_port = resolve_active_tally_port()

        self.tally_host = active_host

        self.tally_port = active_port

        record_active_tally_target(active_host, active_port)

        return active_port



    def _get_open_tally_companies(self, port: int) -> List[Dict[str, Any]]:

        try:

            ok, code, text, _ = self.tally_client.send_xml_request(self.tally_host, port, build_company_list_xml(), timeout=3.0)

            if ok and code == 200:

                return parse_company_list(text)

        except Exception as exc:

            logger.debug(f"Direct Tally company list probe failed: {exc}")

        return []



    def _resolve_ids(self, c_name: str) -> Tuple[Optional[Any], Optional[Any]]:
        return None, None





    def _sync_groups(self, c_name: str, port: int, now_iso: str, org_oid, c_oid):

        return sync_groups(self, c_name, port, now_iso, org_oid, c_oid)



    def _sync_godowns(self, c_name: str, port: int, now_iso: str, org_oid, c_oid):

        return sync_godowns(self, c_name, port, now_iso, org_oid, c_oid)



    def _sync_units(self, c_name: str, port: int, now_iso: str, org_oid, c_oid):

        return sync_units(self, c_name, port, now_iso, org_oid, c_oid)



    def _sync_stock_groups(self, c_name: str, port: int, now_iso: str, org_oid, c_oid):

        return sync_stock_groups(self, c_name, port, now_iso, org_oid, c_oid)



    def _sync_voucher_types(self, c_name: str, port: int, now_iso: str, org_oid, c_oid):

        return sync_voucher_types(self, c_name, port, now_iso, org_oid, c_oid)



    def _sync_ledgers(self, c_name: str, port: int, now_iso: str, now_dt: datetime, org_oid, c_oid) -> Tuple[List[Dict[str, Any]], int]:

        return sync_ledgers(self, c_name, port, now_iso, now_dt, org_oid, c_oid)



    def _sync_stock_items(self, c_name: str, port: int, now_iso: str, org_oid, c_oid) -> Tuple[List[Dict[str, Any]], int]:

        return sync_stock_items(self, c_name, port, now_iso, org_oid, c_oid)



    def _sync_vouchers(

        self,

        c_name: str,

        port: int,

        now_iso: str,

        org_oid,

        c_oid,

        from_alter_id: Optional[int] = None,

        base_pct: int = 0,

        idx: int = 1,

        total_companies: int = 1,

        from_date: Optional[str] = None,

        to_date: Optional[str] = None,

        on_chunk=None,

        out_status: Optional[Dict[str, Any]] = None,

    ) -> Tuple[List[Dict[str, Any]], int]:

        kwargs: Dict[str, Any] = {
            "from_alter_id": from_alter_id,
            "base_pct": base_pct,
            "idx": idx,
            "total_companies": total_companies,
            "from_date": from_date or self.from_date,
            "to_date": to_date or self.to_date,
        }
        if on_chunk is not None:
            kwargs["on_chunk"] = on_chunk
        if out_status is not None:
            kwargs["out_status"] = out_status
        return sync_vouchers(
            self,
            c_name,
            port,
            now_iso,
            org_oid,
            c_oid,
            **kwargs,
        )



    def _push_cloud_sync(

        self,

        c_name: str,

        c_guid: str,

        extracted_ledgers: list,

        extracted_stock_items: list,

        extracted_vouchers: list,

        last_alter_id: int,

        base_pct: int,

        idx: int,

        total_companies: int,

        is_incremental: bool = False,

        company_id: Optional[str] = None,

        start_date: Optional[str] = None,

        end_date: Optional[str] = None,

        is_full_replace: Optional[bool] = None,

        extracted_pl_accounts: Optional[list] = None

    ) -> Tuple[bool, str]:

        return push_cloud_sync(

            self,

            c_name,

            c_guid,

            extracted_ledgers,

            extracted_stock_items,

            extracted_vouchers,

            last_alter_id,

            base_pct,

            idx,

            total_companies,

            is_incremental=is_incremental,

            company_id=company_id,

            start_date=start_date,

            end_date=end_date,

            is_full_replace=is_full_replace,

            extracted_pl_accounts=extracted_pl_accounts

        )

    def _sync_pl_accounts(
        self,
        c_name: str,
        port: int,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        from apps.desktop_app.ui.threads.sync_handlers.pl_syncer import sync_pl_accounts
        return sync_pl_accounts(
            self.tally_client,
            self.tally_host,
            port,
            c_name,
            from_date=from_date,
            to_date=to_date
        )





    def _reconcile_pending_commands(

        self,

        c_name: str,

        org_oid,

        c_oid,

        extracted_ledgers: list,

        extracted_stock_items: list,

        extracted_vouchers: list,

        extracted_voucher_nums: Optional[set] = None,

    ):

        if extracted_voucher_nums is not None:
            return reconcile_pending_commands(
                self,
                c_name,
                org_oid,
                c_oid,
                extracted_ledgers,
                extracted_stock_items,
                extracted_vouchers,
                extracted_voucher_nums=extracted_voucher_nums,
            )
        return reconcile_pending_commands(
            self,
            c_name,
            org_oid,
            c_oid,
            extracted_ledgers,
            extracted_stock_items,
            extracted_vouchers,
        )



    def _sync_single_company(

        self,

        comp: Dict[str, Any],

        idx: int,

        total_companies: int,

        tally_port: int,

        open_companies: List[Dict[str, Any]]

    ) -> Tuple[bool, str]:

        c_name: str = str(comp.get("company_name") or "")

        c_guid: str = str(comp.get("company_guid") or "")

        cloud_cid: Optional[str] = comp.get("cloud_company_id") or comp.get("id")

        if (getattr(self, "is_periodic", False) or not self.target_company) and (
            comp.get("is_sync_enabled") is False
            or is_company_hidden_from_dashboard(c_name, cloud_company_id=str(cloud_cid or ""))
            or ("is_sync_enabled" not in comp and not is_company_sync_enabled(self.source, c_name))
        ):
            logger.info(f"Skipping sync for '{c_name}': sync is disabled or company is hidden.")
            return False, ""
        local_cp: Optional[Dict[str, Any]] = None

        if not cloud_cid or not isinstance(cloud_cid, str) or len(str(cloud_cid).strip()) != 24:

            from shared.cloud.helpers import get_local_checkpoint

            local_cp = get_local_checkpoint(c_name)

            if local_cp and local_cp.get("cloud_company_id"):

                cloud_cid = str(local_cp["cloud_company_id"]).strip()

        base_pct = int(((idx - 1) / total_companies) * 100)



        self.progress_changed.emit(base_pct + 10, f"[{idx}/{total_companies}] Checking Tally Prime for '{c_name}'...")

        matched_oc, match_err = find_matching_tally_company(c_name, open_companies)

        if not matched_oc and not match_err:

            open_companies = self._get_open_tally_companies(tally_port)

            matched_oc, match_err = find_matching_tally_company(c_name, open_companies)



        if match_err:

            logger.warning(f"Sync validation error for '{c_name}': {match_err}")

            self.progress_changed.emit(base_pct + 15, f"⚠️ '{c_name}': {match_err}")

            return False, f"{c_name}: {match_err}"



        if not matched_oc:

            val_error = f"Target company '{c_name}' is not currently open in Tally Prime." if open_companies else f"Tally Prime is offline. Ensure Tally is running on Port {tally_port}."

            logger.warning(f"Sync validation failed for '{c_name}': {val_error}")

            self.progress_changed.emit(base_pct + 15, f"⚠️ '{c_name}': {val_error}")

            return False, f"{c_name}: {val_error}"



        # Exact original open company name in Tally (strictly used for Tally XML queries)

        tally_c_name: str = str(matched_oc.get("name") or "").strip() or c_name

        if matched_oc.get("guid"):

            c_guid = str(matched_oc.get("guid") or "")



        if not c_guid or len(c_guid) < 16 or c_guid.lower() in ("none", "null", "undefined"):

            import uuid

            c_guid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"ctrlbooks.tally.{c_name.strip().lower()}"))

        org_oid, c_oid = self._resolve_ids(c_name)

        now_iso = datetime.now(timezone.utc).isoformat()

        now_dt = datetime.now(timezone.utc)

        # Always load local checkpoint before incremental/date-change checks so date-range wipe detection never hits UnboundLocalError
        from shared.cloud.helpers import (
            get_local_checkpoint,
            get_company_sync_dates,
            format_tally_date,
            normalize_sync_date_range,
            get_voucher_checkpoint_for_range,
        )
        local_cp = (
            get_local_checkpoint(cloud_cid or c_name)
            or get_local_checkpoint(c_name)
            or get_local_checkpoint(tally_c_name)
            or local_cp
        )

        comp_from_date = self.from_date
        comp_to_date = self.to_date
        is_date_filtered = False
        if not comp_from_date or not comp_to_date:
            f_d, t_d, is_c = get_company_sync_dates(cloud_cid or c_name)
            if not is_c and tally_c_name != c_name:
                f_d, t_d, is_c = get_company_sync_dates(tally_c_name)
            if is_c and f_d and t_d:
                comp_from_date = f_d
                comp_to_date = t_d
                is_date_filtered = True
        else:
            is_date_filtered = True

        norm_comp_from, norm_comp_to, _ = normalize_sync_date_range(comp_from_date, comp_to_date)
        fmt_comp_from = None if norm_comp_from == "ALL" else norm_comp_from
        fmt_comp_to = None if norm_comp_to == "ALL" else norm_comp_to

        # Resolve per-date-range voucher checkpoint & normalized date-change status
        # Never reuse a checkpoint from a different FY or UNSET range.
        range_cp_alter_id, is_date_changed, _ = get_voucher_checkpoint_for_range(
            local_cp, comp_from_date, comp_to_date
        )

        from_alter_id: Optional[int] = None
        if not self.is_full_sync and not is_date_changed:
            from_alter_id = range_cp_alter_id

        if is_date_changed:
            last_synced_from = local_cp.get("last_synced_from_date") if local_cp else None
            last_synced_to = local_cp.get("last_synced_to_date") if local_cp else None
            logger.info(
                f"Sync date range changed for '{c_name}' ({last_synced_from}..{last_synced_to} -> "
                f"{norm_comp_from}..{norm_comp_to}). Forcing INITIAL sync with full replace."
            )
            from_alter_id = None

        comp_throttle_key = c_name.strip().lower()
        is_idle_periodic_mode = bool(getattr(self, "is_periodic", False) and not self.is_full_sync and not is_date_changed)
        is_incremental = bool(from_alter_id and from_alter_id > 0 and not is_date_changed)
        is_full_replace = not is_incremental

        use_streaming = ("_sync_vouchers" not in self.__dict__) and ("_push_cloud_sync" not in self.__dict__)

        extracted_ledgers: List[Dict[str, Any]] = []
        max_ledger_alter = 0
        extracted_stock_items: List[Dict[str, Any]] = []
        max_stock_alter = 0
        extracted_vouchers: List[Dict[str, Any]] = []
        max_voucher_alter = 0
        extracted_pl_accounts: List[Dict[str, Any]] = []
        skipped_heavy_masters = False

        if use_streaming:
            v_status: Dict[str, Any] = {}
            total_ledger_count = 0
            total_item_count = 0
            total_voucher_count = 0
            reconcile_ledger_names: List[str] = []
            reconcile_stock_names: List[str] = []
            reconcile_voucher_nums: set = set()
            session = CloudSyncSession(
                worker=self,
                c_name=c_name,
                c_guid=c_guid,
                base_pct=base_pct,
                idx=idx,
                total_companies=total_companies,
                is_incremental=is_incremental,
                company_id=cloud_cid,
                start_date=fmt_comp_from,
                end_date=fmt_comp_to,
                is_full_replace=is_full_replace,
            )

            def _cleanup_and_abort(err_text: str, send_failed: bool = True) -> Tuple[bool, str]:
                extracted_ledgers.clear()
                extracted_stock_items.clear()
                extracted_pl_accounts.clear()
                session.abort(err_text, send_failed_complete=send_failed)
                from shared.memory_trim import trim_process_memory
                trim_process_memory(empty_working_set=True)
                self.progress_changed.emit(base_pct + 95, f"⚠️ '{c_name}': {err_text}")
                return False, f"{c_name}: {err_text}"

            if is_idle_periodic_mode:
                last_master_ts = _LAST_FULL_MASTER_SYNC_AT.get(comp_throttle_key, 0.0)
                masters_cooldown_elapsed = (time.monotonic() - last_master_ts) >= _get_periodic_master_refresh_seconds()
                masters_pushed = {"done": False, "failed": False, "err": ""}
                masters_skipped_in_periodic = False

                def _prepare_periodic_session_and_masters() -> bool:
                    nonlocal max_ledger_alter, max_stock_alter, total_ledger_count, total_item_count, masters_skipped_in_periodic
                    if masters_pushed["done"]:
                        return not masters_pushed["failed"]
                    masters_pushed["done"] = True
                    # For incremental periodic ticks inside the master refresh cooldown, push only delta vouchers
                    # instead of stalling Tally with full un-chunked Ledger, StockItem, and P&L extractions.
                    if is_incremental and not masters_cooldown_elapsed:
                        masters_skipped_in_periodic = True
                        ok_start, err_start = session.ensure_started(
                            last_alter_id=from_alter_id or 0,
                        )
                        if not ok_start:
                            masters_pushed["failed"] = True
                            masters_pushed["err"] = err_start
                            return False
                        return True
                    self.progress_changed.emit(base_pct + 50, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Masters & Balances...")
                    self._sync_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                    self._sync_godowns(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                    self._sync_units(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                    self._sync_stock_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                    self._sync_voucher_types(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                    if self._is_cancelled:
                        masters_pushed["failed"] = True
                        masters_pushed["err"] = "Cancelled"
                        return False
                    l_list, m_l = self._sync_ledgers(tally_c_name, tally_port, now_iso, now_dt, org_oid, c_oid)
                    if self._is_cancelled:
                        masters_pushed["failed"] = True
                        masters_pushed["err"] = "Cancelled"
                        return False
                    s_list, m_s = self._sync_stock_items(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                    if self._is_cancelled:
                        masters_pushed["failed"] = True
                        masters_pushed["err"] = "Cancelled"
                        return False
                    pl_list = self._sync_pl_accounts(
                        tally_c_name, tally_port, from_date=comp_from_date, to_date=comp_to_date
                    )
                    _LAST_FULL_MASTER_SYNC_AT[comp_throttle_key] = time.monotonic()

                    max_ledger_alter = m_l
                    max_stock_alter = m_s
                    total_ledger_count = len(l_list)
                    total_item_count = len(s_list)
                    reconcile_ledger_names.extend(
                        str(l.get("name") or "") for l in l_list if isinstance(l, dict) and l.get("name")
                    )
                    reconcile_stock_names.extend(
                        str(s.get("name") or s.get("itemName") or "")
                        for s in s_list
                        if isinstance(s, dict) and (s.get("name") or s.get("itemName"))
                    )
                    session.update_pl_context(pl_list, l_list)
                    ok_start, err_start = session.ensure_started(
                        total_ledgers=total_ledger_count,
                        total_stock=total_item_count,
                        last_alter_id=max(max_ledger_alter, max_stock_alter, from_alter_id or 0),
                    )
                    if not ok_start:
                        l_list.clear()
                        s_list.clear()
                        pl_list.clear()
                        masters_pushed["failed"] = True
                        masters_pushed["err"] = err_start
                        return False
                    ok_l = session.add_ledgers(l_list)
                    l_list.clear()
                    ok_s = ok_l and session.add_stock_items(s_list)
                    s_list.clear()
                    pl_list.clear()
                    if not ok_s:
                        masters_pushed["failed"] = True
                        masters_pushed["err"] = (
                            "Sync cancelled by user" if self._is_cancelled else "; ".join(session.failed_batches[:2]) or "Batch push failed"
                        )
                        return False
                    return True

                def _on_periodic_chunk(v_chunk: List[Dict[str, Any]]) -> bool:
                    if not _prepare_periodic_session_and_masters():
                        return False
                    return session.add_vouchers(v_chunk)

                sync_label = f"Delta > {from_alter_id}" if from_alter_id else "Full"
                self.progress_changed.emit(base_pct + 40, f"[{idx}/{total_companies}] Checking '{tally_c_name}' Vouchers ({sync_label})...")
                _, max_voucher_alter = self._sync_vouchers(
                    tally_c_name, tally_port, now_iso, org_oid, c_oid,
                    from_alter_id=from_alter_id, base_pct=base_pct, idx=idx, total_companies=total_companies,
                    from_date=comp_from_date, to_date=comp_to_date,
                    on_chunk=_on_periodic_chunk,
                    out_status=v_status,
                )
                if self._is_cancelled or v_status.get("cancelled"):
                    session.abort("Cancelled", send_failed_complete=False)
                    return False, "Cancelled"
                if not v_status.get("ok"):
                    return _cleanup_and_abort(masters_pushed.get("err") or session.last_error or v_status.get("error") or "Voucher extraction failed")

                total_voucher_count = int(v_status.get("voucher_count") or 0)
                reconcile_voucher_nums = set(v_status.get("voucher_nums") or ())
                max_voucher_alter = int(v_status.get("watermark") or 0)

                if total_voucher_count == 0 and not masters_pushed["done"]:
                    if masters_cooldown_elapsed or not is_incremental:
                        if not _prepare_periodic_session_and_masters():
                            if self._is_cancelled:
                                session.abort("Cancelled", send_failed_complete=False)
                                return False, "Cancelled"
                            return _cleanup_and_abort(masters_pushed.get("err") or "Cloud push failed")
                    else:
                        skipped_heavy_masters = True

                last_alter_id = max(max_ledger_alter, max_stock_alter, max_voucher_alter, from_alter_id or 0)
                if skipped_heavy_masters and total_voucher_count == 0:
                    if max_voucher_alter > (from_alter_id or 0):
                        if self._is_cancelled:
                            return False, "Cancelled"
                        from shared.cloud.helpers import set_local_checkpoint
                        set_local_checkpoint(
                            company_key=cloud_cid or c_name,
                            last_alter_id=last_alter_id,
                            last_voucher_alter_id=max_voucher_alter,
                            status="SYNCED",
                            company_name=c_name,
                            cloud_company_id=str(cloud_cid) if cloud_cid else "",
                            last_synced_from_date=norm_comp_from,
                            last_synced_to_date=norm_comp_to,
                            exact_voucher_alter=True,
                        )
                    return True, ""

                push_ok, push_msg = session.finish(last_alter_id=last_alter_id)
                if not push_ok:
                    return _cleanup_and_abort(push_msg, send_failed=False)
            else:
                self.progress_changed.emit(base_pct + 16, f"[{idx}/{total_companies}] Extracting Groups...")
                self._sync_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self.progress_changed.emit(base_pct + 18, f"[{idx}/{total_companies}] Extracting Godowns...")
                self._sync_godowns(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self.progress_changed.emit(base_pct + 20, f"[{idx}/{total_companies}] Extracting Units of Measure...")
                self._sync_units(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self._sync_stock_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self.progress_changed.emit(base_pct + 22, f"[{idx}/{total_companies}] Extracting Voucher Types...")
                self._sync_voucher_types(tally_c_name, tally_port, now_iso, org_oid, c_oid)

                if self._is_cancelled:
                    return False, "Cancelled"

                self.progress_changed.emit(base_pct + 25, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Ledgers & Accounts...")
                extracted_ledgers, max_ledger_alter = self._sync_ledgers(tally_c_name, tally_port, now_iso, now_dt, org_oid, c_oid)
                if self._is_cancelled:
                    extracted_ledgers.clear()
                    return False, "Cancelled"

                self.progress_changed.emit(base_pct + 45, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Stock Items & Inventory...")
                extracted_stock_items, max_stock_alter = self._sync_stock_items(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                if self._is_cancelled:
                    extracted_ledgers.clear()
                    extracted_stock_items.clear()
                    return False, "Cancelled"

                self.progress_changed.emit(base_pct + 55, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Profit & Loss Accounts...")
                extracted_pl_accounts = self._sync_pl_accounts(
                    tally_c_name, tally_port, from_date=comp_from_date, to_date=comp_to_date
                )
                if self._is_cancelled:
                    extracted_ledgers.clear()
                    extracted_stock_items.clear()
                    extracted_pl_accounts.clear()
                    return False, "Cancelled"
                _LAST_FULL_MASTER_SYNC_AT[comp_throttle_key] = time.monotonic()

                total_ledger_count = len(extracted_ledgers)
                total_item_count = len(extracted_stock_items)
                reconcile_ledger_names.extend(
                    str(l.get("name") or "") for l in extracted_ledgers if isinstance(l, dict) and l.get("name")
                )
                reconcile_stock_names.extend(
                    str(s.get("name") or s.get("itemName") or "")
                    for s in extracted_stock_items
                    if isinstance(s, dict) and (s.get("name") or s.get("itemName"))
                )

                session.update_pl_context(extracted_pl_accounts, extracted_ledgers)
                if not is_incremental or total_ledger_count > 0 or total_item_count > 0:
                    ok_start, err_start = session.ensure_started(
                        total_ledgers=total_ledger_count,
                        total_stock=total_item_count,
                        last_alter_id=max(max_ledger_alter, max_stock_alter, from_alter_id or 0),
                    )
                    if not ok_start:
                        return _cleanup_and_abort(err_start, send_failed=False)

                if not session.add_ledgers(extracted_ledgers):
                    extracted_ledgers.clear()
                    extracted_stock_items.clear()
                    extracted_pl_accounts.clear()
                    if self._is_cancelled:
                        return False, "Cancelled"
                    return _cleanup_and_abort("; ".join(session.failed_batches[:2]) or "Ledger push failed")
                extracted_ledgers.clear()

                if not session.add_stock_items(extracted_stock_items):
                    extracted_stock_items.clear()
                    extracted_pl_accounts.clear()
                    if self._is_cancelled:
                        return False, "Cancelled"
                    return _cleanup_and_abort("; ".join(session.failed_batches[:2]) or "Stock push failed")
                extracted_stock_items.clear()
                extracted_pl_accounts.clear()
                from shared.memory_trim import trim_process_memory
                trim_process_memory(empty_working_set=True)

                sync_label = f"Delta > {from_alter_id}" if from_alter_id else "Full"
                self.progress_changed.emit(base_pct + 60, f"[{idx}/{total_companies}] Streaming '{tally_c_name}' Vouchers ({sync_label})...")
                _, max_voucher_alter = self._sync_vouchers(
                    tally_c_name, tally_port, now_iso, org_oid, c_oid,
                    from_alter_id=from_alter_id, base_pct=base_pct, idx=idx, total_companies=total_companies,
                    from_date=comp_from_date, to_date=comp_to_date,
                    on_chunk=session.add_vouchers,
                    out_status=v_status,
                )
                if self._is_cancelled or v_status.get("cancelled"):
                    session.abort("Cancelled", send_failed_complete=False)
                    return False, "Cancelled"
                if not v_status.get("ok"):
                    return _cleanup_and_abort(session.last_error or v_status.get("error") or "Voucher extraction failed")

                total_voucher_count = int(v_status.get("voucher_count") or 0)
                reconcile_voucher_nums = set(v_status.get("voucher_nums") or ())
                max_voucher_alter = int(v_status.get("watermark") or 0)
                last_alter_id = max(max_ledger_alter, max_stock_alter, max_voucher_alter, from_alter_id or 0)

                push_ok, push_msg = session.finish(last_alter_id=last_alter_id)
                if not push_ok:
                    return _cleanup_and_abort(push_msg, send_failed=False)

            self._reconcile_pending_commands(
                c_name,
                org_oid,
                c_oid,
                reconcile_ledger_names,
                reconcile_stock_names,
                [],
                extracted_voucher_nums=reconcile_voucher_nums,
            )
            reconcile_ledger_names.clear()
            reconcile_stock_names.clear()
            reconcile_voucher_nums.clear()

            if not is_date_filtered:
                try:
                    from apps.desktop_app.ui.threads.company_fetch_worker import fetch_tally_company_statistics
                    t_stats = fetch_tally_company_statistics(tally_c_name, host=self.tally_host, port=tally_port, timeout=2.0)
                    if t_stats and isinstance(t_stats, dict):
                        if t_stats.get("vouchers") is not None and t_stats["vouchers"] > 0:
                            total_voucher_count = t_stats["vouchers"]
                        if t_stats.get("ledgers") is not None and t_stats["ledgers"] > 0:
                            total_ledger_count = t_stats["ledgers"]
                        if t_stats.get("items") is not None and t_stats["items"] > 0:
                            total_item_count = t_stats["items"]
                except Exception:
                    pass

            if is_idle_periodic_mode and total_ledger_count == 0 and total_item_count == 0:
                prev_stats = (local_cp or {}).get("stats") if isinstance(local_cp, dict) else None
                if isinstance(prev_stats, dict):
                    total_ledger_count = int(prev_stats.get("ledgers") or 0)
                    total_item_count = int(prev_stats.get("items") or 0)
                    if is_incremental and int(prev_stats.get("vouchers") or 0) > total_voucher_count:
                        total_voucher_count = int(prev_stats.get("vouchers") or 0)

            stats_dict = {
                "ledgers": total_ledger_count,
                "vouchers": total_voucher_count,
                "items": total_item_count,
            }

            if self._is_cancelled:
                return False, "Cancelled"

            from shared.tally_lock import clear_tally_cooldown
            clear_tally_cooldown(self.tally_host, tally_port)

            from shared.cloud.helpers import set_local_checkpoint

            set_local_checkpoint(
                company_key=cloud_cid or c_name,
                last_alter_id=last_alter_id,
                last_voucher_alter_id=max_voucher_alter,
                status="SYNCED",
                stats=stats_dict,
                company_name=c_name,
                cloud_company_id=str(cloud_cid) if cloud_cid else "",
                last_synced_from_date=norm_comp_from,
                last_synced_to_date=norm_comp_to,
                exact_voucher_alter=True,
            )
            self.company_synced.emit(c_name, stats_dict)
            return True, ""

        if is_idle_periodic_mode:
            # Periodic mode: check lightweight delta vouchers FIRST before hitting heavy full Masters/Ledgers/Stock/P&L
            sync_label = f"Delta > {from_alter_id}" if from_alter_id else "Full"
            self.progress_changed.emit(base_pct + 40, f"[{idx}/{total_companies}] Checking '{tally_c_name}' Vouchers ({sync_label})...")
            extracted_vouchers, max_voucher_alter = self._sync_vouchers(
                tally_c_name, tally_port, now_iso, org_oid, c_oid,
                from_alter_id=from_alter_id, base_pct=base_pct, idx=idx, total_companies=total_companies,
                from_date=comp_from_date, to_date=comp_to_date
            )
            if self._is_cancelled:
                return False, "Cancelled"

            last_master_ts = _LAST_FULL_MASTER_SYNC_AT.get(comp_throttle_key, 0.0)
            masters_cooldown_elapsed = (time.monotonic() - last_master_ts) >= PERIODIC_MASTER_REFRESH_SECONDS
            should_refresh_masters = bool(extracted_vouchers) or masters_cooldown_elapsed

            if should_refresh_masters:
                self.progress_changed.emit(base_pct + 50, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Masters & Balances...")
                self._sync_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self._sync_godowns(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self._sync_units(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self._sync_stock_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                self._sync_voucher_types(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                if self._is_cancelled:
                    return False, "Cancelled"
                extracted_ledgers, max_ledger_alter = self._sync_ledgers(tally_c_name, tally_port, now_iso, now_dt, org_oid, c_oid)
                if self._is_cancelled:
                    return False, "Cancelled"
                extracted_stock_items, max_stock_alter = self._sync_stock_items(tally_c_name, tally_port, now_iso, org_oid, c_oid)
                if self._is_cancelled:
                    return False, "Cancelled"
                extracted_pl_accounts = self._sync_pl_accounts(
                    tally_c_name, tally_port, from_date=comp_from_date, to_date=comp_to_date
                )
                _LAST_FULL_MASTER_SYNC_AT[comp_throttle_key] = time.monotonic()
            else:
                skipped_heavy_masters = True
                logger.debug(
                    f"Periodic sync fast-path for '{c_name}': 0 new vouchers and masters synced < {int(PERIODIC_MASTER_REFRESH_SECONDS)}s ago; skipping full Ledger/Stock/P&L scan."
                )
        else:
            self.progress_changed.emit(base_pct + 16, f"[{idx}/{total_companies}] Extracting Groups...")
            self._sync_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)

            self.progress_changed.emit(base_pct + 18, f"[{idx}/{total_companies}] Extracting Godowns...")
            self._sync_godowns(tally_c_name, tally_port, now_iso, org_oid, c_oid)

            self.progress_changed.emit(base_pct + 20, f"[{idx}/{total_companies}] Extracting Units of Measure...")
            self._sync_units(tally_c_name, tally_port, now_iso, org_oid, c_oid)

            self._sync_stock_groups(tally_c_name, tally_port, now_iso, org_oid, c_oid)

            self.progress_changed.emit(base_pct + 22, f"[{idx}/{total_companies}] Extracting Voucher Types...")
            self._sync_voucher_types(tally_c_name, tally_port, now_iso, org_oid, c_oid)

            if self._is_cancelled:
                return False, "Cancelled"

            self.progress_changed.emit(base_pct + 25, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Ledgers & Accounts...")
            extracted_ledgers, max_ledger_alter = self._sync_ledgers(tally_c_name, tally_port, now_iso, now_dt, org_oid, c_oid)

            if self._is_cancelled:
                return False, "Cancelled"

            self.progress_changed.emit(base_pct + 45, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Stock Items & Inventory...")
            extracted_stock_items, max_stock_alter = self._sync_stock_items(tally_c_name, tally_port, now_iso, org_oid, c_oid)

            if self._is_cancelled:
                return False, "Cancelled"

            self.progress_changed.emit(base_pct + 55, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Profit & Loss Accounts...")
            extracted_pl_accounts = self._sync_pl_accounts(
                tally_c_name, tally_port, from_date=comp_from_date, to_date=comp_to_date
            )

            sync_label = f"Delta > {from_alter_id}" if from_alter_id else "Full"
            self.progress_changed.emit(base_pct + 60, f"[{idx}/{total_companies}] Extracting '{tally_c_name}' Vouchers ({sync_label})...")
            extracted_vouchers, max_voucher_alter = self._sync_vouchers(
                tally_c_name, tally_port, now_iso, org_oid, c_oid,
                from_alter_id=from_alter_id, base_pct=base_pct, idx=idx, total_companies=total_companies,
                from_date=comp_from_date, to_date=comp_to_date
            )
            _LAST_FULL_MASTER_SYNC_AT[comp_throttle_key] = time.monotonic()

        last_alter_id = max(max_ledger_alter, max_stock_alter, max_voucher_alter, from_alter_id or 0)

        push_ok, push_msg = self._push_cloud_sync(
            c_name, c_guid, extracted_ledgers, extracted_stock_items,
            extracted_vouchers, last_alter_id, base_pct, idx, total_companies,
            is_incremental=is_incremental,
            company_id=cloud_cid,
            start_date=fmt_comp_from,
            end_date=fmt_comp_to,
            is_full_replace=is_full_replace,
            extracted_pl_accounts=extracted_pl_accounts
        )

        if not push_ok:

            logger.warning(f"Cloud sync incomplete for '{c_name}': {push_msg}")

            if "no subscription" in str(push_msg).lower():

                push_msg = "This company is already registered with a different email address."

            self.progress_changed.emit(base_pct + 95, f"⚠️ '{c_name}': {push_msg}")

            extracted_ledgers.clear()
            extracted_stock_items.clear()
            extracted_vouchers.clear()
            extracted_pl_accounts.clear()
            from shared.memory_trim import trim_process_memory
            trim_process_memory(empty_working_set=True)
            return False, f"{c_name}: {push_msg}"

        if skipped_heavy_masters and not extracted_vouchers:
            # Idle periodic tick with 0 changes: preserve existing checkpoint & UI card counts untouched
            return True, ""



        # Auto-reconcile pending 'SENT' commands for parties/items/vouchers already confirmed in Tally

        self._reconcile_pending_commands(

            c_name, org_oid, c_oid, extracted_ledgers, extracted_stock_items, extracted_vouchers

        )



        # Retrieve total truthful counts from Tally Prime statistics report (live source of truth)

        total_voucher_count = len(extracted_vouchers)
        total_ledger_count = len(extracted_ledgers)
        total_item_count = len(extracted_stock_items)

        # Free extracted payload lists immediately after cloud push & reconciliation
        extracted_ledgers.clear()
        extracted_stock_items.clear()
        extracted_vouchers.clear()
        extracted_pl_accounts.clear()
        from shared.memory_trim import trim_process_memory
        trim_process_memory(empty_working_set=True)

        if not is_date_filtered:
            try:
                from apps.desktop_app.ui.threads.company_fetch_worker import fetch_tally_company_statistics
                t_stats = fetch_tally_company_statistics(tally_c_name, host=self.tally_host, port=tally_port, timeout=2.0)
                if t_stats and isinstance(t_stats, dict):
                    if t_stats.get("vouchers") is not None and t_stats["vouchers"] > 0:
                        total_voucher_count = t_stats["vouchers"]
                    if t_stats.get("ledgers") is not None and t_stats["ledgers"] > 0:
                        total_ledger_count = t_stats["ledgers"]
                    if t_stats.get("items") is not None and t_stats["items"] > 0:
                        total_item_count = t_stats["items"]
            except Exception:
                pass

            pass



        stats_dict = {

            "ledgers": total_ledger_count,

            "vouchers": total_voucher_count,

            "items": total_item_count

        }

        # Persist checkpoint to local json file (pure cloud mode)

        from shared.cloud.helpers import set_local_checkpoint

        set_local_checkpoint(

            company_key=cloud_cid or c_name,

            last_alter_id=last_alter_id,

            last_voucher_alter_id=max_voucher_alter,

            status="SYNCED",

            stats=stats_dict,

            company_name=c_name,

            cloud_company_id=str(cloud_cid) if cloud_cid else "",

            last_synced_from_date=norm_comp_from,

            last_synced_to_date=norm_comp_to,

            exact_voucher_alter=True,

        )

        # Instantly notify Desktop UI to update company card chips in 0ms

        self.company_synced.emit(c_name, stats_dict)



        return True, ""





    def run(self):

        try:

            from shared.auth.cloud_auth_service import cloud_auth_service

            if not cloud_auth_service.has_active_plan(refresh_from_api=False):

                logger.info("BackgroundSyncWorker skipped: No active plan or subscription.")

                self.sync_failed.emit("Active subscription plan required. Please purchase a plan at https://ctrlbooks.com/")

                return

            self.progress_changed.emit(5, f"Initializing {self.source} data sync...")

            time.sleep(0.1)



            tally_port = self._discover_tally_ports()

            if getattr(self, "is_periodic", False):
                from shared.tally_lock import is_tally_in_cooldown
                if is_tally_in_cooldown(self.tally_host, tally_port):
                    logger.info(
                        f"Periodic sync skipped for {self.tally_host}:{tally_port}: Tally is in post-timeout cooldown."
                    )
                    return

            open_companies = self._get_open_tally_companies(tally_port)



            for c in open_companies:

                c_name = c.get("name")

                if c_name:

                    upsert_company_config("TALLY", c_name, company_guid=c.get("guid"))



            if self._is_cancelled:

                return



            configs = get_all_company_configs()

            import re

            def _norm(s: str) -> str:

                return re.sub(r'[\s\.\(\)\-_]+', '', str(s or '')).lower()



            configs_map = {}

            for c in configs:

                cn = str(c.get("company_name") or c.get("name") or "")

                if cn:

                    configs_map[cn.lower()] = c

                    configs_map[_norm(cn)] = c



            if self.target_company:

                target_norm = _norm(self.target_company)

                target_cfg = configs_map.get(self.target_company.lower()) or configs_map.get(target_norm)

                if target_cfg:

                    if getattr(self, "is_periodic", False) and not target_cfg.get("is_sync_enabled", True):

                        logger.info(f"Periodic sync skipped for '{self.target_company}': sync is disabled.")

                        enabled_companies = []

                    else:

                        enabled_companies = [target_cfg]

                else:

                    from shared.cloud.helpers import get_local_checkpoint

                    cp = get_local_checkpoint(self.target_company) or {}

                    if getattr(self, "is_periodic", False) and (

                        cp.get("is_sync_enabled") is False

                        or ("is_sync_enabled" not in cp and not is_company_sync_enabled(self.source, self.target_company))

                    ):

                        logger.info(f"Periodic sync skipped for '{self.target_company}': sync is disabled.")

                        enabled_companies = []

                    else:

                        enabled_companies = [{

                            "company_name": self.target_company,

                            "source_type": self.source,

                            "cloud_company_id": cp.get("cloud_company_id"),

                            "company_guid": cp.get("company_guid"),

                            "last_alter_id": cp.get("last_alter_id", 0),

                            "last_voucher_alter_id": cp.get("last_voucher_alter_id", 0),

                            "is_sync_enabled": cp.get("is_sync_enabled", True),

                        }]

            else:

                # Prioritize currently open companies in Tally Prime!

                enabled_companies = []

                for oc in open_companies:

                    oc_name = oc.get("name")

                    if not oc_name:

                        continue

                    oc_norm = _norm(oc_name)

                    matched_cfg = configs_map.get(oc_name.lower()) or configs_map.get(oc_norm)

                    if matched_cfg:

                        if not matched_cfg.get("is_sync_enabled", True) or is_company_hidden_from_dashboard(oc_name):

                            logger.info(f"Skipping open company '{oc_name}': sync disabled or hidden in configuration.")

                            continue

                        comp_dict = dict(matched_cfg)

                        comp_dict["company_name"] = oc_name

                        comp_dict["company_guid"] = oc.get("guid") or comp_dict.get("company_guid")

                        enabled_companies.append(comp_dict)

                    else:

                        from shared.cloud.helpers import get_local_checkpoint

                        cp = get_local_checkpoint(oc_name) or {}

                        if (
                            cp.get("is_sync_enabled") is False
                            or cp.get("hidden_from_dashboard") is True
                            or is_company_hidden_from_dashboard(oc_name)
                            or ("is_sync_enabled" not in cp and not is_company_sync_enabled(self.source, oc_name))
                        ):

                            logger.info(f"Skipping open company '{oc_name}': sync disabled or hidden in local checkpoint.")

                            continue

                        enabled_companies.append({

                            "company_name": oc_name,

                            "source_type": self.source,

                            "company_guid": oc.get("guid"),

                            "cloud_company_id": cp.get("cloud_company_id"),

                            "last_alter_id": cp.get("last_alter_id", 0),

                            "last_voucher_alter_id": cp.get("last_voucher_alter_id", 0),

                            "is_sync_enabled": cp.get("is_sync_enabled", True),

                        })



                # Fallback if no open_companies detected

                if not enabled_companies and not getattr(self, "is_periodic", False):

                    enabled_companies = [

                        c for c in configs

                        if c.get("is_sync_enabled", True) and c.get("source_type", "").upper() == self.source

                    ]



            if not enabled_companies:

                if getattr(self, "is_periodic", False):

                    logger.debug("Periodic auto-sync idle: No active company currently open in Tally Prime.")

                    return

                self.sync_failed.emit(

                    f"No active {self.source} company found. Please launch Tally Prime and open your company."

                )

                return



            total_companies = len(enabled_companies)

            synced_count = 0

            failed_reasons = []



            for idx, comp in enumerate(enabled_companies, start=1):

                if self._is_cancelled:

                    return



                ok, reason = self._sync_single_company(comp, idx, total_companies, tally_port, open_companies)

                if ok:

                    synced_count += 1

                elif reason and reason != "Cancelled":

                    failed_reasons.append(reason)



            if synced_count > 0:

                self.progress_changed.emit(100, f"Successfully synced {synced_count} company!")

                time.sleep(0.2)

                self.sync_completed.emit(f"Synced {synced_count} company with Cloud successfully.")

            else:

                if getattr(self, "is_periodic", False):

                    logger.debug("Periodic auto-sync completed with 0 companies synced.")

                    return

                err_summary = "; ".join(failed_reasons) if failed_reasons else "Tally Prime is offline or no company is open."

                self.sync_failed.emit(err_summary)



        except Exception as exc:

            logger.error(f"Sync worker unexpected error: {exc}")

            self.sync_failed.emit(f"Sync failed: {exc}")

        finally:
            try:
                self.tally_client.close()
            except Exception:
                pass
            from shared.memory_trim import trim_process_memory
            trim_process_memory(empty_working_set=True)

