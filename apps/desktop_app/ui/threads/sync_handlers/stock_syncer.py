from typing import List, Dict, Any, Tuple

from shared.logging_config import get_logger
from apps.backend.adapters.tally.request_builder import build_collection_xml
from apps.backend.adapters.tally.response_parser import parse_metadata_response
from shared.memory_trim import trim_process_memory

logger = get_logger("app.threads.sync_handlers.stock")


def sync_stock_items(worker, c_name: str, port: int, now_iso: str, org_oid, c_oid) -> Tuple[List[Dict[str, Any]], int]:
    extracted_stock_items: List[Dict[str, Any]] = []
    max_stock_alter = 0
    try:
        s_xml = build_collection_xml(
            "StockItem",
            ["NAME", "PARENT", "CATEGORY", "BASEUNITS", "ADDITIONALUNITS", "GSTREPUOM", "CLOSINGBALANCE", "OPENINGBALANCE", "STARTINGFROM", "ACTIVEFROM", "APPLICABLEFROM", "CLOSINGRATE", "CLOSINGVALUE", "OPENINGRATE", "OPENINGVALUE", "HSNCODE", "GSTAPPLICABLE", "HSNDETAILS.LIST", "GSTDETAILS.LIST", "TARIFFLIST.LIST", "TARIFFCODE", "GSTCLASSIFICATION", "GSTHSNNAME", "HSNNAME", "BATCHNAME", "BATCHALLOCATIONS.LIST", "GODOWNALLOCATIONS.LIST", "GUID", "ALTERID", "REORDERLEVEL"],
            company_name=c_name,
        )
        ok_s, code_s, text_s, err_s = worker.tally_client.send_xml_request(worker.tally_host, port, s_xml, timeout=60.0)
        s_xml = ""
        if ok_s and code_s == 200:
            raw_len = len(text_s) if text_s else 0
            extracted_stock_items = parse_metadata_response(text_s, tag_name="StockItem")
            text_s = ""
            if raw_len >= 1_000_000 or len(extracted_stock_items) >= 200:
                trim_process_memory(empty_working_set=True)
            for s in extracted_stock_items:
                alt = int(s.get("alterid", 0) or 0)
                if alt > max_stock_alter:
                    max_stock_alter = alt
        else:
            logger.error(f"Stock items extraction failed for '{c_name}': {err_s or f'HTTP {code_s}'}")
    except Exception as exc:
        logger.warning(f"Stock items extraction error for '{c_name}': {exc}")

    return extracted_stock_items, max_stock_alter
