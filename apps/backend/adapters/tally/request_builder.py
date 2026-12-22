



METADATA_TYPE_MAP = {
    "companies": ("Company", ["NAME", "GUID", "BOOKSFROM", "STARTINGFROM", "ADDRESS.LIST", "STATENAME", "COUNTRYNAME", "PINCODE", "PHONENUMBER", "EMAIL", "GSTREGISTRATIONNUMBER", "INCOMETAXNUMBER", "CIN", "BASECURRENCYNAME"]),
    "groups": ("Group", ["NAME", "PARENT", "GUID", "ALTERID", "ISADDABLE", "ISSUBLEDGER", "NATUREOFGROUP"]),
    "ledgers": ("Ledger", ["NAME", "PARENT", "CLOSINGBALANCE", "OPENINGBALANCE", "STARTINGFROM", "ACTIVEFROM", "APPLICABLEFROM", "OPENINGBALANCEDATE", "PARTYGSTIN", "GSTIN", "LEDGERCLASSIFICATION", "GUID", "ALTERID", "EMAIL", "LEDGERPHONE", "LEDGERMOBILE", "ADDRESS.LIST", "INCOMETAXNUMBER", "BILLCREDITPERIOD", "CREDITLIMIT", "ISBILLWISEON", "LEDGERGSTREGISTRATIONDETAILS.LIST", "LEDGSTREGDETAILS.*", "LEDMAILINGDETAILS.*", "STATENAME", "COUNTRYNAME", "PINCODE", "BANKDETAILS", "BANKACCOUNTNUMBER", "ACCOUNTNUMBER", "IFSCODE", "BANKNAME", "BRANCHNAME", "ACCOUNTHOLDERNAME", "BANKACCHOLDERNAME", "PAYMENTFAVOURING", "SWIFTCODE", "PAYMENTDETAILS.LIST", "PAYMENTDETAILS.*", "BANKDETAILS.LIST", "BANKDETAILS.*"]),
    "voucher_types": ("VoucherType", ["NAME", "PARENT", "GUID", "ALTERID"]),
    "cost_centres": ("CostCentre", ["NAME", "CATEGORY", "GUID", "ALTERID"]),
    "godowns": ("Godown", ["NAME", "PARENT", "GUID", "ALTERID", "ADDRESS.LIST"]),
    "stock_groups": ("StockGroup", ["NAME", "PARENT", "GUID", "ALTERID", "HSNCODE", "HSN", "GSTAPPLICABLE", "HSNDETAILS.*", "GSTDETAILS.*", "TARIFFLIST.*"]),
    "stock_categories": ("StockCategory", ["NAME", "PARENT", "GUID", "ALTERID"]),
    "stock_items": ("StockItem", ["NAME", "PARENT", "CATEGORY", "BASEUNITS", "ADDITIONALUNITS", "GSTREPUOM", "CLOSINGBALANCE", "OPENINGBALANCE", "STARTINGFROM", "ACTIVEFROM", "APPLICABLEFROM", "CLOSINGRATE", "CLOSINGVALUE", "OPENINGRATE", "OPENINGVALUE", "HSNCODE", "HSN", "GSTAPPLICABLE", "HSNDETAILS.*", "GSTDETAILS.*", "TARIFFLIST.*", "BATCHNAME", "BATCHALLOCATIONS.LIST", "GODOWNALLOCATIONS.LIST", "GUID", "ALTERID", "REORDERLEVEL"]),
    "units": ("Unit", ["NAME", "SYMBOL", "ORIGINALNAME", "DECIMALPLACES", "GUID", "ALTERID"]),
    "vouchers": ("Voucher", [
        "DATE", "EFFECTIVEDATE", "VOUCHERTYPENAME", "VOUCHERNUMBER", "REFERENCE", "REFERENCEDATE",
        "PARTYLEDGERNAME", "PARTYNAME", "BASICBUYERNAME", "PLACEOFSUPPLY", "AMOUNT", "NARRATION",
        "GUID", "ALTERID", "ISOPTIONAL", "ISCANCELLED", "ISPOSTDATED",
        "ALLLEDGERENTRIES.LIST", "ALLINVENTORYENTRIES.LIST", "INVENTORYENTRIES.LIST", "LEDGERENTRIES.LIST",
        "ALLINVENTORYENTRIES.STOCKITEMNAME", "ALLINVENTORYENTRIES.RATE", "ALLINVENTORYENTRIES.AMOUNT",
        "ALLINVENTORYENTRIES.ACTUALQTY", "ALLINVENTORYENTRIES.BILLEDQTY", "ALLINVENTORYENTRIES.GODOWNNAME",
        "ALLINVENTORYENTRIES.BATCHALLOCATIONS.LIST", "ALLINVENTORYENTRIES.BATCHALLOCATIONS.GODOWNNAME",
        "ALLINVENTORYENTRIES.BATCHALLOCATIONS.BATCHNAME", "ALLINVENTORYENTRIES.BATCHALLOCATIONS.BILLEDQTY",
        "ALLINVENTORYENTRIES.BATCHALLOCATIONS.AMOUNT", "ALLINVENTORYENTRIES.BATCHALLOCATIONS.BATCHRATE"
    ]),
}

ALLOWED_METADATA_TYPES = list(METADATA_TYPE_MAP.keys())

def _escape_xml_text(value: str) -> str:
    """Escapes special XML characters safely for TDL tags and formula literals."""
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def build_company_list_xml() -> str:
    """Builds a lightweight XML query to fetch list of open companies from Tally with state & GST details."""
    return build_collection_xml(
        collection_type="Company",
        fetch_fields=["NAME", "GUID", "BOOKSFROM", "STATENAME", "GSTIN", "COUNTRYNAME", "PINCODE"],
    )

def build_collection_xml(
    collection_type: str,
    fetch_fields: list[str],
    company_name: str | None = None,
    from_alter_id: int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    to_alter_id: int | None = None,
    alter_id_equals_zero: bool = False,
    from_master_id: int | None = None,
    to_master_id: int | None = None,
    from_guid: str | None = None,
    to_guid: str | None = None,
    positive_alter_only: bool = False,
) -> str:
    """
    Constructs a valid TDL Envelope for Tally Export request.
    Supports ALTERID, MASTERID, and GUID bounded range filtering for vouchers & masters.
    Supports explicit date range (SVFROMDATE & SVTODATE) for transactional collections (Voucher).
    """
    fetch_tags = "".join([f"<FETCH>{field}</FETCH>" for field in fetch_fields])

    company_var = ""
    if company_name and company_name.strip():
        clean_company = _escape_xml_text(company_name.strip())
        company_var = f"<SVCURRENTCOMPANY>{clean_company}</SVCURRENTCOMPANY>"

    is_voucher = str(collection_type).strip().lower() in ("voucher", "vouchers")

    # Scope vouchers strictly to target company via SVCURRENTCOMPANY without invalid CHILDOF
    scope_tags = ""

    # Ensure full date range for Vouchers so entries from any financial year (e.g. 2024, 2025, 2026, 2027) are extracted
    date_vars = ""
    if from_date or to_date or is_voucher:
        f_date = (from_date or "20000101").replace("-", "").strip()
        t_date = (to_date or "20991231").replace("-", "").strip()
        date_vars = f"""<SVFROMDATE TYPE="Date">{f_date}</SVFROMDATE>
                <SVTODATE TYPE="Date">{t_date}</SVTODATE>"""

    formula_parts: list[str] = []
    if alter_id_equals_zero:
        formula_parts.append("($ALTERID = 0 OR $$IsEmpty:$ALTERID)")
    else:
        if from_alter_id is not None and from_alter_id > 0:
            formula_parts.append(f"$ALTERID &gt; {int(from_alter_id)}")
        elif positive_alter_only:
            formula_parts.append("$ALTERID &gt; 0")
        if to_alter_id is not None and to_alter_id >= 0:
            formula_parts.append(f"$ALTERID &lt;= {int(to_alter_id)}")

    if from_master_id is not None and from_master_id >= 0:
        formula_parts.append(f"$MASTERID &gt; {int(from_master_id)}")
    if to_master_id is not None and to_master_id >= 0:
        formula_parts.append(f"$MASTERID &lt;= {int(to_master_id)}")
    if from_guid is not None:
        formula_parts.append(f'$GUID &gt; &quot;{_escape_xml_text(from_guid)}&quot;')
    if to_guid is not None:
        formula_parts.append(f'$GUID &lt;= &quot;{_escape_xml_text(to_guid)}&quot;')

    filter_tag = ""
    system_tag = ""
    if formula_parts:
        filter_tag = "<FILTER>AlterIdFilter</FILTER>"
        joined_formula = " AND ".join(formula_parts)
        system_tag = f'<SYSTEM TYPE="Formulae" NAME="AlterIdFilter">{joined_formula}</SYSTEM>'

    return f"""<ENVELOPE>
    <HEADER>
        <VERSION>1</VERSION>
        <TALLYREQUEST>EXPORT</TALLYREQUEST>
        <TYPE>COLLECTION</TYPE>
        <ID>CustomCollection</ID>
    </HEADER>
    <BODY>
        <DESC>
            <STATICVARIABLES>
                <SVEXPORTFORMAT>$$SYSNAME:XML</SVEXPORTFORMAT>
                {company_var}
                {date_vars}
            </STATICVARIABLES>
            <TDL>
                <TDLMESSAGE>
                    <COLLECTION NAME="CustomCollection" ISINITIALISE="Yes">
                        <TYPE>{collection_type}</TYPE>
                        {scope_tags}
                        {fetch_tags}
                        {filter_tag}
                    </COLLECTION>
                    {system_tag}
                </TDLMESSAGE>
            </TDL>
        </DESC>
    </BODY>
</ENVELOPE>"""


def build_max_voucher_alter_id_xml(
    company_name: str | None = None,
    from_date: str | None = "20000101",
    to_date: str | None = "20991231",
) -> str:
    """
    Builds the verified 81-byte MaxVchRep TDL export query to obtain the exact
    company-wide maximum voucher ALTERID at run start without transferring voucher bodies.
    """
    company_var = ""
    if company_name and company_name.strip():
        company_var = f"<SVCURRENTCOMPANY>{_escape_xml_text(company_name.strip())}</SVCURRENTCOMPANY>"
    f_date = (from_date or "20000101").replace("-", "").strip()
    t_date = (to_date or "20991231").replace("-", "").strip()
    return f"""<ENVELOPE>
    <HEADER>
        <VERSION>1</VERSION>
        <TALLYREQUEST>EXPORT</TALLYREQUEST>
        <TYPE>DATA</TYPE>
        <ID>MaxVchRep</ID>
    </HEADER>
    <BODY>
        <DESC>
            <STATICVARIABLES>
                <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
                {company_var}
                <SVFROMDATE TYPE="Date">{f_date}</SVFROMDATE>
                <SVTODATE TYPE="Date">{t_date}</SVTODATE>
            </STATICVARIABLES>
            <TDL>
                <TDLMESSAGE>
                    <REPORT NAME="MaxVchRep"><FORMS>MaxVchFrm</FORMS></REPORT>
                    <FORM NAME="MaxVchFrm"><PARTS>MaxVchPrt</PARTS></FORM>
                    <PART NAME="MaxVchPrt"><LINES>MaxVchLn</LINES><SCROLLED>Vertical</SCROLLED></PART>
                    <LINE NAME="MaxVchLn"><FIELDS>MaxAltFld</FIELDS><XMLTAG>MAXVCH</XMLTAG></LINE>
                    <FIELD NAME="MaxAltFld"><SET>$$CollectionField:$ALTERID:1:MaxVchColl</SET><XMLTAG>MAXALTERID</XMLTAG></FIELD>
                    <COLLECTION NAME="MaxVchColl" ISINITIALIZE="Yes">
                        <TYPE>Voucher</TYPE>
                        <NATIVEMETHOD>ALTERID</NATIVEMETHOD>
                        <SORT>@@Default : -$ALTERID</SORT>
                    </COLLECTION>
                </TDLMESSAGE>
            </TDL>
        </DESC>
    </BODY>
</ENVELOPE>"""


def build_voucher_headers_xml(
    company_name: str | None = None,
    from_alter_id: int | None = None,
    to_alter_id: int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    alter_id_equals_zero: bool = False,
    positive_alter_only: bool = False,
) -> str:
    """Builds a lightweight Voucher header collection XML fetching only GUID, ALTERID, MASTERID, and DATE."""
    return build_collection_xml(
        collection_type="Voucher",
        fetch_fields=["GUID", "ALTERID", "MASTERID", "DATE"],
        company_name=company_name,
        from_alter_id=from_alter_id,
        from_date=from_date,
        to_date=to_date,
        to_alter_id=to_alter_id,
        alter_id_equals_zero=alter_id_equals_zero,
        positive_alter_only=positive_alter_only,
    )

def build_daybook_export_xml(
    company_name: str | None = None,
    from_date: str | None = "20000101",
    to_date: str | None = "20991231"
) -> str:
    """Builds a native Day Book report export request XML to extract all vouchers for any company period."""
    clean_company = (company_name or "").strip().replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    f_date = (from_date or "20000101").replace("-", "").strip()
    t_date = (to_date or "20991231").replace("-", "").strip()
    company_var = f"<SVCURRENTCOMPANY>{clean_company}</SVCURRENTCOMPANY>" if clean_company else ""
    return f"""<ENVELOPE>
    <HEADER>
        <TALLYREQUEST>Export Data</TALLYREQUEST>
    </HEADER>
    <BODY>
        <EXPORTDATA>
            <REQUESTDESC>
                <REPORTNAME>Day Book</REPORTNAME>
                <STATICVARIABLES>
                    <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
                    {company_var}
                    <SVFROMDATE TYPE="Date">{f_date}</SVFROMDATE>
                    <SVTODATE TYPE="Date">{t_date}</SVTODATE>
                </STATICVARIABLES>
            </REQUESTDESC>
        </EXPORTDATA>
    </BODY>
</ENVELOPE>"""

