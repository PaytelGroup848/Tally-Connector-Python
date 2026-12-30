import json
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from apps.desktop_app.ui.threads.sync_handlers.common import chunk_list
from shared.auth.cloud_auth_service import cloud_auth_service
from shared.cloud.cloud_sync_client import build_reporting_summary, build_voucher_batch_record
from shared.cloud.helpers import get_company_sync_dates
from shared.cloud.voucher_group_resolver import build_pl_ledger_group_map, resolve_voucher_group
from shared.logging_config import get_logger
from shared.memory_trim import trim_process_memory

logger = get_logger("app.threads.sync_handlers.cloud_push")

LEDGER_BATCH_SIZE = 100
STOCK_BATCH_SIZE = 100
VOUCHER_BATCH_SIZE = 300
VOUCHER_BATCH_MAX_BYTES = 750 * 1024  # 750 KB uncompressed JSON safety cap
VOUCHER_BATCH_DELAY_SECONDS = 0.25


def validate_batch_response(
    ok_b: bool,
    msg_b: str,
    b_data: Any,
    expected_count: int = 0
) -> Tuple[bool, int, str]:
    """
    Validates Cloud API /sync/batch response payload.

    Rules:
    1. If HTTP / transport failed (ok_b is False), return failure.
    2. Response data must be a JSON object (dict).
    3. Explicit 'success: false' is treated as failure.
    4. Required fields 'upserted' (or 'synced') and 'failed' (or 'failedCount') must exist.
       Missing fields are NOT automatically assumed to be zero.
    5. Counts must be non-negative integers.
    6. If 'failed > 0', return failure (partial batch failure).
    7. If expected_count > 0 and upserted == 0 and failed == 0, return failure (contradictory).
    8. Otherwise, return success with validated upserted count.

    Returns:
        Tuple[bool, int, str]: (is_success, upserted_count, error_description)
    """
    if not ok_b:
        return False, 0, msg_b or "Batch HTTP request failed"

    if not isinstance(b_data, dict):
        return False, 0, f"Invalid batch response format: expected dict, got {type(b_data).__name__}"

    # Unwrap nested data if backend sends {"success": true, "data": {...}}
    inner = b_data.get("data")
    payload: Dict[str, Any] = inner if isinstance(inner, dict) else b_data

    # Check explicit success flag if present
    if b_data.get("success") is False or payload.get("success") is False:
        err = b_data.get("message") or payload.get("message") or b_data.get("error") or "Cloud API returned success=False"
        return False, 0, str(err)

    # Extract raw counts - safely check upserted / synced
    raw_upserted = payload.get("upserted")
    if raw_upserted is None:
        raw_upserted = payload.get("synced")

    raw_failed = payload.get("failed")
    if raw_failed is None:
        raw_failed = payload.get("failedCount")

    # Safe validation: Do NOT automatically assume missing counts are 0
    if raw_upserted is None or raw_failed is None:
        missing = []
        if raw_upserted is None:
            missing.append("upserted")
        if raw_failed is None:
            missing.append("failed")
        return False, 0, f"Batch response missing required count field(s): {', '.join(missing)}"

    try:
        upserted_count = int(raw_upserted)
        failed_count = int(raw_failed)
        if upserted_count < 0 or failed_count < 0:
            return False, 0, f"Invalid negative count: upserted={upserted_count}, failed={failed_count}"
    except (ValueError, TypeError):
        return False, 0, f"Invalid count types: upserted={raw_upserted!r}, failed={raw_failed!r}"

    # If all expected records in this batch were successfully upserted, treat as successful!
    if expected_count > 0 and upserted_count >= expected_count:
        if failed_count > 0:
            logger.info(f"Batch completed: {upserted_count} records upserted (server also noted {failed_count} unmapped/failed records).")
        return True, upserted_count, msg_b or f"Batch synced ({upserted_count} upserted)"

    # Check partial batch failure
    if failed_count > 0:
        err_msg = f"Batch reported {failed_count} failed record(s) (upserted={upserted_count})"
        errors_list = payload.get("errors") or b_data.get("errors")
        if isinstance(errors_list, list) and errors_list:
            first_err = str(errors_list[0])
            err_msg += f": {first_err}"
        return False, upserted_count, err_msg

    # Contradictory check: items sent but 0 upserted and 0 failed
    if expected_count > 0 and upserted_count == 0 and failed_count == 0:
        return False, 0, f"Contradictory batch response: {expected_count} records sent but 0 upserted and 0 failed"

    return True, upserted_count, msg_b or f"Batch synced ({upserted_count} upserted)"


def build_pl_context(
    extracted_pl_accounts: Optional[list] = None,
    extracted_ledgers: Optional[list] = None,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, str]]:
    """Builds pl_data structure and ledger->group lookup map before voucher streaming begins."""
    pl_data: Optional[Dict[str, Any]] = None
    if extracted_pl_accounts:
        purchase_acc = next((item for item in extracted_pl_accounts if item.get("category") == "PURCHASE_ACCOUNTS"), {})
        sales_acc = next((item for item in extracted_pl_accounts if item.get("category") == "SALES_ACCOUNTS"), {})
        direct_exp = next((item for item in extracted_pl_accounts if item.get("category") == "DIRECT_EXPENSES"), {})
        indirect_exp = next((item for item in extracted_pl_accounts if item.get("category") == "INDIRECT_EXPENSES"), {})
        direct_inc = next((item for item in extracted_pl_accounts if item.get("category") == "DIRECT_INCOMES"), {})
        indirect_inc = next((item for item in extracted_pl_accounts if item.get("category") == "INDIRECT_INCOMES"), {})
        summary_acc = next((item for item in extracted_pl_accounts if item.get("category") == "PL_SUMMARY"), {})
        pl_data = {
            "purchaseAccounts": purchase_acc,
            "salesAccounts": sales_acc,
            "directExpenses": direct_exp,
            "indirectExpenses": indirect_exp,
            "directIncomes": direct_inc,
            "indirectIncomes": indirect_inc,
            "plSummary": summary_acc,
            "plAccounts": list(extracted_pl_accounts),
        }

    pl_ledger_map = build_pl_ledger_group_map(
        extracted_pl_accounts=extracted_pl_accounts,
        extracted_ledgers=extracted_ledgers,
        pl_data=pl_data,
    )
    return pl_data, pl_ledger_map


class CloudSyncSession:
    """
    Manages one atomic-from-client-perspective Cloud sync session (/sync/start -> streamed /sync/batch -> /sync/complete)
    across Ledgers, Stock Items, and bounded Tally Voucher chunks with an exact 1-batch lookahead
    so `isLastBatch=True` is emitted strictly once on the true final batch.
    """

    def __init__(
        self,
        worker,
        c_name: str,
        c_guid: str,
        base_pct: int,
        idx: int,
        total_companies: int,
        is_incremental: bool = False,
        company_id: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        is_full_replace: Optional[bool] = None,
        extracted_pl_accounts: Optional[list] = None,
        extracted_ledgers_for_pl: Optional[list] = None,
    ):
        self.worker = worker
        self.c_name = c_name
        self.c_guid = c_guid
        self.base_pct = base_pct
        self.idx = idx
        self.total_companies = total_companies
        self.is_incremental = is_incremental
        self.company_id = company_id
        self.start_date = start_date
        self.end_date = end_date

        if not self.start_date or not self.end_date:
            f_d, t_d, _ = get_company_sync_dates(company_id or c_guid or c_name)
            if f_d and not self.start_date:
                self.start_date = f_d
            if t_d and not self.end_date:
                self.end_date = t_d

        if is_full_replace is None:
            is_full_replace = not is_incremental
        self.is_full_replace = bool(is_full_replace)
        self.sync_type_str = "INITIAL" if self.is_full_replace else "INCREMENTAL"

        self.pl_data, self.pl_ledger_map = build_pl_context(
            extracted_pl_accounts=extracted_pl_accounts,
            extracted_ledgers=extracted_ledgers_for_pl,
        )

        self._started = False
        self._completed = False
        self._aborted = False
        self._sync_id = ""
        self._batch_number = 0
        self._pending_batch: Optional[Tuple[str, List[Dict[str, Any]]]] = None
        self._voucher_tail: List[Dict[str, Any]] = []
        self._voucher_tail_bytes: List[int] = []
        self._sent_reporting_summary = False
        self._reporting_summary_bytes = self._estimate_reporting_summary_bytes()

        self.any_batch_failed = False
        self.failed_batches: List[str] = []
        self.last_error: str = ""
        self.synced_ledgers = 0
        self.synced_stock = 0
        self.synced_vouchers = 0
        self.total_records_sent = 0
        self._total_vouchers_batches_sent = 0

    def _estimate_reporting_summary_bytes(self) -> int:
        if not self.pl_data:
            return 0
        rep = build_reporting_summary(self.pl_data, self.start_date, self.end_date)
        return len(json.dumps(rep).encode("utf-8")) if rep else 0

    def update_pl_context(
        self,
        extracted_pl_accounts: Optional[list] = None,
        extracted_ledgers: Optional[list] = None,
    ) -> None:
        self.pl_data, self.pl_ledger_map = build_pl_context(
            extracted_pl_accounts=extracted_pl_accounts,
            extracted_ledgers=extracted_ledgers,
        )
        self._reporting_summary_bytes = self._estimate_reporting_summary_bytes()

    def ensure_started(
        self,
        total_ledgers: int = 0,
        total_stock: int = 0,
        total_vouchers: int = 0,
        last_alter_id: int = 0,
    ) -> Tuple[bool, str]:
        if self._started:
            return True, ""
        if not cloud_auth_service.access_token:
            return True, "No cloud token (offline mode)"
        if getattr(self.worker, "_is_cancelled", False) is True:
            return False, "Sync cancelled by user"

        total_records = total_ledgers + total_stock + total_vouchers
        self.worker.progress_changed.emit(
            self.base_pct + 70,
            f"[{self.idx}/{self.total_companies}] Initiating Cloud Sync ({self.sync_type_str})...",
        )
        sync_ok, sync_msg, s_data = cloud_auth_service.sync_start(
            company_name=self.c_name,
            company_guid=self.c_guid,
            sync_type=self.sync_type_str,
            total_records=total_records,
            metadata={
                "totalLedgers": total_ledgers,
                "totalStockItems": total_stock,
                "totalVouchers": total_vouchers,
                "lastAlterId": last_alter_id,
            },
            company_id=self.company_id,
        )
        if not sync_ok:
            logger.error(f"Cloud sync session start error for '{self.c_name}': {sync_msg}")
            msg_str = str(sync_msg or "")
            if "no subscription" in msg_str.lower() or "different email" in msg_str.lower() or "already registered" in msg_str.lower():
                self.last_error = "This company is already registered with a different email address."
                return False, self.last_error
            self.last_error = f"Cloud Sync rejected: {sync_msg}"
            return False, self.last_error

        self._sync_id = (
            (s_data.get("syncJobId") or s_data.get("syncId") or s_data.get("id"))
            if isinstance(s_data, dict)
            else None
        ) or str(uuid.uuid4())
        self._started = True
        return True, ""

    def _send_one_batch(
        self,
        entity_type: str,
        chunk: List[Dict[str, Any]],
        is_last: bool,
        total_hint: Optional[int] = None,
    ) -> bool:
        if not cloud_auth_service.access_token:
            return True
        if getattr(self.worker, "_is_cancelled", False) is True:
            self._aborted = True
            return False
        if not self._started:
            ok_s, err_s = self.ensure_started()
            if not ok_s:
                self.any_batch_failed = True
                if not self.last_error:
                    self.last_error = err_s
                self.failed_batches.append(err_s)
                return False

        self._batch_number += 1
        b_num = self._batch_number
        self.total_records_sent += len(chunk)

        if entity_type == "LEDGER":
            denom = f"/{total_hint}" if total_hint else ""
            self.worker.progress_changed.emit(self.base_pct + 75, f"Pushing Ledgers Batch #{b_num}{denom} ({len(chunk)} items)...")
        elif entity_type == "STOCK":
            denom = f"/{total_hint}" if total_hint else ""
            self.worker.progress_changed.emit(self.base_pct + 80, f"Pushing Stock Batch #{b_num}{denom} ({len(chunk)} items)...")
        elif entity_type == "VOUCHER":
            self._total_vouchers_batches_sent += 1
            denom = f"/{total_hint}" if total_hint else ""
            self.worker.progress_changed.emit(
                self.base_pct + 85,
                f"Pushing Vouchers Batch #{self._total_vouchers_batches_sent}{denom} ({len(chunk)} items)...",
            )

        send_pl_data = (
            self.pl_data
            if (entity_type == "VOUCHER" and not self._sent_reporting_summary and self.pl_data is not None)
            else None
        )
        ok_b, msg_b, b_data = cloud_auth_service.sync_batch(
            self._sync_id,
            self.c_name,
            entity_type,
            chunk,
            b_num,
            is_last,
            company_id=self.company_id,
            sync_type=self.sync_type_str,
            is_full_replace=self.is_full_replace,
            start_date=self.start_date,
            end_date=self.end_date,
            pl_data=send_pl_data,
        )
        is_valid, count_upserted, err_desc = validate_batch_response(ok_b, msg_b, b_data, expected_count=len(chunk))
        if is_valid:
            if send_pl_data is not None:
                self._sent_reporting_summary = True
            if entity_type == "LEDGER":
                self.synced_ledgers += count_upserted
            elif entity_type == "STOCK":
                self.synced_stock += count_upserted
            elif entity_type == "VOUCHER":
                self.synced_vouchers += count_upserted
        else:
            self.any_batch_failed = True
            self.last_error = f"Cloud upload failed ({entity_type} batch #{b_num}): {err_desc}"
            self.failed_batches.append(f"{entity_type} #{b_num}: {err_desc}")
            logger.warning(f"{entity_type} batch #{b_num} sync notice for '{self.c_name}': {err_desc}")

        if entity_type == "VOUCHER":
            if self._total_vouchers_batches_sent % 10 == 0:
                trim_process_memory(empty_working_set=False)
            time.sleep(VOUCHER_BATCH_DELAY_SECONDS)
        else:
            time.sleep(0.08)

        return is_valid

    def _flush_pending_batch(self, is_last: bool) -> bool:
        if not self._pending_batch:
            return True
        ent, chunk = self._pending_batch
        self._pending_batch = None
        ok = self._send_one_batch(ent, chunk, is_last=is_last)
        chunk.clear()
        return ok

    def add_ledgers(self, extracted_ledgers: list) -> bool:
        if not extracted_ledgers or not cloud_auth_service.access_token:
            return True
        for sub in chunk_list(extracted_ledgers, LEDGER_BATCH_SIZE):
            if getattr(self.worker, "_is_cancelled", False) is True:
                return False
            if self._pending_batch and not self._flush_pending_batch(is_last=False):
                return False
            self._pending_batch = ("LEDGER", list(sub))
        return True

    def add_stock_items(self, extracted_stock_items: list) -> bool:
        if not extracted_stock_items or not cloud_auth_service.access_token:
            return True
        for sub in chunk_list(extracted_stock_items, STOCK_BATCH_SIZE):
            if getattr(self.worker, "_is_cancelled", False) is True:
                return False
            if self._pending_batch and not self._flush_pending_batch(is_last=False):
                return False
            self._pending_batch = ("STOCK", list(sub))
        return True

    def _active_voucher_byte_cap(self) -> int:
        if not self._sent_reporting_summary and self._reporting_summary_bytes > 0:
            return max(64 * 1024, VOUCHER_BATCH_MAX_BYTES - self._reporting_summary_bytes - 1024)
        return VOUCHER_BATCH_MAX_BYTES

    def _pop_next_voucher_batch(self, require_lookahead: bool) -> Optional[List[Dict[str, Any]]]:
        """Pops up to VOUCHER_BATCH_SIZE records fitting within VOUCHER_BATCH_MAX_BYTES."""
        n_avail = len(self._voucher_tail)
        if n_avail == 0:
            return None

        cap_bytes = self._active_voucher_byte_cap()
        if require_lookahead:
            if n_avail <= 1:
                return None
            total_bytes = sum(self._voucher_tail_bytes) + 384
            if n_avail <= VOUCHER_BATCH_SIZE and total_bytes <= cap_bytes:
                return None
            max_pop = n_avail - 1
        else:
            max_pop = n_avail

        take_count = 0
        running_bytes = 384
        for idx_item in range(min(max_pop, VOUCHER_BATCH_SIZE)):
            item_b = self._voucher_tail_bytes[idx_item] + 2
            if take_count > 0 and (running_bytes + item_b) > cap_bytes:
                break
            running_bytes += item_b
            take_count += 1

        if take_count <= 0:
            return None

        batch = self._voucher_tail[:take_count]
        del self._voucher_tail[:take_count]
        del self._voucher_tail_bytes[:take_count]
        return batch

    def add_vouchers(self, chunk_vouchers: list) -> bool:
        if not chunk_vouchers or not cloud_auth_service.access_token:
            return True
        if self.any_batch_failed or getattr(self.worker, "_is_cancelled", False):
            return False

        # Flush any preceding non-voucher tail (ledger/stock) with is_last=False before voucher batches start
        if self._pending_batch and not self._flush_pending_batch(is_last=False):
            return False

        for v in chunk_vouchers:
            if isinstance(v, dict):
                v_grp = resolve_voucher_group(v, pl_ledger_map=self.pl_ledger_map)
                v["voucherGroup"] = v_grp
                if "raw" in v and isinstance(v["raw"], dict):
                    v["raw"]["voucherGroup"] = v_grp
                mapped_rec = build_voucher_batch_record(
                    v,
                    sync_id=self._sync_id,
                    sync_type=self.sync_type_str,
                    is_full_replace=self.is_full_replace,
                    fmt_start=self.start_date,
                    fmt_end=self.end_date,
                    pl_ledger_map=self.pl_ledger_map,
                )
                rec_b = len(json.dumps(mapped_rec).encode("utf-8"))
                self._voucher_tail.append(mapped_rec)
                self._voucher_tail_bytes.append(rec_b)

        # Keep at least 1 item in _voucher_tail as lookahead so isLastBatch is False for every batch flushed here
        while True:
            if getattr(self.worker, "_is_cancelled", False) is True:
                return False
            batch = self._pop_next_voucher_batch(require_lookahead=True)
            if batch is None:
                break
            ok = self._send_one_batch("VOUCHER", batch, is_last=False)
            batch.clear()
            if not ok:
                self._voucher_tail.clear()
                self._voucher_tail_bytes.clear()
                return False

        return True

    def abort(self, reason: str = "Sync aborted", send_failed_complete: bool = True) -> None:
        self._aborted = True
        self._voucher_tail.clear()
        self._voucher_tail_bytes.clear()
        self._pending_batch = None
        if (
            cloud_auth_service.access_token
            and self._started
            and not self._completed
            and send_failed_complete
            and not getattr(self.worker, "_is_cancelled", False)
        ):
            self._completed = True
            cloud_auth_service.sync_complete(
                sync_id=self._sync_id,
                company_name=self.c_name,
                status="FAILED",
                total_synced=self.synced_ledgers + self.synced_stock + self.synced_vouchers,
                last_alter_id=0,
                summary={
                    "ledgersSynced": self.synced_ledgers,
                    "stockItemsSynced": self.synced_stock,
                    "vouchersSynced": self.synced_vouchers,
                    "errors": [reason],
                },
            )

    def finish(self, last_alter_id: int = 0) -> Tuple[bool, str]:
        if not cloud_auth_service.access_token:
            return True, "No cloud token (offline mode)"

        if getattr(self.worker, "_is_cancelled", False) is True:
            self._voucher_tail.clear()
            self._voucher_tail_bytes.clear()
            self._pending_batch = None
            return False, "Sync cancelled by user"

        # If incremental session saw zero changes across all entity types, do not call sync_start/complete
        if self.is_incremental and not self._started and not self._pending_batch and not self._voucher_tail:
            self.worker.progress_changed.emit(self.base_pct + 90, f"[{self.idx}/{self.total_companies}] All cloud records up-to-date.")
            return True, "All cloud records up-to-date."

        if not self._started:
            ok_s, err_s = self.ensure_started(last_alter_id=last_alter_id)
            if not ok_s:
                return False, err_s

        # Flush true final pending batch with is_last=True
        if not self.any_batch_failed:
            if self._voucher_tail:
                if self._pending_batch and not self._flush_pending_batch(is_last=False):
                    pass
                else:
                    while True:
                        if getattr(self.worker, "_is_cancelled", False) is True:
                            self._voucher_tail.clear()
                            self._voucher_tail_bytes.clear()
                            return False, "Sync cancelled by user"
                        batch = self._pop_next_voucher_batch(require_lookahead=False)
                        if batch is None:
                            break
                        is_true_last = len(self._voucher_tail) == 0
                        ok = self._send_one_batch("VOUCHER", batch, is_last=is_true_last)
                        batch.clear()
                        if not ok:
                            self._voucher_tail.clear()
                            self._voucher_tail_bytes.clear()
                            break
            elif self.pl_data is not None and not self._sent_reporting_summary:
                if self._pending_batch and not self._flush_pending_batch(is_last=False):
                    pass
                else:
                    self._send_one_batch("VOUCHER", [], is_last=True)
            elif self._pending_batch:
                self._flush_pending_batch(is_last=True)

        if getattr(self.worker, "_is_cancelled", False) is True:
            self._voucher_tail.clear()
            self._voucher_tail_bytes.clear()
            self._pending_batch = None
            return False, "Sync cancelled by user"

        total_synced = self.synced_ledgers + self.synced_stock + self.synced_vouchers
        final_status = "COMPLETED" if not self.any_batch_failed else "FAILED"
        if self.any_batch_failed:
            logger.error(
                f"Cloud sync completed with failures for '{self.c_name}': "
                f"{len(self.failed_batches)} batches failed: {self.failed_batches[:3]}"
            )
        else:
            logger.info(
                f"Cloud sync completed successfully for '{self.c_name}': "
                f"{total_synced}/{self.total_records_sent} records pushed."
            )

        self._completed = True
        ok_c, msg_c, _ = cloud_auth_service.sync_complete(
            sync_id=self._sync_id,
            company_name=self.c_name,
            status=final_status,
            total_synced=total_synced,
            last_alter_id=last_alter_id,
            summary={
                "ledgersSynced": self.synced_ledgers,
                "stockItemsSynced": self.synced_stock,
                "vouchersSynced": self.synced_vouchers,
                "totalRecords": self.total_records_sent,
                "errors": self.failed_batches[:10] if self.failed_batches else [],
            },
        )

        if self.any_batch_failed:
            err_summary = "; ".join(self.failed_batches[:2])
            return False, f"Cloud sync incomplete: {len(self.failed_batches)} batch(es) failed ({err_summary})"

        if not ok_c:
            return False, f"Cloud sync completion failed (session state uncertain): {msg_c}"

        return True, f"Successfully pushed {total_synced} records to Cloud."


def push_cloud_sync(
    worker,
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
    if not cloud_auth_service.access_token:
        return True, "No cloud token (offline mode)"

    total_records = len(extracted_ledgers) + len(extracted_stock_items) + len(extracted_vouchers)
    if is_incremental and total_records == 0:
        worker.progress_changed.emit(base_pct + 90, f"[{idx}/{total_companies}] All cloud records up-to-date.")
        return True, "All cloud records up-to-date."

    session = CloudSyncSession(
        worker=worker,
        c_name=c_name,
        c_guid=c_guid,
        base_pct=base_pct,
        idx=idx,
        total_companies=total_companies,
        is_incremental=is_incremental,
        company_id=company_id,
        start_date=start_date,
        end_date=end_date,
        is_full_replace=is_full_replace,
        extracted_pl_accounts=extracted_pl_accounts,
        extracted_ledgers_for_pl=extracted_ledgers,
    )
    ok_s, err_s = session.ensure_started(
        total_ledgers=len(extracted_ledgers),
        total_stock=len(extracted_stock_items),
        total_vouchers=len(extracted_vouchers),
        last_alter_id=last_alter_id,
    )
    if not ok_s:
        return False, err_s

    if extracted_ledgers and not session.add_ledgers(extracted_ledgers):
        if getattr(worker, "_is_cancelled", False):
            return False, "Sync cancelled by user"
    if extracted_stock_items and not session.add_stock_items(extracted_stock_items):
        if getattr(worker, "_is_cancelled", False):
            return False, "Sync cancelled by user"
    if extracted_vouchers and not session.add_vouchers(extracted_vouchers):
        if getattr(worker, "_is_cancelled", False):
            return False, "Sync cancelled by user"

    return session.finish(last_alter_id=last_alter_id)
