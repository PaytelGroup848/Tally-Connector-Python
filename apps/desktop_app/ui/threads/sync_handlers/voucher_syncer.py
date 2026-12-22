from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from apps.backend.adapters.tally.request_builder import (
    build_collection_xml,
    build_max_voucher_alter_id_xml,
    build_voucher_headers_xml,
)
from apps.backend.adapters.tally.response_parser import (
    parse_max_voucher_alter_id,
    parse_metadata_response,
    parse_voucher_headers,
)
from shared.cloud.helpers import format_to_tally_date
from shared.logging_config import get_logger
from shared.memory_trim import trim_process_memory

logger = get_logger("app.threads.sync_handlers.voucher")

MAX_VOUCHERS_PER_CHUNK = 300
HEADER_WINDOW_DAYS = 30
MAX_CATCHUP_PASSES = 2
SMALL_DELTA_SINGLE_HEADER_THRESHOLD = 1000

_VOUCHER_FULL_FIELDS = [
    "DATE", "EFFECTIVEDATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "REFERENCE", "REFERENCEDATE",
    "PARTYLEDGERNAME", "PARTYNAME", "BASICBUYERNAME", "PLACEOFSUPPLY", "AMOUNT", "NARRATION",
    "GUID", "ALTERID", "ISOPTIONAL", "ISCANCELLED", "ISPOSTDATED",
    "BASICSHIPDOCUMENTNO", "BILLOFLADINGNO", "BASICSHIPPEDBY", "BASICFINALDESTINATION",
    "BASICSHIPDATE", "BILLOFLADINGDATE", "VEHICLENO", "BASICSHIPVESSELNO",
    "BASICORDERREF", "BASICPURCHASEORDERNO", "BASICORDERDATE", "BASICORDERTERMS.LIST",
    "CONSIGNEEMAILINGNAME", "CONSIGNEEADDRESS.LIST", "BASICBUYERADDRESS.LIST",
    "CONSIGNEESTATENAME", "CONSIGNEECOUNTRYNAME", "CONSIGNEEPINCODE", "CONSIGNEEGSTIN",
    "PARTYGSTIN", "ADDRESS.LIST", "STATENAME", "PINCODE",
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
    "ALLINVENTORYENTRIES.BATCHALLOCATIONS.BATCHRATE",
]


class _SyncCancelledError(Exception):
    pass


class _SyncExtractionError(Exception):
    pass


def _is_cancelled(worker) -> bool:
    return getattr(worker, "_is_cancelled", False) is True


def _check_cancelled(worker) -> None:
    if _is_cancelled(worker):
        raise _SyncCancelledError("Sync cancelled by user")


def _send_tally_request(worker, port: int, xml_body: str, timeout: float = 120.0) -> str:
    _check_cancelled(worker)
    ok, code, text, err = worker.tally_client.send_xml_request(worker.tally_host, port, xml_body, timeout=timeout)
    if not ok or code != 200:
        raise _SyncExtractionError(err or f"Tally request failed (HTTP {code})")
    if text and "<LINEERROR>" in text:
        raise _SyncExtractionError("Tally returned LINEERROR during voucher extraction")
    return text or ""


def _parse_ymd(ymd: str) -> datetime:
    return datetime.strptime(ymd, "%Y%m%d")


def _fmt_ymd(dt: datetime) -> str:
    return dt.strftime("%Y%m%d")


def _iter_fixed_windows(from_ymd: str, to_ymd: str, window_days: int = HEADER_WINDOW_DAYS) -> List[Tuple[str, str]]:
    start_dt = _parse_ymd(from_ymd)
    end_dt = _parse_ymd(to_ymd)
    if start_dt > end_dt:
        return []
    windows: List[Tuple[str, str]] = []
    cur = start_dt
    step = max(1, window_days) - 1
    while cur <= end_dt:
        w_end = min(cur + timedelta(days=step), end_dt)
        windows.append((_fmt_ymd(cur), _fmt_ymd(w_end)))
        cur = w_end + timedelta(days=1)
    return windows


def _fetch_company_watermark(
    worker,
    c_name: str,
    port: int,
    from_date: str = "20000101",
    to_date: str = "20991231",
) -> Tuple[int, bool]:
    """Returns (max_alter_id, has_any_voucher_in_scope) using verified 81-byte MaxVchRep TDL."""
    q_xml = build_max_voucher_alter_id_xml(company_name=c_name, from_date=from_date, to_date=to_date)
    text = _send_tally_request(worker, port, q_xml, timeout=120.0)
    ok, max_alt, err = parse_max_voucher_alter_id(text)
    if not ok:
        raise _SyncExtractionError(err or "Failed to parse MaxVchRep watermark")
    # Distinguish empty <MAXALTERID></MAXALTERID> from explicit 0 when probing empty years/decades
    has_records = True
    try:
        start_idx = text.find("<MAXALTERID>")
        end_idx = text.find("</MAXALTERID>")
        if start_idx != -1 and end_idx != -1:
            inner = text[start_idx + len("<MAXALTERID>"):end_idx].strip()
            has_records = bool(inner)
    except Exception:
        has_records = True
    return max_alt, has_records


def _find_populated_date_spans(
    worker,
    c_name: str,
    port: int,
    from_ymd: str,
    to_ymd: str,
    min_alter_exclusive: Optional[int] = None,
) -> List[Tuple[str, str]]:
    """
    Uses lightweight MaxVchRep probes by decade and year when spanning > 400 days
    (e.g. ALL RECORDS 2000-2099) to avoid issuing hundreds of empty 30-day queries.
    """
    start_dt = _parse_ymd(from_ymd)
    end_dt = _parse_ymd(to_ymd)
    if (end_dt - start_dt).days <= 400:
        return [(from_ymd, to_ymd)]

    active_ranges: List[Tuple[str, str]] = []
    start_yr = start_dt.year
    end_yr = end_dt.year

    dec_start = start_yr
    while dec_start <= end_yr:
        dec_end = min(dec_start + 9, end_yr)
        d_from = from_ymd if dec_start == start_yr else f"{dec_start:04d}0101"
        d_to = to_ymd if dec_end == end_yr else f"{dec_end:04d}1231"
        dec_max, dec_has = _fetch_company_watermark(worker, c_name, port, d_from, d_to)
        if dec_has and (min_alter_exclusive is None or dec_max > min_alter_exclusive):
            for yr in range(dec_start, dec_end + 1):
                y_from = from_ymd if yr == start_yr else f"{yr:04d}0101"
                y_to = to_ymd if yr == end_yr else f"{yr:04d}1231"
                if dec_start == dec_end:
                    active_ranges.append((y_from, y_to))
                    continue
                yr_max, yr_has = _fetch_company_watermark(worker, c_name, port, y_from, y_to)
                if yr_has and (min_alter_exclusive is None or yr_max > min_alter_exclusive):
                    active_ranges.append((y_from, y_to))
        dec_start = dec_end + 1

    return active_ranges


def _partition_headers_by_master_id(
    headers: List[Dict[str, Any]],
    ws: str,
    we: str,
    alt_filter: Dict[str, Any],
) -> Optional[List[Dict[str, Any]]]:
    """Partitions headers into <= MAX_VOUCHERS_PER_CHUNK slices using $MASTERID if strictly feasible."""
    if not headers:
        return []
    zero_or_missing = sum(1 for h in headers if int(h.get("masterid") or 0) <= 0)
    if zero_or_missing > MAX_VOUCHERS_PER_CHUNK:
        return None

    counts_by_mid: Dict[int, int] = {}
    for h in headers:
        mid = int(h.get("masterid") or 0)
        counts_by_mid[mid] = counts_by_mid.get(mid, 0) + 1
        if counts_by_mid[mid] > MAX_VOUCHERS_PER_CHUNK:
            return None

    sorted_mids = sorted(counts_by_mid.keys())
    chunks: List[Dict[str, Any]] = []
    cur_count = 0
    prev_hi: Optional[int] = None
    last_mid: Optional[int] = None

    for mid in sorted_mids:
        cnt = counts_by_mid[mid]
        if cur_count + cnt > MAX_VOUCHERS_PER_CHUNK and last_mid is not None:
            chunks.append({
                "ws": ws,
                "we": we,
                "from_master_id": prev_hi,
                "to_master_id": last_mid,
                "expected": cur_count,
                **alt_filter,
            })
            prev_hi = last_mid
            cur_count = cnt
            last_mid = mid
        else:
            cur_count += cnt
            last_mid = mid

    if cur_count > 0 and last_mid is not None:
        chunks.append({
            "ws": ws,
            "we": we,
            "from_master_id": prev_hi,
            "to_master_id": last_mid,
            "expected": cur_count,
            **alt_filter,
        })
    return chunks


def _partition_headers_by_guid(
    headers: List[Dict[str, Any]],
    ws: str,
    we: str,
    alt_filter: Dict[str, Any],
) -> Optional[List[Dict[str, Any]]]:
    """Partitions headers into <= MAX_VOUCHERS_PER_CHUNK slices using $GUID if strictly feasible."""
    if not headers:
        return []
    counts_by_guid: Dict[str, int] = {}
    for h in headers:
        g = str(h.get("guid") or "").strip()
        counts_by_guid[g] = counts_by_guid.get(g, 0) + 1
        if counts_by_guid[g] > MAX_VOUCHERS_PER_CHUNK:
            return None

    # Empty GUID (<= 300) naturally precedes all non-empty GUIDs under $GUID <= "..."
    sorted_guids = sorted(counts_by_guid.keys())
    chunks: List[Dict[str, Any]] = []
    cur_count = 0
    prev_hi: Optional[str] = None
    last_guid: Optional[str] = None

    for g in sorted_guids:
        cnt = counts_by_guid[g]
        if cur_count + cnt > MAX_VOUCHERS_PER_CHUNK and last_guid is not None:
            chunks.append({
                "ws": ws,
                "we": we,
                "from_guid": prev_hi,
                "to_guid": last_guid,
                "expected": cur_count,
                **alt_filter,
            })
            prev_hi = last_guid
            cur_count = cnt
            last_guid = g
        else:
            cur_count += cnt
            last_guid = g

    if cur_count > 0 and last_guid is not None:
        chunks.append({
            "ws": ws,
            "we": we,
            "from_guid": prev_hi,
            "to_guid": last_guid,
            "expected": cur_count,
            **alt_filter,
        })
    return chunks


def _plan_secondary_subchunks(
    headers: List[Dict[str, Any]],
    ws: str,
    we: str,
    alt_filter: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    Divides a bucket with > MAX_VOUCHERS_PER_CHUNK records (such as ALTERID=0 or duplicate ALTERIDs)
    into bounded <= 300 chunks using:
      1. 1-day date grouping (when multi-day window)
      2. Numeric $MASTERID partitioning
      3. Lexicographic $GUID partitioning
    Fails explicitly (_SyncExtractionError) if no safe <= 300 partition exists.
    """
    if not headers:
        return []
    if len(headers) <= MAX_VOUCHERS_PER_CHUNK:
        return [{"ws": ws, "we": we, "expected": len(headers), **alt_filter}]

    # Step 1: Adaptive date split down to single-day buckets when dates span > 1 day
    if ws != we:
        by_date: Dict[str, List[Dict[str, Any]]] = {}
        unknown_date: List[Dict[str, Any]] = []
        for h in headers:
            d = h.get("date") or ""
            if len(d) == 8 and ws <= d <= we:
                by_date.setdefault(d, []).append(h)
            else:
                unknown_date.append(h)
        if by_date and not unknown_date:
            planned: List[Dict[str, Any]] = []
            for day in sorted(by_date.keys()):
                planned.extend(_plan_secondary_subchunks(by_date[day], day, day, alt_filter))
            return planned

    # Step 2: Primary secondary partition via numeric $MASTERID
    mid_chunks = _partition_headers_by_master_id(headers, ws, we, alt_filter)
    if mid_chunks is not None:
        return mid_chunks

    # Step 3: Secondary fallback via lexicographic $GUID
    guid_chunks = _partition_headers_by_guid(headers, ws, we, alt_filter)
    if guid_chunks is not None:
        return guid_chunks

    raise _SyncExtractionError(
        f"Aborting sync safely: dense voucher bucket ({len(headers)} records in {ws}..{we}) "
        f"cannot be partitioned into <= {MAX_VOUCHERS_PER_CHUNK}-record chunks without unbounded fallback."
    )


def _plan_window_chunks(
    headers: List[Dict[str, Any]],
    ws: str,
    we: str,
    from_alter_id: Optional[int],
    upper_watermark: int,
) -> List[Dict[str, Any]]:
    """Builds exact bounded chunk specs (each <= MAX_VOUCHERS_PER_CHUNK) for one window."""
    if not headers:
        return []

    is_inc = bool(from_alter_id is not None and from_alter_id > 0)

    if len(headers) <= MAX_VOUCHERS_PER_CHUNK:
        return [{
            "ws": ws,
            "we": we,
            "from_alter_id": from_alter_id if is_inc else None,
            "to_alter_id": upper_watermark,
            "positive_alter_only": False,
            "alter_id_equals_zero": False,
            "expected": len(headers),
        }]

    specs: List[Dict[str, Any]] = []

    zero_headers = [h for h in headers if int(h.get("alterid") or 0) <= 0] if not is_inc else []
    if zero_headers:
        specs.extend(_plan_secondary_subchunks(
            zero_headers,
            ws,
            we,
            {
                "from_alter_id": None,
                "to_alter_id": None,
                "positive_alter_only": False,
                "alter_id_equals_zero": True,
            },
        ))

    pos_headers = [h for h in headers if int(h.get("alterid") or 0) > 0]
    if not pos_headers:
        return specs

    by_alt: Dict[int, List[Dict[str, Any]]] = {}
    for h in pos_headers:
        a = int(h.get("alterid") or 0)
        by_alt.setdefault(a, []).append(h)

    sorted_alts = sorted(by_alt.keys())
    cur_count = 0
    prev_lo = int(from_alter_id) if (from_alter_id is not None and from_alter_id > 0) else 0
    last_alt: Optional[int] = None

    for alt in sorted_alts:
        cnt = len(by_alt[alt])
        if cnt > MAX_VOUCHERS_PER_CHUNK:
            # Flush any preceding positive batch before secondary-splitting this single dense ALTERID
            if cur_count > 0 and last_alt is not None:
                specs.append({
                    "ws": ws,
                    "we": we,
                    "from_alter_id": prev_lo if prev_lo > 0 else None,
                    "to_alter_id": last_alt,
                    "positive_alter_only": (prev_lo == 0),
                    "alter_id_equals_zero": False,
                    "expected": cur_count,
                })
                cur_count = 0
            specs.extend(_plan_secondary_subchunks(
                by_alt[alt],
                ws,
                we,
                {
                    "from_alter_id": (alt - 1) if (alt - 1) > 0 else None,
                    "to_alter_id": alt,
                    "positive_alter_only": (alt == 1),
                    "alter_id_equals_zero": False,
                },
            ))
            prev_lo = alt
            last_alt = None
            continue

        if cur_count + cnt > MAX_VOUCHERS_PER_CHUNK and last_alt is not None:
            specs.append({
                "ws": ws,
                "we": we,
                "from_alter_id": prev_lo if prev_lo > 0 else None,
                "to_alter_id": last_alt,
                "positive_alter_only": (prev_lo == 0),
                "alter_id_equals_zero": False,
                "expected": cur_count,
            })
            prev_lo = last_alt
            cur_count = cnt
            last_alt = alt
        else:
            cur_count += cnt
            last_alt = alt

    if cur_count > 0 and last_alt is not None:
        specs.append({
            "ws": ws,
            "we": we,
            "from_alter_id": prev_lo if prev_lo > 0 else None,
            "to_alter_id": last_alt,
            "positive_alter_only": (prev_lo == 0),
            "alter_id_equals_zero": False,
            "expected": cur_count,
        })

    return specs


def _fetch_headers_adaptive(
    worker,
    c_name: str,
    port: int,
    ws: str,
    we: str,
    from_alter_id: Optional[int],
    to_alter_id: int,
    tally_from: str,
    tally_to: str,
) -> List[Tuple[str, str, List[Dict[str, Any]]]]:
    """
    Fetches lightweight headers for [ws, we] strictly bounded by to_alter_id.
    If [ws, we] fails (e.g., dense period timeout/size), adaptively splits date range in halves down to 1 day.
    Never widens to an unbounded full-period query.
    """
    _check_cancelled(worker)
    hdr_xml = build_voucher_headers_xml(
        company_name=c_name,
        from_alter_id=from_alter_id,
        to_alter_id=to_alter_id,
        from_date=ws,
        to_date=we,
    )
    try:
        raw_hdr = _send_tally_request(worker, port, hdr_xml, timeout=120.0)
        hdr_xml = ""
        ok_h, headers, err_h = parse_voucher_headers(raw_hdr)
        raw_hdr = ""
        if not ok_h:
            raise _SyncExtractionError(err_h or "Failed parsing voucher headers")
    except _SyncCancelledError:
        raise
    except Exception as exc:
        start_dt = _parse_ymd(ws)
        end_dt = _parse_ymd(we)
        span_days = (end_dt - start_dt).days
        if span_days <= 0:
            raise _SyncExtractionError(f"1-day header scan failed on {ws} for '{c_name}': {exc}") from exc
        mid_dt = start_dt + timedelta(days=span_days // 2)
        left = _fetch_headers_adaptive(
            worker, c_name, port, ws, _fmt_ymd(mid_dt), from_alter_id, to_alter_id, tally_from, tally_to
        )
        right = _fetch_headers_adaptive(
            worker, c_name, port, _fmt_ymd(mid_dt + timedelta(days=1)), we, from_alter_id, to_alter_id, tally_from, tally_to
        )
        return left + right

    # Enforce configured date range & upper watermark strictly in Python as defense-in-depth
    lo_alt = int(from_alter_id or 0) if (from_alter_id is not None and from_alter_id > 0) else None
    filtered: List[Dict[str, Any]] = []
    for h in headers:
        alt = int(h.get("alterid") or 0)
        if lo_alt is not None and alt <= lo_alt:
            continue
        if alt > to_alter_id:
            continue
        h_date = h.get("date") or ""
        if h_date and (h_date < tally_from or h_date > tally_to):
            continue
        filtered.append(h)

    return [(ws, we, filtered)]


def _normalize_extracted_chunk(
    raw_vouchers: List[Dict[str, Any]],
    tally_from: str,
    tally_to: str,
    upper_watermark: int,
    lo_alter_exclusive: Optional[int],
    seen_identities: Set[str],
    voucher_nums: Set[str],
) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for v in raw_vouchers:
        alt = int(v.get("alterid", 0) or 0)
        if lo_alter_exclusive is not None and alt <= lo_alter_exclusive:
            continue
        if alt > upper_watermark:
            continue

        v_date_raw = v.get("date") or v.get("effectiveDate") or ""
        v_date_tally = format_to_tally_date(v_date_raw)
        if v_date_tally and tally_from and tally_to:
            if not (tally_from <= v_date_tally <= tally_to):
                continue

        ident = str(v.get("guid") or v.get("tallyExternalId") or v.get("voucherId") or v.get("voucherNumber") or "").strip()
        if ident:
            if ident in seen_identities:
                continue
            seen_identities.add(ident)

        v_num = str(v.get("voucher_number") or v.get("voucherNumber") or "").strip()
        if v_num:
            voucher_nums.add(v_num.lower())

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

        normalized.append(v)
    return normalized


def _extract_bounded_pass(
    worker,
    c_name: str,
    port: int,
    tally_from: str,
    tally_to: str,
    from_alter_id: Optional[int],
    to_alter_id: int,
    seen_identities: Set[str],
    voucher_nums: Set[str],
    on_chunk: Optional[Callable[[List[Dict[str, Any]]], bool]],
    collected_vouchers: List[Dict[str, Any]],
    force_positive_lower_bound: bool = False,
) -> int:
    """
    Executes one completely bounded extraction pass over (from_alter_id, to_alter_id] (or <= to_alter_id for INITIAL).
    Returns count of vouchers yielded in this pass.
    """
    is_inc = bool(force_positive_lower_bound or (from_alter_id is not None and from_alter_id > 0))
    lo_exclusive = int(from_alter_id or 0) if is_inc else None
    extracted_in_pass = 0

    span_days = (_parse_ymd(tally_to) - _parse_ymd(tally_from)).days

    # Incremental fast-path header scan when delta window is small & period <= 400 days; falls back cleanly to 30d windows
    header_batches: Optional[List[Tuple[str, str, List[Dict[str, Any]]]]] = None
    if is_inc and span_days <= 400 and (to_alter_id - int(from_alter_id or 0)) <= SMALL_DELTA_SINGLE_HEADER_THRESHOLD:
        try:
            header_batches = _fetch_headers_adaptive(
                worker, c_name, port, tally_from, tally_to, from_alter_id, to_alter_id, tally_from, tally_to
            )
        except _SyncCancelledError:
            raise
        except Exception as fast_exc:
            logger.debug(f"Single-span incremental header scan fell back to 30d windows for '{c_name}': {fast_exc}")
            header_batches = None

    if header_batches is None:
        populated_spans = _find_populated_date_spans(
            worker,
            c_name,
            port,
            tally_from,
            tally_to,
            min_alter_exclusive=lo_exclusive,
        )
        windows: List[Tuple[str, str]] = []
        for s_ymd, e_ymd in populated_spans:
            windows.extend(_iter_fixed_windows(s_ymd, e_ymd, HEADER_WINDOW_DAYS))

        header_batches = []
        for ws, we in windows:
            header_batches.extend(
                _fetch_headers_adaptive(
                    worker, c_name, port, ws, we, from_alter_id, to_alter_id, tally_from, tally_to
                )
            )

    chunk_counter = 0
    for ws, we, win_headers in header_batches:
        if not win_headers:
            continue
        specs = _plan_window_chunks(win_headers, ws, we, from_alter_id, to_alter_id)
        for spec in specs:
            _check_cancelled(worker)
            v_xml = build_collection_xml(
                "Voucher",
                _VOUCHER_FULL_FIELDS,
                company_name=c_name,
                from_alter_id=spec.get("from_alter_id"),
                from_date=spec["ws"],
                to_date=spec["we"],
                to_alter_id=spec.get("to_alter_id"),
                alter_id_equals_zero=bool(spec.get("alter_id_equals_zero")),
                from_master_id=spec.get("from_master_id"),
                to_master_id=spec.get("to_master_id"),
                from_guid=spec.get("from_guid"),
                to_guid=spec.get("to_guid"),
                positive_alter_only=bool(spec.get("positive_alter_only")),
            )
            text_v = _send_tally_request(worker, port, v_xml, timeout=180.0)
            v_xml = ""

            raw_len = len(text_v) if text_v else 0
            parsed_chunk = parse_metadata_response(text_v, tag_name="Voucher")
            text_v = ""

            if len(parsed_chunk) > MAX_VOUCHERS_PER_CHUNK:
                raise _SyncExtractionError(
                    f"Bounded chunk violation for '{c_name}': expected <= {MAX_VOUCHERS_PER_CHUNK}, got {len(parsed_chunk)}."
                )

            norm_chunk = _normalize_extracted_chunk(
                parsed_chunk,
                tally_from=tally_from,
                tally_to=tally_to,
                upper_watermark=to_alter_id,
                lo_alter_exclusive=lo_exclusive,
                seen_identities=seen_identities,
                voucher_nums=voucher_nums,
            )
            parsed_chunk.clear()

            extracted_in_pass += len(norm_chunk)
            chunk_counter += 1

            if norm_chunk:
                if on_chunk is not None:
                    ok_stream = bool(on_chunk(norm_chunk))
                    norm_chunk.clear()
                    if not ok_stream:
                        stream_owner = getattr(on_chunk, "__self__", None)
                        detail = str(getattr(stream_owner, "last_error", "") or "").strip()
                        raise _SyncExtractionError(
                            detail or f"Cloud batch upload failed while processing '{c_name}'."
                        )
                else:
                    collected_vouchers.extend(norm_chunk)

            if raw_len >= 1_000_000 or chunk_counter % 5 == 0:
                trim_process_memory(empty_working_set=True)

    return extracted_in_pass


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
    to_date: Optional[str] = None,
    on_chunk: Optional[Callable[[List[Dict[str, Any]]], bool]] = None,
    out_status: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Extracts vouchers in bounded <= 300 chunks anchored to a run-start company-wide
    ALTERID watermark (MaxVchRep), with finite bounded catch-up on INITIAL syncs and zero
    unbounded full-period or Day Book fallbacks.
    """
    extracted_vouchers: List[Dict[str, Any]] = []
    seen_identities: Set[str] = set()
    voucher_nums: Set[str] = set()
    total_extracted_count = 0

    status_box = out_status if out_status is not None else {}
    status_box.update({
        "ok": False,
        "cancelled": False,
        "error": None,
        "watermark": int(from_alter_id or 0) if (from_alter_id and from_alter_id > 0) else 0,
        "voucher_count": 0,
        "voucher_nums": voucher_nums,
        "has_unverified_post_catchup_edits": False,
    })

    try:
        from shared.cloud.helpers import get_company_sync_dates, format_to_tally_date

        if not from_date or not to_date:
            saved_f, saved_t, _ = get_company_sync_dates(c_name)
            from_date = from_date or saved_f or "20000101"
            to_date = to_date or saved_t or "20991231"

        tally_from = format_to_tally_date(from_date) or "20000101"
        tally_to = format_to_tally_date(to_date) or "20991231"

        _check_cancelled(worker)

        # 1. Run-start company-wide watermark W (81-byte MaxVchRep TDL)
        run_start_w, has_any_voucher = _fetch_company_watermark(worker, c_name, port, "20000101", "20991231")
        is_inc = bool(from_alter_id is not None and from_alter_id > 0)

        if is_inc:
            prev_cp = int(from_alter_id or 0)
            if not has_any_voucher or run_start_w <= prev_cp:
                # Idle fast path: no new/edited vouchers exist beyond prev_cp
                if has_any_voucher and run_start_w < prev_cp:
                    logger.warning(
                        f"Tally company max ALTERID ({run_start_w}) is below stored checkpoint ({prev_cp}) "
                        f"for '{c_name}'; preserving checkpoint without unbounded scan."
                    )
                status_box["ok"] = True
                status_box["watermark"] = prev_cp
                if getattr(worker, "progress_changed", None):
                    worker.progress_changed.emit(base_pct + 67, f"[{idx}/{total_companies}] Vouchers up to date (0 new).")
                return [], prev_cp

            total_extracted_count += _extract_bounded_pass(
                worker,
                c_name,
                port,
                tally_from,
                tally_to,
                from_alter_id=prev_cp,
                to_alter_id=run_start_w,
                seen_identities=seen_identities,
                voucher_nums=voucher_nums,
                on_chunk=on_chunk,
                collected_vouchers=extracted_vouchers,
            )
            verified_w = run_start_w
        else:
            # INITIAL pass bounded strictly by run-start W (includes ALTERID=0)
            if has_any_voucher:
                total_extracted_count += _extract_bounded_pass(
                    worker,
                    c_name,
                    port,
                    tally_from,
                    tally_to,
                    from_alter_id=None,
                    to_alter_id=run_start_w,
                    seen_identities=seen_identities,
                    voucher_nums=voucher_nums,
                    on_chunk=on_chunk,
                    collected_vouchers=extracted_vouchers,
                )
            verified_w = run_start_w

            # Finite bounded catch-up passes for edits/creations committed during INITIAL extraction.
            # NOTE: Because Tally Prime lacks MVCC snapshots, edits after the final catch-up query
            # cannot be eliminated client-side and will be captured by the next INCREMENTAL sync (> verified_w).
            if has_any_voucher:
                caught_up_cleanly = False
                for catchup_idx in range(1, MAX_CATCHUP_PASSES + 1):
                    _check_cancelled(worker)
                    w_end, _ = _fetch_company_watermark(worker, c_name, port, "20000101", "20991231")
                    if w_end <= verified_w:
                        caught_up_cleanly = True
                        break
                    logger.info(
                        f"INITIAL catch-up pass #{catchup_idx} for '{c_name}': "
                        f"extracting bounded range ({verified_w}, {w_end}]..."
                    )
                    total_extracted_count += _extract_bounded_pass(
                        worker,
                        c_name,
                        port,
                        tally_from,
                        tally_to,
                        from_alter_id=verified_w,
                        to_alter_id=w_end,
                        seen_identities=seen_identities,
                        voucher_nums=voucher_nums,
                        on_chunk=on_chunk,
                        collected_vouchers=extracted_vouchers,
                        force_positive_lower_bound=True,
                    )
                    verified_w = w_end

                # Final observation check only if finite catch-up budget exhausted without settling
                if not caught_up_cleanly and not _is_cancelled(worker):
                    w_post, _ = _fetch_company_watermark(worker, c_name, port, "20000101", "20991231")
                    if w_post > verified_w:
                        status_box["has_unverified_post_catchup_edits"] = True
                        logger.info(
                            f"New Tally commits detected up to ALTERID={w_post} after finite INITIAL catch-up "
                            f"(verified_w={verified_w}); saved checkpoint={verified_w} so next INCREMENTAL sync captures them."
                        )

        status_box["ok"] = True
        status_box["watermark"] = verified_w
        status_box["voucher_count"] = total_extracted_count
        status_box["voucher_nums"] = voucher_nums

        if getattr(worker, "progress_changed", None):
            msg = (
                f"Extracted {total_extracted_count} voucher(s)."
                if total_extracted_count
                else "Vouchers up to date (0 new)."
            )
            worker.progress_changed.emit(base_pct + 67, f"[{idx}/{total_companies}] {msg}")

        return extracted_vouchers, verified_w

    except _SyncCancelledError:
        status_box["ok"] = False
        status_box["cancelled"] = True
        status_box["error"] = "Sync cancelled by user"
        extracted_vouchers.clear()
        return [], 0
    except Exception as exc:
        logger.error(f"Bounded voucher extraction aborted for '{c_name}': {exc}")
        status_box["ok"] = False
        status_box["error"] = str(exc)
        extracted_vouchers.clear()
        return [], 0
