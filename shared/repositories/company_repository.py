from typing import List, Optional, Dict, Any
from datetime import datetime, timezone
import uuid

from shared.cloud.helpers import (
    _CHECKPOINT_LOCK,
    _write_checkpoints_atomic,
    get_local_checkpoint,
    set_local_checkpoint,
    get_all_local_checkpoints,
    _normalize_checkpoint_key,
)
from shared.logging_config import get_logger

logger = get_logger("app.repositories.company")


def _find_matching_checkpoint_keys(all_cps: Dict[str, Any], *identifiers: Optional[str]) -> List[str]:
    norm_targets = {_normalize_checkpoint_key(i) for i in identifiers if i and str(i).strip()}
    raw_targets = {str(i).strip().lower() for i in identifiers if i and str(i).strip()}
    matched: List[str] = []
    for k, v in all_cps.items():
        k_str = str(k).strip()
        if k_str.lower() in raw_targets or _normalize_checkpoint_key(k_str) in norm_targets:
            matched.append(k)
            continue
        if isinstance(v, dict):
            c_name = str(v.get("company_name") or v.get("name") or "").strip()
            c_id = str(v.get("cloud_company_id") or "").strip()
            if (
                c_name.lower() in raw_targets
                or _normalize_checkpoint_key(c_name) in norm_targets
                or (c_id and c_id.lower() in raw_targets)
            ):
                matched.append(k)
    return matched


def _build_local_checkpoint_configs(all_cps: Dict[str, Any], include_hidden: bool = False) -> List[Dict[str, Any]]:
    seen_names = set()
    local_res: List[Dict[str, Any]] = []
    for k, val in all_cps.items():
        if not isinstance(val, dict):
            continue
        if not include_hidden and val.get("hidden_from_dashboard") is True:
            continue
        c_name = val.get("company_name") or k
        norm_name = str(c_name).strip().lower()
        if not norm_name or norm_name in seen_names:
            continue
        seen_names.add(norm_name)
        c_id = val.get("cloud_company_id") or str(uuid.uuid4())
        local_res.append({
            "id": c_id,
            "cloud_company_id": val.get("cloud_company_id"),
            "source_type": str(val.get("source_type") or "TALLY"),
            "company_name": c_name,
            "name": c_name,
            "company_guid": val.get("company_guid"),
            "financial_year_from": val.get("financial_year_from", "01-Apr-2025"),
            "is_sync_enabled": bool(val.get("is_sync_enabled", True)),
            "hidden_from_dashboard": bool(val.get("hidden_from_dashboard", False)),
            "status": val.get("status", "CONNECTED"),
            "last_sync_at": val.get("updated_at"),
            "last_alter_id": val.get("last_alter_id", 0),
            "last_voucher_alter_id": val.get("last_voucher_alter_id", 0),
            "stats": val.get("stats", {"ledgers": 0, "vouchers": 0, "items": 0}),
        })
    return local_res


def get_all_company_configs(
    organization_id: Optional[str] = None,
    device_id: Optional[str] = None,
    email: Optional[str] = None,
    allow_all: bool = False,
    include_hidden: bool = False,
) -> List[Dict[str, Any]]:
    """
    Fetches company configurations strictly in Pure Cloud + local JSON checkpoint mode.
    Retrieves canonical linked companies from Cloud API when authenticated and enriches
    them with persistent local checkpoints, falling back to local checkpoints offline.
    """
    if not allow_all:
        try:
            from shared.auth.cloud_auth_service import cloud_auth_service
            if cloud_auth_service.is_authenticated:
                ok, cloud_comps = cloud_auth_service.get_cloud_companies()
                if ok and isinstance(cloud_comps, list) and cloud_comps:
                    results = []
                    for c in cloud_comps:
                        c_id = str(c.get("id") or c.get("_id") or "")
                        c_name = c.get("tallyCompanyName") or c.get("companyName") or c.get("name") or ""
                        c_guid = c.get("tallyCompanyGuid") or c.get("companyGuid")
                        cp = get_local_checkpoint(c_id) or get_local_checkpoint(c_name) or {}
                        if not include_hidden and cp.get("hidden_from_dashboard") is True:
                            continue
                        cloud_enabled = c.get("isSyncEnabled", c.get("is_sync_enabled", True))
                        is_enabled = cp["is_sync_enabled"] if "is_sync_enabled" in cp else cloud_enabled
                        results.append({
                            "id": c_id,
                            "cloud_company_id": c_id,
                            "source_type": "TALLY",
                            "company_name": c_name,
                            "name": c_name,
                            "company_guid": c_guid,
                            "financial_year_from": c.get("financial_year_from", "01-Apr-2025"),
                            "is_sync_enabled": bool(is_enabled),
                            "hidden_from_dashboard": bool(cp.get("hidden_from_dashboard", False)),
                            "status": cp.get("status") or c.get("status", "CONNECTED"),
                            "last_sync_at": cp.get("updated_at") or c.get("last_sync_at"),
                            "last_alter_id": cp.get("last_alter_id", 0),
                            "last_voucher_alter_id": cp.get("last_voucher_alter_id", 0),
                            "stats": cp.get("stats", {"ledgers": 0, "vouchers": 0, "items": 0}),
                            "organizationId": str(c.get("organizationId") or c.get("organization_id") or ""),
                        })
                    return results
        except Exception as exc:
            logger.debug(f"Cloud fetch for get_all_company_configs notice: {exc}")

    try:
        cps = get_all_local_checkpoints()
        if cps:
            return _build_local_checkpoint_configs(cps, include_hidden=include_hidden)
    except Exception as exc:
        logger.debug(f"Local checkpoint company lookup notice: {exc}")

    return []


def get_enabled_company_configs(source_type: str) -> List[Dict[str, Any]]:
    """Fetches company configs for a given source type where is_sync_enabled == True."""
    all_configs = get_all_company_configs()
    if all_configs:
        return [
            c for c in all_configs
            if str(c.get("source_type", "")).upper() == source_type.upper() and c.get("is_sync_enabled", True)
        ]
    return []


def is_company_sync_enabled(source_type: str, company_name: str) -> bool:
    """Checks if sync is enabled for a specific company."""
    cp = get_local_checkpoint(company_name)
    if cp and "is_sync_enabled" in cp:
        return bool(cp["is_sync_enabled"])

    all_configs = get_all_company_configs()
    for c in all_configs:
        c_n = c.get("company_name") or c.get("name")
        if c_n and c_n.strip().lower() == company_name.strip().lower():
            return bool(c.get("is_sync_enabled", True))

    return True


def upsert_company_config(
    source_type: str,
    company_name: str,
    company_guid: Optional[str] = None,
    financial_year_from: Optional[str] = None,
    status: str = "CONNECTED",
    organization_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Inserts or updates a company configuration record in local checkpoints without redundant disk writes."""
    with _CHECKPOINT_LOCK:
        all_cps = get_all_local_checkpoints()
        existing = get_local_checkpoint(company_name)
        cp: Dict[str, Any] = dict(existing or {})
        norm_source = source_type.upper() if source_type else str(cp.get("source_type") or "TALLY").upper()

        is_existing_entry = existing is not None and company_name in all_cps
        unchanged = (
            is_existing_entry
            and (not company_guid or cp.get("company_guid") == company_guid)
            and (not financial_year_from or cp.get("financial_year_from") == financial_year_from)
            and str(cp.get("source_type") or "").upper() == norm_source
            and str(cp.get("company_name") or "") == company_name
            and "is_sync_enabled" in cp
        )
        if unchanged:
            return {"company_name": company_name, "is_sync_enabled": bool(cp.get("is_sync_enabled", True))}

        now_iso = datetime.now(timezone.utc).isoformat()
        cp.setdefault("status", status)
        if not cp.get("status"):
            cp["status"] = status
        cp["company_name"] = company_name
        cp["updated_at"] = now_iso
        if company_guid:
            cp["company_guid"] = company_guid
        if financial_year_from:
            cp["financial_year_from"] = financial_year_from
        if source_type:
            cp["source_type"] = norm_source
        cp.setdefault("is_sync_enabled", True)
        cp.setdefault("last_alter_id", 0)
        all_cps[company_name] = cp
        if cp.get("cloud_company_id"):
            all_cps[str(cp["cloud_company_id"])] = cp
        try:
            _write_checkpoints_atomic(all_cps)
        except Exception as exc:
            logger.debug(f"Could not persist company config checkpoint: {exc}")

    return {"company_name": company_name, "is_sync_enabled": bool(cp.get("is_sync_enabled", True))}


def set_company_sync_enabled(source_type: str, company_name: str, is_enabled: bool) -> bool:
    """Toggles sync ON/OFF for a target company in local checkpoints."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with _CHECKPOINT_LOCK:
        all_cps = get_all_local_checkpoints()
        cp: Dict[str, Any] = dict(get_local_checkpoint(company_name) or {"company_name": company_name})
        cp["source_type"] = source_type.upper()
        cp["is_sync_enabled"] = bool(is_enabled)
        cp["updated_at"] = now_iso
        norm_target = _normalize_checkpoint_key(company_name)
        matched_keys = [
            k for k, v in all_cps.items()
            if _normalize_checkpoint_key(k) == norm_target
            or (isinstance(v, dict) and _normalize_checkpoint_key(str(v.get("company_name") or "")) == norm_target)
        ]
        if not matched_keys:
            matched_keys = [company_name]
        for k in matched_keys:
            all_cps[k] = cp
        try:
            _write_checkpoints_atomic(all_cps)
        except Exception as exc:
            logger.debug(f"Could not persist sync toggle checkpoint: {exc}")
    return True


def is_company_hidden_from_dashboard(company_id_or_name: str, cloud_company_id: str = "") -> bool:
    """Checks whether a company has been locally removed/hidden from the dashboard."""
    with _CHECKPOINT_LOCK:
        all_cps = get_all_local_checkpoints()
        for k in _find_matching_checkpoint_keys(all_cps, company_id_or_name, cloud_company_id):
            val = all_cps.get(k)
            if isinstance(val, dict) and val.get("hidden_from_dashboard") is True:
                return True
    return False


def hide_company_from_dashboard(
    company_id_or_name: str,
    company_name: str = "",
    cloud_company_id: str = "",
) -> bool:
    """Marks a company as hidden_from_dashboard in local JSON checkpoints without deleting Cloud data."""
    target_name = str(company_name or company_id_or_name or "").strip()
    if not target_name and not cloud_company_id:
        return False
    now_iso = datetime.now(timezone.utc).isoformat()
    with _CHECKPOINT_LOCK:
        all_cps = get_all_local_checkpoints()
        matched = _find_matching_checkpoint_keys(all_cps, company_id_or_name, target_name, cloud_company_id)
        if not matched:
            base = dict(get_local_checkpoint(target_name) or {})
            base.setdefault("company_name", target_name)
            if cloud_company_id:
                base["cloud_company_id"] = str(cloud_company_id).strip()
            base["hidden_from_dashboard"] = True
            base["updated_at"] = now_iso
            all_cps[target_name] = base
        else:
            for k in matched:
                entry = dict(all_cps[k]) if isinstance(all_cps[k], dict) else {}
                entry.setdefault("company_name", target_name)
                if cloud_company_id and not entry.get("cloud_company_id"):
                    entry["cloud_company_id"] = str(cloud_company_id).strip()
                entry["hidden_from_dashboard"] = True
                entry["updated_at"] = now_iso
                all_cps[k] = entry
        try:
            _write_checkpoints_atomic(all_cps)
        except Exception as exc:
            logger.debug(f"Could not persist hidden_from_dashboard state: {exc}")
    return True


def unhide_company_on_dashboard(
    company_id_or_name: str,
    company_name: str = "",
    cloud_company_id: str = "",
) -> bool:
    """Restores visibility for a previously hidden company (e.g. on explicit reconnect or link)."""
    target_name = str(company_name or company_id_or_name or "").strip()
    if not target_name and not cloud_company_id:
        return False
    now_iso = datetime.now(timezone.utc).isoformat()
    changed = False
    with _CHECKPOINT_LOCK:
        all_cps = get_all_local_checkpoints()
        for k in _find_matching_checkpoint_keys(all_cps, company_id_or_name, target_name, cloud_company_id):
            val = all_cps.get(k)
            if isinstance(val, dict) and val.get("hidden_from_dashboard"):
                entry = dict(val)
                entry["hidden_from_dashboard"] = False
                entry["updated_at"] = now_iso
                all_cps[k] = entry
                changed = True
        if changed:
            try:
                _write_checkpoints_atomic(all_cps)
            except Exception as exc:
                logger.debug(f"Could not persist unhide company state: {exc}")
    return changed


def delete_company_config(company_id_or_name: str) -> bool:
    """Deletes a company config by ID or name from local checkpoints."""
    with _CHECKPOINT_LOCK:
        all_cps = get_all_local_checkpoints()
        norm_target = _normalize_checkpoint_key(company_id_or_name)
        keys_to_remove = []
        for k, v in all_cps.items():
            if str(k) == str(company_id_or_name) or _normalize_checkpoint_key(k) == norm_target:
                keys_to_remove.append(k)
                continue
            if isinstance(v, dict):
                c_name = str(v.get("company_name") or v.get("name") or "")
                c_id = str(v.get("cloud_company_id") or "")
                if _normalize_checkpoint_key(c_name) == norm_target or c_id == str(company_id_or_name):
                    keys_to_remove.append(k)
        for k in keys_to_remove:
            all_cps.pop(k, None)
        try:
            _write_checkpoints_atomic(all_cps)
        except Exception as exc:
            logger.debug(f"Could not persist company config deletion: {exc}")
    return True


def update_company_last_alter_id(source_type: str, company_name: str, last_alter_id: int) -> bool:
    """Updates last_alter_id checkpoint for a company in local checkpoints."""
    set_local_checkpoint(
        company_key=company_name,
        last_alter_id=last_alter_id,
        company_name=company_name,
    )
    return True
