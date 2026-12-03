"""
CtrlBooks - Smart Voucher Queue Repository
------------------------------------------------------
Durable local queue for incoming cloud vouchers and commands that cannot be
immediately posted to Tally Prime because Tally is closed or the target company
is not currently opened.

Persists to MongoDB Atlas collection 'pending_voucher_queue' with an automatic
local JSON file fallback so no voucher is ever lost even across application restarts.
"""

import json
import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from shared.cloud.helpers import _get_writable_data_file
from shared.db.mongo_client import get_collection
from shared.logging_config import get_logger

logger = get_logger("app.repositories.voucher_queue")

COMMAND_PRIORITY_PARTY = 1
COMMAND_PRIORITY_ITEM = 2
COMMAND_PRIORITY_VOUCHER = 3

_PARTY_CMD_TYPES = frozenset({
    "CREATE_LEDGER", "CREATE_PARTY", "CREATE_CUSTOMER", "CREATE_SUPPLIER", "CREATE_VENDOR", "CREATE_BANK",
    "UPDATE_LEDGER", "UPDATE_PARTY", "UPDATE_CUSTOMER", "UPDATE_SUPPLIER", "UPDATE_VENDOR", "UPDATE_BANK", "ALTER_LEDGER",
})
_ITEM_CMD_TYPES = frozenset({
    "CREATE_STOCK_ITEM", "CREATE_ITEM", "UPDATE_STOCK_ITEM", "UPDATE_ITEM", "ALTER_STOCK_ITEM",
})


def get_command_priority(cmd_type: str) -> int:
    """Returns execution priority: 1=Party/Ledger, 2=Stock Item, 3=Voucher."""
    t = str(cmd_type or "").strip().upper()
    if t in _PARTY_CMD_TYPES:
        return COMMAND_PRIORITY_PARTY
    if t in _ITEM_CMD_TYPES:
        return COMMAND_PRIORITY_ITEM
    return COMMAND_PRIORITY_VOUCHER


def _queue_sort_key(item: Dict[str, Any], idx: int = 0):
    raw_prio = item.get("priority")
    try:
        prio = int(raw_prio) if raw_prio is not None else get_command_priority(item.get("cmd_type", ""))
    except (ValueError, TypeError):
        prio = get_command_priority(item.get("cmd_type", ""))
    created_at = str(item.get("created_at") or "")
    try:
        seq = int(item.get("seq")) if item.get("seq") is not None else idx
    except (ValueError, TypeError):
        seq = idx
    return (prio, created_at, seq, idx)


def _get_queue_cache_file() -> Path:
    return _get_writable_data_file("pending_vouchers.json")

QUEUE_CACHE_FILE = _get_queue_cache_file()


class VoucherQueueRepository:
    """Manages the pending voucher queue across MongoDB Atlas and local disk fallback."""

    def _read_local_queue(self) -> List[Dict[str, Any]]:
        try:
            if QUEUE_CACHE_FILE.exists():
                with open(QUEUE_CACHE_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data
        except Exception as exc:
            logger.debug(f"Error reading local pending queue file: {exc}")
        return []

    def _write_local_queue(self, items: List[Dict[str, Any]]):
        try:
            # Auto-purge older completed items to prevent unbounded file growth
            pruned_items = []
            completed_count = 0
            # Reverse iterate to keep the 100 most recent completed items
            for item in reversed(items):
                status = str(item.get("status", "")).upper()
                if status in ("COMPLETED", "PROCESSED"):
                    if completed_count < 100:
                        pruned_items.append(item)
                        completed_count += 1
                else:
                    # Always retain all pending / failed items needing retry or user attention
                    pruned_items.append(item)
            pruned_items.reverse()

            QUEUE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(QUEUE_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(pruned_items, f, indent=2, default=str)
        except Exception as exc:
            logger.debug(f"Error writing local pending queue file: {exc}")

    def enqueue_pending_voucher(
        self,
        cmd_id: str,
        cmd_type: str,
        payload: Dict[str, Any],
        target_company: str,
        user_email: Optional[str] = None,
        organization_id: Optional[str] = None,
        reason: Optional[str] = None
    ) -> str:
        """
        Stores an incoming voucher into the pending queue.
        Idempotent by cmd_id.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        queue_id = f"queue_{cmd_id}"
        priority = get_command_priority(cmd_type)

        local_items = self._read_local_queue()
        existing_seq = None
        max_seq = 0
        for item in local_items:
            try:
                it_seq = int(item.get("seq") or 0)
                if it_seq > max_seq:
                    max_seq = it_seq
            except (ValueError, TypeError):
                pass
            if str(item.get("cmd_id")) == str(cmd_id):
                existing_seq = item.get("seq")
                if item.get("created_at"):
                    now_iso = str(item["created_at"])

        seq_val = int(existing_seq) if existing_seq is not None else (max_seq + 1)

        doc = {
            "queue_id": queue_id,
            "cmd_id": str(cmd_id),
            "cmd_type": cmd_type,
            "priority": priority,
            "seq": seq_val,
            "target_company": target_company.strip() if target_company else "",
            "user_email": (user_email or "").strip().lower(),
            "organization_id": str(organization_id or ""),
            "payload": payload,
            "status": "PENDING_TALLY",
            "reason": reason or "Tally Prime is offline or company is not opened.",
            "attempts": 0,
            "created_at": now_iso,
            "last_attempt_at": datetime.now(timezone.utc).isoformat(),
        }

        # 1. Persist to MongoDB (only if direct_mongo_sync_enabled)
        from shared.config import get_settings
        if get_settings().direct_mongo_sync_enabled:
            try:
                col = get_collection("pending_voucher_queue")
                col.update_one(
                    {"cmd_id": str(cmd_id)},
                    {"$set": doc},
                    upsert=True
                )
            except Exception as exc:
                logger.debug(f"MongoDB pending queue enqueue error: {exc}")

        # 2. Persist to local JSON cache
        updated = False
        for i, item in enumerate(local_items):
            if str(item.get("cmd_id")) == str(cmd_id):
                local_items[i] = doc
                updated = True
                break
        if not updated:
            local_items.append(doc)
        self._write_local_queue(local_items)

        logger.info(f"Enqueued command [{cmd_type}, priority={priority}, seq={seq_val}] for company '{target_company}' (cmd_id={cmd_id}, queue_id={queue_id})")
        return queue_id

    def get_pending_vouchers(
        self,
        organization_id: Optional[str] = None,
        user_email: Optional[str] = None,
        company_name: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Retrieves active pending vouchers filtered by tenant and optionally by company.
        """
        pending_list: List[Dict[str, Any]] = []

        from shared.config import get_settings
        if get_settings().direct_mongo_sync_enabled:
            try:
                col = get_collection("pending_voucher_queue")
                query: Dict[str, Any] = {"status": "PENDING_TALLY"}
                if organization_id:
                    query["$or"] = [
                        {"organization_id": str(organization_id)},
                        {"organization_id": ""},
                        {"organization_id": {"$exists": False}}
                    ]
                if user_email:
                    query["user_email"] = str(user_email).strip().lower()
                if company_name:
                    query["target_company"] = {"$regex": f"^{company_name.strip()}$", "$options": "i"}

                docs = list(col.find(query).sort([("priority", 1), ("created_at", 1), ("seq", 1)]))
                if docs:
                    for d in docs:
                        d["id"] = str(d.get("_id", d.get("queue_id", "")))
                        pending_list.append(d)
                    pending_list.sort(key=lambda item: _queue_sort_key(item))
                    return pending_list
            except Exception as exc:
                logger.debug(f"MongoDB pending queue lookup error: {exc}")

        # Fallback to local queue file
        local_items = self._read_local_queue()
        matched = []
        for idx, item in enumerate(local_items):
            if item.get("status") != "PENDING_TALLY":
                continue
            if organization_id and item.get("organization_id") and str(item.get("organization_id")) != str(organization_id):
                continue
            if user_email and item.get("user_email") and str(item.get("user_email")).lower() != str(user_email).strip().lower():
                continue
            if company_name and str(item.get("target_company")).strip().lower() != str(company_name).strip().lower():
                continue
            matched.append((idx, item))
        matched.sort(key=lambda pair: _queue_sort_key(pair[1], pair[0]))
        return [pair[1] for pair in matched]

    def mark_voucher_completed(self, cmd_id: str, tally_voucher_number: Optional[str] = None) -> bool:
        """Marks a voucher in the pending queue as successfully posted into Tally."""
        now_iso = datetime.now(timezone.utc).isoformat()
        from shared.config import get_settings
        if get_settings().direct_mongo_sync_enabled:
            try:
                col = get_collection("pending_voucher_queue")
                col.update_one(
                    {"cmd_id": str(cmd_id)},
                    {"$set": {
                        "status": "COMPLETED",
                        "tally_voucher_number": tally_voucher_number,
                        "completed_at": now_iso
                    }}
                )
            except Exception as exc:
                logger.debug(f"MongoDB queue completion update error: {exc}")

        local_items = self._read_local_queue()
        for item in local_items:
            if str(item.get("cmd_id")) == str(cmd_id):
                item["status"] = "COMPLETED"
                item["tally_voucher_number"] = tally_voucher_number
                item["completed_at"] = now_iso
        self._write_local_queue(local_items)
        logger.info(f"Marked pending voucher cmd_id={cmd_id} as COMPLETED (Voucher #{tally_voucher_number})")
        return True

    def mark_voucher_attempt(self, cmd_id: str, error_reason: str) -> bool:
        """Records a failed attempt or retry on a pending voucher."""
        now_iso = datetime.now(timezone.utc).isoformat()
        from shared.config import get_settings
        if get_settings().direct_mongo_sync_enabled:
            try:
                col = get_collection("pending_voucher_queue")
                col.update_one(
                    {"cmd_id": str(cmd_id)},
                    {
                        "$inc": {"attempts": 1},
                        "$set": {"last_attempt_at": now_iso, "reason": error_reason}
                    }
                )
            except Exception:
                pass

        local_items = self._read_local_queue()
        for item in local_items:
            if str(item.get("cmd_id")) == str(cmd_id):
                item["attempts"] = item.get("attempts", 0) + 1
                item["last_attempt_at"] = now_iso
                item["reason"] = error_reason
        self._write_local_queue(local_items)
        return True

    def mark_voucher_failed(self, cmd_id: str, error_reason: str) -> bool:
        """Marks a voucher in the queue as FAILED permanently."""
        now_iso = datetime.now(timezone.utc).isoformat()
        from shared.config import get_settings
        if get_settings().direct_mongo_sync_enabled:
            try:
                col = get_collection("pending_voucher_queue")
                col.update_one(
                    {"cmd_id": str(cmd_id)},
                    {"$set": {
                        "status": "FAILED",
                        "reason": error_reason,
                        "failed_at": now_iso
                    }}
                )
            except Exception as exc:
                logger.debug(f"MongoDB queue failure update error: {exc}")

        local_items = self._read_local_queue()
        for item in local_items:
            if str(item.get("cmd_id")) == str(cmd_id):
                item["status"] = "FAILED"
                item["reason"] = error_reason
                item["failed_at"] = now_iso
        self._write_local_queue(local_items)
        logger.info(f"Marked pending voucher cmd_id={cmd_id} as FAILED: {error_reason}")
        return True

    def delete_pending_voucher(self, cmd_id: str) -> bool:
        """Removes a voucher from the pending queue."""
        from shared.config import get_settings
        if get_settings().direct_mongo_sync_enabled:
            try:
                col = get_collection("pending_voucher_queue")
                col.delete_one({"cmd_id": str(cmd_id)})
            except Exception:
                pass

        local_items = self._read_local_queue()
        local_items = [it for it in local_items if str(it.get("cmd_id")) != str(cmd_id)]
        self._write_local_queue(local_items)
        return True


voucher_queue_repo = VoucherQueueRepository()

