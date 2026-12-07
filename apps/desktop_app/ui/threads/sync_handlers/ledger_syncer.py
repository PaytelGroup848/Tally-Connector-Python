from datetime import datetime
from typing import List, Dict, Any, Tuple
from shared.logging_config import get_logger
from apps.backend.adapters.tally.request_builder import build_collection_xml
from apps.backend.adapters.tally.response_parser import parse_metadata_response
from shared.memory_trim import trim_process_memory

logger = get_logger("app.threads.sync_handlers.ledger")


def sync_ledgers(worker, c_name: str, port: int, now_iso: str, now_dt: datetime, org_oid, c_oid) -> Tuple[List[Dict[str, Any]], int]:
    extracted_ledgers: List[Dict[str, Any]] = []
    max_ledger_alter = 0
    try:
        l_xml = build_collection_xml(
            "Ledger",
            ["NAME", "PARENT", "CLOSINGBALANCE", "OPENINGBALANCE", "STARTINGFROM", "ACTIVEFROM", "APPLICABLEFROM", "OPENINGBALANCEDATE", "PARTYGSTIN", "GSTIN", "LEDGERCLASSIFICATION", "GUID", "ALTERID", "EMAIL", "LEDGERPHONE", "LEDGERMOBILE", "ADDRESS.LIST", "BILLCREDITPERIOD", "CREDITLIMIT", "ISBILLWISEON", "LEDGERGSTREGISTRATIONDETAILS.LIST", "LEDGSTREGDETAILS.*", "LEDMAILINGDETAILS.*", "STATENAME", "COUNTRYNAME", "PINCODE", "BANKDETAILS", "BANKACCOUNTNUMBER", "ACCOUNTNUMBER", "IFSCODE", "BANKNAME", "BRANCHNAME", "ACCOUNTHOLDERNAME", "BANKACCHOLDERNAME", "PAYMENTFAVOURING", "SWIFTCODE", "PAYMENTDETAILS.*", "BANKDETAILS.*"],
            company_name=c_name,
        )
        ok_l, code_l, text_l, err_l = worker.tally_client.send_xml_request(worker.tally_host, port, l_xml, timeout=60.0)
        l_xml = ""
        if ok_l and code_l == 200:
            raw_len = len(text_l) if text_l else 0
            extracted_ledgers = parse_metadata_response(text_l, tag_name="Ledger")
            text_l = ""
            if raw_len >= 1_000_000 or len(extracted_ledgers) >= 200:
                trim_process_memory(empty_working_set=True)
            for l in extracted_ledgers:
                alt = int(l.get("alterid", 0) or 0)
                if alt > max_ledger_alter:
                    max_ledger_alter = alt
                # Safe cloud fallback: if bankDetails exists but accountHolderName is empty,
                # fall back to company name (standard for Bank Accounts) or ledger name
                b_det = l.get("bankDetails")
                if isinstance(b_det, dict):
                    if not b_det.get("accountHolderName") and c_name:
                        b_det["accountHolderName"] = c_name
        else:
            logger.error(f"Ledger extraction failed for '{c_name}': {err_l or f'HTTP {code_l}'}")
    except Exception as exc:
        logger.warning(f"Ledger extraction error for '{c_name}': {exc}")

    return extracted_ledgers, max_ledger_alter
