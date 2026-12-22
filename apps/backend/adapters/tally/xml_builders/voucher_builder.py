import re
from datetime import datetime
from typing import Any

from apps.backend.adapters.tally.xml_builders.common import (
    _clean_str,
    escape_xml,
    format_tally_date,
    is_bank_ledger_name,
    is_cash_ledger_name,
    is_tax_ledger_name,
    normalize_tally_state,
)
from shared.logging_config import get_logger

logger = get_logger("app.adapters.tally.voucher_builder")

__all__ = [
    "_ITEM_MASTER_HSN_CACHE",
    "_ITEM_MASTER_UNIT_CACHE",
    "_PARTY_MASTER_GSTIN_CACHE",
    "_balance_double_entry_accounting",
    "_lookup_item_master_hsn",
    "_lookup_item_master_unit",
    "_lookup_party_master_gstin",
    "build_voucher_import_xml",
]

def _parse_float(value: Any, default: float = 0.0) -> float:
    """Safely extracts a floating point number from various string or numeric representations."""
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace(",", "")
    match = re.search(r"[-+]?\d*\.?\d+", s)
    if match:
        try:
            return float(match.group(0))
        except ValueError:
            return default
    return default

def _extract_user_description_lines(entry: Any, item_or_ledger_name: str = "") -> list[str]:
    """Extracts Tally BasicUserDescription lines from item or ledger dicts."""
    if not isinstance(entry, dict):
        return []

    desc_keys = (
        "description", "itemDescription", "item_description",
        "userDescription", "user_description",
        "additionalDescription", "additional_description",
        "basicUserDescription", "basic_user_description",
        "ledgerDescription", "ledger_description",
    )

    raw_val: Any = None
    for k in desc_keys:
        val = entry.get(k)
        if isinstance(val, list) and any(_clean_str(x) for x in val):
            raw_val = val
            break
        if isinstance(val, str) and _clean_str(val):
            raw_val = val
            break

    if raw_val is None and isinstance(entry.get("raw"), dict):
        raw_sub = entry["raw"]
        for k in desc_keys:
            val = raw_sub.get(k)
            if isinstance(val, list) and any(_clean_str(x) for x in val):
                raw_val = val
                break
            if isinstance(val, str) and _clean_str(val):
                raw_val = val
                break

    if raw_val is None:
        return []

    if isinstance(raw_val, list):
        lines = [_clean_str(x) for x in raw_val if _clean_str(x)]
    else:
        text = str(raw_val).replace("\r\n", "\n").replace("\r", "\n")
        lines = [ln.strip() for ln in text.split("\n") if ln.strip() and ln.strip().lower() not in ("none", "null", "undefined")]

    if not lines:
        return []

    # If the item/ledger has no explicit name key and used `description` as its name fallback, avoid duplicating it.
    explicit_name_keys = (
        "stockItemName", "stock_item_name", "stock_item", "stockItem",
        "itemName", "item_name", "item", "name", "productName", "product_name", "product", "title",
        "ledgerName", "ledger_name", "partyName", "party_name", "ledger", "party",
    )
    has_explicit_name = any(
        bool(_clean_str(entry.get(k))) if not isinstance(entry.get(k), dict) else bool(entry.get(k))
        for k in explicit_name_keys
    )
    if not has_explicit_name and item_or_ledger_name and "\n".join(lines).strip() == item_or_ledger_name.strip():
        return []

    return lines


def _build_user_description_xml(entry: Any, item_or_ledger_name: str = "", indent: str = "                    ") -> str:
    """Builds Tally's <BASICUSERDESCRIPTION.LIST TYPE='String'> XML block if description exists."""
    lines = _extract_user_description_lines(entry, item_or_ledger_name)
    if not lines:
        return ""
    child_indent = indent + "    "
    inner = "".join(f"\n{child_indent}<BASICUSERDESCRIPTION>{escape_xml(ln)}</BASICUSERDESCRIPTION>" for ln in lines)
    return f'\n{indent}<BASICUSERDESCRIPTION.LIST TYPE="String">{inner}\n{indent}</BASICUSERDESCRIPTION.LIST>'


def _extract_item_name(item: Any) -> str:
    """Extracts stock item name across all common web/JSON naming variations."""
    if not item:
        return ""
    if isinstance(item, str):
        return _clean_str(item)
    if isinstance(item, dict):
        for key in (
            "stockItemName", "stock_item_name", "stock_item", "stockItem",
            "itemName", "item_name", "item", "name", "productName", "product_name",
            "product", "title", "description", "itemDescription"
        ):
            val = item.get(key)
            if isinstance(val, str) and _clean_str(val):
                return _clean_str(val)
            elif isinstance(val, dict):
                sub_name = val.get("name") or val.get("itemName") or val.get("stockItemName") or val.get("item")
                if sub_name and _clean_str(sub_name):
                    return _clean_str(sub_name)

        raw_dict = item.get("raw")
        if isinstance(raw_dict, dict):
            for key in ("name", "stockItemName", "itemName", "item", "stock_item_name", "stock_item"):
                val = raw_dict.get(key)
                if val and _clean_str(val):
                    return _clean_str(val)

    return ""

def _extract_items_list(voucher_data: dict[str, Any]) -> list:
    """Finds the items list from various incoming payload keys."""
    raw_items = voucher_data.get("items")
    if isinstance(raw_items, dict):
        combined = []
        for sub_k in ("source", "destination", "consumption", "production", "items_out", "items_in", "items", "rows"):
            sub_list = raw_items.get(sub_k)
            if isinstance(sub_list, list):
                combined.extend(sub_list)
        if combined:
            return combined

    for key in (
        "items", "inventory_entries", "inventoryEntries", "inventory",
        "stock_items", "stockItems", "line_items", "lineItems",
        "lines", "products", "itemsList"
    ):
        val = voucher_data.get(key)
        if isinstance(val, list) and len(val) > 0:
            return val
        elif isinstance(val, dict):
            combined = []
            for sub_k in ("source", "destination", "consumption", "production", "items_out", "items_in", "items", "rows"):
                sub_list = val.get(sub_k)
                if isinstance(sub_list, list):
                    combined.extend(sub_list)
            if combined:
                return combined

    raw = voucher_data.get("raw")
    if isinstance(raw, dict):
        for key in ("inventory_entries", "inventoryEntries", "items", "line_items"):
            val = raw.get(key)
            if isinstance(val, list) and len(val) > 0:
                return val
            elif isinstance(val, dict):
                combined = []
                for sub_k in ("source", "destination", "consumption", "production", "items_out", "items_in", "items", "rows"):
                    sub_list = val.get(sub_k)
                    if isinstance(sub_list, list):
                        combined.extend(sub_list)
                if combined:
                    return combined

    return []

def _extract_party_ledger(voucher_data: dict[str, Any]) -> str:
    """Extracts party ledger name from payload, prioritizing specific party names over generic 'Cash'/'Bank'."""
    v_type = str(voucher_data.get("voucher_type") or voucher_data.get("voucherType") or "").strip().lower()
    candidates = []

    # 1. Type-specific priority keys
    if "payment" in v_type:
        type_party_keys = ("toAccount", "to_account", "destinationAccount", "destination_account", "paidTo", "paid_to", "received_by")
    elif "receipt" in v_type:
        type_party_keys = ("fromAccount", "from_account", "sourceAccount", "source_account", "receivedFrom", "received_from", "paid_by")
    elif "contra" in v_type:
        type_party_keys = ("toAccount", "to_account", "destinationAccount", "destination_account")
    else:
        type_party_keys = ()

    for key in type_party_keys:
        val = voucher_data.get(key)
        if isinstance(val, str) and _clean_str(val):
            candidates.append(_clean_str(val))
        elif isinstance(val, dict):
            sub = val.get("name") or val.get("ledgerName") or val.get("customerName") or val.get("partyName")
            if sub and _clean_str(sub):
                candidates.append(_clean_str(sub))

    for key in (
        "party_ledger", "partyLedger", "party_name", "partyName",
        "party", "customer", "customer_name", "customerName",
        "supplier", "supplier_name", "supplierName",
        "vendor", "vendor_name", "vendorName",
        "received_from", "receivedFrom", "paid_to", "paidTo",
        "ledger_name", "ledgerName", "party_ledger_name", "debtor", "creditor", "ledger"
    ):
        val = voucher_data.get(key)
        if isinstance(val, str) and _clean_str(val):
            candidates.append(_clean_str(val))
        elif isinstance(val, dict):
            sub = val.get("name") or val.get("ledgerName") or val.get("customerName") or val.get("partyName")
            if sub and _clean_str(sub):
                candidates.append(_clean_str(sub))

    raw = voucher_data.get("raw")
    if isinstance(raw, dict):
        for key in ("partyLedger", "party_ledger", "party", "party_name", "customer", "customerName", "supplier", "supplierName", "ledger"):
            val = raw.get(key)
            if isinstance(val, str) and _clean_str(val):
                candidates.append(_clean_str(val))

    # Check particulars or ledger_entries for first party
    for p_key in ("particulars", "ledger_entries", "ledgerEntries", "debit_particulars", "credit_particulars", "items"):
        parts = voucher_data.get(p_key)
        if isinstance(parts, list):
            for p in parts:
                if isinstance(p, dict):
                    p_name = _clean_str(
                        p.get("partyName") or p.get("party_name")
                        or p.get("ledgerName") or p.get("ledger_name")
                        or p.get("name") or p.get("ledger") or p.get("party")
                        or p.get("customer") or p.get("customerName")
                        or p.get("supplier") or p.get("supplierName")
                    )
                    if p_name:
                        candidates.append(p_name)

    is_bank_transfer = "payment" in v_type or "receipt" in v_type or "contra" in v_type
    known_bank = _extract_bank_ledger(voucher_data).strip().lower() if is_bank_transfer else ""
    # First look for a non-cash, non-bank candidate OR a distinct bank for Bank-to-Bank transfers
    for cand in candidates:
        c_low = cand.strip().lower()
        if cand and c_low != known_bank and not is_cash_ledger_name(cand) and c_low not in ("contra account", "journal account"):
            if not is_bank_ledger_name(cand) or is_bank_transfer or not known_bank:
                return cand

    # Fallback to first candidate that is different from known_bank
    for cand in candidates:
        if cand and cand.strip().lower() != known_bank:
            return cand

    # Fallback to first non-empty candidate if only Cash/Bank exists
    for cand in candidates:
        if cand:
            return cand

    return "Cash"


def _extract_bank_ledger(voucher_data: dict[str, Any]) -> str:
    """Extracts bank/cash ledger name from payload, respecting voucher type semantics."""
    v_type = str(voucher_data.get("voucher_type") or voucher_data.get("voucherType") or "").strip().lower()

    # 1. Type-specific priority keys
    if "payment" in v_type or "contra" in v_type:
        type_priority_keys = ("fromAccount", "from_account", "sourceAccount", "source_account", "paying_bank")
    elif "receipt" in v_type:
        type_priority_keys = ("toAccount", "to_account", "depositTo", "deposit_to", "received_into", "destinationAccount", "destination_account")
    else:
        type_priority_keys = ()

    for key in type_priority_keys:
        val = voucher_data.get(key)
        if isinstance(val, str) and _clean_str(val):
            return _clean_str(val)
        elif isinstance(val, dict):
            sub = val.get("name") or val.get("ledgerName") or val.get("accountName")
            if sub and _clean_str(sub):
                return _clean_str(sub)

    # 2. Standard explicit bank ledger keys
    for key in (
        "bank_ledger", "bankLedger", "cash_bank_ledger", "cashBankLedger",
        "account", "accountName", "account_name", "bank_account", "bankAccount"
    ):
        val = voucher_data.get(key)
        if isinstance(val, str) and _clean_str(val):
            return _clean_str(val)
        elif isinstance(val, dict):
            sub = val.get("name") or val.get("ledgerName") or val.get("accountName")
            if sub and _clean_str(sub):
                return _clean_str(sub)

    # 3. Explicit transactionType (CtrlBooks Web payment mode / bank account)
    raw_txn = _clean_str(voucher_data.get("transactionType") or voucher_data.get("transaction_type"))
    if raw_txn and raw_txn.lower() not in ("payment", "receipt", "contra", "sales", "purchase", "journal", "debit_note", "credit_note", "sales_order", "purchase_order"):
        return "Cash" if raw_txn.upper() in ("CASH", "CASH_IN_HAND", "CASH-IN-HAND") else raw_txn

    # 4. Only fallback to "ledger" / "ledgerName" if no explicit fromAccount/toAccount/transactionType
    for key in ("ledger", "ledgerName", "ledger_name"):
        val = voucher_data.get(key)
        if isinstance(val, str) and is_bank_ledger_name(val):
            if ("payment" in v_type or "contra" in v_type) and any(voucher_data.get(k) for k in ("fromAccount", "from_account", "sourceAccount", "source_account")):
                continue
            if "receipt" in v_type and any(voucher_data.get(k) for k in ("toAccount", "to_account", "depositTo", "deposit_to")):
                continue
            return _clean_str(val)

    if raw_txn:
        return "Cash" if raw_txn.upper() in ("CASH", "CASH_IN_HAND", "CASH-IN-HAND") else raw_txn

    return "Cash"

def _extract_company_name(voucher_data: dict[str, Any]) -> str:
    """Extracts cleaned company name from payload, with companyId database lookup fallback."""
    for key in ("company_name", "companyName", "company", "current_company"):
        val = voucher_data.get(key)
        cleaned = _clean_str(val)
        if cleaned:
            return cleaned

    return ""

GST_STATE_CODES: dict[str, str] = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan",
    "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
    "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
    "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand",
    "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu", "27": "Maharashtra", "28": "Andhra Pradesh",
    "29": "Karnataka", "30": "Goa", "31": "Lakshadweep", "32": "Kerala",
    "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman and Nicobar Islands",
    "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh"
}

_PARTY_MASTER_GSTIN_CACHE: dict[tuple[str, str], tuple[str | None, str | None, str | None]] = {}

def _lookup_party_master_gstin(company_name: str, party_name: str) -> tuple[str | None, str | None, str | None]:
    """Returns cached or empty party GSTIN/state/address without local DB dependencies."""
    if not party_name:
        return None, None, None
    key = (company_name or "", party_name.strip().lower())
    if key in _PARTY_MASTER_GSTIN_CACHE:
        return _PARTY_MASTER_GSTIN_CACHE[key]
    _PARTY_MASTER_GSTIN_CACHE[key] = (None, None, None)
    return None, None, None

_COMPANY_MASTER_GST_CACHE: dict[str, tuple[str | None, str | None]] = {}

def _lookup_company_gstin_and_state(company_name: str) -> tuple[str | None, str | None]:
    """Returns cached or empty company GSTIN/state without local DB dependencies."""
    if not company_name:
        return None, None
    key = company_name.strip().lower()
    if key in _COMPANY_MASTER_GST_CACHE:
        return _COMPANY_MASTER_GST_CACHE[key]
    _COMPANY_MASTER_GST_CACHE[key] = (None, None)
    return None, None

GST_STATE_CODES: dict[str, str] = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "28": "Andhra Pradesh",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
    "99": "Centre Jurisdiction",
}

def normalize_state_name(state: str | None) -> str:
    if not state:
        return ""
    clean = re.sub(r"[^a-zA-Z0-9\s]", "", str(state)).strip().lower()
    clean = re.sub(r"\s+", " ", clean)
    if clean in ("new delhi", "delhi ncr", "delhi", "dl"):
        return "delhi"
    if clean in ("up", "uttar pradesh"):
        return "uttar pradesh"
    if clean in ("uk", "uttarakhand", "uttaranchal"):
        return "uttarakhand"
    if clean in ("mh", "maharashtra"):
        return "maharashtra"
    if clean in ("tn", "tamil nadu", "tamilnadu"):
        return "tamil nadu"
    if clean in ("ka", "karnataka"):
        return "karnataka"
    if clean in ("gj", "gujarat"):
        return "gujarat"
    if clean in ("wb", "west bengal"):
        return "west bengal"
    if clean in ("hr", "haryana"):
        return "haryana"
    if clean in ("pb", "punjab"):
        return "punjab"
    if clean in ("rj", "rajasthan"):
        return "rajasthan"
    if clean in ("br", "bihar"):
        return "bihar"
    if clean in ("mp", "madhya pradesh"):
        return "madhya pradesh"
    if clean in ("ap", "andhra pradesh"):
        return "andhra pradesh"
    if clean in ("ts", "tg", "telangana"):
        return "telangana"
    if clean in ("kl", "kerala"):
        return "kerala"
    return clean

def get_state_code_from_gstin(gstin: str | None) -> str | None:
    if not gstin:
        return None
    clean = re.sub(r"[^A-Za-z0-9]", "", str(gstin)).strip()
    if len(clean) >= 2 and clean[:2].isdigit():
        code = clean[:2]
        if code in GST_STATE_CODES:
            return code
    return None

def _is_inter_state_transaction(voucher_data: dict[str, Any]) -> bool:
    """
    Determines whether a transaction is Inter-State (IGST) or Intra-State (CGST + SGST).
    Adheres strictly to the Indian GST Act:
    - Intra-State (Same State): CGST + SGST
    - Inter-State (Different State): IGST
    """
    # 1. Explicit override flag
    if "is_inter_state" in voucher_data and voucher_data["is_inter_state"] is not None:
        return bool(voucher_data["is_inter_state"])
    if "isInterState" in voucher_data and voucher_data["isInterState"] is not None:
        return bool(voucher_data["isInterState"])

    # 1b. Explicit gstType indicator from web portal (e.g. ctrlbooks.com)
    gst_type = str(voucher_data.get("gstType") or voucher_data.get("gst_type") or "").strip().upper()
    if gst_type in ("CGST_SGST", "INTRA_STATE", "INTRASTATE", "LOCAL"):
        return False
    if gst_type in ("IGST", "INTER_STATE", "INTERSTATE", "CENTRAL"):
        return True

    # 1c. Item-level tax indicators from web portal items
    raw_items = voucher_data.get("items") or voucher_data.get("inventory_entries") or []
    if isinstance(raw_items, list) and raw_items:
        has_cgst_sgst = False
        has_igst = False
        for it in raw_items:
            if isinstance(it, dict):
                cgst_a = _parse_float(it.get("cgstAmount") or it.get("cgst_amount"), 0.0)
                sgst_a = _parse_float(it.get("sgstAmount") or it.get("sgst_amount"), 0.0)
                igst_a = _parse_float(it.get("igstAmount") or it.get("igst_amount"), 0.0)
                if (cgst_a > 0 or sgst_a > 0) and igst_a == 0:
                    has_cgst_sgst = True
                elif igst_a > 0 and cgst_a == 0 and sgst_a == 0:
                    has_igst = True
        if has_cgst_sgst and not has_igst:
            return False
        if has_igst and not has_cgst_sgst:
            return True

    company_name = _clean_str(voucher_data.get("company_name") or voucher_data.get("company"))
    party_name = _clean_str(voucher_data.get("party_ledger") or voucher_data.get("party") or voucher_data.get("customer") or voucher_data.get("vendor"))

    # Resolve Company GSTIN & State
    comp_gstin = _clean_str(
        voucher_data.get("company_gstin")
        or voucher_data.get("companyGstin")
        or voucher_data.get("supplier_gstin")
        or voucher_data.get("supplierGstin")
    )
    comp_state = _clean_str(
        voucher_data.get("company_state")
        or voucher_data.get("companyState")
        or voucher_data.get("supplier_state")
        or voucher_data.get("supplierState")
    )
    if not comp_gstin or not comp_state:
        lk_gst, lk_st = _lookup_company_gstin_and_state(company_name)
        if not comp_gstin and lk_gst:
            comp_gstin = lk_gst
        if not comp_state and lk_st:
            comp_state = lk_st

    # Resolve Party GSTIN & State
    party_gstin = _clean_str(
        voucher_data.get("gstin")
        or voucher_data.get("party_gstin")
        or voucher_data.get("partyGstin")
        or voucher_data.get("buyer_gstin")
        or voucher_data.get("buyerGstin")
        or voucher_data.get("consignee_gstin")
        or voucher_data.get("consigneeGstin")
    )
    party_state = _clean_str(
        voucher_data.get("place_of_supply")
        or voucher_data.get("placeOfSupply")
        or voucher_data.get("state")
        or voucher_data.get("party_state")
        or voucher_data.get("partyState")
        or voucher_data.get("buyer_state")
        or voucher_data.get("buyerState")
        or voucher_data.get("customer_state")
        or voucher_data.get("consignee_state")
        or voucher_data.get("consigneeState")
    )
    if not party_gstin or not party_state:
        lk_pgst, lk_pst, _ = _lookup_party_master_gstin(company_name, party_name)
        if not party_gstin and lk_pgst:
            party_gstin = lk_pgst
        if not party_state and lk_pst:
            party_state = lk_pst

    # 2. Compare GSTIN state codes (first 2 digits)
    c_code = get_state_code_from_gstin(comp_gstin)
    p_code = get_state_code_from_gstin(party_gstin)

    if c_code and p_code:
        return c_code != p_code

    # 3. Compare state names
    c_norm = normalize_state_name(comp_state) if comp_state else ""
    if not c_norm and c_code:
        c_norm = normalize_state_name(GST_STATE_CODES.get(c_code, ""))

    p_norm = normalize_state_name(party_state) if party_state else ""
    if not p_norm and p_code:
        p_norm = normalize_state_name(GST_STATE_CODES.get(p_code, ""))

    if c_norm and p_norm:
        return c_norm != p_norm

    # 4. Compare one code and one name
    if c_code and p_norm:
        c_state_from_code = normalize_state_name(GST_STATE_CODES.get(c_code, ""))
        if c_state_from_code:
            return c_state_from_code != p_norm
    if p_code and c_norm:
        p_state_from_code = normalize_state_name(GST_STATE_CODES.get(p_code, ""))
        if p_state_from_code:
            return c_norm != p_state_from_code

    # 5. Ledger hints (Central Sales / Interstate) or default Intra-State fallback
    p_lower = party_name.lower()
    return any(k in p_lower for k in ("interstate", "inter-state", "outstation", "ogs", "central sales"))


def _extract_voucher_ledgers_and_taxes(
    voucher_data: dict[str, Any], base_val: float
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Extracts explicit GST tax entries and additional 'other' ledger adjustments
    from both legacy (`taxes` list, `additional_ledgers`) and web UI (`ledgers`,
    `otherLedgers`, `gstLedgers`) payload structures, preserving `add`/`less` effects.
    """
    explicit_gst_entries: list[dict[str, Any]] = []
    other_ledger_entries: list[dict[str, Any]] = []

    candidate_sources: list[tuple[str, Any]] = []
    raw_taxes = voucher_data.get("taxes")
    if isinstance(raw_taxes, list):
        candidate_sources.append(("taxes", raw_taxes))

    for src_name, keys in (
        ("additional_ledgers", ("additional_ledgers", "additionalLedgers")),
        ("ledgers", ("ledgers",)),
        ("other_ledgers", ("other_ledgers", "otherLedgers")),
        ("gst_ledgers", ("gst_ledgers", "gstLedgers")),
        ("extra_ledgers", ("extra_ledgers", "extraLedgers")),
    ):
        for k in keys:
            val = voucher_data.get(k)
            if isinstance(val, list) and val:
                candidate_sources.append((src_name, val))
                break

    for src_name, rows in candidate_sources:
        for row in rows:
            if not isinstance(row, dict):
                continue
            el_name = _clean_str(
                row.get("ledgerName")
                or row.get("ledger_name")
                or row.get("name")
                or row.get("tax_name")
                or row.get("ledger")
            )
            if not el_name:
                continue

            raw_amt = row.get("calculatedAmount")
            if raw_amt is None:
                raw_amt = row.get("calculated_amount")
            if raw_amt is None:
                raw_amt = row.get("amount")
            if raw_amt is None:
                raw_amt = row.get("tax_amount")
            if raw_amt is None and row.get("value") is not None:
                calc_type = str(row.get("calculationType") or row.get("calculation_type") or "").strip().lower()
                val_num = _parse_float(row.get("value"), 0.0)
                if "perc" in calc_type and base_val > 0:
                    raw_amt = round(base_val * val_num / 100.0, 2)
                else:
                    raw_amt = val_num

            amt_val = _parse_float(raw_amt, 0.0)
            if amt_val == 0.0:
                continue

            effect_raw = str(row.get("effect") or row.get("adjustmentEffect") or row.get("type") or "").strip().lower()
            is_less = effect_raw in ("less", "subtract", "sub", "minus", "deduct", "deduction") or (
                not effect_raw and amt_val < 0
            )
            signed_amt = -abs(amt_val) if is_less else abs(amt_val)
            effect = "less" if is_less else "add"

            cat_raw = str(row.get("category") or "").strip().lower()
            if cat_raw in ("other", "other_ledger", "other_led", "expense", "income", "charge", "discount", "round_off", "roundoff"):
                is_gst = False
            elif cat_raw in ("gst", "tax", "duties", "duties_and_taxes", "gst_tax"):
                is_gst = True
            else:
                low_n = el_name.lower()
                is_generic = low_n in ("gst", "tax", "output gst", "input gst") or bool(re.match(r"^gst\s*\d+", low_n))
                is_gst = src_name in ("taxes", "gst_ledgers") or is_tax_ledger_name(el_name) or is_generic

            entry_obj = {
                "name": el_name,
                "amount": signed_amt,
                "effect": effect,
                "category": "gst" if is_gst else "other",
            }
            if is_gst:
                explicit_gst_entries.append(entry_obj)
            else:
                other_ledger_entries.append(entry_obj)

    return explicit_gst_entries, other_ledger_entries


def _append_adjustment_ledger_entries(
    ledger_entries_xml: list[str],
    entries: list[dict[str, Any]],
    *,
    is_purchase_or_cn: bool,
    tag_name: str,
) -> None:
    """Appends GST tax and other ledger XML entries with exact Tally Dr/Cr signs."""
    for entry in entries:
        l_name = escape_xml(_clean_str(entry.get("name")))
        if not l_name:
            continue
        signed_val = float(entry.get("amount") or 0.0)
        if signed_val == 0.0:
            continue
        # Sales/DN: +add => Credit (+val, No); -less => Debit (-val, Yes)
        # Purchase/CN: +add => Debit (-val, Yes); -less => Credit (+val, No)
        xml_amt = -signed_val if is_purchase_or_cn else signed_val
        deemed_pos = "Yes" if xml_amt < 0 else "No"
        ledger_entries_xml.append(
            f""" <{tag_name}>
                    <LEDGERNAME>{l_name}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>{deemed_pos}</ISDEEMEDPOSITIVE>
                    <AMOUNT>{xml_amt:.2f}</AMOUNT>
                </{tag_name}>"""
        )


_ITEM_MASTER_UNIT_CACHE: dict[tuple[str, str], str | None] = {}

def _lookup_item_master_unit(company_name: str, item_name: str) -> str | None:
    """Returns cached or empty item unit without local DB dependencies."""
    if not item_name:
        return None
    key = (company_name or "", item_name.strip().lower())
    if key in _ITEM_MASTER_UNIT_CACHE:
        return _ITEM_MASTER_UNIT_CACHE[key]
    _ITEM_MASTER_UNIT_CACHE[key] = None
    return None

_ITEM_MASTER_HSN_CACHE: dict[tuple[str, str], str | None] = {}

def _lookup_item_master_hsn(company_name: str, item_name: str) -> str | None:
    """Returns cached or empty item HSN without local DB dependencies."""
    if not item_name:
        return None
    key = (company_name or "", item_name.strip().lower())
    if key in _ITEM_MASTER_HSN_CACHE:
        return _ITEM_MASTER_HSN_CACHE[key]
    _ITEM_MASTER_HSN_CACHE[key] = None
    return None

def _balance_double_entry_accounting(
    ledger_entries_xml: list,
    inventory_entries_xml: list,
    has_valid_items: bool,
    voucher_data: dict[str, Any]
) -> None:
    """
    Guarantees that total Debits + total Credits sum to 0.00 down to the exact paisa.
    If a penny discrepancy (0 < |diff| <= 1.00) exists due to floating-point rounding
    of line items/taxes, automatically appends a balanced Round Off ledger line.
    """
    total_balance = 0.0

    for entry in ledger_entries_xml:
        m = re.search(r"<AMOUNT>([-+]?\d+\.?\d*)</AMOUNT>", entry)
        if m:
            try:
                total_balance += float(m.group(1))
            except ValueError:
                pass

    for inv_entry in inventory_entries_xml:
        allocs = re.findall(r"<ACCOUNTINGALLOCATIONS\.LIST>.*?</ACCOUNTINGALLOCATIONS\.LIST>", inv_entry, re.DOTALL)
        for alloc in allocs:
            m = re.search(r"<AMOUNT>([-+]?\d+\.?\d*)</AMOUNT>", alloc)
            if m:
                try:
                    total_balance += float(m.group(1))
                except ValueError:
                    pass

    diff = round(total_balance, 2)
    if diff != 0.0:
        if abs(diff) <= 1.00:
            round_off_tag = "LEDGERENTRIES.LIST" if has_valid_items else "ALLLEDGERENTRIES.LIST"
            if diff < 0:
                ro_amt = abs(diff)
                ro_deemed = "No"
            else:
                ro_amt = -abs(diff)
                ro_deemed = "Yes"

            ledger_entries_xml.append(f"""<{round_off_tag}>
                    <LEDGERNAME>Round Off</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>{ro_deemed}</ISDEEMEDPOSITIVE>
                    <AMOUNT>{ro_amt:.2f}</AMOUNT>
                </{round_off_tag}>""")
            voucher_data["_has_round_off"] = True
            logger.info(f"Auto-balanced voucher #{voucher_data.get('voucher_number')} with Round Off of {ro_amt:.2f} (original imbalance: {diff:.2f})")
        else:
            logger.warning(f"Significant accounting imbalance of {diff:.2f} detected in voucher #{voucher_data.get('voucher_number')}")

def _build_physical_stock_voucher_xml(
    voucher_data: dict[str, Any],
    company_name: str,
    company_tag: str,
    voucher_type: str,
    tally_date: str,
    voucher_number: str,
    reference: str,
    narration: str,
) -> str:
    """Build XML envelope for a Physical Stock voucher."""
    ps_items = _extract_items_list(voucher_data)
    ps_entries_xml = []
    for item in ps_items:
        i_name = _extract_item_name(item)
        if not i_name:
            continue
        i_qty = _parse_float(
            item.get("quantity") if item.get("quantity") is not None
            else item.get("qty", item.get("actualQty", item.get("billedQty", 1.0))),
            1.0,
        )
        if i_qty <= 0:
            i_qty = 1.0
        master_unit = _lookup_item_master_unit(company_name, i_name)
        i_unit = master_unit or _clean_str(item.get("units") or item.get("unit") or item.get("uom")) or "Pcs"
        qty_str = f"{int(i_qty)} {i_unit}" if float(i_qty).is_integer() else f"{i_qty:.3f}".rstrip("0").rstrip(".") + f" {i_unit}"
        godown = _clean_str(item.get("godown") or item.get("godown_name") or voucher_data.get("godown") or voucher_data.get("godown_name")) or "Main Location"
        batch = _clean_str(item.get("batch") or item.get("batch_name") or item.get("batch_no")) or "Primary Batch"
        desc_tag = _build_user_description_xml(item, i_name)

        ps_entries_xml.append(f""" <INVENTORYENTRIES.LIST>
                    <STOCKITEMNAME>{escape_xml(i_name)}</STOCKITEMNAME>{desc_tag}
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <ACTUALQTY>{escape_xml(qty_str)}</ACTUALQTY>
                    <BILLEDQTY>{escape_xml(qty_str)}</BILLEDQTY>
                    <BATCHALLOCATIONS.LIST>
                        <GODOWNNAME>{escape_xml(godown)}</GODOWNNAME>
                        <BATCHNAME>{escape_xml(batch)}</BATCHNAME>
                        <ACTUALQTY>{escape_xml(qty_str)}</ACTUALQTY>
                        <BILLEDQTY>{escape_xml(qty_str)}</BILLEDQTY>
                    </BATCHALLOCATIONS.LIST>
                </INVENTORYENTRIES.LIST>""")

    inventory_block = ("\n" + "\n".join(ps_entries_xml)) if ps_entries_xml else ""
    return f"""<ENVELOPE>
    <HEADER>
        <TALLYREQUEST>Import Data</TALLYREQUEST>
    </HEADER>
    <BODY>
        <IMPORTDATA>
            <REQUESTDESC>
                <REPORTNAME>Vouchers</REPORTNAME>
                <STATICVARIABLES>
                    {company_tag}
                </STATICVARIABLES>
            </REQUESTDESC>
            <REQUESTDATA>
                <TALLYMESSAGE xmlns:UDF="TallyUDF">
                    <VOUCHER ACTION="Create" VCHTYPE="{voucher_type}">
                        <DATE>{tally_date}</DATE>
                        <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>
                        <VOUCHERTYPENAME>{voucher_type}</VOUCHERTYPENAME>
                        <VOUCHERNUMBER>{voucher_number}</VOUCHERNUMBER>
                        <REFERENCE>{reference}</REFERENCE>
                        <NARRATION>{narration}</NARRATION>{inventory_block}
                    </VOUCHER>
                </TALLYMESSAGE>
            </REQUESTDATA>
        </IMPORTDATA>
    </BODY>
</ENVELOPE>"""


def _build_stock_journal_voucher_xml(
    voucher_data: dict[str, Any],
    company_name: str,
    company_tag: str,
    voucher_type: str,
    tally_date: str,
    voucher_number: str,
    reference: str,
    narration: str,
) -> str:
    """Build XML envelope for a Stock Journal voucher."""
    raw_items_dict: dict[str, Any] = {}
    raw_items_val = voucher_data.get("items")
    if isinstance(raw_items_val, dict):
        raw_items_dict = dict(raw_items_val)

    out_items_raw = list(
        voucher_data.get("source_items")
        or voucher_data.get("sourceItems")
        or voucher_data.get("consumption_items")
        or voucher_data.get("consumptionItems")
        or voucher_data.get("items_out")
        or voucher_data.get("itemsOut")
        or voucher_data.get("outward_items")
        or voucher_data.get("outwardItems")
        or raw_items_dict.get("source")
        or raw_items_dict.get("consumption")
        or raw_items_dict.get("items_out")
        or raw_items_dict.get("itemsOut")
        or raw_items_dict.get("outward")
        or []
    )
    in_items_raw = list(
        voucher_data.get("destination_items")
        or voucher_data.get("destinationItems")
        or voucher_data.get("production_items")
        or voucher_data.get("productionItems")
        or voucher_data.get("items_in")
        or voucher_data.get("itemsIn")
        or voucher_data.get("inward_items")
        or voucher_data.get("inwardItems")
        or raw_items_dict.get("destination")
        or raw_items_dict.get("production")
        or raw_items_dict.get("items_in")
        or raw_items_dict.get("itemsIn")
        or raw_items_dict.get("inward")
        or []
    )
    gen_items = _extract_items_list(voucher_data)

    if not out_items_raw and not in_items_raw:
        for it in gen_items:
            itype = str(it.get("type", "") or it.get("item_type", "") or it.get("itemType", "")).lower()
            if itype in ("source", "consumption", "out", "outward", "issue"):
                out_items_raw.append(it)
            elif itype in ("destination", "production", "in", "inward", "receipt"):
                in_items_raw.append(it)

        if not out_items_raw and not in_items_raw:
            out_items_raw = list(gen_items)
            in_items_raw = list(gen_items)

    src_godown_default = _clean_str(
        voucher_data.get("source_godown")
        or voucher_data.get("sourceGodown")
        or voucher_data.get("from_godown")
        or voucher_data.get("fromGodown")
        or voucher_data.get("godown")
    ) or "Main Location"
    dest_godown_default = _clean_str(
        voucher_data.get("destination_godown")
        or voucher_data.get("destinationGodown")
        or voucher_data.get("to_godown")
        or voucher_data.get("toGodown")
        or voucher_data.get("dest_godown")
        or voucher_data.get("destGodown")
        or voucher_data.get("godown")
    ) or "Main Location"

    sj_entries_xml = []

    for item in out_items_raw:
        i_name = _extract_item_name(item)
        if not i_name:
            continue
        i_qty = _parse_float(item.get("quantity") if item.get("quantity") is not None else item.get("qty", 1.0), 1.0)
        if i_qty <= 0:
            i_qty = 1.0
        master_unit = _lookup_item_master_unit(company_name, i_name)
        i_unit = master_unit or _clean_str(item.get("units") or item.get("unit") or item.get("uom")) or "Pcs"
        qty_str = f"{int(i_qty)} {i_unit}" if float(i_qty).is_integer() else f"{i_qty:.3f}".rstrip("0").rstrip(".") + f" {i_unit}"
        i_rate = _parse_float(item.get("rate") if item.get("rate") is not None else item.get("price", 0.0), 0.0)
        amt = abs(round(_parse_float(item.get("amount") or item.get("total"), i_qty * i_rate), 2))
        rate_str = f"{i_rate:.2f}/{i_unit}" if i_unit else f"{i_rate:.2f}"
        g_name = _clean_str(item.get("source_godown") or item.get("sourceGodown") or item.get("godown") or item.get("godownName") or item.get("godown_name") or src_godown_default) or "Main Location"
        b_name = _clean_str(item.get("batch") or item.get("batch_name") or item.get("batchName") or item.get("batch_no") or item.get("batchNo")) or "Primary Batch"
        desc_tag = _build_user_description_xml(item, i_name)

        sj_entries_xml.append(f"""<INVENTORYENTRIESOUT.LIST>
                    <STOCKITEMNAME>{escape_xml(i_name)}</STOCKITEMNAME>{desc_tag}
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <RATE>{escape_xml(rate_str)}</RATE>
                    <AMOUNT>{amt:.2f}</AMOUNT>
                    <ACTUALQTY>-{escape_xml(qty_str)}</ACTUALQTY>
                    <BILLEDQTY>-{escape_xml(qty_str)}</BILLEDQTY>
                    <BATCHALLOCATIONS.LIST>
                        <GODOWNNAME>{escape_xml(g_name)}</GODOWNNAME>
                        <BATCHNAME>{escape_xml(b_name)}</BATCHNAME>
                        <AMOUNT>{amt:.2f}</AMOUNT>
                        <ACTUALQTY>-{escape_xml(qty_str)}</ACTUALQTY>
                        <BILLEDQTY>-{escape_xml(qty_str)}</BILLEDQTY>
                    </BATCHALLOCATIONS.LIST>
                </INVENTORYENTRIESOUT.LIST>""")

    for item in in_items_raw:
        i_name = _extract_item_name(item)
        if not i_name:
            continue
        i_qty = _parse_float(item.get("quantity") if item.get("quantity") is not None else item.get("qty", 1.0), 1.0)
        if i_qty <= 0:
            i_qty = 1.0
        master_unit = _lookup_item_master_unit(company_name, i_name)
        i_unit = master_unit or _clean_str(item.get("units") or item.get("unit") or item.get("uom")) or "Pcs"
        qty_str = f"{int(i_qty)} {i_unit}" if float(i_qty).is_integer() else f"{i_qty:.3f}".rstrip("0").rstrip(".") + f" {i_unit}"
        i_rate = _parse_float(item.get("rate") if item.get("rate") is not None else item.get("price", 0.0), 0.0)
        amt = abs(round(_parse_float(item.get("amount") or item.get("total"), i_qty * i_rate), 2))
        rate_str = f"{i_rate:.2f}/{i_unit}" if i_unit else f"{i_rate:.2f}"
        g_name = _clean_str(item.get("destination_godown") or item.get("destinationGodown") or item.get("godown") or item.get("godownName") or item.get("godown_name") or dest_godown_default) or "Main Location"
        b_name = _clean_str(item.get("batch") or item.get("batch_name") or item.get("batchName") or item.get("batch_no") or item.get("batchNo")) or "Primary Batch"
        desc_tag = _build_user_description_xml(item, i_name)

        sj_entries_xml.append(f"""<INVENTORYENTRIESIN.LIST>
                    <STOCKITEMNAME>{escape_xml(i_name)}</STOCKITEMNAME>{desc_tag}
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <RATE>{escape_xml(rate_str)}</RATE>
                    <AMOUNT>-{amt:.2f}</AMOUNT>
                    <ACTUALQTY>{escape_xml(qty_str)}</ACTUALQTY>
                    <BILLEDQTY>{escape_xml(qty_str)}</BILLEDQTY>
                    <BATCHALLOCATIONS.LIST>
                        <GODOWNNAME>{escape_xml(g_name)}</GODOWNNAME>
                        <BATCHNAME>{escape_xml(b_name)}</BATCHNAME>
                        <AMOUNT>-{amt:.2f}</AMOUNT>
                        <ACTUALQTY>{escape_xml(qty_str)}</ACTUALQTY>
                        <BILLEDQTY>{escape_xml(qty_str)}</BILLEDQTY>
                    </BATCHALLOCATIONS.LIST>
                </INVENTORYENTRIESIN.LIST>""")

    inventory_block = ("\n" + "\n".join(sj_entries_xml)) if sj_entries_xml else ""
    return f"""<ENVELOPE>
    <HEADER>
        <TALLYREQUEST>Import Data</TALLYREQUEST>
    </HEADER>
    <BODY>
        <IMPORTDATA>
            <REQUESTDESC>
                <REPORTNAME>Vouchers</REPORTNAME>
                <STATICVARIABLES>
                    {company_tag}
                </STATICVARIABLES>
            </REQUESTDESC>
            <REQUESTDATA>
                <TALLYMESSAGE xmlns:UDF="TallyUDF">
                    <VOUCHER ACTION="Create" VCHTYPE="{voucher_type}">
                        <DATE>{tally_date}</DATE>
                        <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>
                        <VOUCHERTYPENAME>{voucher_type}</VOUCHERTYPENAME>
                        <VOUCHERNUMBER>{voucher_number}</VOUCHERNUMBER>
                        <REFERENCE>{reference}</REFERENCE>
                        <NARRATION>{narration}</NARRATION>{inventory_block}
                    </VOUCHER>
                </TALLYMESSAGE>
            </REQUESTDATA>
        </IMPORTDATA>
    </BODY>
</ENVELOPE>"""


def build_voucher_import_xml(voucher_data: dict[str, Any]) -> str:
    """
    Constructs a valid Tally XML Import envelope with ACTION="Create" to insert a VOUCHER
    (Sales Invoice, Item Sales Invoice, Receipt, Payment, etc.) into Tally Prime via HTTP interface (port 9000).
    Robustly handles any JSON key variations and formats.
    """
    company_name = escape_xml(_extract_company_name(voucher_data))
    voucher_type = escape_xml(
        _clean_str(
            voucher_data.get("voucher_type")
            or voucher_data.get("voucherType")
            or voucher_data.get("vtype")
            or voucher_data.get("type")
        )
        or "Sales"
    )
    raw_date = str(
        voucher_data.get("date")
        or voucher_data.get("voucherDate")
        or voucher_data.get("effectiveDate")
        or voucher_data.get("invoice_date")
        or ""
    )
    tally_date = format_tally_date(raw_date)

    v_raw_num = (
        voucher_data.get("voucher_number")
        or voucher_data.get("voucherNumber")
        or voucher_data.get("voucher_no")
        or voucher_data.get("voucherNo")
        or voucher_data.get("invoice_number")
        or voucher_data.get("invoiceNumber")
        or voucher_data.get("bill_no")
        or voucher_data.get("billNo")
        or voucher_data.get("reference")
        or voucher_data.get("referenceNumber")
        or voucher_data.get("reference_number")
    )
    if not v_raw_num or not _clean_str(v_raw_num):
        import random
        v_raw_num = f"WEB-{datetime.now().strftime('%d%H%M%S')}-{random.randint(100, 999)}"
    voucher_data["_generated_voucher_number"] = str(v_raw_num)
    voucher_number = escape_xml(str(v_raw_num))
    reference = escape_xml(_clean_str(voucher_data.get("reference", voucher_number)) or voucher_number)
    narration = escape_xml(_clean_str(voucher_data.get("narration")) or "Imported from Cloud/Web 2-Way Sync")
    party_ledger = escape_xml(_extract_party_ledger(voucher_data))

    adv_settings_raw = voucher_data.get("advancedSettings") or voucher_data.get("advanced_settings")
    adv_settings: dict[str, Any] = {}
    if isinstance(adv_settings_raw, dict):
        adv_settings = dict(adv_settings_raw)

    raw_party_gstin = _clean_str(
        voucher_data.get("gstin")
        or voucher_data.get("gstinUin")
        or voucher_data.get("gstNumber")
        or voucher_data.get("party_gstin")
        or voucher_data.get("partyGstin")
        or voucher_data.get("buyerGstin")
        or voucher_data.get("supplierGstin")
        or adv_settings.get("gstinUin")
        or adv_settings.get("gstin")
        or voucher_data.get("consigneeGstinUin")
    )
    raw_party_state = _clean_str(
        voucher_data.get("state")
        or voucher_data.get("party_state")
        or voucher_data.get("placeOfSupply")
        or voucher_data.get("place_of_supply")
        or voucher_data.get("supplierState")
        or adv_settings.get("supplierState")
        or adv_settings.get("state")
    )
    raw_party_address = _clean_str(
        voucher_data.get("address")
        or voucher_data.get("party_address")
        or voucher_data.get("partyAddress")
        or adv_settings.get("address")
        or adv_settings.get("partyAddress")
        or voucher_data.get("consigneeAddress")
    )

    # Consignee Details (Ship To)
    consignee_name = _clean_str(
        voucher_data.get("consignee_name")
        or voucher_data.get("consigneeName")
        or adv_settings.get("consigneeName")
        or adv_settings.get("consignee_name")
        or adv_settings.get("shipToName")
    )
    consignee_gstin = _clean_str(
        voucher_data.get("consignee_gstin")
        or voucher_data.get("consigneeGstinUin")
        or voucher_data.get("consignee_gstin_uin")
        or voucher_data.get("consigneeGstin")
        or adv_settings.get("consigneeGstinUin")
        or adv_settings.get("consignee_gstin_uin")
        or adv_settings.get("consigneeGstin")
    )
    consignee_state = _clean_str(
        voucher_data.get("consignee_state")
        or voucher_data.get("consigneeState")
        or adv_settings.get("consigneeState")
        or adv_settings.get("consignee_state")
    )
    consignee_country = _clean_str(
        voucher_data.get("consignee_country")
        or voucher_data.get("consigneeCountry")
        or adv_settings.get("consigneeCountry")
        or adv_settings.get("consignee_country")
        or "India"
    )
    consignee_pincode = _clean_str(
        voucher_data.get("consignee_pincode")
        or voucher_data.get("consigneePostalCode")
        or voucher_data.get("consignee_postal_code")
        or voucher_data.get("consigneePincode")
        or adv_settings.get("consigneePostalCode")
        or adv_settings.get("consignee_postal_code")
        or adv_settings.get("consigneePincode")
    )
    consignee_address = _clean_str(
        voucher_data.get("consignee_address")
        or voucher_data.get("consigneeAddress")
        or adv_settings.get("consigneeAddress")
        or adv_settings.get("consignee_address")
    )

    # Dispatch Details
    dispatch_doc_no = _clean_str(
        voucher_data.get("dispatch_doc_no")
        or voucher_data.get("dispatchDocNo")
        or adv_settings.get("dispatchDocNo")
        or adv_settings.get("dispatch_doc_no")
        or adv_settings.get("lrNo")
        or adv_settings.get("lrNumber")
    )
    dispatch_through = _clean_str(
        voucher_data.get("dispatch_through")
        or voucher_data.get("dispatchThrough")
        or adv_settings.get("dispatchThrough")
        or adv_settings.get("dispatch_through")
        or adv_settings.get("transporter")
    )
    dispatch_from = _clean_str(
        voucher_data.get("dispatch_destination")
        or voucher_data.get("dispatchFrom")
        or voucher_data.get("dispatch_from")
        or voucher_data.get("destination")
        or adv_settings.get("dispatchFrom")
        or adv_settings.get("dispatch_from")
        or adv_settings.get("destination")
    )
    dispatch_date_raw = (
        voucher_data.get("dispatch_date")
        or voucher_data.get("dispatchDate")
        or adv_settings.get("dispatchDate")
        or adv_settings.get("dispatch_date")
    )
    vehicle_no = _clean_str(
        voucher_data.get("vehicle_no")
        or voucher_data.get("vehicleNo")
        or voucher_data.get("motorVehicleNo")
        or adv_settings.get("motorVehicleNo")
        or adv_settings.get("vehicleNo")
    )

    # Order Details
    order_no = _clean_str(
        voucher_data.get("order_no")
        or voucher_data.get("orderNo")
        or voucher_data.get("orderNumber")
        or voucher_data.get("order_number")
        or adv_settings.get("orderNo")
        or adv_settings.get("order_no")
        or adv_settings.get("orderNumber")
    )
    order_date_raw = (
        voucher_data.get("order_date")
        or voucher_data.get("orderDate")
        or adv_settings.get("orderDate")
        or adv_settings.get("order_date")
    )
    terms_of_delivery = _clean_str(
        voucher_data.get("terms_of_delivery")
        or voucher_data.get("termsOfDelivery")
        or adv_settings.get("termsOfDelivery")
        or adv_settings.get("terms_of_delivery")
    )
    party_pincode = _clean_str(
        voucher_data.get("postal_code")
        or voucher_data.get("postalCode")
        or voucher_data.get("pincode")
        or adv_settings.get("postalCode")
    )

    auto_gstin, auto_state, auto_addr = _lookup_party_master_gstin(company_name, party_ledger)
    party_gstin = raw_party_gstin or auto_gstin or ""
    party_address = raw_party_address or auto_addr or ""
    raw_st = raw_party_state or auto_state or ""
    party_state = normalize_tally_state(raw_st, gstin=party_gstin)

    total_amount = _parse_float(
        voucher_data.get("amount")
        or voucher_data.get("total_amount")
        or voucher_data.get("total")
        or voucher_data.get("grandTotal")
        or voucher_data.get("subTotal"),
        0.0,
    )
    if total_amount <= 0.0 or "contra" in voucher_type.lower() or "journal" in voucher_type.lower():
        for p_key in ("particulars", "ledger_entries", "ledgerEntries", "debit_particulars", "items"):
            parts = voucher_data.get(p_key)
            if isinstance(parts, list) and len(parts) > 0:
                p_deb_sum = 0.0
                p_cred_sum = 0.0
                has_debit_or_credit = False
                for p in parts:
                    if isinstance(p, dict):
                        p_val = _parse_float(p.get("amount") or p.get("amt") or 0.0)
                        p_typ = str(p.get("type") or p.get("entry_type") or "").strip().lower()
                        if p_typ in ("debit", "dr", "by") or p.get("isDebit") is True or p.get("is_debit") is True:
                            p_deb_sum += p_val
                            has_debit_or_credit = True
                        elif p_typ in ("credit", "cr", "to") or p.get("isDebit") is False or p.get("is_debit") is False:
                            p_cred_sum += p_val
                            has_debit_or_credit = True
                if has_debit_or_credit:
                    if p_deb_sum > 0 and (total_amount <= 0.0 or p_deb_sum == p_cred_sum or round(total_amount, 2) == round(p_deb_sum + p_cred_sum, 2)):
                        total_amount = round(p_deb_sum, 2)
                    elif p_cred_sum > 0 and total_amount <= 0.0:
                        total_amount = round(p_cred_sum, 2)
                    if total_amount > 0:
                        voucher_data["amount"] = total_amount
                        break

    company_tag = f"<SVCURRENTCOMPANY>{company_name}</SVCURRENTCOMPANY>" if company_name else ""

    v_type_lower = voucher_type.lower()
    is_stock_journal = "stock journal" in v_type_lower
    is_physical_stock = "physical stock" in v_type_lower

    if is_physical_stock:
        return _build_physical_stock_voucher_xml(
            voucher_data,
            company_name,
            company_tag,
            voucher_type,
            tally_date,
            voucher_number,
            reference,
            narration,
        )

    if is_stock_journal:
        return _build_stock_journal_voucher_xml(
            voucher_data,
            company_name,
            company_tag,
            voucher_type,
            tally_date,
            voucher_number,
            reference,
            narration,
        )

    sales_ledger = escape_xml(
        _clean_str(
            voucher_data.get("sales_ledger")
            or voucher_data.get("salesLedger")
            or voucher_data.get("sales_account")
            or voucher_data.get("salesAccount")
            or voucher_data.get("income_ledger")
        )
        or "Sales"
    )

    items = _extract_items_list(voucher_data)
    if ("journal" in voucher_type.lower() or "contra" in voucher_type.lower()) and not is_stock_journal:
        items = []
    inventory_entries_xml = []
    calculated_items_total = 0.0

    if items and isinstance(items, list):
        for item in items:
            i_name = _extract_item_name(item)
            if not i_name:
                logger.warning(f"Skipping item entry with missing/empty item name in payload: {item}")
                continue

            i_qty = _parse_float(
                item.get("quantity")
                if item.get("quantity") is not None
                else item.get("qty", item.get("actualQty", item.get("billedQty", 1.0))),
                1.0,
            )
            if i_qty <= 0:
                i_qty = 1.0

            master_unit = _lookup_item_master_unit(company_name, i_name)
            raw_unit = _clean_str(
                item.get("units")
                or item.get("unit")
                or item.get("uom")
                or item.get("symbol")
                or item.get("baseUnits")
                or item.get("base_units")
            )
            # If incoming unit is purely numeric (e.g. "442" database ID), discard it
            if raw_unit and raw_unit.isdigit():
                raw_unit = ""

            unit_aliases = {
                "pcs": "Pcs", "piece": "Pcs", "pieces": "Pcs",
                "nos": "Nos", "no": "Nos", "number": "Nos", "numbers": "Nos",
                "box": "Box", "boxes": "Box",
                "kgs": "Kgs", "kg": "Kgs", "kilogram": "Kgs", "kilograms": "Kgs",
                "gms": "Gms", "gm": "Gms", "gram": "Gms", "grams": "Gms",
                "mtr": "Mtr", "meter": "Mtr", "meters": "Mtr", "mtrs": "Mtr",
                "ltr": "Ltr", "liter": "Ltr", "litre": "Ltr", "liters": "Ltr",
                "pkt": "Pkt", "packet": "Pkt", "packets": "Pkt",
                "bag": "Bag", "bags": "Bag",
                "set": "Set", "sets": "Set",
                "btl": "Btl", "bottle": "Btl", "bottles": "Btl",
                "can": "Can", "cans": "Can",
                "tin": "Tin", "tins": "Tin",
                "crt": "Crt", "carton": "Crt", "cartons": "Crt",
                "sqft": "Sqft", "sqm": "Sqm", "ton": "Ton", "tons": "Ton", "mt": "MT"
            }

            if master_unit:
                i_unit = master_unit
            elif raw_unit:
                i_unit = unit_aliases.get(raw_unit.lower(), raw_unit)
            else:
                i_unit = "Pcs"

            master_hsn = _lookup_item_master_hsn(company_name, i_name)
            raw_hsn = _clean_str(
                item.get("hsn_code")
                or item.get("hsnCode")
                or item.get("hsn")
                or item.get("hsnCodeValue")
                or item.get("hsn_code_value")
            )
            i_hsn = raw_hsn or master_hsn or ""

            i_rate = _parse_float(
                item.get("rate")
                if item.get("rate") is not None
                else item.get("price", item.get("unitPrice", item.get("unit_price", 0.0))),
                0.0,
            )

            disc_pct = _parse_float(
                item.get("discount")
                or item.get("discount_pct")
                or item.get("discountPct")
                or item.get("disc")
                or 0.0,
                0.0,
            )

            has_tax_context = bool(
                voucher_data.get("taxes")
                if isinstance(voucher_data.get("taxes"), list)
                else _parse_float(voucher_data.get("taxes"), 0.0) > 0
            ) or any(
                isinstance(ld, dict) and str(ld.get("category") or "").strip().lower() in ("gst", "tax", "duties", "duties_and_taxes", "gst_tax")
                for ld in (voucher_data.get("ledgers") or voucher_data.get("gstLedgers") or [])
            ) or _parse_float(item.get("taxAmount") or item.get("tax_amount"), 0.0) > 0

            is_tax_inclusive = (
                item.get("taxInclusive") is True
                or str(item.get("taxMode") or "").strip().lower() in ("included", "inclusive")
            )
            taxable_explicit = item.get("taxableValue") if item.get("taxableValue") is not None else item.get("taxable_value")

            explicit_amt = item.get("amount") or item.get("net_amount") or item.get("netAmount") or item.get("total")
            if is_tax_inclusive and has_tax_context and taxable_explicit is not None:
                explicit_amt = taxable_explicit
            if explicit_amt is not None:
                net_amt = round(_parse_float(explicit_amt, 0.0), 2)
                if i_rate == 0.0 and i_qty > 0 and net_amt > 0:
                    i_rate = round(net_amt / i_qty, 2)
            else:
                gross_amt = i_qty * i_rate
                disc_amt = round(gross_amt * (disc_pct / 100.0), 2) if disc_pct > 0 else 0.0
                net_amt = round(gross_amt - disc_amt, 2)

            calculated_items_total += net_amt

            if float(i_qty).is_integer():
                qty_str = f"{int(i_qty)} {i_unit}"
            else:
                qty_str = f"{i_qty:.3f}".rstrip("0").rstrip(".") + f" {i_unit}"

            rate_str = f"{i_rate:.2f}/{i_unit}" if i_unit else f"{i_rate:.2f}"

            order_no_val = _clean_str(
                item.get("order_no")
                or item.get("orderNo")
                or item.get("order_number")
                or item.get("orderNumber")
                or order_no
                or voucher_data.get("order_no")
                or voucher_data.get("orderNo")
                or voucher_data.get("order_number")
                or voucher_data.get("orderNumber")
                or (v_raw_num if "order" in voucher_type.lower() else "")
            )
            raw_due_date = (
                item.get("due_date")
                or item.get("dueDate")
                or item.get("order_due_date")
                or item.get("orderDueDate")
                or item.get("delivery_date")
                or item.get("deliveryDate")
                or voucher_data.get("due_date")
                or voucher_data.get("dueDate")
                or voucher_data.get("order_due_date")
                or voucher_data.get("orderDueDate")
                or voucher_data.get("delivery_date")
                or voucher_data.get("deliveryDate")
            )
            order_due_date_val = format_tally_date(str(raw_due_date)) if raw_due_date else (tally_date if "order" in voucher_type.lower() else "")

            godown_val = _clean_str(
                item.get("godown")
                or item.get("godown_name")
                or item.get("godownName")
                or item.get("location")
                or item.get("warehouse")
            )
            if godown_val and godown_val.strip().lower() in ("main", "default", "primary"):
                godown_val = "Main Location"

            batch_val = _clean_str(
                item.get("batch")
                or item.get("batch_name")
                or item.get("batchName")
                or item.get("batch_no")
                or item.get("batchNo")
            ) or "Primary Batch"

            is_order_voucher = "order" in voucher_type.lower()
            is_purchase = "purchase" in voucher_type.lower()
            is_credit_note = "credit note" in voucher_type.lower() or "sales return" in voucher_type.lower()
            is_debit_note = "debit note" in voucher_type.lower() or "purchase return" in voucher_type.lower()

            if is_purchase or is_credit_note:
                item_deemed_positive = "Yes"
                item_amount = -abs(net_amt)
                alloc_deemed_positive = "Yes"
                alloc_amount = -abs(net_amt)
                if is_purchase:
                    item_alloc_ledger = escape_xml(_clean_str(item.get("purchase_ledger") or item.get("purchaseLedger") or voucher_data.get("purchase_ledger") or voucher_data.get("purchaseLedger")) or "Purchase")
                else:
                    item_alloc_ledger = escape_xml(_clean_str(item.get("credit_note_ledger") or item.get("creditNoteLedger") or item.get("sales_return_ledger") or item.get("salesReturnLedger") or voucher_data.get("credit_note_ledger") or voucher_data.get("creditNoteLedger") or voucher_data.get("sales_return_ledger") or voucher_data.get("salesReturnLedger")) or "Sales Return")
            else:
                item_deemed_positive = "No"
                item_amount = abs(net_amt)
                alloc_deemed_positive = "No"
                alloc_amount = abs(net_amt)
                if is_debit_note:
                    item_alloc_ledger = escape_xml(_clean_str(item.get("debit_note_ledger") or item.get("debitNoteLedger") or item.get("purchase_return_ledger") or item.get("purchaseReturnLedger") or voucher_data.get("debit_note_ledger") or voucher_data.get("debitNoteLedger") or voucher_data.get("purchase_return_ledger") or voucher_data.get("purchaseReturnLedger")) or "Purchase Return")
                else:
                    item_alloc_ledger = escape_xml(_clean_str(item.get("sales_ledger") or item.get("salesLedger") or voucher_data.get("sales_ledger") or voucher_data.get("salesLedger")) or sales_ledger)

            godown_tag = ""
            if godown_val or is_order_voucher or order_no_val:
                g_name = godown_val or "Main Location"
                order_tags = ""
                if order_no_val:
                    order_tags += f"\n <ORDERNO>{escape_xml(order_no_val)}</ORDERNO>"
                if order_due_date_val:
                    order_tags += f"\n <ORDERDUEDATE>{escape_xml(order_due_date_val)}</ORDERDUEDATE>"

                godown_tag = f"""
                        <BATCHALLOCATIONS.LIST>
                            <GODOWNNAME>{escape_xml(g_name)}</GODOWNNAME>
                            <BATCHNAME>{escape_xml(batch_val)}</BATCHNAME>
                            <AMOUNT>{alloc_amount:.2f}</AMOUNT>
                            <ACTUALQTY>{escape_xml(qty_str)}</ACTUALQTY>
                            <BILLEDQTY>{escape_xml(qty_str)}</BILLEDQTY>{order_tags}
                        </BATCHALLOCATIONS.LIST>"""

            discount_tag = f"\n  <DISCOUNT>{disc_pct:g}%</DISCOUNT>" if disc_pct > 0 else ""
            hsn_tag = f"\n <GSTHSNNAME>{escape_xml(i_hsn)}</GSTHSNNAME>" if i_hsn else ""
            desc_tag = _build_user_description_xml(item, i_name)

            accounting_alloc_tag = f"""
                        <ACCOUNTINGALLOCATIONS.LIST>
                            <LEDGERNAME>{item_alloc_ledger}</LEDGERNAME>
                            <ISDEEMEDPOSITIVE>{alloc_deemed_positive}</ISDEEMEDPOSITIVE>
                            <AMOUNT>{alloc_amount:.2f}</AMOUNT>
                        </ACCOUNTINGALLOCATIONS.LIST>"""

            inventory_entries_xml.append(f""" <INVENTORYENTRIES.LIST>
                    <STOCKITEMNAME>{escape_xml(i_name)}</STOCKITEMNAME>{desc_tag}
                    <ISDEEMEDPOSITIVE>{item_deemed_positive}</ISDEEMEDPOSITIVE>{hsn_tag}
                    <RATE>{escape_xml(rate_str)}</RATE>
                    <AMOUNT>{item_amount:.2f}</AMOUNT>
                    <ACTUALQTY>{escape_xml(qty_str)}</ACTUALQTY>
                    <BILLEDQTY>{escape_xml(qty_str)}</BILLEDQTY>{discount_tag}{godown_tag}{accounting_alloc_tag}
                </INVENTORYENTRIES.LIST>""")

    has_valid_items = len(inventory_entries_xml) > 0

    gst_rate = _parse_float(voucher_data.get("gst_rate") or voucher_data.get("tax_rate") or voucher_data.get("gstRate") or voucher_data.get("taxRate"), 0.0)
    if gst_rate <= 0:
        for it in items:
            it_tax = _parse_float(it.get("gst_rate") or it.get("tax_rate") or it.get("gstRate"), 0.0)
            if it_tax > 0:
                gst_rate = it_tax
                break

    base_val = calculated_items_total if has_valid_items else total_amount
    is_inter_state = _is_inter_state_transaction(voucher_data)
    voucher_data["_is_inter_state"] = is_inter_state

    explicit_gst_entries, other_ledger_entries = _extract_voucher_ledgers_and_taxes(voucher_data, base_val)
    tax_entries: list[dict[str, Any]] = list(explicit_gst_entries)

    raw_numeric_taxes = voucher_data.get("taxes")
    raw_grand_total_check = _parse_float(voucher_data.get("grandTotal") or voucher_data.get("grand_total"), 0.0)
    other_sum_preview = round(sum(o["amount"] for o in other_ledger_entries), 2)

    has_taxes_key = "taxes" in voucher_data
    has_explicit_zero_taxes = (
        (has_taxes_key and isinstance(raw_numeric_taxes, (int, float)) and float(raw_numeric_taxes) <= 0.0)
        or (has_taxes_key and raw_numeric_taxes is None)
        or (has_taxes_key and isinstance(raw_numeric_taxes, list) and len(raw_numeric_taxes) == 0)
    )
    item_tax_vals = [
        it.get("taxAmount") if it.get("taxAmount") is not None else it.get("tax_amount")
        for it in items
        if isinstance(it, dict) and (it.get("taxAmount") is not None or it.get("tax_amount") is not None)
    ]
    has_explicit_zero_item_taxes = bool(item_tax_vals) and all(_parse_float(v, 0.0) <= 0.0 for v in item_tax_vals)
    grand_total_matches_pre_tax = (
        raw_grand_total_check > 0
        and base_val > 0
        and abs(raw_grand_total_check - (base_val + other_sum_preview)) <= 1.00
    )
    gst_explicitly_disabled = (
        has_explicit_zero_taxes
        or has_explicit_zero_item_taxes
        or grand_total_matches_pre_tax
        or str(voucher_data.get("gstType") or voucher_data.get("gst_type") or "").strip().upper() in ("NONE", "NO_GST", "NOGST", "EXEMPT", "NIL")
        or str(voucher_data.get("taxMode") or voucher_data.get("tax_mode") or "").strip().lower() in ("none", "no_tax", "exempt")
    )

    # Prefer Web-computed numeric `taxes` when provided; never auto-invent GST from catalog gstRate
    # if the Web payload explicitly indicates zero tax / pre-tax grandTotal.
    if (
        not tax_entries
        and isinstance(raw_numeric_taxes, (int, float))
        and float(raw_numeric_taxes) > 0
        and base_val > 0
        and (raw_grand_total_check <= 0 or abs(raw_grand_total_check - (base_val + float(raw_numeric_taxes) + other_sum_preview)) <= 1.00)
    ):
        num_tax = round(float(raw_numeric_taxes), 2)
        if is_inter_state:
            sum_igst = sum(_parse_float(it.get("igstAmount") or it.get("igst_amount"), 0.0) for it in items if isinstance(it, dict))
            igst_amt = round(sum_igst, 2) if sum_igst > 0 else num_tax
            tax_name = f"IGST {gst_rate:g}%" if gst_rate > 0 else "IGST"
            tax_entries.append({"name": tax_name, "amount": igst_amt, "effect": "add", "category": "gst"})
        else:
            half_rate = gst_rate / 2.0
            sum_cgst = sum(_parse_float(it.get("cgstAmount") or it.get("cgst_amount"), 0.0) for it in items if isinstance(it, dict))
            sum_sgst = sum(_parse_float(it.get("sgstAmount") or it.get("sgst_amount"), 0.0) for it in items if isinstance(it, dict))
            if sum_cgst > 0 and sum_sgst > 0:
                half_tax = round(sum_cgst, 2)
                sgst_tax = round(sum_sgst, 2)
            else:
                half_tax = round(num_tax / 2.0, 2)
                sgst_tax = round(num_tax - half_tax, 2)
            cgst_name = f"CGST {half_rate:g}%" if gst_rate > 0 else "CGST"
            sgst_name = f"SGST {half_rate:g}%" if gst_rate > 0 else "SGST"
            tax_entries.append({"name": cgst_name, "amount": half_tax, "effect": "add", "category": "gst"})
            tax_entries.append({"name": sgst_name, "amount": sgst_tax, "effect": "add", "category": "gst"})
    elif not tax_entries and not gst_explicitly_disabled and gst_rate > 0 and base_val > 0:
        total_tax = round(base_val * (gst_rate / 100.0), 2)
        if is_inter_state:
            sum_igst = sum(_parse_float(it.get("igstAmount") or it.get("igst_amount"), 0.0) for it in items if isinstance(it, dict))
            igst_amt = round(sum_igst, 2) if sum_igst > 0 else total_tax
            tax_entries.append({"name": f"IGST {gst_rate:g}%" if f"{gst_rate:g}" not in "0" else "IGST", "amount": igst_amt, "effect": "add", "category": "gst"})
        else:
            half_rate = gst_rate / 2.0
            sum_cgst = sum(_parse_float(it.get("cgstAmount") or it.get("cgst_amount"), 0.0) for it in items if isinstance(it, dict))
            sum_sgst = sum(_parse_float(it.get("sgstAmount") or it.get("sgst_amount"), 0.0) for it in items if isinstance(it, dict))
            if sum_cgst > 0 and sum_sgst > 0:
                half_tax = round(sum_cgst, 2)
                sgst_tax = round(sum_sgst, 2)
            else:
                half_tax = round(total_tax / 2.0, 2)
                sgst_tax = round(total_tax - half_tax, 2)
            tax_entries.append({"name": f"CGST {half_rate:g}%" if f"{half_rate:g}" not in "0" else "CGST", "amount": half_tax, "effect": "add", "category": "gst"})
            tax_entries.append({"name": f"SGST {half_rate:g}%" if f"{half_rate:g}" not in "0" else "SGST", "amount": sgst_tax, "effect": "add", "category": "gst"})
    elif tax_entries:
        # Check if explicit GST entries contained generic "GST" or mismatched heads
        has_generic = any(t["name"].lower() in ("gst", "tax", "output gst", "input gst") or bool(re.match(r"^gst\s*\d+", t["name"].lower())) for t in tax_entries)
        if has_generic:
            norm_taxes = []
            for t in tax_entries:
                t_low = t["name"].lower()
                if t_low in ("gst", "tax", "output gst", "input gst") or bool(re.match(r"^gst\s*\d+", t_low)):
                    t_amt = t["amount"]
                    sign_mul = -1.0 if t_amt < 0 else 1.0
                    abs_t_amt = abs(t_amt)
                    rate_str = f" {gst_rate:g}%" if gst_rate > 0 else ""
                    if is_inter_state:
                        norm_taxes.append({"name": f"IGST{rate_str}" if rate_str else "IGST", "amount": t_amt, "effect": t.get("effect", "add"), "category": "gst"})
                    else:
                        h_amt = round(abs_t_amt / 2.0, 2) * sign_mul
                        s_amt = round(abs_t_amt - abs(h_amt), 2) * sign_mul
                        h_rate = f" {gst_rate/2.0:g}%" if gst_rate > 0 else ""
                        norm_taxes.append({"name": f"CGST{h_rate}" if h_rate else "CGST", "amount": h_amt, "effect": t.get("effect", "add"), "category": "gst"})
                        norm_taxes.append({"name": f"SGST{h_rate}" if h_rate else "SGST", "amount": s_amt, "effect": t.get("effect", "add"), "category": "gst"})
                else:
                    norm_taxes.append(t)
            tax_entries = norm_taxes

    voucher_data["_calculated_tax_entries"] = tax_entries
    voucher_data["_calculated_other_ledgers"] = other_ledger_entries
    all_adjustment_entries = tax_entries + other_ledger_entries
    tax_total = round(sum(t["amount"] for t in tax_entries), 2)
    other_total = round(sum(o["amount"] for o in other_ledger_entries), 2)
    adjustments_total = round(tax_total + other_total, 2)

    raw_grand_total = _parse_float(voucher_data.get("grandTotal") or voucher_data.get("grand_total"), 0.0)
    raw_sub_total = _parse_float(voucher_data.get("subTotal") or voucher_data.get("sub_total"), 0.0)
    base_invoice_amt = total_amount

    if has_valid_items and (total_amount <= 0.0 or calculated_items_total > 0):
        computed_total = round(calculated_items_total + adjustments_total, 2)
        if raw_grand_total > 0 and 0 < abs(raw_grand_total - computed_total) <= 1.00:
            total_amount = round(raw_grand_total, 2)
        else:
            total_amount = computed_total
    elif adjustments_total != 0.0 and total_amount > 0 and not has_valid_items:
        if raw_sub_total > 0:
            base_invoice_amt = round(raw_sub_total, 2)
            total_amount = round(base_invoice_amt + adjustments_total, 2)
        elif raw_grand_total > 0:
            base_invoice_amt = round(total_amount - adjustments_total, 2)
        else:
            base_invoice_amt = total_amount
            total_amount = round(total_amount + adjustments_total, 2)

    voucher_data["amount"] = total_amount
    if company_name:
        voucher_data["company_name"] = company_name

    ledger_entries_xml = []
    provided_entries = (
        voucher_data.get("ledger_entries")
        or voucher_data.get("ledgerEntries")
        or voucher_data.get("particulars")
    )
    if not provided_entries and ("contra" in voucher_type.lower() or "journal" in voucher_type.lower()):
        cand_items = voucher_data.get("items")
        if isinstance(cand_items, list) and any(
            isinstance(x, dict) and (
                "type" in x
                or "isDebit" in x
                or "is_debit" in x
                or "partyName" in x
                or "ledgerName" in x
            )
            for x in cand_items
        ):
            provided_entries = cand_items

    if provided_entries and isinstance(provided_entries, list) and not has_valid_items:
        has_debit_leg = False
        has_credit_leg = False
        parsed_entries_count = 0
        for entry in provided_entries:
            if not isinstance(entry, dict):
                continue
            l_name = escape_xml(
                _clean_str(
                    entry.get("ledger_name")
                    or entry.get("ledgerName")
                    or entry.get("partyName")
                    or entry.get("party_name")
                    or entry.get("name")
                    or entry.get("ledger")
                    or entry.get("party")
                    or entry.get("itemName")
                )
            )
            if not l_name:
                continue
            amt = _parse_float(entry.get("amount", 0.0) or entry.get("amt", 0.0))
            entry_type = str(entry.get("type") or entry.get("entry_type") or "").strip().upper()
            is_debit = (
                entry.get("is_debit", False)
                or entry.get("isDebit", False)
                or entry_type in ("DR", "DEBIT", "BY")
                or (entry.get("isDeemedPositive") == "Yes")
            )
            if is_debit:
                has_debit_leg = True
            else:
                has_credit_leg = True
            is_deemed_pos = "Yes" if is_debit else "No"
            tally_amt = -abs(amt) if is_debit else abs(amt)
            ledger_desc_tag = _build_user_description_xml(entry, l_name)

            ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{l_name}</LEDGERNAME>{ledger_desc_tag}
                    <ISDEEMEDPOSITIVE>{is_deemed_pos}</ISDEEMEDPOSITIVE>
                    <AMOUNT>{tally_amt:.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            parsed_entries_count += 1

        # For Receipt vouchers: if particulars only supplied the Credit (Party) side, automatically append Bank/Cash debit leg
        if "receipt" in voucher_type.lower() and parsed_entries_count > 0 and not has_debit_leg:
            bank_ledger_auto = escape_xml(_extract_bank_ledger(voucher_data))
            ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{bank_ledger_auto}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")

        # For Payment vouchers: if particulars only supplied the Debit (Party) side, automatically append Bank/Cash credit leg
        elif "payment" in voucher_type.lower() and parsed_entries_count > 0 and not has_credit_leg:
            bank_ledger_auto = escape_xml(_extract_bank_ledger(voucher_data))
            ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{bank_ledger_auto}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
    if not ledger_entries_xml and has_valid_items:
        v_low_entries = voucher_type.lower()
        is_debit_or_pr = "debit note" in v_low_entries or "purchase return" in v_low_entries
        is_purchase_or_cn = (not is_debit_or_pr) and (
            "purchase" in v_low_entries or "credit note" in v_low_entries or "sales return" in v_low_entries
        )
        party_deemed_pos = "No" if is_purchase_or_cn else "Yes"
        party_amt = abs(total_amount) if is_purchase_or_cn else -abs(total_amount)
        party_gstin_tag = f"\n                    <PARTYGSTIN>{party_gstin}</PARTYGSTIN>" if party_gstin else ""

        ledger_entries_xml.append(f""" <LEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>{party_deemed_pos}</ISDEEMEDPOSITIVE>
                    <ISPARTYLEDGER>Yes</ISPARTYLEDGER>{party_gstin_tag}
                    <AMOUNT>{party_amt:.2f}</AMOUNT>
                </LEDGERENTRIES.LIST>""")
        _append_adjustment_ledger_entries(
            ledger_entries_xml,
            all_adjustment_entries,
            is_purchase_or_cn=is_purchase_or_cn,
            tag_name="LEDGERENTRIES.LIST",
        )
    elif not ledger_entries_xml:
        party_gstin_tag = f"\n                    <PARTYGSTIN>{party_gstin}</PARTYGSTIN>" if party_gstin else ""
        if "sale" in voucher_type.lower():
            ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>{party_gstin_tag}
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{sales_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(base_invoice_amt):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            _append_adjustment_ledger_entries(
                ledger_entries_xml,
                all_adjustment_entries,
                is_purchase_or_cn=False,
                tag_name="ALLLEDGERENTRIES.LIST",
            )
        elif "receipt" in voucher_type.lower():
            bank_ledger = escape_xml(_extract_bank_ledger(voucher_data))
            if party_ledger.lower() == bank_ledger.lower():
                raw_t = _clean_str(voucher_data.get("transactionType") or voucher_data.get("transaction_type"))
                raw_l = _clean_str(voucher_data.get("ledger") or voucher_data.get("ledgerName"))
                if raw_t and raw_l and raw_t.lower() != raw_l.lower():
                    if bank_ledger.lower() == raw_t.lower():
                        party_ledger = escape_xml(raw_l)
                    elif bank_ledger.lower() == raw_l.lower():
                        party_ledger = escape_xml(raw_t)
                else:
                    alt_party = _extract_party_ledger(voucher_data)
                    if alt_party and alt_party.lower() != bank_ledger.lower():
                        party_ledger = escape_xml(alt_party)

            bill_num = escape_xml(
                _clean_str(
                    voucher_data.get("bill_number")
                    or voucher_data.get("bill_no")
                    or voucher_data.get("invoice_number")
                    or voucher_data.get("billNo")
                )
            )
            bill_alloc_xml = ""
            if bill_num:
                bill_alloc_xml = f"""
                        <BILLALLOCATIONS.LIST>
                            <NAME>{bill_num}</NAME>
                            <BILLTYPE>Agst Ref</BILLTYPE>
                            <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                        </BILLALLOCATIONS.LIST>"""
            elif v_raw_num:
                bill_alloc_xml = f"""
                        <BILLALLOCATIONS.LIST>
                            <NAME>{v_raw_num}</NAME>
                            <BILLTYPE>On Account</BILLTYPE>
                            <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                        </BILLALLOCATIONS.LIST>"""

            ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{bank_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(total_amount):.2f}</AMOUNT>{bill_alloc_xml}
                </ALLLEDGERENTRIES.LIST>""")
        elif "payment" in voucher_type.lower():
            bank_ledger = escape_xml(_extract_bank_ledger(voucher_data))
            if party_ledger.lower() == bank_ledger.lower():
                raw_t = _clean_str(voucher_data.get("transactionType") or voucher_data.get("transaction_type"))
                raw_l = _clean_str(voucher_data.get("ledger") or voucher_data.get("ledgerName"))
                if raw_t and raw_l and raw_t.lower() != raw_l.lower():
                    if bank_ledger.lower() == raw_t.lower():
                        party_ledger = escape_xml(raw_l)
                    elif bank_ledger.lower() == raw_l.lower():
                        party_ledger = escape_xml(raw_t)
                else:
                    alt_party = _extract_party_ledger(voucher_data)
                    if alt_party and alt_party.lower() != bank_ledger.lower():
                        party_ledger = escape_xml(alt_party)

            bill_num = escape_xml(
                _clean_str(
                    voucher_data.get("bill_number")
                    or voucher_data.get("bill_no")
                    or voucher_data.get("invoice_number")
                    or voucher_data.get("billNo")
                )
            )
            bill_alloc_xml = ""
            if bill_num:
                bill_alloc_xml = f"""
                        <BILLALLOCATIONS.LIST>
                            <NAME>{bill_num}</NAME>
                            <BILLTYPE>Agst Ref</BILLTYPE>
                            <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                        </BILLALLOCATIONS.LIST>"""
            elif v_raw_num:
                bill_alloc_xml = f"""
                        <BILLALLOCATIONS.LIST>
                            <NAME>{v_raw_num}</NAME>
                            <BILLTYPE>On Account</BILLTYPE>
                            <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                        </BILLALLOCATIONS.LIST>"""

            ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>{bill_alloc_xml}
                </ALLLEDGERENTRIES.LIST>""")
            ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{bank_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
        elif "credit note" in voucher_type.lower() or "sales return" in voucher_type.lower():
            credit_note_ledger = escape_xml(_clean_str(voucher_data.get("credit_note_ledger") or voucher_data.get("sales_return_ledger") or voucher_data.get("creditNoteLedger") or voucher_data.get("salesReturnLedger")) or "Sales Return")
            ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            if not has_valid_items:
                ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{credit_note_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(base_invoice_amt):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
                _append_adjustment_ledger_entries(
                    ledger_entries_xml,
                    all_adjustment_entries,
                    is_purchase_or_cn=True,
                    tag_name="ALLLEDGERENTRIES.LIST",
                )
        elif "debit note" in voucher_type.lower() or "purchase return" in voucher_type.lower():
            debit_note_ledger = escape_xml(_clean_str(voucher_data.get("debit_note_ledger") or voucher_data.get("purchase_return_ledger") or voucher_data.get("debitNoteLedger") or voucher_data.get("purchaseReturnLedger")) or "Purchase Return")
            ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            if not has_valid_items:
                ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{debit_note_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(base_invoice_amt):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
                _append_adjustment_ledger_entries(
                    ledger_entries_xml,
                    all_adjustment_entries,
                    is_purchase_or_cn=False,
                    tag_name="ALLLEDGERENTRIES.LIST",
                )
        elif "purchase" in voucher_type.lower():
            purchase_ledger = escape_xml(
                _clean_str(
                    voucher_data.get("purchase_ledger")
                    or voucher_data.get("purchaseLedger")
                    or "Purchase"
                )
            )
            if has_valid_items:
                ledger_entries_xml.append(f""" <LEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </LEDGERENTRIES.LIST>""")
            else:
                ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
                ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{purchase_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(base_invoice_amt):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
                _append_adjustment_ledger_entries(
                    ledger_entries_xml,
                    all_adjustment_entries,
                    is_purchase_or_cn=True,
                    tag_name="ALLLEDGERENTRIES.LIST",
                )
        elif "contra" in voucher_type.lower():
            raw_contra_items = (
                voucher_data.get("particulars")
                or voucher_data.get("ledger_entries")
                or voucher_data.get("ledgerEntries")
                or voucher_data.get("items")
                or []
            )
            if not raw_contra_items:
                deb_p = voucher_data.get("debit_particulars") or voucher_data.get("debitParticulars") or []
                cred_p = voucher_data.get("credit_particulars") or voucher_data.get("creditParticulars") or []
                if deb_p or cred_p:
                    raw_contra_items = []
                    if isinstance(deb_p, list):
                        for dp in deb_p:
                            if isinstance(dp, dict):
                                item_dp = dict(dp)
                                item_dp["type"] = "Debit"
                                raw_contra_items.append(item_dp)
                    if isinstance(cred_p, list):
                        for cp in cred_p:
                            if isinstance(cp, dict):
                                item_cp = dict(cp)
                                item_cp["type"] = "Credit"
                                raw_contra_items.append(item_cp)

            if raw_contra_items and isinstance(raw_contra_items, list):
                for cit in raw_contra_items:
                    cp_name = escape_xml(
                        _clean_str(
                            cit.get("partyName")
                            or cit.get("party_name")
                            or cit.get("ledgerName")
                            or cit.get("ledger_name")
                            or cit.get("name")
                            or cit.get("itemName")
                            or cit.get("ledger")
                            or cit.get("party")
                        )
                    )
                    if not cp_name:
                        continue
                    c_type = str(cit.get("type") or cit.get("entry_type") or "").strip().lower()
                    is_debit = (
                        c_type in ("debit", "dr", "by")
                        or cit.get("isDebit") is True
                        or cit.get("is_debit") is True
                        or cit.get("isDeemedPositive") == "Yes"
                    )
                    try:
                        c_amt = abs(float(cit.get("amount") or cit.get("amt") or 0.0))
                    except (ValueError, TypeError):
                        c_amt = 0.0
                    if is_debit:
                        ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{cp_name}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{c_amt:.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
                    else:
                        ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{cp_name}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{c_amt:.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")

            if not ledger_entries_xml:
                to_acc = escape_xml(_clean_str(voucher_data.get("to_account") or voucher_data.get("toAccount") or voucher_data.get("bank_ledger") or party_ledger))
                from_acc = escape_xml(_clean_str(voucher_data.get("from_account") or voucher_data.get("fromAccount") or voucher_data.get("cash_ledger") or "Cash"))
                ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{to_acc}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
                ledger_entries_xml.append(f"""<ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{from_acc}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
        elif "journal" in voucher_type.lower():
            raw_journal_items = (
                voucher_data.get("particulars")
                or voucher_data.get("ledger_entries")
                or voucher_data.get("ledgerEntries")
                or voucher_data.get("items")
                or []
            )
            if not raw_journal_items:
                deb_p = voucher_data.get("debit_particulars") or voucher_data.get("debitParticulars") or []
                cred_p = voucher_data.get("credit_particulars") or voucher_data.get("creditParticulars") or []
                if deb_p or cred_p:
                    raw_journal_items = []
                    if isinstance(deb_p, list):
                        for dp in deb_p:
                            if isinstance(dp, dict):
                                item_dp = dict(dp)
                                item_dp["type"] = "Debit"
                                raw_journal_items.append(item_dp)
                    if isinstance(cred_p, list):
                        for cp in cred_p:
                            if isinstance(cp, dict):
                                item_cp = dict(cp)
                                item_cp["type"] = "Credit"
                                raw_journal_items.append(item_cp)

            if raw_journal_items and isinstance(raw_journal_items, list):
                for jit in raw_journal_items:
                    jp_name = escape_xml(
                        _clean_str(
                            jit.get("partyName")
                            or jit.get("party_name")
                            or jit.get("ledgerName")
                            or jit.get("ledger_name")
                            or jit.get("name")
                            or jit.get("itemName")
                            or jit.get("ledger")
                            or jit.get("party")
                        )
                    )
                    if not jp_name:
                        continue
                    j_type = str(jit.get("type") or jit.get("entry_type") or "").strip().lower()
                    is_debit = (
                        j_type in ("debit", "dr", "by")
                        or jit.get("isDebit") is True
                        or jit.get("is_debit") is True
                        or jit.get("isDeemedPositive") == "Yes"
                    )
                    try:
                        j_amt = abs(float(jit.get("amount") or jit.get("amt") or 0.0))
                    except (ValueError, TypeError):
                        j_amt = 0.0
                    if is_debit:
                        ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{jp_name}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{j_amt:.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
                    else:
                        ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{jp_name}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{j_amt:.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            else:
                ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
        else:
            other_ledger = escape_xml(
                _clean_str(
                    voucher_data.get("bank_ledger")
                    or voucher_data.get("bankLedger")
                    or voucher_data.get("cash_bank_ledger")
                    or voucher_data.get("account")
                    or voucher_data.get("sales_ledger")
                    or voucher_data.get("salesLedger")
                    or voucher_data.get("purchase_ledger")
                    or voucher_data.get("purchaseLedger")
                )
            )
            ledger_entries_xml.append(f"""  <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{party_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
                    <AMOUNT>-{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")
            if other_ledger and other_ledger.lower() != party_ledger.lower():
                ledger_entries_xml.append(f""" <ALLLEDGERENTRIES.LIST>
                    <LEDGERNAME>{other_ledger}</LEDGERNAME>
                    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
                    <AMOUNT>{abs(total_amount):.2f}</AMOUNT>
                </ALLLEDGERENTRIES.LIST>""")

    # Enforce exact penny double-entry accounting balance
    _balance_double_entry_accounting(ledger_entries_xml, inventory_entries_xml, has_valid_items, voucher_data)

    ledgers_block = "\n".join(ledger_entries_xml)
    inventory_block = ("\n" + "\n".join(inventory_entries_xml)) if inventory_entries_xml else ""
    isinvoice_tag = "\n  <ISINVOICE>Yes</ISINVOICE>" if has_valid_items else ""
    buyer_tags = []
    if party_ledger and party_ledger.lower() != "cash":
        buyer_tags.append(f"<BASICBUYERNAME>{party_ledger}</BASICBUYERNAME>")
        buyer_tags.append(f"<PARTYNAME>{party_ledger}</PARTYNAME>")
    if party_gstin:
        buyer_tags.append(f"<PARTYGSTIN>{party_gstin}</PARTYGSTIN>")
    if party_state:
        buyer_tags.append(f"<PLACEOFSUPPLY>{escape_xml(party_state)}</PLACEOFSUPPLY>")
        buyer_tags.append(f"<STATENAME>{escape_xml(party_state)}</STATENAME>")
    party_country = _clean_str(voucher_data.get("country") or adv_settings.get("supplierCountry") or "India")
    buyer_tags.append(f"<COUNTRYOFRESIDENCE>{escape_xml(party_country or 'India')}</COUNTRYOFRESIDENCE>")
    if party_pincode:
        buyer_tags.append(f"<PARTYPINCODE>{escape_xml(party_pincode)}</PARTYPINCODE>")

    if party_address:
        lines = [ln.strip() for ln in party_address.replace("\r", "").split("\n") if ln.strip()]
        if not lines:
            lines = [ln.strip() for ln in party_address.split(",") if ln.strip()]
        if not lines:
            lines = [party_address.strip()]
        b_lines = "".join(f"\n                        <BASICBUYERADDRESS>{escape_xml(l)}</BASICBUYERADDRESS>" for l in lines[:4])
        buyer_tags.append(f"<BASICBUYERADDRESS.LIST TYPE=\"String\">{b_lines}\n                    </BASICBUYERADDRESS.LIST>")
        a_lines = "".join(f"\n                        <ADDRESS>{escape_xml(l)}</ADDRESS>" for l in lines[:4])
        buyer_tags.append(f"<ADDRESS.LIST TYPE=\"String\">{a_lines}\n                    </ADDRESS.LIST>")

    # Consignee Details (Ship To)
    if consignee_name:
        buyer_tags.append(f"<CONSIGNEEMAILINGNAME>{escape_xml(consignee_name)}</CONSIGNEEMAILINGNAME>")
    if consignee_state:
        buyer_tags.append(f"<CONSIGNEESTATENAME>{escape_xml(consignee_state)}</CONSIGNEESTATENAME>")
    if consignee_country:
        buyer_tags.append(f"<CONSIGNEECOUNTRYNAME>{escape_xml(consignee_country)}</CONSIGNEECOUNTRYNAME>")
    if consignee_pincode:
        buyer_tags.append(f"<CONSIGNEEPINCODE>{escape_xml(consignee_pincode)}</CONSIGNEEPINCODE>")
    if consignee_gstin:
        buyer_tags.append(f"<CONSIGNEEGSTIN>{escape_xml(consignee_gstin)}</CONSIGNEEGSTIN>")
    if consignee_address:
        c_lines = [ln.strip() for ln in consignee_address.replace("\r", "").split("\n") if ln.strip()]
        if not c_lines:
            c_lines = [ln.strip() for ln in consignee_address.split(",") if ln.strip()]
        if not c_lines:
            c_lines = [consignee_address.strip()]
        ca_lines = "".join(f"\n                        <CONSIGNEEADDRESS>{escape_xml(l)}</CONSIGNEEADDRESS>" for l in c_lines[:4])
        buyer_tags.append(f"<CONSIGNEEADDRESS.LIST TYPE=\"String\">{ca_lines}\n                    </CONSIGNEEADDRESS.LIST>")

    # Dispatch Details
    if dispatch_doc_no:
        buyer_tags.append(f"<BASICSHIPDOCUMENTNO>{escape_xml(dispatch_doc_no)}</BASICSHIPDOCUMENTNO>")
        buyer_tags.append(f"<BILLOFLADINGNO>{escape_xml(dispatch_doc_no)}</BILLOFLADINGNO>")
    if dispatch_through:
        buyer_tags.append(f"<BASICSHIPPEDBY>{escape_xml(dispatch_through)}</BASICSHIPPEDBY>")
    if dispatch_from:
        buyer_tags.append(f"<BASICFINALDESTINATION>{escape_xml(dispatch_from)}</BASICFINALDESTINATION>")
    if dispatch_date_raw:
        formatted_disp_date = format_tally_date(dispatch_date_raw)
        buyer_tags.append(f"<BASICSHIPDATE>{formatted_disp_date}</BASICSHIPDATE>")
        buyer_tags.append(f"<BILLOFLADINGDATE>{formatted_disp_date}</BILLOFLADINGDATE>")
    if vehicle_no:
        buyer_tags.append(f"<BASICSHIPVESSELNO>{escape_xml(vehicle_no)}</BASICSHIPVESSELNO>")
        buyer_tags.append(f"<VEHICLENO>{escape_xml(vehicle_no)}</VEHICLENO>")

    # Order Details
    if order_no:
        buyer_tags.append(f"<BASICORDERREF>{escape_xml(order_no)}</BASICORDERREF>")
        buyer_tags.append(f"<BASICPURCHASEORDERNO>{escape_xml(order_no)}</BASICPURCHASEORDERNO>")
    if order_date_raw:
        buyer_tags.append(f"<BASICORDERDATE>{format_tally_date(order_date_raw)}</BASICORDERDATE>")
    if terms_of_delivery:
        t_lines = [ln.strip() for ln in terms_of_delivery.replace("\r", "").split("\n") if ln.strip()]
        if not t_lines:
            t_lines = [terms_of_delivery.strip()]
        ot_lines = "".join(f"\n                        <BASICORDERTERMS>{escape_xml(tl)}</BASICORDERTERMS>" for tl in t_lines[:4])
        buyer_tags.append(f"<BASICORDERTERMS.LIST TYPE=\"String\">{ot_lines}\n                    </BASICORDERTERMS.LIST>")

    buyer_details_xml = ("\n                        " + "\n                        ".join(buyer_tags)) if buyer_tags else ""

    xml_envelope = f"""<ENVELOPE>
    <HEADER>
        <TALLYREQUEST>Import Data</TALLYREQUEST>
    </HEADER>
    <BODY>
        <IMPORTDATA>
            <REQUESTDESC>
                <REPORTNAME>Vouchers</REPORTNAME>
                <STATICVARIABLES>
                    {company_tag}
                </STATICVARIABLES>
            </REQUESTDESC>
            <REQUESTDATA>
                <TALLYMESSAGE xmlns:UDF="TallyUDF">
                    <VOUCHER ACTION="Create" VCHTYPE="{voucher_type}">{isinvoice_tag}
                        <DATE>{tally_date}</DATE>
                        <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>
                        <VOUCHERTYPENAME>{voucher_type}</VOUCHERTYPENAME>
                        <VOUCHERNUMBER>{voucher_number}</VOUCHERNUMBER>
                        <REFERENCE>{reference}</REFERENCE>
                        <NARRATION>{narration}</NARRATION>
                        <PARTYLEDGERNAME>{party_ledger}</PARTYLEDGERNAME>{buyer_details_xml}
{ledgers_block}{inventory_block}
                    </VOUCHER>
                </TALLYMESSAGE>
            </REQUESTDATA>
        </IMPORTDATA>
    </BODY>
</ENVELOPE>"""
    return xml_envelope
