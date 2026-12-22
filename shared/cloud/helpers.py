import os
import sys
import shutil
import threading
import uuid

import json

from pathlib import Path

from typing import Optional, Dict, Any, Tuple, List

from datetime import datetime, timezone

from shared.logging_config import get_logger
from shared.cloud.voucher_group_resolver import build_pl_ledger_group_map, resolve_voucher_group



logger = get_logger("app.cloud.helpers")

DATA_PATH_CONFLICTS: List[Dict[str, str]] = []


def get_data_path_conflicts() -> List[Dict[str, str]]:
    """Returns recorded split-directory data file conflicts without modifying any files."""
    return [dict(c) for c in DATA_PATH_CONFLICTS]


def _record_data_path_conflict(filename: str, primary_path: Path, fallback_path: Path, active_path: Path) -> None:
    try:
        if primary_path.resolve() == fallback_path.resolve():
            return
        if primary_path.read_bytes() == fallback_path.read_bytes():
            return
    except Exception:
        pass
    entry = {
        "filename": filename,
        "primary_path": str(primary_path),
        "fallback_path": str(fallback_path),
        "active_path": str(active_path),
    }
    if entry not in DATA_PATH_CONFLICTS:
        DATA_PATH_CONFLICTS.append(entry)
    logger.warning(
        f"Data path conflict detected for '{filename}': both '{primary_path}' and '{fallback_path}' "
        f"exist with different contents. Keeping existing '{active_path}' untouched without merging."
    )


def _get_writable_data_file(filename: str) -> Path:

    """Returns a consistent writable Path across manual launch, Windows Startup, and tests."""
    # Frozen packaged builds (e.g. Windows Startup CWD=System32 vs manual CWD={app})
    # must resolve data relative to the executable directory so both share one data dir.
    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).resolve().parent
    else:
        base_dir = Path.cwd()

    primary_path = base_dir / "data" / filename
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    fallback = Path(local_app_data) / "CtrlBooks" / "data" / filename

    try:
        primary_path.parent.mkdir(parents=True, exist_ok=True)
        test_file = primary_path.parent / ".perm_check"
        test_file.touch(exist_ok=True)
        test_file.unlink(missing_ok=True)
        if getattr(sys, "frozen", False):
            if primary_path.exists() and fallback.exists():
                _record_data_path_conflict(filename, primary_path, fallback, primary_path)
            elif not primary_path.exists() and fallback.exists():
                # Preserve legacy LOCALAPPDATA file from earlier Startup launches without overwriting primary
                try:
                    shutil.copy2(fallback, primary_path)
                except Exception:
                    pass
        return primary_path
    except Exception:
        pass

    try:
        fallback.parent.mkdir(parents=True, exist_ok=True)
        if getattr(sys, "frozen", False):
            if primary_path.exists() and fallback.exists():
                _record_data_path_conflict(filename, primary_path, fallback, fallback)
            elif not fallback.exists() and primary_path.exists():
                try:
                    shutil.copy2(primary_path, fallback)
                except Exception:
                    pass
        return fallback
    except Exception:
        import tempfile
        tmp = Path(tempfile.gettempdir()) / "CtrlBooks" / "data" / filename
        tmp.parent.mkdir(parents=True, exist_ok=True)
        return tmp



AUTH_SESSION_FILE = _get_writable_data_file("auth_session.json")

DEVICE_CONFIG_FILE = _get_writable_data_file("device_id.json")

SYNC_CHECKPOINTS_FILE = _get_writable_data_file("sync_checkpoints.json")
_CHECKPOINT_LOCK = threading.RLock()



def _normalize_checkpoint_key(key: str) -> str:

    import re

    return re.sub(r'[\s\.\(\)\-_]+', '', str(key or '')).lower()



def _write_checkpoints_atomic(all_cps: Dict[str, Any]) -> None:
    SYNC_CHECKPOINTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = SYNC_CHECKPOINTS_FILE.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(all_cps, f, indent=2)
    os.replace(tmp_path, SYNC_CHECKPOINTS_FILE)


def get_all_local_checkpoints() -> Dict[str, Any]:
    """Retrieves all persisted local sync checkpoints in Pure Cloud JSON mode."""
    with _CHECKPOINT_LOCK:
        target = SYNC_CHECKPOINTS_FILE
        if target.exists():
            try:
                with open(target, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception as exc:
                logger.debug(f"Error reading sync checkpoints file: {exc}")
        return {}


def clear_all_local_checkpoints() -> None:
    """Removes and clears all sync checkpoint files from disk across all candidate paths."""
    with _CHECKPOINT_LOCK:
        for p in (SYNC_CHECKPOINTS_FILE, Path("data/sync_checkpoints.json"), Path("data") / "sync_checkpoints.json"):
            try:
                if p.exists():
                    p.unlink()
                    logger.info(f"Unlinked sync checkpoints file: {p}")
            except Exception as exc:
                logger.debug(f"Error unlinking checkpoint file {p}: {exc}")



def get_local_checkpoint(company_key: str) -> Optional[Dict[str, Any]]:

    """

    Retrieves sync checkpoint for a company (by ObjectId, company name, or normalized name).

    Works in pure cloud mode without requiring MongoDB.

    """

    if not company_key:

        return None

    raw_key = str(company_key).strip()

    norm_key = _normalize_checkpoint_key(raw_key)

    all_cps = get_all_local_checkpoints()



    # 1. Direct exact key match (ObjectId or exact name)

    if raw_key in all_cps and isinstance(all_cps[raw_key], dict):

        return all_cps[raw_key]



    # 2. Check normalized keys and inner company_name / cloud_company_id

    for k, val in all_cps.items():

        if not isinstance(val, dict):

            continue

        if _normalize_checkpoint_key(k) == norm_key:

            return val

        c_name = val.get("company_name") or val.get("tallyCompanyName") or val.get("name")

        if c_name and _normalize_checkpoint_key(str(c_name)) == norm_key:

            return val

        c_id = val.get("cloud_company_id") or val.get("id")

        if c_id and str(c_id).strip() == raw_key:

            return val

    return None



def normalize_sync_date_range(
    from_date: Optional[str],
    to_date: Optional[str],
) -> Tuple[str, str, str]:
    """
    Canonicalizes sync date boundaries into (norm_from, norm_to, range_key).
    Normalizes None, empty strings, "ALL", and 2000-01-01..2099-12-31 consistently to "ALL".
    """
    f_raw = str(from_date or "").strip()
    t_raw = str(to_date or "").strip()
    if (not f_raw and not t_raw) or f_raw.upper() == "ALL" or t_raw.upper() == "ALL":
        return "ALL", "ALL", "ALL"

    norm_f = format_tally_date(f_raw) if f_raw else "2000-01-01"
    norm_t = format_tally_date(t_raw) if t_raw else "2099-12-31"
    if norm_f == "2000-01-01" and norm_t == "2099-12-31":
        return "ALL", "ALL", "ALL"
    return norm_f, norm_t, f"{norm_f}..{norm_t}"


def get_voucher_checkpoint_for_range(
    cp: Optional[Dict[str, Any]],
    from_date: Optional[str],
    to_date: Optional[str],
) -> Tuple[Optional[int], bool, str]:
    """
    Resolves (from_alter_id, is_date_changed, target_range_key) strictly within
    the canonical requested date range so one FY checkpoint never advances or skips another.
    """
    _, _, target_range_key = normalize_sync_date_range(from_date, to_date)
    if not isinstance(cp, dict) or not cp:
        return None, False, target_range_key

    last_from = cp.get("last_synced_from_date")
    last_to = cp.get("last_synced_to_date")
    if not last_from and not last_to:
        last_synced_key = "UNSET"
    else:
        _, _, last_synced_key = normalize_sync_date_range(last_from, last_to)

    is_date_changed = bool(last_synced_key != "UNSET" and target_range_key != last_synced_key)
    raw_range_map = cp.get("date_range_checkpoints")
    range_map: Dict[str, Any] = raw_range_map if isinstance(raw_range_map, dict) else {}

    # Wait for explicit Cloud re-sync whenever active Cloud range differs from last_synced_range
    if is_date_changed:
        return None, True, target_range_key

    # 1. Exact range-scoped checkpoint slot (survives failed range switches to other FYs)
    if target_range_key in range_map:
        entry = range_map.get(target_range_key)
        raw_val = entry.get("last_voucher_alter_id") if isinstance(entry, dict) else entry
        if raw_val is not None:
            try:
                return int(raw_val), False, target_range_key
            except (ValueError, TypeError):
                return None, False, target_range_key

    # 2. Backward-compatibility fallback ONLY when last_synced_key matches target_range_key explicitly
    # Missing/UNSET previous range must NEVER silently reuse an unrelated top-level checkpoint.
    if last_synced_key == target_range_key and last_synced_key != "UNSET":
        raw_top = cp.get("last_voucher_alter_id")
        if raw_top is not None:
            try:
                return int(raw_top), False, target_range_key
            except (ValueError, TypeError):
                return None, False, target_range_key

    return None, False, target_range_key


def set_local_checkpoint(
    company_key: str,
    last_alter_id: int = 0,
    last_voucher_alter_id: int = 0,
    status: str = "SYNCED",
    stats: Optional[Dict[str, Any]] = None,
    company_name: str = "",
    cloud_company_id: str = "",
    force_voucher_alter_reset: bool = False,
    last_synced_from_date: Optional[str] = None,
    last_synced_to_date: Optional[str] = None,
    exact_voucher_alter: bool = False,
) -> None:
    """
    Persists sync checkpoint (alter IDs, sync status, stats) locally.
    Stores per-date-range voucher checkpoints in date_range_checkpoints so one FY
    never advances or corrupts another FY's checkpoint.
    """
    if not company_key and not company_name and not cloud_company_id:
        return
    with _CHECKPOINT_LOCK:
        primary_key = str(cloud_company_id or company_key or company_name).strip()
        all_cps = get_all_local_checkpoints()

        # Collect all candidate keys that represent this company
        candidate_keys = [k for k in [
            primary_key,
            str(company_key).strip() if company_key else None,
            str(company_name).strip() if company_name else None,
            str(cloud_company_id).strip() if cloud_company_id else None
        ] if k]

        existing = get_local_checkpoint(primary_key) or {}
        if not existing:
            for ck in candidate_keys:
                cand = get_local_checkpoint(ck)
                if cand:
                    existing = cand
                    break
        updated_cp = dict(existing)

        # CRITICAL: Preserve date configuration fields from ANY candidate entry in all_cps
        # This prevents set_local_checkpoint from erasing user-configured sync dates when sync finishes!
        for ck in candidate_keys:
            cand = all_cps.get(ck)
            if isinstance(cand, dict):
                for field in ("sync_from_date", "sync_to_date", "financial_year", "date_configured", "last_synced_from_date", "last_synced_to_date"):
                    if field in cand and cand[field] is not None and not updated_cp.get(field):
                        updated_cp[field] = cand[field]
                cand_ranges = cand.get("date_range_checkpoints")
                if isinstance(cand_ranges, dict) and cand_ranges:
                    merged_ranges = dict(updated_cp.get("date_range_checkpoints") or {})
                    for rk, rv in cand_ranges.items():
                        merged_ranges.setdefault(rk, rv)
                    updated_cp["date_range_checkpoints"] = merged_ranges

        # If date_configured is still not found, search all_cps by company_name
        if not updated_cp.get("date_configured") and company_name:
            for k, v in all_cps.items():
                if isinstance(v, dict) and v.get("date_configured"):
                    c_name = str(v.get("company_name", "")).strip().lower()
                    if c_name == company_name.strip().lower():
                        for field in ("sync_from_date", "sync_to_date", "financial_year", "date_configured", "last_synced_from_date", "last_synced_to_date"):
                            if field in v and v[field] is not None and not updated_cp.get(field):
                                updated_cp[field] = v[field]
                        break

        now_iso = datetime.now(timezone.utc).isoformat()
        updated_cp["updated_at"] = now_iso
        updated_cp["status"] = status
        if last_alter_id > 0 or "last_alter_id" not in updated_cp:
            updated_cp["last_alter_id"] = max(last_alter_id, updated_cp.get("last_alter_id", 0))

        eff_from = last_synced_from_date if last_synced_from_date is not None else updated_cp.get("last_synced_from_date") or updated_cp.get("sync_from_date")
        eff_to = last_synced_to_date if last_synced_to_date is not None else updated_cp.get("last_synced_to_date") or updated_cp.get("sync_to_date")
        has_explicit_range = bool(last_synced_from_date is not None or last_synced_to_date is not None or eff_from or eff_to)
        _, _, target_range_key = normalize_sync_date_range(eff_from, eff_to)

        range_map = dict(updated_cp.get("date_range_checkpoints") or {})
        existing_range_entry = range_map.get(target_range_key)
        if isinstance(existing_range_entry, dict):
            prev_range_val = int(existing_range_entry.get("last_voucher_alter_id", 0) or 0)
        elif existing_range_entry is not None:
            prev_range_val = int(existing_range_entry or 0)
        else:
            prev_range_val = 0

        if force_voucher_alter_reset:
            new_voucher_alt = 0
            updated_cp["last_voucher_alter_id"] = 0
            if has_explicit_range:
                range_map[target_range_key] = {"last_voucher_alter_id": 0, "updated_at": now_iso}
        elif exact_voucher_alter:
            # Used by run-start watermark sync completion: write exact range watermark without max() against other FYs
            new_voucher_alt = max(0, int(last_voucher_alter_id or 0))
            updated_cp["last_voucher_alter_id"] = new_voucher_alt
            range_map[target_range_key] = {"last_voucher_alter_id": new_voucher_alt, "updated_at": now_iso}
        elif last_voucher_alter_id > 0 or "last_voucher_alter_id" not in updated_cp:
            # Only apply monotonic max within the same canonical date range (never across different FYs)
            baseline = prev_range_val if (target_range_key in range_map or has_explicit_range) else int(updated_cp.get("last_voucher_alter_id", 0) or 0)
            new_voucher_alt = max(int(last_voucher_alter_id or 0), baseline)
            updated_cp["last_voucher_alter_id"] = new_voucher_alt
            if has_explicit_range:
                range_map[target_range_key] = {"last_voucher_alter_id": new_voucher_alt, "updated_at": now_iso}

        if range_map:
            updated_cp["date_range_checkpoints"] = range_map

        if stats:
            updated_cp["stats"] = stats
        if company_name:
            updated_cp["company_name"] = company_name
        if cloud_company_id:
            updated_cp["cloud_company_id"] = cloud_company_id
        if last_synced_from_date:
            updated_cp["last_synced_from_date"] = str(last_synced_from_date)
        if last_synced_to_date:
            updated_cp["last_synced_to_date"] = str(last_synced_to_date)

        all_cps[primary_key] = updated_cp
        if company_name and company_name != primary_key:
            all_cps[company_name] = updated_cp
        if cloud_company_id and cloud_company_id != primary_key:
            all_cps[cloud_company_id] = updated_cp

        try:
            _write_checkpoints_atomic(all_cps)
        except Exception as exc:
            logger.warning(f"Could not persist sync checkpoint: {exc}")


def get_company_sync_dates(company_key: str) -> Tuple[Optional[str], Optional[str], bool]:
    """Returns (from_date, to_date, is_configured) for a company from persistent checkpoints."""
    if not company_key:
        return None, None, False
    clean_key = str(company_key).strip()
    all_cps = get_all_local_checkpoints()

    # 1. Direct checkpoint lookup
    cp = get_local_checkpoint(clean_key) or {}

    # 2. If not configured or dates missing, search all_cps for matching company_name or cloud_company_id
    if not (cp.get("date_configured") and cp.get("sync_from_date") and cp.get("sync_to_date")):
        for k, v in all_cps.items():
            if isinstance(v, dict):
                c_name = str(v.get("company_name", "")).strip().lower()
                c_cid = str(v.get("cloud_company_id", "")).strip().lower()
                if clean_key.lower() in (k.lower(), c_name, c_cid):
                    if v.get("date_configured") and v.get("sync_from_date") and v.get("sync_to_date"):
                        cp = v
                        break

    f_date = cp.get("sync_from_date")
    t_date = cp.get("sync_to_date")
    is_conf = bool(cp.get("date_configured", False) and f_date and t_date)
    return f_date, t_date, is_conf


def save_company_sync_dates(
    company_key: str,
    from_date: str,
    to_date: str,
    fy_label: str = "",
    company_name: str = "",
    reset_voucher_checkpoint: bool = False,
    cloud_company_id: str = ""
) -> None:
    """Persists sync date range (from_date, to_date) into company checkpoint."""
    if not company_key and not company_name:
        return
    with _CHECKPOINT_LOCK:
        primary_key = str(company_key or company_name).strip()
        all_cps = get_all_local_checkpoints()

        # Look up existing checkpoint across candidate keys
        candidate_keys = [k for k in [
            primary_key,
            str(company_key).strip() if company_key else None,
            str(company_name).strip() if company_name else None,
            str(cloud_company_id).strip() if cloud_company_id else None
        ] if k]

        existing = {}
        for ck in candidate_keys:
            cand = all_cps.get(ck)
            if isinstance(cand, dict) and cand:
                existing = dict(cand)
                break
        if not existing:
            existing = get_local_checkpoint(primary_key) or {}
        updated_cp = dict(existing)

        updated_cp["sync_from_date"] = from_date
        updated_cp["sync_to_date"] = to_date
        if fy_label:
            updated_cp["financial_year"] = fy_label
        updated_cp["date_configured"] = True
        if company_name:
            updated_cp["company_name"] = company_name

        # Try to resolve cloud_company_id if not explicitly provided
        resolved_cloud_id = cloud_company_id or updated_cp.get("cloud_company_id") or ""
        if not resolved_cloud_id:
            for ck in candidate_keys:
                cand = all_cps.get(ck)
                if isinstance(cand, dict) and cand.get("cloud_company_id"):
                    resolved_cloud_id = str(cand["cloud_company_id"]).strip()
                    break
        if resolved_cloud_id:
            updated_cp["cloud_company_id"] = resolved_cloud_id

        # Reset voucher alter id checkpoint ONLY for the newly selected range so other completed ranges remain intact
        _, _, new_range_key = normalize_sync_date_range(from_date, to_date)
        if reset_voucher_checkpoint:
            range_map = dict(updated_cp.get("date_range_checkpoints") or {})
            range_map[new_range_key] = {
                "last_voucher_alter_id": 0,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            updated_cp["date_range_checkpoints"] = range_map
            updated_cp["last_voucher_alter_id"] = 0

        all_cps[primary_key] = updated_cp
        if company_name and company_name != primary_key:
            all_cps[company_name] = updated_cp
        if resolved_cloud_id and resolved_cloud_id != primary_key:
            all_cps[resolved_cloud_id] = updated_cp

        try:
            _write_checkpoints_atomic(all_cps)
            logger.info(f"Saved sync dates for '{primary_key}': {from_date} -> {to_date} ({fy_label})")
        except Exception as exc:
            logger.error(f"Failed to persist company sync dates: {exc}")

def format_to_tally_date(date_str: Optional[str]) -> str:

    """Converts any date string (YYYY-MM-DD, DD-MM-YYYY, etc.) to Tally's YYYYMMDD format."""

    if not date_str:

        return ""

    clean = str(date_str).strip()

    import re

    from datetime import datetime

    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y%m%d", "%d/%m/%Y", "%d-%b-%Y"):

        try:

            dt = datetime.strptime(clean, fmt)

            return dt.strftime("%Y%m%d")

        except ValueError:

            pass

    digits = re.sub(r'[^0-9]', '', clean)

    return digits if len(digits) == 8 else clean



def _get_machine_guid_device_id() -> Optional[str]:
    """Derives a deterministic UUID from Windows MachineGuid so reinstalls keep the same deviceId."""
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
        ) as key:
            machine_guid, _ = winreg.QueryValueEx(key, "MachineGuid")
            clean_guid = str(machine_guid or "").strip().lower()
            if clean_guid:
                return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"ctrlbooks.device.{clean_guid}"))
    except Exception:
        pass
    return None


def get_or_create_device_id() -> str:

    """Returns persistent unique hardware device identifier."""

    target_file = DEVICE_CONFIG_FILE

    if target_file.exists():

        try:

            with open(target_file, "r", encoding="utf-8") as f:

                data = json.load(f)

                dev_id = data.get("deviceId") or data.get("device_id")

                if dev_id:

                    return str(dev_id)

        except Exception:

            pass



    new_device_id = _get_machine_guid_device_id() or str(uuid.uuid4())

    try:

        DEVICE_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)

        with open(DEVICE_CONFIG_FILE, "w", encoding="utf-8") as f:

            json.dump({"deviceId": new_device_id, "created_at": datetime.now(timezone.utc).isoformat()}, f, indent=2)

    except Exception as exc:

        logger.warning(f"Could not persist device ID file: {exc}")



    return new_device_id



def format_tally_date(d_str: Optional[str]) -> str:

    """Formats Tally date string (YYYYMMDD, DD-Mon-YYYY, etc.) to YYYY-MM-DD."""

    if not d_str or not str(d_str).strip():

        return "2022-04-01"

    s = str(d_str).strip()

    if len(s) == 8 and s.isdigit():

        return f"{s[:4]}-{s[4:6]}-{s[6:]}"

    if len(s) == 10 and s[4] == '-' and s[7] == '-':

        return s

    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d-%m-%Y", "%d/%m/%Y"):

        try:

            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")

        except Exception:

            pass

    return s



def classify_ledger_type(parent: Optional[str], raw_type: Optional[str] = None) -> str:

    """Classifies ledger type into CUSTOMER, VENDOR, BANK, CASH, EXPENSE, INCOME, TAX, ASSET, LIABILITY, or GENERAL."""

    if raw_type and str(raw_type).strip():

        return str(raw_type).strip().upper()

    if not parent:

        return "GENERAL"

    p = str(parent).strip().lower()

    if "debtor" in p or "customer" in p:

        return "CUSTOMER"

    elif "creditor" in p or "supplier" in p or "vendor" in p:

        return "VENDOR"

    elif "bank" in p:

        return "BANK"

    elif "cash" in p:

        return "CASH"

    elif "sales" in p:

        return "SALES"

    elif "purchase" in p:

        return "PURCHASE"

    elif "expense" in p:

        return "EXPENSE"

    elif "income" in p or "revenue" in p:

        return "INCOME"

    elif "tax" in p or "duties" in p or "gst" in p or "vat" in p or "tds" in p:

        return "TAX"

    elif "asset" in p or "stock" in p or "deposit" in p or "investment" in p:

        return "ASSET"

    elif "liabilit" in p or "loan" in p or "capital" in p or "provision" in p:

        return "LIABILITY"

    return "GENERAL"

