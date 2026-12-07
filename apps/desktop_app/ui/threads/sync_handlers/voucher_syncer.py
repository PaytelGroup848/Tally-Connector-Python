from typing import List, Dict, Any, Tuple, Optional




from shared.logging_config import get_logger

from apps.backend.adapters.tally.request_builder import build_collection_xml

from apps.backend.adapters.tally.response_parser import parse_metadata_response
from shared.memory_trim import trim_process_memory




logger = get_logger("app.threads.sync_handlers.voucher")



def sync_vouchers(

    worker,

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

    to_date: Optional[str] = None

) -> Tuple[List[Dict[str, Any]], int]:

    extracted_vouchers: List[Dict[str, Any]] = []

    max_voucher_alter = 0

    try:

        from shared.cloud.helpers import get_company_sync_dates, format_to_tally_date

        if not from_date or not to_date:

            saved_f, saved_t, _ = get_company_sync_dates(c_name)

            from_date = from_date or saved_f or "20000101"

            to_date = to_date or saved_t or "20991231"



        tally_from = format_to_tally_date(from_date) or "20000101"

        tally_to = format_to_tally_date(to_date) or "20991231"



        v_xml = build_collection_xml(

            "Voucher",

            [

                "DATE", "EFFECTIVEDATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "REFERENCE", "REFERENCEDATE",

                "PARTYLEDGERNAME", "PARTYNAME", "BASICBUYERNAME", "PLACEOFSUPPLY", "AMOUNT", "NARRATION",

                "GUID", "ALTERID", "ISOPTIONAL", "ISCANCELLED", "ISPOSTDATED",

                "BASICSHIPDOCUMENTNO", "BILLOFLADINGNO", "BASICSHIPPEDBY", "BASICFINALDESTINATION", "BASICSHIPDATE", "BILLOFLADINGDATE", "VEHICLENO", "BASICSHIPVESSELNO",

                "BASICORDERREF", "BASICPURCHASEORDERNO", "BASICORDERDATE", "BASICORDERTERMS.LIST",

                "CONSIGNEEMAILINGNAME", "CONSIGNEEADDRESS.LIST", "BASICBUYERADDRESS.LIST", "CONSIGNEESTATENAME", "CONSIGNEECOUNTRYNAME",

                "CONSIGNEEPINCODE", "CONSIGNEEGSTIN", "PARTYGSTIN", "ADDRESS.LIST", "STATENAME", "PINCODE",

                "ALLLEDGERENTRIES.LIST",

                "ALLLEDGERENTRIES.BASICUSERDESCRIPTION.LIST",

                "ALLLEDGERENTRIES.BILLALLOCATIONS.LIST",

                "ALLLEDGERENTRIES.BILLALLOCATIONS.NAME",

                "ALLLEDGERENTRIES.BILLALLOCATIONS.BILLTYPE",

                "ALLLEDGERENTRIES.BILLALLOCATIONS.AMOUNT",

                "ALLLEDGERENTRIES.BILLALLOCATIONS.BILLCREDITPERIOD",

                "ALLLEDGERENTRIES.BILLALLOCATIONS.DUEDATEOFTOTALAMOUNT",

                "ALLINVENTORYENTRIES.LIST",

                "ALLINVENTORYENTRIES.BASICUSERDESCRIPTION.LIST",

                "ALLINVENTORYENTRIES.STOCKITEMNAME",

                "ALLINVENTORYENTRIES.RATE",

                "ALLINVENTORYENTRIES.AMOUNT",

                "ALLINVENTORYENTRIES.ACTUALQTY",

                "ALLINVENTORYENTRIES.BILLEDQTY",

                "ALLINVENTORYENTRIES.GODOWNNAME",

                "ALLINVENTORYENTRIES.BATCHNAME",

                "ALLINVENTORYENTRIES.BATCHALLOCATIONS.LIST",

                "ALLINVENTORYENTRIES.BATCHALLOCATIONS.GODOWNNAME",

                "ALLINVENTORYENTRIES.BATCHALLOCATIONS.BATCHNAME",

                "ALLINVENTORYENTRIES.BATCHALLOCATIONS.BILLEDQTY",

                "ALLINVENTORYENTRIES.BATCHALLOCATIONS.AMOUNT",

                "ALLINVENTORYENTRIES.BATCHALLOCATIONS.BATCHRATE"

            ],

            company_name=c_name,

            from_alter_id=from_alter_id,

            from_date=tally_from,

            to_date=tally_to

        )

        is_periodic = bool(getattr(worker, "is_periodic", False))
        ok_v, code_v, text_v, err_v = worker.tally_client.send_xml_request(worker.tally_host, port, v_xml, timeout=300.0)
        v_xml = ""

        if ok_v and code_v == 200:

            raw_len = len(text_v) if text_v else 0
            extracted_vouchers = parse_metadata_response(text_v, tag_name="Voucher")
            text_v = ""
            if raw_len >= 1_000_000 or len(extracted_vouchers) >= 200:
                trim_process_memory(empty_working_set=True)

            for v in extracted_vouchers:

                alt = int(v.get("alterid", 0) or 0)

                if alt > max_voucher_alter:

                    max_voucher_alter = alt

        else:

            logger.error(f"Voucher extraction failed for '{c_name}': {err_v or f'HTTP {code_v}'}")



        # Skip heavy full-company fallback scans during idle periodic background ticks when primary HTTP 200 succeeded
        if not extracted_vouchers and (from_alter_id is None or from_alter_id == 0) and (not is_periodic or not ok_v):

            logger.info(f"Retrying voucher extraction for '{c_name}' with safe core fields fallback...")

            fallback_fields = [

                "DATE", "EFFECTIVEDATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "REFERENCE", "REFERENCEDATE",

                "PARTYLEDGERNAME", "PARTYNAME", "BASICBUYERNAME", "PLACEOFSUPPLY", "AMOUNT", "NARRATION",

                "GUID", "ALTERID", "ISOPTIONAL", "ISCANCELLED", "ISPOSTDATED",

                "BASICSHIPDOCUMENTNO", "BILLOFLADINGNO", "BASICSHIPPEDBY", "BASICFINALDESTINATION", "BASICSHIPDATE", "BILLOFLADINGDATE", "VEHICLENO", "BASICSHIPVESSELNO",

                "BASICORDERREF", "BASICPURCHASEORDERNO", "BASICORDERDATE", "BASICORDERTERMS.LIST",

                "CONSIGNEEMAILINGNAME", "CONSIGNEEADDRESS.LIST", "BASICBUYERADDRESS.LIST", "CONSIGNEESTATENAME", "CONSIGNEECOUNTRYNAME",

                "CONSIGNEEPINCODE", "CONSIGNEEGSTIN", "PARTYGSTIN", "ADDRESS.LIST", "STATENAME", "PINCODE",

                "ALLLEDGERENTRIES.LIST", "ALLINVENTORYENTRIES.LIST",

                "ALLINVENTORYENTRIES.STOCKITEMNAME", "ALLINVENTORYENTRIES.RATE", "ALLINVENTORYENTRIES.AMOUNT",

                "ALLINVENTORYENTRIES.BILLEDQTY", "ALLINVENTORYENTRIES.GODOWNNAME"

            ]

            v_fb_xml = build_collection_xml("Voucher", fallback_fields, company_name=c_name, from_date=tally_from, to_date=tally_to)

            ok_fb, code_fb, text_fb, err_fb = worker.tally_client.send_xml_request(worker.tally_host, port, v_fb_xml, timeout=180.0)
            v_fb_xml = ""

            if ok_fb and code_fb == 200:

                raw_len = len(text_fb) if text_fb else 0
                extracted_vouchers = parse_metadata_response(text_fb, tag_name="Voucher")
                text_fb = ""
                if raw_len >= 1_000_000 or len(extracted_vouchers) >= 200:
                    trim_process_memory(empty_working_set=True)

                for v in extracted_vouchers:

                    alt = int(v.get("alterid", 0) or 0)

                    if alt > max_voucher_alter:

                        max_voucher_alter = alt



        if not extracted_vouchers and (from_alter_id is None or from_alter_id == 0):

            logger.info(f"Retrying voucher extraction for '{c_name}' with minimal raw collection fallback...")

            min_fields = [

                "DATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "PARTYLEDGERNAME", "PARTYNAME",

                "AMOUNT", "GUID", "ALTERID", "ALLLEDGERENTRIES.LIST"

            ]

            v_min_xml = build_collection_xml("Voucher", min_fields, company_name=c_name, from_date=tally_from, to_date=tally_to)

            ok_min, code_min, text_min, err_min = worker.tally_client.send_xml_request(worker.tally_host, port, v_min_xml, timeout=120.0)
            v_min_xml = ""

            if ok_min and code_min == 200:

                raw_len = len(text_min) if text_min else 0
                extracted_vouchers = parse_metadata_response(text_min, tag_name="Voucher")
                text_min = ""
                if raw_len >= 1_000_000 or len(extracted_vouchers) >= 200:
                    trim_process_memory(empty_working_set=True)

                for v in extracted_vouchers:

                    alt = int(v.get("alterid", 0) or 0)

                    if alt > max_voucher_alter:

                        max_voucher_alter = alt

        # Final ultra-resilient fallback: Native Day Book Report Export

        if not extracted_vouchers and (from_alter_id is None or from_alter_id == 0):

            try:

                from apps.backend.adapters.tally.request_builder import build_daybook_export_xml

                logger.info(f"Retrying voucher extraction for '{c_name}' with native Day Book export fallback...")

                db_xml = build_daybook_export_xml(company_name=c_name, from_date=tally_from, to_date=tally_to)

                ok_db, code_db, text_db, _ = worker.tally_client.send_xml_request(worker.tally_host, port, db_xml, timeout=120.0)
                db_xml = ""

                if ok_db and code_db == 200 and text_db:

                    raw_len = len(text_db)
                    extracted_vouchers = parse_metadata_response(text_db, tag_name="Voucher")
                    text_db = ""
                    if raw_len >= 1_000_000 or len(extracted_vouchers) >= 200:
                        trim_process_memory(empty_working_set=True)

                    for v in extracted_vouchers:

                        alt = int(v.get("alterid", 0) or 0)

                        if alt > max_voucher_alter:

                            max_voucher_alter = alt

            except Exception as e_db:

                logger.debug(f"Day Book export fallback notice for '{c_name}': {e_db}")



        # Intelligent Self-Healing: Check if from_alter_id was contaminated by master alter IDs (manual syncs only)

        if not extracted_vouchers and from_alter_id and from_alter_id > 0 and not is_periodic:

            try:

                chk_xml = build_collection_xml("Voucher", ["VOUCHERNUMBER", "ALTERID"], company_name=c_name, from_date=tally_from, to_date=tally_to)

                ok_chk, code_chk, text_chk, _ = worker.tally_client.send_xml_request(worker.tally_host, port, chk_xml, timeout=30.0)
                chk_xml = ""

                if ok_chk and code_chk == 200 and text_chk:

                    chk_vouchers = parse_metadata_response(text_chk, tag_name="Voucher")
                    text_chk = ""

                    if chk_vouchers:

                        actual_max_alter = max(int(v.get("alterid", 0) or 0) for v in chk_vouchers)

                        if from_alter_id > actual_max_alter:

                            logger.warning(

                                f"Voucher checkpoint alter_id={from_alter_id} exceeds actual Tally max alter_id={actual_max_alter} "

                                f"for '{c_name}'. Self-healing by triggering full voucher extraction..."

                            )

                            v_full_xml = build_collection_xml(

                                "Voucher",

                                [

                                    "DATE", "EFFECTIVEDATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "REFERENCE", "REFERENCEDATE",

                                    "PARTYLEDGERNAME", "PARTYNAME", "BASICBUYERNAME", "PLACEOFSUPPLY", "AMOUNT", "NARRATION",

                                    "GUID", "ALTERID", "ISOPTIONAL", "ISCANCELLED", "ISPOSTDATED",

                                    "BASICSHIPDOCUMENTNO", "BILLOFLADINGNO", "BASICSHIPPEDBY", "BASICFINALDESTINATION", "BASICSHIPDATE", "BILLOFLADINGDATE", "VEHICLENO", "BASICSHIPVESSELNO",

                                    "BASICORDERREF", "BASICPURCHASEORDERNO", "BASICORDERDATE", "BASICORDERTERMS.LIST",

                                    "CONSIGNEEMAILINGNAME", "CONSIGNEEADDRESS.LIST", "BASICBUYERADDRESS.LIST", "CONSIGNEESTATENAME", "CONSIGNEECOUNTRYNAME",

                                    "CONSIGNEEPINCODE", "CONSIGNEEGSTIN", "PARTYGSTIN", "ADDRESS.LIST", "STATENAME", "PINCODE",

                                    "ALLLEDGERENTRIES.LIST", "ALLINVENTORYENTRIES.LIST"

                                ],

                                company_name=c_name,

                                from_date=tally_from,

                                to_date=tally_to

                            )

                            ok_rec, code_rec, text_rec, _ = worker.tally_client.send_xml_request(worker.tally_host, port, v_full_xml, timeout=180.0)
                            v_full_xml = ""

                            if ok_rec and code_rec == 200 and text_rec:

                                raw_len = len(text_rec)
                                extracted_vouchers = parse_metadata_response(text_rec, tag_name="Voucher")
                                text_rec = ""
                                if raw_len >= 1_000_000 or len(extracted_vouchers) >= 200:
                                    trim_process_memory(empty_working_set=True)

                                max_voucher_alter = 0

                                for v in extracted_vouchers:

                                    alt = int(v.get("alterid", 0) or 0)

                                    if alt > max_voucher_alter:

                                        max_voucher_alter = alt

            except Exception as e_rec:

                logger.debug(f"Voucher self-healing check notice for '{c_name}': {e_rec}")

    except Exception as exc:

        logger.warning(f"Voucher extraction error for '{c_name}': {exc}")

    # Strict Date Range Filtering: Drop any vouchers falling outside the configured date range
    if tally_from and tally_to and extracted_vouchers:
        total_raw = len(extracted_vouchers)
        filtered = []
        for v in extracted_vouchers:
            v_date_raw = v.get("date") or v.get("effectiveDate") or ""
            v_date_tally = format_to_tally_date(v_date_raw)
            if v_date_tally:
                if tally_from <= v_date_tally <= tally_to:
                    filtered.append(v)
            else:
                filtered.append(v)
        logger.info(f"Voucher Date Filter for '{c_name}': Kept {len(filtered)} of {total_raw} vouchers strictly within {tally_from} to {tally_to}")
        extracted_vouchers = filtered

    # Recalculate max_voucher_alter strictly from filtered vouchers & assign voucherGroup
    max_voucher_alter = 0
    for v in extracted_vouchers:
        alt = int(v.get("alterid", 0) or 0)
        if alt > max_voucher_alter:
            max_voucher_alter = alt
        if not v.get("voucherGroup"):
            v_type_str = str(v.get("voucherType") or v.get("voucher_type") or v.get("parent") or "")
            comb = v_type_str.lower()
            if "sale" in comb or "credit note" in comb:
                v["voucherGroup"] = "Sales Accounts"
            elif "purchase" in comb or "debit note" in comb:
                v["voucherGroup"] = "Purchase Accounts"
            elif "indirect exp" in comb:
                v["voucherGroup"] = "Indirect Expenses"
            elif "direct exp" in comb:
                v["voucherGroup"] = "Direct Expenses"
            elif "indirect inc" in comb:
                v["voucherGroup"] = "Indirect Incomes"
            elif "direct inc" in comb:
                v["voucherGroup"] = "Direct Incomes"
            elif "receipt" in comb:
                v["voucherGroup"] = "Receipt"
            elif "payment" in comb:
                v["voucherGroup"] = "Payment"
            elif "contra" in comb:
                v["voucherGroup"] = "Contra"
            elif "journal" in comb:
                v["voucherGroup"] = "Journal"
            else:
                v["voucherGroup"] = v_type_str or "Sales Accounts"



    if from_alter_id and from_alter_id > max_voucher_alter and not extracted_vouchers:

        max_voucher_alter = from_alter_id


    if getattr(worker, "progress_changed", None):
        msg = f"Extracted {len(extracted_vouchers)} voucher(s)." if extracted_vouchers else "Vouchers up to date (0 new)."
        worker.progress_changed.emit(base_pct + 67, f"[{idx}/{total_companies}] {msg}")

    return extracted_vouchers, max_voucher_alter
