import unittest
from apps.backend.adapters.tally.response_parser import parse_metadata_response, parse_qty, parse_rate


class TestVoucherInventoryEntriesParsing(unittest.TestCase):

    def test_parse_qty(self):
        qty, unit = parse_qty("10 Nos")
        self.assertEqual(qty, 10.0)
        self.assertEqual(unit, "Nos")

        qty, unit = parse_qty(" 25.50 pcs ")
        self.assertEqual(qty, 25.5)
        self.assertEqual(unit, "pcs")

        qty, unit = parse_qty(None)
        self.assertEqual(qty, 0.0)
        self.assertEqual(unit, "")

    def test_parse_rate(self):
        rate = parse_rate("826.00/Nos")
        self.assertEqual(rate, 826.0)

        rate = parse_rate("150.00/pcs")
        self.assertEqual(rate, 150.0)

        rate = parse_rate(None)
        self.assertEqual(rate, 0.0)

    def test_parse_voucher_with_inventory_entries(self):
        xml_content = """<ENVELOPE>
            <BODY>
                <DATA>
                    <TALLYMESSAGE>
                        <VOUCHER VCHTYPE="Sales" ACTION="Create">
                            <DATE>20261010</DATE>
                            <VOUCHERNUMBER>TEST-INV-99</VOUCHERNUMBER>
                            <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
                            <PARTYLEDGERNAME>AVN Traders</PARTYLEDGERNAME>
                            <AMOUNT>8260.00</AMOUNT>
                            <GUID>tally-vch-guid-99</GUID>
                            <ALLLEDGERENTRIES.LIST>
                                <LEDGERNAME>AVN Traders</LEDGERNAME>
                                <AMOUNT>-8260.00</AMOUNT>
                            </ALLLEDGERENTRIES.LIST>
                            <ALLLEDGERENTRIES.LIST>
                                <LEDGERNAME>Sales</LEDGERNAME>
                                <AMOUNT>8260.00</AMOUNT>
                            </ALLLEDGERENTRIES.LIST>
                            <ALLINVENTORYENTRIES.LIST>
                                <STOCKITEMNAME>Refractory Brick</STOCKITEMNAME>
                                <RATE>826.00/Nos</RATE>
                                <AMOUNT>8260.00</AMOUNT>
                                <BILLEDQTY>10 Nos</BILLEDQTY>
                                <ACTUALQTY>10 Nos</ACTUALQTY>
                                <GODOWNNAME>Main Location</GODOWNNAME>
                                <HSNCODE>69021000</HSNCODE>
                                <GUID>tally-item-guid-123</GUID>
                            </ALLINVENTORYENTRIES.LIST>
                        </VOUCHER>
                    </TALLYMESSAGE>
                </DATA>
            </BODY>
        </ENVELOPE>"""

        vouchers = parse_metadata_response(xml_content, tag_name="Voucher")
        self.assertEqual(len(vouchers), 1)
        v = vouchers[0]

        # Verify ledger lines
        self.assertEqual(len(v["ledgerEntries"]), 2)
        self.assertEqual(v["ledgerEntries"][0]["ledgerName"], "AVN Traders")
        self.assertEqual(v["ledgerEntries"][0]["amount"], -8260.0)
        self.assertEqual(v["ledgerEntries"][1]["ledgerName"], "Sales")
        self.assertEqual(v["ledgerEntries"][1]["amount"], 8260.0)

        # Verify inventoryEntries
        inv = v.get("inventoryEntries")
        self.assertIsNotNone(inv)
        self.assertEqual(len(inv), 1)

        entry = inv[0]
        self.assertEqual(entry["itemName"], "Refractory Brick")
        self.assertEqual(entry["itemTallyExternalId"], "tally-item-guid-123")
        self.assertEqual(entry["hsnCode"], "69021000")
        self.assertEqual(entry["quantity"], 10)
        self.assertEqual(entry["unit"], "Nos")
        self.assertEqual(entry["rate"], 826.0)
        self.assertEqual(entry["amount"], 8260.0)
        self.assertEqual(entry["godown"], "Main Location")
        self.assertEqual(entry["description"], "")

    def test_parse_voucher_with_item_and_ledger_descriptions(self):
        xml_content = """<ENVELOPE>
            <BODY>
                <DATA>
                    <TALLYMESSAGE>
                        <VOUCHER VCHTYPE="Sales" ACTION="Create">
                            <DATE>20261128</DATE>
                            <VOUCHERNUMBER>INV-DESC-1</VOUCHERNUMBER>
                            <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
                            <PARTYLEDGERNAME>Customer A</PARTYLEDGERNAME>
                            <NARRATION>Voucher bottom narration</NARRATION>
                            <ALLLEDGERENTRIES.LIST>
                                <LEDGERNAME>Customer A</LEDGERNAME>
                                <AMOUNT>-4935.00</AMOUNT>
                                <BASICUSERDESCRIPTION.LIST TYPE="String">
                                    <BASICUSERDESCRIPTION>Ledger note 1</BASICUSERDESCRIPTION>
                                </BASICUSERDESCRIPTION.LIST>
                            </ALLLEDGERENTRIES.LIST>
                            <ALLINVENTORYENTRIES.LIST>
                                <STOCKITEMNAME>Wild Stone 150ml</STOCKITEMNAME>
                                <BASICUSERDESCRIPTION.LIST TYPE="String">
                                    <BASICUSERDESCRIPTION>kjmjjjjjjjjjj</BASICUSERDESCRIPTION>
                                    <BASICUSERDESCRIPTION>Second line detail</BASICUSERDESCRIPTION>
                                </BASICUSERDESCRIPTION.LIST>
                                <RATE>141.00/Pcs</RATE>
                                <AMOUNT>4935.00</AMOUNT>
                                <BILLEDQTY>35 Pcs</BILLEDQTY>
                                <ACTUALQTY>35 Pcs</ACTUALQTY>
                            </ALLINVENTORYENTRIES.LIST>
                        </VOUCHER>
                    </TALLYMESSAGE>
                </DATA>
            </BODY>
        </ENVELOPE>"""

        vouchers = parse_metadata_response(xml_content, tag_name="Voucher")
        self.assertEqual(len(vouchers), 1)
        v = vouchers[0]
        self.assertEqual(v["narration"], "Voucher bottom narration")
        self.assertEqual(v["ledgerEntries"][0]["description"], "Ledger note 1")
        self.assertEqual(v["inventoryEntries"][0]["itemName"], "Wild Stone 150ml")
        self.assertEqual(v["inventoryEntries"][0]["description"], "kjmjjjjjjjjjj\nSecond line detail")

    def test_build_voucher_xml_includes_item_and_ledger_user_descriptions(self):
        from xml.etree import ElementTree as ET
        from apps.backend.adapters.tally.xml_builders.voucher_builder import build_voucher_import_xml

        # 1. Item Invoice with item description (keeping narration separate)
        xml_sales = build_voucher_import_xml({
            "voucher_type": "Sales",
            "company_name": "Test Co",
            "party_ledger": "Customer A",
            "date": "2026-11-28",
            "narration": "Keep narration intact",
            "items": [
                {
                    "itemName": "Wild Stone 150ml",
                    "quantity": 35,
                    "rate": 141,
                    "units": "Pcs",
                    "godown": "delhi",
                    "hsnCode": "1254",
                    "description": "kjmjjjjjjjjjj\nBatch fresh stock",
                }
            ],
        })
        root = ET.fromstring(xml_sales)
        self.assertEqual(root.findtext(".//NARRATION"), "Keep narration intact")
        inv = root.find(".//INVENTORYENTRIES.LIST")
        self.assertIsNotNone(inv)
        self.assertEqual(inv.findtext("STOCKITEMNAME"), "Wild Stone 150ml")
        desc_nodes = inv.findall("BASICUSERDESCRIPTION.LIST/BASICUSERDESCRIPTION")
        self.assertEqual([d.text for d in desc_nodes], ["kjmjjjjjjjjjj", "Batch fresh stock"])

        # 2. Legacy item dict with only `description` (used as item name fallback) must NOT duplicate description
        xml_legacy = build_voucher_import_xml({
            "voucher_type": "Sales",
            "company_name": "Test Co",
            "party_ledger": "Customer A",
            "date": "2026-11-28",
            "items": [{"description": "Fallback Item Only", "quantity": 1, "rate": 100}],
        })
        root_legacy = ET.fromstring(xml_legacy)
        inv_legacy = root_legacy.find(".//INVENTORYENTRIES.LIST")
        self.assertEqual(inv_legacy.findtext("STOCKITEMNAME"), "Fallback Item Only")
        self.assertEqual(inv_legacy.findall("BASICUSERDESCRIPTION.LIST/BASICUSERDESCRIPTION"), [])

        # 3. Journal voucher ledger particulars with description
        xml_journal = build_voucher_import_xml({
            "voucher_type": "Journal",
            "company_name": "Test Co",
            "party_ledger": "Party X",
            "date": "2026-11-28",
            "particulars": [
                {"ledgerName": "Party X", "isDebit": True, "amount": 500, "description": "Debit ledger desc"},
                {"ledgerName": "Expenses", "isDebit": False, "amount": 500, "description": "Credit ledger desc"},
            ],
        })
        root_j = ET.fromstring(xml_journal)
        ledgers = root_j.findall(".//ALLLEDGERENTRIES.LIST")
        self.assertEqual(ledgers[0].findtext("BASICUSERDESCRIPTION.LIST/BASICUSERDESCRIPTION"), "Debit ledger desc")
        self.assertEqual(ledgers[1].findtext("BASICUSERDESCRIPTION.LIST/BASICUSERDESCRIPTION"), "Credit ledger desc")

        # 4. Stock Journal item description in OUT and IN
        xml_sj = build_voucher_import_xml({
            "voucher_type": "Stock Journal",
            "company_name": "Test Co",
            "date": "2026-11-28",
            "source_items": [{"itemName": "Raw Material", "quantity": 2, "rate": 50, "description": "Out desc"}],
            "destination_items": [{"itemName": "Finished Good", "quantity": 1, "rate": 100, "description": "In desc"}],
        })
        root_sj = ET.fromstring(xml_sj)
        self.assertEqual(root_sj.findtext(".//INVENTORYENTRIESOUT.LIST/BASICUSERDESCRIPTION.LIST/BASICUSERDESCRIPTION"), "Out desc")
        self.assertEqual(root_sj.findtext(".//INVENTORYENTRIESIN.LIST/BASICUSERDESCRIPTION.LIST/BASICUSERDESCRIPTION"), "In desc")


if __name__ == "__main__":
    unittest.main()

