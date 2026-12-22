import gzip
import json
import httpx
from typing import Dict, Any, Optional, Tuple, List
from shared.logging_config import get_logger
from shared.cloud.helpers import (
    format_tally_date,
    classify_ledger_type,
)

logger = get_logger("app.cloud.sync_client")


def build_reporting_summary(
    pl_data: Optional[Dict[str, Any]],
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Builds the company-level reportingSummary payload sent once per sync period."""
    if not isinstance(pl_data, dict) or not pl_data:
        return None

    def _cat_obj(val: Any) -> Dict[str, Any]:
        if isinstance(val, dict):
            return {
                "totalAmount": round(float(val.get("totalAmount") or 0.0), 2),
                "ledgers": list(val.get("ledgers") or []),
            }
        return {"totalAmount": 0.0, "ledgers": []}

    raw_period_val = pl_data.get("period")
    raw_period: Dict[str, Any] = raw_period_val if isinstance(raw_period_val, dict) else {}
    p_start = str(raw_period.get("startDate") or start_date or "")
    p_end = str(raw_period.get("endDate") or end_date or "")
    pl_sum_val = pl_data.get("plSummary")
    pl_sum: Dict[str, Any] = pl_sum_val if isinstance(pl_sum_val, dict) else {}

    summary_out: Dict[str, Any] = {
        "salesAccounts": _cat_obj(pl_data.get("salesAccounts")),
        "purchaseAccounts": _cat_obj(pl_data.get("purchaseAccounts")),
        "directExpenses": _cat_obj(pl_data.get("directExpenses")),
        "indirectExpenses": _cat_obj(pl_data.get("indirectExpenses")),
        "directIncomes": _cat_obj(pl_data.get("directIncomes")),
        "indirectIncomes": _cat_obj(pl_data.get("indirectIncomes")),
        "plSummary": {
            "openingStock": round(float(pl_sum.get("openingStock") or 0.0), 2),
            "closingStock": round(float(pl_sum.get("closingStock") or 0.0), 2),
            "grossProfit": round(float(pl_sum.get("grossProfit") or 0.0), 2),
            "nettProfit": round(float(pl_sum.get("nettProfit") or 0.0), 2),
            "purchaseAccountsTotal": round(float(pl_sum.get("purchaseAccountsTotal") or pl_sum.get("purchaseAccounts") or 0.0), 2),
            "salesAccountsTotal": round(float(pl_sum.get("salesAccountsTotal") or pl_sum.get("salesAccounts") or 0.0), 2),
            "purchaseAccounts": round(float(pl_sum.get("purchaseAccounts") or 0.0), 2),
            "salesAccounts": round(float(pl_sum.get("salesAccounts") or 0.0), 2),
            "directExpenses": round(float(pl_sum.get("directExpenses") or 0.0), 2),
            "indirectExpenses": round(float(pl_sum.get("indirectExpenses") or 0.0), 2),
            "directIncomes": round(float(pl_sum.get("directIncomes") or 0.0), 2),
            "indirectIncomes": round(float(pl_sum.get("indirectIncomes") or 0.0), 2),
        },
    }
    if p_start or p_end:
        summary_out["period"] = {"startDate": p_start, "endDate": p_end}
    return summary_out


def build_voucher_batch_record(
    r: Dict[str, Any],
    sync_id: str = "",
    sync_type: str = "INCREMENTAL",
    is_full_replace: bool = False,
    fmt_start: Optional[str] = None,
    fmt_end: Optional[str] = None,
    pl_ledger_map: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Formats a parsed voucher dict into the slim nested {voucher, sync} batch record."""
    if isinstance(r.get("voucher"), dict) and isinstance(r.get("sync"), dict):
        # Already mapped into canonical {voucher, sync} format; strip any accidental reportingSummary
        v_copy = dict(r["voucher"])
        s_copy = dict(r["sync"])
        s_copy.setdefault("jobId", sync_id)
        s_copy.setdefault("type", sync_type)
        s_copy.setdefault("isFullReplace", is_full_replace)
        if fmt_start:
            s_copy.setdefault("startDate", fmt_start)
        if fmt_end:
            s_copy.setdefault("endDate", fmt_end)
        s_copy.setdefault("status", "SYNCED")
        return {"voucher": v_copy, "sync": s_copy}

    raw_val = r.get("raw")
    raw_dict: Dict[str, Any] = dict(raw_val) if isinstance(raw_val, dict) else {}

    v_num = str(r.get("voucherNumber") or r.get("voucher_number") or raw_dict.get("name") or raw_dict.get("vouchernumber") or "")
    v_type = str(r.get("voucherType") or r.get("voucher_type") or raw_dict.get("parent") or raw_dict.get("vouchertypename") or "Sales")
    v_party = str(r.get("partyLedger") or r.get("party_ledger") or raw_dict.get("party") or raw_dict.get("partyledgername") or "Cash")

    v_group = str(r.get("voucherGroup") or raw_dict.get("voucherGroup") or "").strip()
    if not v_group or (pl_ledger_map and v_group in (v_type, "General", "Sales Accounts")):
        from shared.cloud.voucher_group_resolver import resolve_voucher_group
        v_group = resolve_voucher_group(r, pl_ledger_map=pl_ledger_map)

    raw_amt = r.get("amount")
    if raw_amt is None:
        raw_amt = raw_dict.get("amount", raw_dict.get("closing_balance", raw_dict.get("closingbalance", 0.0)))
    try:
        amt_val = abs(float(raw_amt)) if raw_amt is not None else 0.0
    except (ValueError, TypeError):
        amt_val = 0.0

    d_val = r.get("date") or raw_dict.get("date") or r.get("effectiveDate")
    formatted_date = format_tally_date(d_val) or "2023-04-01"
    v_narr = str(r.get("narration") or raw_dict.get("narration") or "")
    t_ext_id = str(r.get("voucherId") or r.get("tallyExternalId") or r.get("guid") or raw_dict.get("guid") or v_num)
    alter_id = int(raw_dict.get("alterid") or r.get("alterid") or r.get("alter_id") or r.get("alterId") or 0)

    adv_settings = r.get("advancedSettings") or raw_dict.get("advancedSettings") or {}
    if not isinstance(adv_settings, dict):
        adv_settings = {}
    ref_num = str(r.get("reference") or raw_dict.get("reference") or "")
    ref_date = str(r.get("referenceDate") or raw_dict.get("referenceDate") or formatted_date)
    pos_val = str(r.get("placeOfSupply") or raw_dict.get("placeOfSupply") or "")
    party_gstin_val = str(r.get("partyGstin") or r.get("party_gstin") or r.get("gstin") or raw_dict.get("partyGstin") or raw_dict.get("partygstin") or "")

    inv_items = list(r.get("inventoryEntries") or r.get("items") or [])
    raw_ledger_lines = r.get("ledgerEntries") or r.get("lines") or []
    bills = list(r.get("billAllocations") or [])
    banks = list(r.get("bankAllocations") or [])

    mapped_ledger_entries = []
    for le in raw_ledger_lines:
        if not isinstance(le, dict):
            continue
        le_bills = []
        for b_idx, b in enumerate(le.get("billAllocations") or []):
            if not isinstance(b, dict):
                continue
            le_bills.append({
                "id": str(b.get("id") or b.get("tallyExternalId") or f"{t_ext_id}:bill:{b_idx}"),
                "name": str(b.get("name") or b.get("billName") or v_num),
                "type": str(b.get("type") or b.get("billType") or "On Account"),
                "amount": float(b.get("amount") or 0.0),
                "party": str(b.get("party") or le.get("ledgerName") or v_party),
                "date": str(b.get("date") or formatted_date),
            })
        mapped_ledger_entries.append({
            "ledgerName": str(le.get("ledgerName") or ""),
            "amount": float(le.get("amount") or 0.0),
            "isDeemedPositive": bool(le.get("isDeemedPositive", False)),
            "isPartyLedger": bool(le.get("isPartyLedger", False)),
            "billAllocations": le_bills,
            "bankAllocations": list(le.get("bankAllocations") or []),
            "description": str(le.get("description") or ""),
        })

    dispatch_doc_no = str(adv_settings.get("dispatchDocNo") or r.get("dispatchDocNo") or raw_dict.get("dispatchDocNo") or "")
    dispatched_through = str(adv_settings.get("dispatchedThrough") or r.get("dispatchedThrough") or raw_dict.get("dispatchedThrough") or "")
    destination = str(adv_settings.get("destination") or r.get("destination") or raw_dict.get("destination") or "")
    vehicle_no = str(adv_settings.get("vehicleNo") or adv_settings.get("carrier") or r.get("vehicleNo") or raw_dict.get("vehicleNo") or "")
    carrier_val = str(adv_settings.get("carrier") or r.get("carrier") or vehicle_no)
    dispatch_date = str(adv_settings.get("dispatchDate") or adv_settings.get("dispatch_date") or r.get("dispatchDate") or r.get("dispatch_date") or raw_dict.get("dispatchDate") or "")
    order_no = str(adv_settings.get("orderNo") or r.get("orderNo") or raw_dict.get("orderNo") or "")
    order_date = str(adv_settings.get("orderDate") or r.get("orderDate") or raw_dict.get("orderDate") or "")
    terms_val = str(adv_settings.get("terms") or r.get("terms") or raw_dict.get("terms") or "")
    consignee_name = str(adv_settings.get("consigneeName") or r.get("consigneeName") or raw_dict.get("consigneeName") or "")
    consignee_address = str(adv_settings.get("consigneeAddress") or r.get("consigneeAddress") or raw_dict.get("consigneeAddress") or "")
    consignee_state = str(adv_settings.get("consigneeState") or r.get("consigneeState") or raw_dict.get("consigneeState") or "")
    consignee_country = str(adv_settings.get("consigneeCountry") or r.get("consigneeCountry") or raw_dict.get("consigneeCountry") or "")
    consignee_pincode = str(adv_settings.get("consigneePincode") or r.get("consigneePincode") or raw_dict.get("consigneePincode") or "")
    consignee_gstin = str(adv_settings.get("consigneeGstin") or r.get("consigneeGstin") or raw_dict.get("consigneeGstin") or "")

    sync_meta: Dict[str, Any] = {
        "jobId": sync_id,
        "type": sync_type,
        "isFullReplace": is_full_replace,
        "status": "SYNCED",
    }
    if fmt_start:
        sync_meta["startDate"] = fmt_start
    if fmt_end:
        sync_meta["endDate"] = fmt_end

    return {
        "voucher": {
            "id": t_ext_id,
            "tallyExternalId": t_ext_id,
            "alterId": alter_id,
            "number": v_num,
            "invoiceNumber": v_num,
            "type": v_type,
            "parent": str(raw_dict.get("parent") or v_type),
            "group": str(v_group),
            "invoiceType": v_type,
            "parentVoucherType": str(r.get("parentVoucherType") or raw_dict.get("parentVoucherType") or ""),
            "date": formatted_date,
            "invoiceDate": formatted_date,
            "reference": ref_num,
            "referenceDate": ref_date,
            "amount": float(amt_val),
            "narration": v_narr,
            "party": {
                "name": v_party,
                "ledgerName": v_party,
                "gstin": party_gstin_val,
                "placeOfSupply": pos_val,
            },
            "ledgerEntries": mapped_ledger_entries,
            "inventoryEntries": inv_items,
            "bankAllocations": banks,
            "billAllocations": bills,
            "dispatch": {
                "documentNo": dispatch_doc_no,
                "dispatchedThrough": dispatched_through,
                "destination": destination,
                "carrier": carrier_val,
                "vehicleNo": vehicle_no,
                "date": dispatch_date,
            },
            "order": {
                "number": order_no,
                "date": order_date,
                "terms": terms_val,
            },
            "consignee": {
                "name": consignee_name,
                "address": consignee_address,
                "state": consignee_state,
                "country": consignee_country,
                "pincode": consignee_pincode,
                "gstin": consignee_gstin,
            },
        },
        "sync": sync_meta,
    }


def _is_24_hex_id(val: Any) -> bool:
    import re
    return bool(val and isinstance(val, (str, bytes)) and re.match(r"^[0-9a-fA-F]{24}$", str(val).strip()))


def _norm_name(s: str) -> str:
    import re
    return re.sub(r'[\s\.\(\)\-_]+', '', str(s or '')).lower()


class CloudSyncClient:
    """Handles cloud batch sync streaming operations (sync/start, sync/batch, sync/complete)."""

    def __init__(self, auth_service):
        self.auth = auth_service

    @property
    def base_url(self) -> str:
        return self.auth.base_url

    @property
    def access_token(self) -> Optional[str]:
        return self.auth.access_token

    @property
    def refresh_token_val(self) -> Optional[str]:
        return self.auth.refresh_token_val

    @property
    def _device_id(self) -> str:
        return self.auth._device_id

    def _get_client(self, timeout: float = 30.0) -> httpx.Client:
        return self.auth._get_client(timeout)

    def refresh_token(self):
        return self.auth.refresh_token()

    def get_cloud_companies(self):
        return self.auth.get_cloud_companies()

    def link_company(self, company_name: str, company_guid: str = ""):
        return self.auth.link_company(company_name, company_guid)

    def _extract_error_message(self, res: httpx.Response, data: Dict[str, Any], default_msg: str) -> str:
        return self.auth._extract_error_message(res, data, default_msg)

    def sync_start(
        self,
        company_name: str,
        company_guid: str = "",
        sync_type: str = "INCREMENTAL",
        total_records: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
        company_id: Optional[str] = None
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Calls Cloud Sync Start endpoint (/sync/start)."""
        if not self.access_token:
            return False, "Not authenticated. Please login first.", {}

        import re, uuid
        def _is_24_hex_id(val: Any) -> bool:
            return bool(val and isinstance(val, (str, bytes)) and re.match(r"^[0-9a-fA-F]{24}$", str(val).strip()))

        def _norm_name(s: str) -> str:
            return re.sub(r'[\s\.\(\)\-_]+', '', str(s or '')).lower()

        target_cid = str(company_id).strip() if _is_24_hex_id(company_id) else None
        clean_name = str(company_name or "").strip()
        eff_guid = str(company_guid or "").strip()
        if not eff_guid or len(eff_guid) < 16 or eff_guid.lower() in ("none", "null", "undefined"):
            eff_guid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"ctrlbooks.tally.{clean_name.lower()}"))

        # 1. Lookup in Cloud companies list for canonical 24-character ObjectId
        if not target_cid:
            ok_c, c_list = self.get_cloud_companies()
            if ok_c and c_list:
                for c in c_list:
                    c_n = str(c.get("tallyCompanyName") or c.get("companyName") or c.get("name") or "").strip()
                    if c_n.lower() == clean_name.lower() or _norm_name(c_n) == _norm_name(clean_name):
                        c_cand = c.get("id") or c.get("_id")
                        if _is_24_hex_id(c_cand):
                            target_cid = str(c_cand).strip()
                            break

        # 2. Lookup in local checkpoint cache as fallback
        if not target_cid:
            from shared.cloud.helpers import get_local_checkpoint
            local_cp = get_local_checkpoint(clean_name)
            if local_cp and _is_24_hex_id(local_cp.get("cloud_company_id")):
                target_cid = str(local_cp["cloud_company_id"]).strip()

        # 3. If not found in cloud list, call link_company to obtain canonical cloud ObjectId
        last_link_err = ""
        if not target_cid:
            link_ok, link_msg, link_data = self.link_company(clean_name, eff_guid)
            if link_ok and isinstance(link_data, dict):
                c_cand = link_data.get("id") or link_data.get("_id")
                if _is_24_hex_id(c_cand):
                    target_cid = str(c_cand).strip()
            else:
                last_link_err = str(link_msg or "")

        # 4. If still not resolved, re-fetch cloud companies list as fallback
        if not target_cid:
            ok_c, c_list = self.get_cloud_companies()
            if ok_c and c_list:
                for c in c_list:
                    c_n = str(c.get("tallyCompanyName") or c.get("companyName") or c.get("name") or "").strip()
                    if c_n.lower() == clean_name.lower() or _norm_name(c_n) == _norm_name(clean_name):
                        c_cand = c.get("id") or c.get("_id")
                        if _is_24_hex_id(c_cand):
                            target_cid = str(c_cand).strip()
                            break

        # CRITICAL: If canonical 24-char ObjectId is still missing, NEVER use Tally GUID as cloud_company_id!
        if not target_cid or not _is_24_hex_id(target_cid):
            logger.error(f"Cannot start cloud sync for '{company_name}': Cloud server has not assigned a valid 24-character ObjectId. Link error: {last_link_err}")
            fail_reason = last_link_err if last_link_err else f"Company '{company_name}' could not be registered on cloud account. Please check internet connection."
            return False, fail_reason, {}

        # Persist the validated 24-character ObjectId into local checkpoint
        from shared.cloud.helpers import set_local_checkpoint
        set_local_checkpoint(
            company_key=target_cid,
            company_name=company_name,
            cloud_company_id=str(target_cid)
        )

        s_type = "INITIAL" if sync_type.upper() in ("INITIAL", "FULL") else "INCREMENTAL"

        url = f"{self.base_url}/sync/start"
        headers = {"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"}
        payload = {
            "companyId": str(target_cid),
            "type": s_type
        }
        logger.info(f"Calling Cloud Sync Start for '{company_name}' ({s_type}, companyId: {target_cid})")

        try:
            client = self._get_client(15.0)
            res = client.post(url, json=payload, headers=headers)
            data = res.json() if res.text else {}

            if res.status_code == 401 and self.refresh_token_val:
                refreshed, _ = self.refresh_token()
                if refreshed and self.access_token:
                    headers["Authorization"] = f"Bearer {self.access_token}"
                    res = client.post(url, json=payload, headers=headers)
                    data = res.json() if res.text else {}

            if res.status_code == 200 or data.get("success") is True:
                resp_data = data.get("data") or data
                msg = data.get("message", "Cloud sync session started successfully.")
                return True, msg, resp_data
            else:
                err_msg = self._extract_error_message(res, data, "Failed to start sync session")
                logger.warning(f"Cloud sync/start HTTP {res.status_code}: {err_msg}")
                return False, err_msg, {}
        except Exception as exc:
            logger.error(f"Error calling sync/start: {exc}")
            return False, f"Connection error starting sync session: {exc}", {}

    def sync_batch(
        self,
        sync_id: str,
        company_name: str,
        entity_type: str,
        items: list[Dict[str, Any]],
        batch_number: int = 1,
        is_last_batch: bool = False,
        company_id: Optional[str] = None,
        sync_type: str = "INCREMENTAL",
        is_full_replace: Optional[bool] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        pl_data: Optional[Dict[str, Any]] = None,
        compress_gzip: bool = False,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Calls Cloud Sync Batch endpoint (/companies/:id/sync/batch or /sync/batch)."""
        if not self.access_token:
            return False, "Not authenticated. Please login first.", {}

        # Resolve target company ObjectId (24 hex characters)
        target_cid = str(company_id).strip() if (company_id and _is_24_hex_id(company_id)) else (str(company_id).strip() if company_id else "")
        if not target_cid:
            from shared.cloud.helpers import get_local_checkpoint
            local_cp = get_local_checkpoint(company_name)
            if local_cp and local_cp.get("cloud_company_id"):
                target_cid = str(local_cp["cloud_company_id"]).strip()

        # Construct endpoint URL: /api/connector/:id/sync/batch (with fallbacks to /sync/batch & /companies/:id/sync/batch)
        clean_base = self.base_url.rstrip("/")
        if clean_base.endswith("/connector"):
            api_root = clean_base[:-len("/connector")]
        elif clean_base.endswith("/api"):
            api_root = clean_base
        else:
            api_root = clean_base

        candidate_urls = []
        if target_cid:
            primary_url = f"{self.base_url}/{target_cid}/sync/batch"
            candidate_urls.append(primary_url)
            candidate_urls.append(f"{self.base_url}/sync/batch")
            candidate_urls.append(f"{api_root}/companies/{target_cid}/sync/batch")
        else:
            primary_url = f"{self.base_url}/sync/batch"
            candidate_urls.append(primary_url)

        headers = {"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"}
        
        u_type = str(entity_type or "").strip().upper()
        if (
            "VOUCHER_TYPE" in u_type
            or "VOUCHERTYPE" in u_type
            or "STOCK_GROUP" in u_type
            or "STOCKGROUP" in u_type
            or u_type in ("GROUP", "GROUPS", "GODOWN", "GODOWNS", "UNIT", "UNITS")
        ):
            logger.warning(f"Unsupported cloud sync entity_type '{entity_type}': backend /sync/batch has no contract for this entity.")
            return False, f"Unsupported cloud entity type: {entity_type}", {}
        elif "LEDGER" in u_type:
            norm_entity = "LEDGER"
        elif "STOCK" in u_type:
            norm_entity = "STOCK"
        elif "SUPPLIER" in u_type or "VENDOR" in u_type:
            norm_entity = "SUPPLIER"
        elif "CUSTOMER" in u_type:
            norm_entity = "CUSTOMER"
        elif "PL" in u_type or "PROFIT" in u_type:
            norm_entity = "PL_ACCOUNTS"
        elif u_type in ("VOUCHER", "VOUCHERS", "INVOICE", "INVOICES", "SALES", "PURCHASE", "PAYMENT", "RECEIPT", "CONTRA", "JOURNAL"):
            norm_entity = "VOUCHER"
        else:
            logger.warning(f"Unsupported cloud sync entity_type '{entity_type}': refusing to map unknown entity to VOUCHER.")
            return False, f"Unsupported cloud entity type: {entity_type}", {}

        eff_full_replace = bool(is_full_replace) if is_full_replace is not None else bool(sync_type.upper() in ("INITIAL", "FULL"))
        eff_sync_type = "INITIAL" if eff_full_replace else "INCREMENTAL"

        # Format start and end dates
        fmt_start = format_tally_date(start_date) if start_date else None
        fmt_end = format_tally_date(end_date) if end_date else None

        if not fmt_start or not fmt_end:
            from shared.cloud.helpers import get_company_sync_dates
            f_d, t_d, is_conf = get_company_sync_dates(target_cid or company_name)
            if f_d and not fmt_start:
                fmt_start = format_tally_date(f_d)
            if t_d and not fmt_end:
                fmt_end = format_tally_date(t_d)

        records_to_send = []
        if norm_entity == "STOCK":
            for r in items:
                if not isinstance(r, dict):
                    continue
                t_ext_id = r.get("tallyExternalId") or r.get("guid") or r.get("name") or ""
                item_name = r.get("itemName") or r.get("name") or ""
                item_ext_id = r.get("itemTallyExternalId") or r.get("guid") or t_ext_id
                godown_val = r.get("godown") or "Main Location"
                parent_val = str(r.get("parent") or r.get("group") or "")
                group_val = str(r.get("group") or r.get("parent") or parent_val)
                cat_val = str(r.get("category") or "")

                try:
                    qty = float(r.get("quantity", 0.0) or r.get("closingBalance", 0.0) or 0.0)
                except (ValueError, TypeError):
                    qty = 0.0
                try:
                    rate = float(r.get("rate", 0.0) or r.get("closingRate", 0.0) or 0.0)
                except (ValueError, TypeError):
                    rate = 0.0
                try:
                    val = float(r.get("value", 0.0) or r.get("closingValue", 0.0) or 0.0)
                except (ValueError, TypeError):
                    val = 0.0
                if val == 0.0 and qty != 0.0 and rate != 0.0:
                    val = round(qty * rate, 2)

                try:
                    op_qty = float(r.get("openingBalance", 0.0) or 0.0)
                except (ValueError, TypeError):
                    op_qty = 0.0
                try:
                    op_rate = float(r.get("openingRate", 0.0) or 0.0)
                except (ValueError, TypeError):
                    op_rate = 0.0
                try:
                    op_val = float(r.get("openingValue", 0.0) or 0.0)
                except (ValueError, TypeError):
                    op_val = 0.0

                try:
                    gst_rate_val = float(r.get("gstRate") or r.get("gst_rate") or r.get("taxRate") or r.get("tax_rate") or 0.0)
                except (ValueError, TypeError):
                    gst_rate_val = 0.0

                taxability_val = str(r.get("taxability") or ("Taxable" if gst_rate_val > 0 else "Exempt"))
                unit_val = str(r.get("unit") or r.get("uom") or r.get("units") or r.get("unit_name") or r.get("baseUnits") or r.get("base_units") or "").strip()
                if not unit_val:
                    unit_val = "Pcs"
                hsn_val = str(r.get("hsnCode") or r.get("hsn_code") or r.get("hsn") or "").strip()
                batch_val = str(r.get("batch") or r.get("batchName") or r.get("batch_name") or "Primary Batch").strip()

                records_to_send.append({
                    "tallyExternalId": str(t_ext_id),
                    "itemName": str(item_name),
                    "name": str(item_name),
                    "itemTallyExternalId": str(item_ext_id),
                    "parent": parent_val,
                    "group": group_val,
                    "category": cat_val,
                    "godown": str(godown_val),
                    "batch": str(batch_val),
                    "quantity": qty,
                    "rate": rate,
                    "value": val,
                    "openingBalance": op_qty,
                    "openingRate": op_rate,
                    "openingValue": op_val,
                    "closingBalance": qty,
                    "closingRate": rate,
                    "closingValue": val,
                    "unit": unit_val,
                    "units": unit_val,
                    "uom": unit_val,
                    "unit_name": unit_val,
                    "baseUnits": unit_val,
                    "base_units": unit_val,
                    "unit_details": r.get("unit_details") or {},
                    "hsnCode": hsn_val,
                    "hsn_code": hsn_val,
                    "hsn": hsn_val,
                    "gstRate": gst_rate_val,
                    "gst_rate": gst_rate_val,
                    "taxRate": gst_rate_val,
                    "tax_rate": gst_rate_val,
                    "taxability": taxability_val,
                    "gstApplicable": str(r.get("gstApplicable") or "Applicable"),
                    "reorderLevel": str(r.get("reorderLevel") or "0"),
                    "alternateUnit": str(r.get("alternateUnit") or ""),
                })
        elif norm_entity == "CUSTOMER":
            for r in items:
                if not isinstance(r, dict):
                    continue
                raw_val = r.get("raw")
                raw_dict: Dict[str, Any] = dict(raw_val) if isinstance(raw_val, dict) else {}
                t_ext_id = r.get("tallyExternalId") or r.get("guid") or r.get("name") or raw_dict.get("guid") or ""
                name_val = r.get("name") or raw_dict.get("name") or ""
                parent_val = r.get("parent") or raw_dict.get("parent") or "Sundry Debtors"
                group_val = r.get("group") or raw_dict.get("group") or parent_val
                gstin_val = r.get("gstin") or raw_dict.get("gstin") or raw_dict.get("partygstin") or ""
                email_val = r.get("email") or raw_dict.get("email") or ""
                phone_val = r.get("phone") or raw_dict.get("phone") or raw_dict.get("mobile") or ""
                address_val = r.get("address") or raw_dict.get("address") or ""
                state_val = r.get("state") or raw_dict.get("state") or ""
                country_val = r.get("country") or raw_dict.get("country") or "India"
                pincode_val = r.get("pincode") or raw_dict.get("pincode") or ""
                reg_type_val = r.get("registration_type") or raw_dict.get("registration_type") or ""
                pan_val = r.get("pan") or raw_dict.get("pan") or raw_dict.get("incometaxnumber") or ""
                credit_limit_val = float(r.get("creditLimit", 0.0) or raw_dict.get("creditLimit", 0.0) or 0.0)
                credit_days_val = int(r.get("creditDays", 0) or raw_dict.get("creditDays", 0) or 0)
                credit_period_val = str(r.get("creditPeriod") or raw_dict.get("creditPeriod") or raw_dict.get("billCreditPeriod") or "")
                alt_id = int(r.get("alter_id", 0) or r.get("alterId", 0) or raw_dict.get("alterid", 0) or 0)
                from apps.backend.adapters.tally.response_parser import compute_signed_balance
                is_processed = bool(r.get("isBalanceProcessed") or raw_dict.get("isBalanceProcessed", False))
                if is_processed and r.get("closingBalance") is not None:
                    try:
                        c_bal_val = float(r["closingBalance"])
                    except (ValueError, TypeError):
                        c_bal_val = 0.0
                    try:
                        op_bal_val = float(r.get("openingBalance", 0.0) or 0.0)
                    except (ValueError, TypeError):
                        op_bal_val = 0.0
                else:
                    raw_c = r.get("closingBalance") if r.get("closingBalance") is not None else raw_dict.get("rawClosingBalance", raw_dict.get("closingbalance", raw_dict.get("closing_balance")))
                    raw_op = r.get("openingBalance") if r.get("openingBalance") is not None else raw_dict.get("rawOpeningBalance", raw_dict.get("openingbalance", raw_dict.get("opening_balance")))
                    c_bal_val = compute_signed_balance(raw_c, is_asset=True)
                    op_bal_val = compute_signed_balance(raw_op, is_asset=True)

                cust_rec = {
                    "tallyExternalId": str(t_ext_id),
                    "name": str(name_val),
                    "parent": str(parent_val),
                    "group": str(group_val),
                    "ledgerType": "CUSTOMER",
                    "gstin": str(gstin_val) if gstin_val else None,
                    "pan": str(pan_val),
                    "email": str(email_val),
                    "phone": str(phone_val),
                    "address": str(address_val),
                    "state": str(state_val),
                    "country": str(country_val),
                    "pincode": str(pincode_val),
                    "registration_type": str(reg_type_val),
                    "creditLimit": credit_limit_val,
                    "creditDays": credit_days_val,
                    "creditPeriod": credit_period_val,
                    "billCreditPeriod": credit_period_val,
                    "openingBalance": float(op_bal_val),
                    "closingBalance": float(c_bal_val),
                    "isDeemedPositive": bool(c_bal_val >= 0),
                    "alterId": alt_id
                }
                if fmt_start:
                    cust_rec["startDate"] = fmt_start
                if fmt_end:
                    cust_rec["endDate"] = fmt_end
                b_det = r.get("bankDetails") or raw_dict.get("bankDetails")
                if b_det and isinstance(b_det, dict):
                    b_det_copy = dict(b_det)
                    if not b_det_copy.get("accountHolderName"):
                        b_det_copy["accountHolderName"] = str(name_val) or company_name
                    cust_rec["bankDetails"] = b_det_copy
                records_to_send.append(cust_rec)
        elif norm_entity == "SUPPLIER":
            for r in items:
                if not isinstance(r, dict):
                    continue
                raw_val = r.get("raw")
                raw_dict: Dict[str, Any] = dict(raw_val) if isinstance(raw_val, dict) else {}
                t_ext_id = r.get("tallyExternalId") or r.get("guid") or r.get("name") or raw_dict.get("guid") or ""
                name_val = r.get("name") or raw_dict.get("name") or ""
                parent_val = r.get("parent") or raw_dict.get("parent") or "Sundry Creditors"
                group_val = r.get("group") or raw_dict.get("group") or parent_val
                gstin_val = r.get("gstin") or raw_dict.get("gstin") or raw_dict.get("partygstin") or ""
                email_val = r.get("email") or raw_dict.get("email") or ""
                phone_val = r.get("phone") or raw_dict.get("phone") or raw_dict.get("mobile") or ""
                address_val = r.get("address") or raw_dict.get("address") or ""
                state_val = r.get("state") or raw_dict.get("state") or ""
                country_val = r.get("country") or raw_dict.get("country") or "India"
                pincode_val = r.get("pincode") or raw_dict.get("pincode") or ""
                reg_type_val = r.get("registration_type") or raw_dict.get("registration_type") or ""
                pan_val = r.get("pan") or raw_dict.get("pan") or raw_dict.get("incometaxnumber") or ""
                credit_limit_val = float(r.get("creditLimit", 0.0) or raw_dict.get("creditLimit", 0.0) or 0.0)
                credit_days_val = int(r.get("creditDays", 0) or raw_dict.get("creditDays", 0) or 0)
                credit_period_val = str(r.get("creditPeriod") or raw_dict.get("creditPeriod") or raw_dict.get("billCreditPeriod") or "")
                alt_id = int(r.get("alter_id", 0) or r.get("alterId", 0) or raw_dict.get("alterid", 0) or 0)
                from apps.backend.adapters.tally.response_parser import compute_signed_balance
                is_processed = bool(r.get("isBalanceProcessed") or raw_dict.get("isBalanceProcessed", False))
                if is_processed and r.get("closingBalance") is not None:
                    try:
                        c_bal_val = float(r["closingBalance"])
                    except (ValueError, TypeError):
                        c_bal_val = 0.0
                    try:
                        op_bal_val = float(r.get("openingBalance", 0.0) or 0.0)
                    except (ValueError, TypeError):
                        op_bal_val = 0.0
                else:
                    raw_c = r.get("closingBalance") if r.get("closingBalance") is not None else raw_dict.get("rawClosingBalance", raw_dict.get("closingbalance", raw_dict.get("closing_balance")))
                    raw_op = r.get("openingBalance") if r.get("openingBalance") is not None else raw_dict.get("rawOpeningBalance", raw_dict.get("openingbalance", raw_dict.get("opening_balance")))
                    c_bal_val = compute_signed_balance(raw_c, is_asset=False)
                    op_bal_val = compute_signed_balance(raw_op, is_asset=False)

                supp_rec = {
                    "tallyExternalId": str(t_ext_id),
                    "name": str(name_val),
                    "parent": str(parent_val),
                    "group": str(group_val),
                    "ledgerType": "LIABILITY",
                    "gstin": str(gstin_val) if gstin_val else None,
                    "pan": str(pan_val),
                    "email": str(email_val),
                    "phone": str(phone_val),
                    "address": str(address_val),
                    "state": str(state_val),
                    "country": str(country_val),
                    "pincode": str(pincode_val),
                    "registration_type": str(reg_type_val),
                    "creditLimit": credit_limit_val,
                    "creditDays": credit_days_val,
                    "creditPeriod": credit_period_val,
                    "billCreditPeriod": credit_period_val,
                    "openingBalance": float(op_bal_val),
                    "closingBalance": float(c_bal_val),
                    "isDeemedPositive": bool(c_bal_val >= 0),
                    "alterId": alt_id
                }
                if fmt_start:
                    supp_rec["startDate"] = fmt_start
                if fmt_end:
                    supp_rec["endDate"] = fmt_end
                b_det = r.get("bankDetails") or raw_dict.get("bankDetails")
                if b_det and isinstance(b_det, dict):
                    b_det_copy = dict(b_det)
                    if not b_det_copy.get("accountHolderName"):
                        b_det_copy["accountHolderName"] = str(name_val) or company_name
                    supp_rec["bankDetails"] = b_det_copy
                records_to_send.append(supp_rec)
        elif norm_entity == "LEDGER":
            for r in items:
                if not isinstance(r, dict):
                    continue
                raw_val = r.get("raw")
                raw_dict: Dict[str, Any] = dict(raw_val) if isinstance(raw_val, dict) else {}
                
                from apps.backend.adapters.tally.response_parser import compute_signed_balance, is_asset_ledger
                parent_val = r.get("parent") or raw_dict.get("parent") or ""
                group_val = r.get("group") or parent_val
                raw_ltype = r.get("ledgerType") or r.get("ledger_type") or raw_dict.get("ledger_type") or raw_dict.get("ledgerclassification")
                comp_ltype = classify_ledger_type(parent_val, raw_ltype)
                is_asset = is_asset_ledger(comp_ltype, parent_val)

                is_processed = bool(r.get("isBalanceProcessed") or raw_dict.get("isBalanceProcessed", False))
                if is_processed and r.get("closingBalance") is not None:
                    try:
                        c_bal_val = float(r["closingBalance"])
                    except (ValueError, TypeError):
                        c_bal_val = 0.0
                    try:
                        op_bal_val = float(r.get("openingBalance", 0.0) or 0.0)
                    except (ValueError, TypeError):
                        op_bal_val = 0.0
                else:
                    raw_c = r.get("closingBalance") if r.get("closingBalance") is not None else raw_dict.get("rawClosingBalance", raw_dict.get("closingbalance", raw_dict.get("closing_balance")))
                    raw_op = r.get("openingBalance") if r.get("openingBalance") is not None else raw_dict.get("rawOpeningBalance", raw_dict.get("openingbalance", raw_dict.get("opening_balance")))
                    c_bal_val = compute_signed_balance(raw_c, is_asset=is_asset)
                    op_bal_val = compute_signed_balance(raw_op, is_asset=is_asset)

                gstin_val = r.get("gstin") or raw_dict.get("gstin") or raw_dict.get("partygstin")
                t_ext_id = r.get("tallyExternalId") or r.get("guid") or raw_dict.get("guid") or r.get("name") or raw_dict.get("name") or ""
                name_val = r.get("name") or raw_dict.get("name") or ""

                email_val = r.get("email") or raw_dict.get("email") or ""
                phone_val = r.get("phone") or raw_dict.get("phone") or raw_dict.get("mobile") or ""
                address_val = r.get("address") or raw_dict.get("address") or ""
                state_val = r.get("state") or raw_dict.get("state") or ""
                country_val = r.get("country") or raw_dict.get("country") or "India"
                pincode_val = r.get("pincode") or raw_dict.get("pincode") or ""
                reg_type_val = r.get("registration_type") or raw_dict.get("registration_type") or ""
                pan_val = r.get("pan") or raw_dict.get("pan") or raw_dict.get("incometaxnumber") or ""
                credit_limit_val = float(r.get("creditLimit", 0.0) or raw_dict.get("creditLimit", 0.0) or 0.0)
                credit_days_val = int(r.get("creditDays", 0) or raw_dict.get("creditDays", 0) or 0)
                credit_period_val = str(r.get("creditPeriod") or raw_dict.get("creditPeriod") or raw_dict.get("billCreditPeriod") or "")
                alt_id = int(r.get("alter_id", 0) or r.get("alterId", 0) or raw_dict.get("alterid", 0) or 0)

                ledg_rec = {
                    "tallyExternalId": str(t_ext_id),
                    "name": str(name_val),
                    "parent": str(parent_val),
                    "group": str(group_val),
                    "ledgerType": comp_ltype,
                    "openingBalance": float(op_bal_val),
                    "closingBalance": float(c_bal_val),
                    "isDeemedPositive": bool(c_bal_val >= 0),
                    "gstin": str(gstin_val) if gstin_val else None,
                    "pan": str(pan_val),
                    "email": str(email_val),
                    "phone": str(phone_val),
                    "address": str(address_val),
                    "state": str(state_val),
                    "country": str(country_val),
                    "pincode": str(pincode_val),
                    "registration_type": str(reg_type_val),
                    "creditLimit": credit_limit_val,
                    "creditDays": credit_days_val,
                    "creditPeriod": credit_period_val,
                    "billCreditPeriod": credit_period_val,
                    "alterId": alt_id
                }
                if fmt_start:
                    ledg_rec["startDate"] = fmt_start
                if fmt_end:
                    ledg_rec["endDate"] = fmt_end
                b_det = r.get("bankDetails") or raw_dict.get("bankDetails")
                if b_det and isinstance(b_det, dict):
                    b_det_copy = dict(b_det)
                    if not b_det_copy.get("accountHolderName"):
                        b_det_copy["accountHolderName"] = company_name or str(name_val)
                    ledg_rec["bankDetails"] = b_det_copy
                records_to_send.append(ledg_rec)
        elif norm_entity == "VOUCHER":
            from shared.cloud.voucher_group_resolver import build_pl_ledger_group_map
            pl_ledger_map = build_pl_ledger_group_map(pl_data=pl_data) if pl_data else None

            for r in items:
                if not isinstance(r, dict):
                    continue
                records_to_send.append(
                    build_voucher_batch_record(
                        r,
                        sync_id=sync_id,
                        sync_type=eff_sync_type,
                        is_full_replace=eff_full_replace,
                        fmt_start=fmt_start,
                        fmt_end=fmt_end,
                        pl_ledger_map=pl_ledger_map,
                    )
                )
        else:
            records_to_send = items

        # Inject sync metadata directly into non-VOUCHER records (VOUCHER carries slim {voucher, sync} without raw/P&L bloat)
        if norm_entity != "VOUCHER":
            for r in records_to_send:
                if isinstance(r, dict):
                    r["syncJobId"] = sync_id
                    r["syncType"] = eff_sync_type
                    r["isFullReplace"] = eff_full_replace
                    if fmt_start:
                        r["startDate"] = fmt_start
                    if fmt_end:
                        r["endDate"] = fmt_end
                    if "raw" in r and isinstance(r["raw"], dict):
                        r["raw"]["syncJobId"] = sync_id
                        r["raw"]["syncType"] = eff_sync_type
                        r["raw"]["isFullReplace"] = eff_full_replace
                        if fmt_start:
                            r["raw"]["startDate"] = fmt_start
                        if fmt_end:
                            r["raw"]["endDate"] = fmt_end

        sync_session_meta: Dict[str, Any] = {
            "jobId": sync_id,
            "type": eff_sync_type,
            "batchNumber": batch_number,
            "isLastBatch": is_last_batch,
            "isFullReplace": eff_full_replace,
        }
        if fmt_start:
            sync_session_meta["startDate"] = fmt_start
        if fmt_end:
            sync_session_meta["endDate"] = fmt_end

        payload: Dict[str, Any] = {
            "sync": sync_session_meta,
            "syncJobId": sync_id,
            "companyId": target_cid or "",
            "entityType": norm_entity,
            "syncType": eff_sync_type,
            "isFullReplace": eff_full_replace,
            "records": records_to_send,
            "batchNumber": batch_number,
            "isLastBatch": is_last_batch,
        }

        if fmt_start:
            payload["startDate"] = fmt_start
        if fmt_end:
            payload["endDate"] = fmt_end

        if norm_entity == "VOUCHER" and pl_data:
            rep_summary = build_reporting_summary(pl_data, fmt_start, fmt_end)
            if rep_summary is not None:
                payload["reportingSummary"] = rep_summary

        date_info = f" [{fmt_start} -> {fmt_end}]" if (eff_full_replace and fmt_start and fmt_end) else ""
        logger.info(
            f"Calling Cloud Sync Batch #{batch_number} for '{company_name}' "
            f"({norm_entity}: {len(records_to_send)} items, {eff_sync_type}, replace={eff_full_replace}{date_info}, url={primary_url})"
        )

        import time

        max_attempts = 3
        batch_timeout = httpx.Timeout(90.0, connect=15.0, read=90.0, write=90.0, pool=15.0)
        retryable_statuses = (429, 500, 502, 503, 504)
        retryable_exc_types = (
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
            httpx.ReadError,
            httpx.WriteError,
        )

        def _send_request(url: str):
            if compress_gzip:
                gz_headers = {**headers, "Content-Encoding": "gzip"}
                gz_body = gzip.compress(json.dumps(payload).encode("utf-8"))
                return client.post(url, content=gz_body, headers=gz_headers, timeout=batch_timeout)
            return client.post(url, json=payload, headers=headers, timeout=batch_timeout)

        last_err_msg = f"Failed to sync batch #{batch_number}"
        for attempt in range(1, max_attempts + 1):
            try:
                client = self._get_client(90.0)
                res = None
                target_url = primary_url
                for cand_url in candidate_urls:
                    target_url = cand_url
                    res = _send_request(target_url)
                    if res.status_code != 404:
                        break
                    logger.info(f"Target {target_url} returned 404, falling back to next candidate URL...")

                data = res.json() if res and res.text else {}

                if res and res.status_code == 401 and self.refresh_token_val:
                    refreshed, _ = self.refresh_token()
                    if refreshed and self.access_token:
                        headers["Authorization"] = f"Bearer {self.access_token}"
                        res = _send_request(target_url)
                        data = res.json() if res and res.text else {}

                if res and (res.status_code == 200 or data.get("success") is True):
                    resp_data = data.get("data") or data
                    msg = data.get("message", f"Batch #{batch_number} synced successfully.")
                    return True, msg, resp_data

                raw_err_msg = self._extract_error_message(res, data, f"Failed to sync batch #{batch_number}") if res else "No response"
                status_code = res.status_code if res else None
                if status_code is not None and f"{status_code}" not in str(raw_err_msg):
                    last_err_msg = f"HTTP {status_code}: {raw_err_msg}"
                else:
                    last_err_msg = str(raw_err_msg)
                logger.warning(f"Cloud sync/batch HTTP {status_code}: {raw_err_msg}")
                if status_code in retryable_statuses and attempt < max_attempts:
                    delay = 1.5 * (2 ** (attempt - 1))
                    logger.warning(
                        f"Retrying sync batch #{batch_number} after HTTP {status_code} "
                        f"(attempt {attempt + 1}/{max_attempts} in {delay:.1f}s)..."
                    )
                    time.sleep(delay)
                    continue
                return False, last_err_msg, {}
            except retryable_exc_types as exc:
                last_err_msg = f"Connection error sending sync batch: {exc}"
                if attempt < max_attempts:
                    delay = 1.5 * (2 ** (attempt - 1))
                    logger.warning(
                        f"Transient error on sync batch #{batch_number} ({exc}); "
                        f"retrying attempt {attempt + 1}/{max_attempts} in {delay:.1f}s..."
                    )
                    time.sleep(delay)
                    continue
                return False, last_err_msg, {}
            except Exception as exc:
                return False, f"Connection error sending sync batch: {exc}", {}

        return False, last_err_msg, {}


    def sync_complete(
        self,
        sync_id: str,
        company_name: str = "",
        status: str = "COMPLETED",
        total_synced: int = 0,
        last_alter_id: int = 0,
        summary: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Calls Cloud Sync Complete endpoint (/sync/complete)."""
        if not self.access_token:
            return False, "Not authenticated. Please login first.", {}

        url = f"{self.base_url}/sync/complete"
        headers = {"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"}
        payload = {
            "syncJobId": sync_id,
            "status": status.upper()
        }
        logger.info(f"Calling Cloud Sync Complete for '{company_name}' (Status: {status})")

        try:
            client = self._get_client(15.0)
            res = client.post(url, json=payload, headers=headers)
            data = res.json() if res.text else {}

            if res.status_code == 401 and self.refresh_token_val:
                refreshed, _ = self.refresh_token()
                if refreshed and self.access_token:
                    headers["Authorization"] = f"Bearer {self.access_token}"
                    res = client.post(url, json=payload, headers=headers)
                    data = res.json() if res.text else {}

            if res.status_code == 200 or data.get("success") is True:
                resp_data = data.get("data") or data
                msg = data.get("message", "Cloud sync session completed successfully.")
                return True, msg, resp_data
            else:
                err_msg = self._extract_error_message(res, data, "Failed to complete sync session")
                logger.warning(f"Cloud sync/complete HTTP {res.status_code}: {err_msg}")
                return False, err_msg, {}
        except Exception as exc:
            logger.error(f"Error calling sync/complete: {exc}")
            return False, f"Connection error completing sync session: {exc}", {}


