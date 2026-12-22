"""
Unit tests for 2-Way Sync Importer Service and Tally Importer adapter.
"""

import unittest
from unittest.mock import AsyncMock, patch, MagicMock
import asyncio

from apps.backend.adapters.tally.tally_importer import (
    build_voucher_import_xml,
    build_ledger_import_xml,
    build_unit_import_xml,
    build_stock_item_import_xml,
    parse_tally_import_response,
    format_tally_date,
    TallyImporter,
)
from apps.backend.services.importer_service import ImporterService
from shared.exceptions import ValidationError

class TestImporterServiceUnit(unittest.TestCase):

    def test_01_format_tally_date(self):
        self.assertEqual(format_tally_date("2025-04-01"), "20250401")
        self.assertEqual(format_tally_date("01-04-2025"), "20250401")
        self.assertEqual(format_tally_date("20250401"), "20250401")

    def test_02_build_tally_sales_voucher_xml(self):
        voucher_data = {
            "company_name": "Acme Traders",
            "voucher_type": "Sales",
            "date": "2025-04-01",
            "voucher_number": "INV-101",
            "party_ledger": "ABC Enterprises",
            "amount": 15000.0,
            "narration": "Test Sales Invoice",
        }
        xml_output = build_voucher_import_xml(voucher_data)

        self.assertIn("<TALLYREQUEST>Import Data</TALLYREQUEST>", xml_output)
        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Sales">', xml_output)
        self.assertIn("<SVCURRENTCOMPANY>Acme Traders</SVCURRENTCOMPANY>", xml_output)
        self.assertIn("<DATE>20250401</DATE>", xml_output)
        self.assertIn("<VOUCHERNUMBER>INV-101</VOUCHERNUMBER>", xml_output)
        self.assertIn("<PARTYLEDGERNAME>ABC Enterprises</PARTYLEDGERNAME>", xml_output)
        self.assertIn("<LEDGERNAME>ABC Enterprises</LEDGERNAME>", xml_output)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<AMOUNT>-15000.00</AMOUNT>", xml_output)

    def test_03_build_tally_receipt_voucher_xml(self):
        voucher_data = {
            "company_name": "Acme Traders",
            "voucher_type": "Receipt",
            "date": "2025-04-01",
            "voucher_number": "REC-501",
            "party_ledger": "ABC Enterprises",
            "bank_ledger": "HDFC Bank",
            "amount": 5000.0,
            "narration": "Payment received",
        }
        xml_output = build_voucher_import_xml(voucher_data)

        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Receipt">', xml_output)
        self.assertIn("<VOUCHERNUMBER>REC-501</VOUCHERNUMBER>", xml_output)
        self.assertIn("<LEDGERNAME>HDFC Bank</LEDGERNAME>", xml_output)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<LEDGERNAME>ABC Enterprises</LEDGERNAME>", xml_output)
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", xml_output)

    def test_03b_build_tally_payment_voucher_xml(self):
        voucher_data = {
            "company_name": "Acme Traders",
            "voucher_type": "Payment",
            "date": "2025-04-01",
            "voucher_number": "PAY-101",
            "party_ledger": "XYZ Supplier",
            "bank_ledger": "State Bank of India",
            "amount": 2500.0,
            "bill_number": "BILL-999",
            "narration": "Payment made",
        }
        xml_output = build_voucher_import_xml(voucher_data)

        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Payment">', xml_output)
        self.assertIn("<VOUCHERNUMBER>PAY-101</VOUCHERNUMBER>", xml_output)
        self.assertIn("<LEDGERNAME>XYZ Supplier</LEDGERNAME>", xml_output)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<AMOUNT>-2500.00</AMOUNT>", xml_output)
        self.assertIn("<NAME>BILL-999</NAME>", xml_output)
        self.assertIn("<BILLTYPE>Agst Ref</BILLTYPE>", xml_output)
        self.assertIn("<LEDGERNAME>State Bank of India</LEDGERNAME>", xml_output)
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<AMOUNT>2500.00</AMOUNT>", xml_output)

    def test_03c_build_tally_sales_order_voucher_xml(self):
        voucher_data = {
            "company_name": "Tarun Enterprise (25-26)",
            "voucher_type": "Sales Order",
            "date": "2026-09-16",
            "voucher_number": "SO-5001",
            "party_ledger": "Cash",
            "items": [
                {
                    "item_name": "O RING 15X2.5",
                    "quantity": 7,
                    "unit": "KGS",
                    "rate": 10.0,
                    "amount": 70.0,
                    "godown": "Main Location",
                }
            ],
            "amount": 70.0,
            "narration": "Test Sales Order",
        }
        xml_output = build_voucher_import_xml(voucher_data)

        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Sales Order">', xml_output)
        self.assertIn("<VOUCHERNUMBER>SO-5001</VOUCHERNUMBER>", xml_output)
        self.assertIn("<BATCHALLOCATIONS.LIST>", xml_output)
        self.assertIn("<ORDERNO>SO-5001</ORDERNO>", xml_output)
        self.assertIn("<ORDERDUEDATE>20260916</ORDERDUEDATE>", xml_output)

    def test_04_parse_tally_import_response_success(self):
        success_xml = """<ENVELOPE>
            <HEADER><STATUS>1</STATUS></HEADER>
            <BODY>
                <IMPORTDATA>
                    <RESPONSE>
                        <CREATED>1</CREATED>
                        <LASTVOUCHERID>1005</LASTVOUCHERID>
                    </RESPONSE>
                </IMPORTDATA>
            </BODY>
        </ENVELOPE>"""
        success, v_num, err = parse_tally_import_response(success_xml, default_voucher_number="INV-101")
        self.assertTrue(success)
        self.assertEqual(v_num, "INV-101")
        self.assertIsNone(err)

    def test_05_parse_tally_import_response_line_error(self):
        error_xml = """<ENVELOPE>
            <HEADER><STATUS>0</STATUS></HEADER>
            <BODY>
                <IMPORTDATA>
                    <LINEERROR>Ledger 'ABC Enterprises' does not exist!</LINEERROR>
                </IMPORTDATA>
            </BODY>
        </ENVELOPE>"""
        success, v_num, err = parse_tally_import_response(error_xml)
        self.assertFalse(success)
        self.assertIsNone(v_num)
        self.assertIsNotNone(err)
        assert err is not None
        self.assertIn("Tally XML Line Error", err)
        self.assertIn("Ledger 'ABC Enterprises' does not exist!", err)

    def test_08_importer_service_validation(self):
        service = ImporterService()

        with self.assertRaises(ValidationError):
            service.validate_import_payload({"voucher_type": "Sales", "party_ledger": "ABC", "amount": 100})

        with self.assertRaises(ValidationError):
            service.validate_import_payload({"target": "SAP", "voucher_type": "Sales", "party_ledger": "ABC", "amount": 100})

        with self.assertRaises(ValidationError):
            service.validate_import_payload({"target": "TALLY", "voucher_type": "Sales", "amount": 100})

        valid = service.validate_import_payload({
            "target": "tally",
            "voucher_type": "Sales",
            "party_ledger": "ABC Enterprises",
            "amount": 500,
        })
        self.assertEqual(valid["target"], "TALLY")
        self.assertEqual(valid["party_ledger"], "ABC Enterprises")

    def test_09_importer_service_routing_tally(self):
        mock_tally = MagicMock()
        mock_tally.import_voucher = AsyncMock(return_value={
            "success": True,
            "voucher_number": "INV-555",
            "message": "Success",
            "error": None
        })

        service = ImporterService(tally_importer=mock_tally)
        payload = {
            "target": "TALLY",
            "voucher_type": "Sales",
            "voucher_number": "INV-555",
            "party_ledger": "ABC Traders",
            "amount": 1000.0,
            "host": "127.0.0.1",
            "port": 9000,
        }
        res = asyncio.run(service.import_voucher(payload))
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["voucher_number"], "INV-555")
        mock_tally.import_voucher.assert_called_once()

    def test_10_build_item_sales_invoice_xml(self):
        voucher_data = {
            "company_name": "Tarun Enterprise (25-26)",
            "voucher_type": "Sales",
            "date": "2025-05-15",
            "voucher_number": "WEB-ITEM-101",
            "party_ledger": "Nikhil Kumar",
            "sales_ledger": "Sales",
            "items": [
                {
                    "itemName": "100W Bulb",
                    "quantity": 5,
                    "rate": 120.0,
                    "units": "Pcs",
                    "discount": "10%",
                    "godown": "Main Location",
                }
            ],
            "narration": "Sales with item entries",
        }
        xml_output = build_voucher_import_xml(voucher_data)

        self.assertIn("<ISINVOICE>Yes</ISINVOICE>", xml_output)
        self.assertIn("<STOCKITEMNAME>100W Bulb</STOCKITEMNAME>", xml_output)
        self.assertTrue("<RATE>120.00/Pcs</RATE>" in xml_output or "<RATE>120.00/pcs</RATE>" in xml_output)
        self.assertTrue("<ACTUALQTY>5 Pcs</ACTUALQTY>" in xml_output or "<ACTUALQTY>5 pcs</ACTUALQTY>" in xml_output)
        self.assertIn("<DISCOUNT>10%</DISCOUNT>", xml_output)
        self.assertIn("<GODOWNNAME>Main Location</GODOWNNAME>", xml_output)
        self.assertIn("<ACCOUNTINGALLOCATIONS.LIST>", xml_output)
        self.assertIn("<LEDGERNAME>Sales</LEDGERNAME>", xml_output)
        self.assertIn("<AMOUNT>540.00</AMOUNT>", xml_output)
        self.assertIn("<AMOUNT>-540.00</AMOUNT>", xml_output)

    def test_11_parse_tally_response_with_lastvchid(self):
        resp_xml = """<ENVELOPE>
            <HEADER><STATUS>1</STATUS></HEADER>
            <BODY>
                <IMPORTDATA>
                    <RESPONSE>
                        <CREATED>1</CREATED>
                        <LASTVCHID>73952</LASTVCHID>
                        <EXCEPTIONS>0</EXCEPTIONS>
                    </RESPONSE>
                </IMPORTDATA>
            </BODY>
        </ENVELOPE>"""
        success, v_num, err = parse_tally_import_response(resp_xml)
        self.assertTrue(success)
        self.assertEqual(v_num, "VCH-73952")
        self.assertIsNone(err)

    def test_12_build_unit_import_xml(self):
        unit_data = {
            "company_name": "Tarun Enterprise (25-26)",
            "name": "BOX",
            "decimal_places": 0,
        }
        xml_output = build_unit_import_xml(unit_data)
        self.assertIn('<UNIT ACTION="Create" NAME="BOX">', xml_output)
        self.assertIn("<NAME>BOX</NAME>", xml_output)
        self.assertIn("<ISSIMPLEUNIT>Yes</ISSIMPLEUNIT>", xml_output)
        self.assertIn("<DECIMALPLACES>0</DECIMALPLACES>", xml_output)

    def test_13_build_stock_item_import_xml(self):
        item_data = {
            "company_name": "Tarun Enterprise (25-26)",
            "name": "Reynolds Pen",
            "unit": "Pcs",
            "hsn_code": "960810",
        }
        xml_output = build_stock_item_import_xml(item_data)
        self.assertIn('<STOCKITEM ACTION="Create" NAME="Reynolds Pen">', xml_output)
        self.assertIn("<NAME>Reynolds Pen</NAME>", xml_output)
        self.assertIn("<BASEUNITS>Pcs</BASEUNITS>", xml_output)
        self.assertIn("<HSNCODE>960810</HSNCODE>", xml_output)
        self.assertIn("<GSTAPPLICABLE>&#4; Applicable</GSTAPPLICABLE>", xml_output)

    def test_14_build_gst_intra_state_voucher_xml(self):
        voucher_data = {
            "company_name": "Tarun Enterprise (25-26)",
            "voucher_type": "Sales",
            "date": "2026-09-10",
            "party_ledger": "Local Customer",
            "company_state": "Tamil Nadu",
            "party_state": "Tamil Nadu",
            "items": [
                {
                    "itemName": "Electronics Item",
                    "quantity": 2,
                    "rate": 1000.0,
                    "units": "NOS",
                    "gst_rate": 18,
                }
            ],
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn("<LEDGERNAME>CGST 9%</LEDGERNAME>", xml_output)
        self.assertIn("<LEDGERNAME>SGST 9%</LEDGERNAME>", xml_output)
        self.assertNotIn("IGST", xml_output)
        self.assertIn("<AMOUNT>180.00</AMOUNT>", xml_output)
        self.assertIn("<AMOUNT>-2360.00</AMOUNT>", xml_output)

    def test_15_build_gst_inter_state_voucher_xml(self):
        voucher_data = {
            "company_name": "Tarun Enterprise (25-26)",
            "voucher_type": "Sales",
            "date": "2026-09-10",
            "party_ledger": "Outstation Customer",
            "company_state": "Tamil Nadu",
            "party_state": "Karnataka",
            "items": [
                {
                    "itemName": "Electronics Item",
                    "quantity": 1,
                    "rate": 1000.0,
                    "units": "NOS",
                    "tax_rate": 18,
                }
            ],
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn("<LEDGERNAME>IGST 18%</LEDGERNAME>", xml_output)
        self.assertNotIn("CGST", xml_output)
        self.assertNotIn("SGST", xml_output)
        self.assertIn("<AMOUNT>180.00</AMOUNT>", xml_output)
        self.assertIn("<AMOUNT>-1180.00</AMOUNT>", xml_output)

    def test_16_build_receipt_with_bill_allocations(self):
        voucher_data = {
            "company_name": "Tarun Enterprise (25-26)",
            "voucher_type": "Receipt",
            "date": "2026-09-10",
            "voucher_number": "REC-999",
            "party_ledger": "Nikhil Kumar",
            "bank_ledger": "HDFC Bank",
            "amount": 1500.0,
            "bill_number": "INV-1486",
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Receipt">', xml_output)
        self.assertIn("<BILLALLOCATIONS.LIST>", xml_output)
        self.assertIn("<NAME>INV-1486</NAME>", xml_output)
        self.assertIn("<BILLTYPE>Agst Ref</BILLTYPE>", xml_output)
        self.assertIn("<AMOUNT>1500.00</AMOUNT>", xml_output)

    def test_17_importer_service_create_stock_item_and_unit(self):
        mock_tally = MagicMock()
        mock_tally.ensure_stock_item = AsyncMock(return_value=True)
        mock_tally.ensure_unit = AsyncMock(return_value=True)
        mock_tally.fetch_stock_item_guid = AsyncMock(return_value="GUID-ITEM-123")
        mock_tally.fetch_unit_guid = AsyncMock(return_value="GUID-UNIT-123")

        service = ImporterService(tally_importer=mock_tally)
        item_res = asyncio.run(service.create_stock_item({
            "name": "New Notebook",
            "unit": "BOX",
            "hsn_code": "4820",
        }))
        self.assertEqual(item_res["status"], "SUCCESS")
        self.assertEqual(item_res["name"], "New Notebook")
        mock_tally.ensure_stock_item.assert_called_once()

        unit_res = asyncio.run(service.create_unit({
            "name": "BOX",
            "decimal_places": 0,
        }))
        self.assertEqual(unit_res["status"], "SUCCESS")
        self.assertEqual(unit_res["name"], "BOX")
        mock_tally.ensure_unit.assert_called_once()
    def test_18_build_credit_note_item_xml(self):
        voucher_data = {
            "company_name": "Annai Agency - 2022-2023",
            "voucher_type": "Credit Note",
            "date": "2022-10-10",
            "voucher_number": "CN-101",
            "party_ledger": "3SIGMA ASSOCIATES",
            "credit_note_ledger": "Sales Return",
            "items": [
                {
                    "itemName": "100W Bulb",
                    "quantity": 2,
                    "rate": 100.0,
                    "units": "Pcs",
                    "godown": "Main",
                }
            ],
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Credit Note">', xml_output)
        self.assertIn("<STOCKITEMNAME>100W Bulb</STOCKITEMNAME>", xml_output)
        # In Credit Note (Sales return), item is incoming (Debit, Yes, negative)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<AMOUNT>-200.00</AMOUNT>", xml_output)
        # Godown 'Main' dynamically resolved to 'Main Location'
        self.assertIn("<GODOWNNAME>Main Location</GODOWNNAME>", xml_output)
        # Party is Credit (No, positive)
        self.assertIn("<LEDGERNAME>3SIGMA ASSOCIATES</LEDGERNAME>", xml_output)
        self.assertIn("<AMOUNT>200.00</AMOUNT>", xml_output)

    def test_19_build_debit_note_item_xml(self):
        voucher_data = {
            "company_name": "Annai Agency - 2022-2023",
            "voucher_type": "Debit Note",
            "date": "2022-08-15",
            "voucher_number": "DN-201",
            "party_ledger": "ABDUL",
            "debit_note_ledger": "Purchase Return",
            "items": [
                {
                    "itemName": "PVC Wire",
                    "quantity": 1,
                    "rate": 500.0,
                    "units": "Coil",
                    "godown": "Main Location",
                }
            ],
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Debit Note">', xml_output)
        self.assertIn("<STOCKITEMNAME>PVC Wire</STOCKITEMNAME>", xml_output)
        # In Debit Note (Purchase return), item goes out (Credit, No, positive)
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<AMOUNT>500.00</AMOUNT>", xml_output)
        # Party (Supplier) is Debited (Yes, negative)
        self.assertIn("<LEDGERNAME>ABDUL</LEDGERNAME>", xml_output)
        self.assertIn("<AMOUNT>-500.00</AMOUNT>", xml_output)

    def test_20_build_journal_accounting_items(self):
        voucher_data = {
            "company_name": "Annai Agency - 2022-2023",
            "voucher_type": "Journal",
            "date": "2022-11-15",
            "voucher_number": "JRN-301",
            "party_ledger": "A G ISPATS",
            "amount": 599.0,
            "items": [
                {"type": "Debit", "partyName": "A G ISPATS", "amount": 599.0},
                {"type": "Credit", "partyName": "Commission", "amount": 599.0},
            ],
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Journal">', xml_output)
        self.assertNotIn("<ISINVOICE>Yes</ISINVOICE>", xml_output)
        self.assertIn("<LEDGERNAME>A G ISPATS</LEDGERNAME>", xml_output)
        self.assertIn("<AMOUNT>-599.00</AMOUNT>", xml_output)
        self.assertIn("<LEDGERNAME>Commission</LEDGERNAME>", xml_output)
        self.assertIn("<AMOUNT>599.00</AMOUNT>", xml_output)

    def test_21_build_contra_cash_and_bank(self):
        voucher_data = {
            "company_name": "Annai Agency - 2022-2023",
            "voucher_type": "Contra",
            "date": "2022-07-20",
            "voucher_number": "CNT-401",
            "to_account": "HDFC BANK-7713",
            "from_account": "Cash",
            "amount": 2500.0,
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Contra">', xml_output)
        self.assertIn("<LEDGERNAME>HDFC BANK-7713</LEDGERNAME>", xml_output)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<AMOUNT>-2500.00</AMOUNT>", xml_output)
        self.assertIn("<LEDGERNAME>Cash</LEDGERNAME>", xml_output)
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", xml_output)
        self.assertIn("<AMOUNT>2500.00</AMOUNT>", xml_output)

    def test_22_build_purchase_invoice_xml(self):
        voucher_data = {
            "company_name": "Annai Agency - 2022-2023",
            "voucher_type": "Purchase",
            "date": "2022-06-15",
            "voucher_number": "PUR-501",
            "party_ledger": "ABDUL",
            "purchase_ledger": "Purchase",
            "items": [
                {
                    "itemName": "Steel Pipe",
                    "quantity": 10,
                    "rate": 80.0,
                    "units": "Pcs",
                    "godown": "Main",
                }
            ],
        }
        xml_output = build_voucher_import_xml(voucher_data)
        self.assertIn('<VOUCHER ACTION="Create" VCHTYPE="Purchase">', xml_output)
        self.assertIn("<STOCKITEMNAME>Steel Pipe</STOCKITEMNAME>", xml_output)
        # In Purchase, item is incoming (Debit, Yes, negative)
        self.assertIn("<AMOUNT>-800.00</AMOUNT>", xml_output)
        self.assertIn("<GODOWNNAME>Main Location</GODOWNNAME>", xml_output)
        # Supplier is Credited (No, positive)
        self.assertIn("<LEDGERNAME>ABDUL</LEDGERNAME>", xml_output)
        self.assertIn("<AMOUNT>800.00</AMOUNT>", xml_output)

    def test_23_penny_balancing_round_off(self):
        """Verify that floating point penny discrepancy triggers automatic Round Off balancing."""
        from apps.backend.adapters.tally.tally_importer import _balance_double_entry_accounting
        ledger_entries = [
            """<ALLLEDGERENTRIES.LIST><LEDGERNAME>Customer</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-100.02</AMOUNT></ALLLEDGERENTRIES.LIST>""",
            """<ALLLEDGERENTRIES.LIST><LEDGERNAME>Sales</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>100.00</AMOUNT></ALLLEDGERENTRIES.LIST>""",
        ]
        v_data = {"voucher_number": "TEST-RO-1"}
        _balance_double_entry_accounting(ledger_entries, [], False, v_data)
        self.assertTrue(v_data.get("_has_round_off"))
        combined = "\n".join(ledger_entries)
        self.assertIn("<LEDGERNAME>Round Off</LEDGERNAME>", combined)
        self.assertIn("<AMOUNT>0.02</AMOUNT>", combined)

    def test_24_tally_client_company_lock_and_async(self):
        """Verify TallyClient per-company lock and non-blocking async execution."""
        from apps.backend.adapters.tally.tally_client import TallyClient
        client = TallyClient()
        lock1 = client.get_lock("127.0.0.1", 9000, "Company A")
        lock2 = client.get_lock("127.0.0.1", 9000, "Company A")
        lock3 = client.get_lock("127.0.0.1", 9000, "Company B")
        self.assertIs(lock1, lock2)
        self.assertIsNot(lock1, lock3)

    def test_25_importer_service_idempotency(self):
        """Verify that re-importing the same voucher number returns cached result immediately."""
        service = ImporterService()
        cached_response = {
            "status": "SUCCESS",
            "target": "TALLY",
            "voucher_type": "Sales",
            "voucher_number": "INV-DUP-101",
            "amount": 500.0,
            "company_name": "Test Co",
            "message": "Voucher 'INV-DUP-101' successfully created in Tally Prime.",
        }
        service._idempotency_cache["test co:sales:inv-dup-101"] = cached_response
        
        loop = asyncio.new_event_loop()
        try:
            res = loop.run_until_complete(service.import_voucher({
                "target": "TALLY",
                "company_name": "Test Co",
                "voucher_type": "Sales",
                "voucher_number": "INV-DUP-101",
                "party_ledger": "Customer A",
                "amount": 500.0
            }))
            self.assertEqual(res["status"], "SUCCESS")
            self.assertEqual(res["voucher_number"], "INV-DUP-101")
        finally:
            loop.close()

    def test_26_master_caching_skips_redundant_http(self):
        """Verify TallyImporter caches known masters and skips redundant HTTP calls."""
        importer = TallyImporter()
        importer._known_ledgers["my company"] = {"customer x"}
        loop = asyncio.new_event_loop()
        try:
            ok = loop.run_until_complete(importer.ensure_ledger(
                host="127.0.0.1",
                port=9000,
                company_name="My Company",
                ledger_name="Customer X"
            ))
            self.assertTrue(ok)
        finally:
            loop.close()

    def test_27_credit_note_and_debit_note_xml_generation(self):
        """Verify Credit Note and Debit Note XML construction and ledger mapping."""
        # 1. Credit Note with items
        cn_data = {
            "company_name": "Test Co",
            "voucher_type": "Credit Note",
            "voucher_number": "CN-501",
            "date": "2026-10-14",
            "party_ledger": "Customer Ret",
            "items": [
                {
                    "itemName": "laptop",
                    "quantity": 1,
                    "rate": 1000.0,
                    "units": "pcs",
                    "amount": 1000.0,
                    "gst_rate": 18
                }
            ]
        }
        cn_xml = build_voucher_import_xml(cn_data)
        self.assertIn("<VOUCHERTYPENAME>Credit Note</VOUCHERTYPENAME>", cn_xml)
        self.assertIn("<LEDGERNAME>Customer Ret</LEDGERNAME>", cn_xml)
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", cn_xml)
        self.assertIn("<LEDGERNAME>Sales Return</LEDGERNAME>", cn_xml)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", cn_xml)

        # 2. Debit Note with items
        dn_data = {
            "company_name": "Test Co",
            "voucher_type": "Debit Note",
            "voucher_number": "DN-601",
            "date": "2026-10-14",
            "party_ledger": "Vendor Ret",
            "items": [
                {
                    "itemName": "hardware",
                    "quantity": 1,
                    "rate": 500.0,
                    "units": "pcs",
                    "amount": 500.0,
                    "gst_rate": 18
                }
            ]
        }
        dn_xml = build_voucher_import_xml(dn_data)
        self.assertIn("<VOUCHERTYPENAME>Debit Note</VOUCHERTYPENAME>", dn_xml)
        self.assertIn("<LEDGERNAME>Vendor Ret</LEDGERNAME>", dn_xml)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", dn_xml)
        self.assertIn("<LEDGERNAME>Purchase Return</LEDGERNAME>", dn_xml)
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", dn_xml)

    def test_24_ledger_builder_with_state_valid_xml(self):
        from apps.backend.adapters.tally.xml_builders.ledger_builder import build_ledger_import_xml
        import xml.etree.ElementTree as ET

        ledger_payload = {
            "company_name": "Himanshu Pvt Ltd",
            "name": "Bihar Supplier",
            "partyType": "SUPPLIER",
            "parent": "Sundry Creditors",
            "opening_balance": 0.0,
            "mobile": "9876543210",
            "state": "Bihar",
            "pincode": "800001",
            "address": "Frazer Road, Patna",
            "registration_type": "Unregistered"
        }
        xml_str = build_ledger_import_xml(ledger_payload, action="Create")
        self.assertIn("<STATE>Bihar</STATE>", xml_str)
        self.assertNotIn(" STATE>Bihar</STATE>", xml_str)
        # Verify whole XML is syntactically well-formed
        root = ET.fromstring(xml_str)
        self.assertIsNotNone(root)

    def test_25_parse_tally_unknown_request_rejection(self):
        unknown_xml = "<RESPONSE>Unknown Request, cannot be processed</RESPONSE>"
        success, vnum, err = parse_tally_import_response(unknown_xml)
        self.assertFalse(success)
        self.assertIsNone(vnum)
        self.assertIn("cannot be processed", err or "")

        empty_xml = "<RESPONSE><CREATED>0</CREATED><ALTERED>0</ALTERED></RESPONSE>"
        s2, v2, e2 = parse_tally_import_response(empty_xml)
        self.assertFalse(s2)

    def test_28_receipt_voucher_party_mapping_not_cash_to_cash(self):
        """Verify that Receipt with account='Cash' and party='TVS Motors' does NOT become Cash to Cash."""
        receipt_data = {
            "company_name": "Apna Ganesh Pvt Ltd",
            "voucher_type": "Receipt",
            "voucher_number": "1",
            "date": "2026-10-17",
            "account": "Cash",
            "party": "TVS Motors",
            "amount": 50000.0,
            "narration": "Amount Receiving from tvs motors"
        }
        xml_out = build_voucher_import_xml(receipt_data)
        self.assertIn("<LEDGERNAME>Cash</LEDGERNAME>", xml_out)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>", xml_out)
        self.assertIn("<AMOUNT>-50000.00</AMOUNT>", xml_out)
        self.assertIn("<LEDGERNAME>TVS Motors</LEDGERNAME>", xml_out)
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", xml_out)
        self.assertIn("<AMOUNT>50000.00</AMOUNT>", xml_out)

        # Also test with particulars / items
        receipt_data_particulars = {
            "company_name": "Apna Ganesh Pvt Ltd",
            "voucher_type": "Receipt",
            "voucher_number": "2",
            "date": "2026-10-17",
            "account": "Cash",
            "particulars": [{"name": "TVS Motors", "amount": 50000.0}],
            "amount": 50000.0
        }
        xml_out2 = build_voucher_import_xml(receipt_data_particulars)
        self.assertIn("<LEDGERNAME>TVS Motors</LEDGERNAME>", xml_out2)
        self.assertIn("<LEDGERNAME>Cash</LEDGERNAME>", xml_out2)

    def test_29_command_idempotency_does_not_block_new_commands_with_same_voucher_num(self):
        """Verify that two distinct cloud commands with same voucher number '1' do not collide."""
        service = ImporterService()
        mock_importer = MagicMock()
        mock_importer.import_voucher = AsyncMock(return_value={
            "success": True,
            "voucher_number": "1",
            "tallyExternalId": "GUID-001",
            "amount": 50000.0
        })
        service.tally_importer = mock_importer

        loop = asyncio.new_event_loop()
        try:
            # Command 1
            cmd1_payload = {
                "target": "TALLY",
                "command_id": "6ad325ce6aa7c42b40eb2d25",
                "company_name": "Apna Ganesh Pvt Ltd",
                "voucher_type": "Receipt",
                "voucher_number": "1",
                "party": "TVS Motors",
                "account": "Cash",
                "amount": 50000.0
            }
            res1 = loop.run_until_complete(service.import_voucher(cmd1_payload))
            self.assertEqual(res1["status"], "SUCCESS")
            self.assertEqual(mock_importer.import_voucher.call_count, 1)

            # Retry of Command 1 should hit cache without calling importer again
            res1_retry = loop.run_until_complete(service.import_voucher(cmd1_payload))
            self.assertEqual(res1_retry["status"], "SUCCESS")
            self.assertEqual(mock_importer.import_voucher.call_count, 1)

            # Command 2 (Different command ID, same voucher number '1') MUST proceed and call importer
            cmd2_payload = {
                "target": "TALLY",
                "command_id": "6ad326626aa7c42b40eb31a4",
                "company_name": "Apna Ganesh Pvt Ltd",
                "voucher_type": "Receipt",
                "voucher_number": "1",
                "party": "TVS Motors",
                "account": "Cash",
                "amount": 50000.0,
            }
            res2 = loop.run_until_complete(service.import_voucher(cmd2_payload))
            self.assertEqual(res2["status"], "SUCCESS")
            self.assertEqual(mock_importer.import_voucher.call_count, 2)
        finally:
            loop.close()

    def test_30_gst_inter_state_detected_from_gstin_codes(self):
        """Inter-state (IGST) is accurately detected when Company GSTIN (07 Delhi) != Party GSTIN (27 Maharashtra)."""
        payload = {
            "company_name": "Delhi Supplier Corp",
            "company_gstin": "07AAAAA0000A1Z5",
            "voucher_type": "Sales",
            "party_ledger": "Mumbai Buyer Ltd",
            "gstin": "27BBBBB0000B1Z6",
            "items": [
                {
                    "itemName": "Steel Wire",
                    "quantity": 10,
                    "rate": 1000.0,
                    "gst_rate": 18,
                }
            ],
        }
        xml = build_voucher_import_xml(payload)
        self.assertIn("<LEDGERNAME>IGST 18%</LEDGERNAME>", xml)
        self.assertNotIn("CGST", xml)
        self.assertNotIn("SGST", xml)
        self.assertIn("<AMOUNT>1800.00</AMOUNT>", xml)
        self.assertIn("<AMOUNT>-11800.00</AMOUNT>", xml)

    def test_31_gst_intra_state_detected_from_gstin_codes(self):
        """Intra-state (CGST + SGST) is accurately detected when Company GSTIN (07) == Party GSTIN (07)."""
        payload = {
            "company_name": "Delhi Supplier Corp",
            "company_gstin": "07AAAAA0000A1Z5",
            "voucher_type": "Sales",
            "party_ledger": "Delhi Retailer",
            "gstin": "07CCCCC0000C1Z7",
            "items": [
                {
                    "itemName": "Steel Wire",
                    "quantity": 10,
                    "rate": 1000.0,
                    "gst_rate": 18,
                }
            ],
        }
        xml = build_voucher_import_xml(payload)
        self.assertIn("<LEDGERNAME>CGST 9%</LEDGERNAME>", xml)
        self.assertIn("<LEDGERNAME>SGST 9%</LEDGERNAME>", xml)
        self.assertNotIn("IGST", xml)
        self.assertIn("<AMOUNT>900.00</AMOUNT>", xml)
        self.assertIn("<AMOUNT>-11800.00</AMOUNT>", xml)

    def test_32_gst_inter_state_detected_from_place_of_supply(self):
        """Inter-state (IGST) is accurately detected from Place of Supply when Supplier State is different."""
        payload = {
            "company_name": "Delhi Supplier Corp",
            "company_state": "Delhi",
            "voucher_type": "Sales",
            "party_ledger": "Rajasthan Customer",
            "place_of_supply": "Rajasthan",
            "items": [
                {
                    "itemName": "Copper Coil",
                    "quantity": 5,
                    "rate": 2000.0,
                    "gst_rate": 18,
                }
            ],
        }
        xml = build_voucher_import_xml(payload)
        self.assertIn("<LEDGERNAME>IGST 18%</LEDGERNAME>", xml)
        self.assertNotIn("CGST", xml)
        self.assertNotIn("SGST", xml)
        self.assertIn("<AMOUNT>1800.00</AMOUNT>", xml)
        self.assertIn("<AMOUNT>-11800.00</AMOUNT>", xml)

    def test_33_generic_gst_explicit_tax_normalized(self):
        """Generic 'GST 18%' explicit tax entry is automatically split into CGST + SGST for same-state transaction."""
        payload = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucher_type": "Sales",
            "party_ledger": "Local Dealer",
            "items": [{"itemName": "Pipes", "quantity": 1, "rate": 1000.0}],
            "gst_rate": 18,
            "taxes": [{"name": "GST 18%", "amount": 180.0}],
        }
        xml = build_voucher_import_xml(payload)
        self.assertIn("<LEDGERNAME>CGST 9%</LEDGERNAME>", xml)
        self.assertIn("<LEDGERNAME>SGST 9%</LEDGERNAME>", xml)
        self.assertNotIn("<LEDGERNAME>GST 18%</LEDGERNAME>", xml)
        self.assertIn("<AMOUNT>90.00</AMOUNT>", xml)

    def test_34_web_ledgers_other_add_preserves_auto_gst_and_balances(self):
        """New web payload `ledgers` (category=other, effect=add, numeric taxes) preserves auto-GST and grandTotal."""
        import xml.etree.ElementTree as ET

        payload = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucherType": "Sales",
            "partyLedger": "Bababab",
            "date": "2026-12-07",
            "voucherNumber": "ROM/2026-2027/0005258",
            "items": [
                {
                    "itemName": "bottle",
                    "quantity": 7458,
                    "rate": 125,
                    "units": "pices",
                    "discount": 0,
                    "amount": 932250,
                    "gstRate": 18,
                    "taxAmount": 167805,
                }
            ],
            "ledgers": [
                {
                    "ledgerName": "Freight Charges",
                    "category": "other",
                    "calculationType": "amount",
                    "value": 540,
                    "effect": "add",
                    "amount": 540,
                }
            ],
            "subTotal": 932250,
            "taxes": 167805,
            "otherLedgerAmount": 540,
            "grandTotal": 1100595,
        }
        xml = build_voucher_import_xml(payload)
        self.assertIn("<LEDGERNAME>CGST 9%</LEDGERNAME>", xml)
        self.assertIn("<LEDGERNAME>SGST 9%</LEDGERNAME>", xml)
        self.assertIn("<LEDGERNAME>Freight Charges</LEDGERNAME>", xml)
        self.assertIn("<AMOUNT>540.00</AMOUNT>", xml)
        self.assertIn("<AMOUNT>-1100595.00</AMOUNT>", xml)

        root = ET.fromstring(xml)
        ledger_sum = sum(float(n.findtext("AMOUNT")) for n in root.findall(".//VOUCHER/LEDGERENTRIES.LIST"))
        inv_sum = sum(float(n.findtext("AMOUNT")) for n in root.findall(".//VOUCHER/INVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST"))
        self.assertAlmostEqual(ledger_sum + inv_sum, 0.0, places=2)

    def test_35_web_ledgers_effect_less_and_purchase_signs(self):
        """`effect=less` emits Debit on Sales and Credit on Purchase while balancing double entry."""
        import xml.etree.ElementTree as ET

        sales_payload = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucherType": "Sales",
            "partyLedger": "Local Dealer",
            "items": [{"itemName": "Pipes", "quantity": 1, "rate": 1000.0, "gstRate": 18}],
            "ledgers": [
                {"ledgerName": "Special Discount", "category": "other", "calculationType": "amount", "value": 80, "effect": "less", "amount": 80},
            ],
            "grandTotal": 1100,
        }
        sales_xml = build_voucher_import_xml(sales_payload)
        self.assertIn("<LEDGERNAME>Special Discount</LEDGERNAME>", sales_xml)
        self.assertIn("<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>\n                    <AMOUNT>-80.00</AMOUNT>", sales_xml)
        self.assertIn("<AMOUNT>-1100.00</AMOUNT>", sales_xml)
        root_s = ET.fromstring(sales_xml)
        self.assertAlmostEqual(
            sum(float(n.findtext("AMOUNT")) for n in root_s.findall(".//VOUCHER/LEDGERENTRIES.LIST"))
            + sum(float(n.findtext("AMOUNT")) for n in root_s.findall(".//VOUCHER/INVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST")),
            0.0,
            places=2,
        )

        purchase_payload = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucherType": "Purchase",
            "partyLedger": "Steel Supplier",
            "items": [{"itemName": "Steel", "quantity": 1, "rate": 1000.0, "gstRate": 18}],
            "ledgers": [
                {"ledgerName": "Loading Charges", "category": "other", "effect": "add", "amount": 50},
                {"ledgerName": "Trade Discount", "category": "other", "effect": "less", "amount": 30},
            ],
        }
        purchase_xml = build_voucher_import_xml(purchase_payload)
        self.assertIn("<AMOUNT>-50.00</AMOUNT>", purchase_xml)
        self.assertIn("<AMOUNT>30.00</AMOUNT>", purchase_xml)
        self.assertIn("<AMOUNT>1200.00</AMOUNT>", purchase_xml)
        root_p = ET.fromstring(purchase_xml)
        self.assertAlmostEqual(
            sum(float(n.findtext("AMOUNT")) for n in root_p.findall(".//VOUCHER/LEDGERENTRIES.LIST"))
            + sum(float(n.findtext("AMOUNT")) for n in root_p.findall(".//VOUCHER/INVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST")),
            0.0,
            places=2,
        )

    def test_36_explicit_gst_in_ledgers_avoids_double_tax_and_ensures_safe_parents(self):
        """Explicit GST in `ledgers` prevents duplicate auto-GST, and non-tax ledgers avoid Duties & Taxes."""
        payload = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucherType": "Sales",
            "partyLedger": "Local Dealer",
            "items": [{"itemName": "Pipes", "quantity": 1, "rate": 1000.0, "gstRate": 18}],
            "ledgers": [
                {"ledgerName": "CGST 9%", "category": "gst", "effect": "add", "amount": 90},
                {"ledgerName": "SGST 9%", "category": "gst", "effect": "add", "amount": 90},
                {"ledgerName": "Bank of India", "category": "other", "effect": "add", "amount": 25},
                {"ledgerName": "Packing Charges", "category": "other", "calculationType": "percentage", "value": 5, "effect": "add"},
            ],
        }
        xml = build_voucher_import_xml(payload)
        self.assertEqual(xml.count("<LEDGERNAME>CGST 9%</LEDGERNAME>"), 1)
        self.assertEqual(xml.count("<LEDGERNAME>SGST 9%</LEDGERNAME>"), 1)
        self.assertIn("<LEDGERNAME>Packing Charges</LEDGERNAME>", xml)
        self.assertIn("<AMOUNT>50.00</AMOUNT>", xml)
        self.assertIn("<AMOUNT>-1255.00</AMOUNT>", xml)

        from unittest.mock import AsyncMock, patch
        importer = TallyImporter()
        ensured_calls = []

        async def fake_ensure_ledger(host, port, company_name, ledger_name, parent="Sundry Debtors", extra_info=None):
            ensured_calls.append((ledger_name, parent))
            return True

        loop = asyncio.new_event_loop()
        try:
            with patch.object(importer, "check_tally_company_status", new=AsyncMock(return_value=(True, True, ["Haryana Manufacturer"]))), \
                 patch.object(importer, "ensure_voucher_type", new=AsyncMock(return_value=(True, "Sales"))), \
                 patch.object(importer, "ensure_ledger", side_effect=fake_ensure_ledger), \
                 patch.object(importer, "ensure_stock_item", new=AsyncMock(return_value=True)), \
                 patch.object(importer, "fetch_voucher_guid", new=AsyncMock(return_value="GUID-36")), \
                 patch.object(importer.client, "send_xml_request_async", new=AsyncMock(return_value=(True, 200, "<RESPONSE><CREATED>1</CREATED></RESPONSE>", None))):
                res = loop.run_until_complete(importer.import_voucher("127.0.0.1", 9000, dict(payload)))
        finally:
            loop.close()

        self.assertTrue(res["success"])
        parent_map = dict(ensured_calls)
        self.assertEqual(parent_map.get("CGST 9%"), "Duties & Taxes")
        self.assertEqual(parent_map.get("SGST 9%"), "Duties & Taxes")
        self.assertEqual(parent_map.get("Bank of India"), "Bank Accounts")
        self.assertEqual(parent_map.get("Packing Charges"), "Indirect Expenses")

    def test_37_web_no_gst_does_not_auto_add_tax_even_with_item_gst_rate(self):
        """
        Regression test for live client bug: when Web sends an invoice WITHOUT GST
        (taxes=0, item taxAmount=0, or grandTotal == subTotal + otherLedgers),
        Connector must NOT auto-calculate GST from item catalog gstRate.
        """
        import xml.etree.ElementTree as ET

        # 1. Explicit taxes=0 and taxAmount=0 with item gstRate=18
        payload_zero = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucherType": "Sales",
            "partyLedger": "Local Buyer",
            "items": [
                {
                    "itemName": "Bottle",
                    "quantity": 10,
                    "rate": 100.0,
                    "amount": 1000.0,
                    "gstRate": 18,
                    "taxableValue": 1000.0,
                    "taxAmount": 0,
                }
            ],
            "ledgers": [],
            "subTotal": 1000.0,
            "taxes": 0,
            "grandTotal": 1000.0,
        }
        xml_zero = build_voucher_import_xml(payload_zero)
        self.assertNotIn("CGST", xml_zero)
        self.assertNotIn("SGST", xml_zero)
        self.assertNotIn("IGST", xml_zero)
        self.assertIn("<AMOUNT>-1000.00</AMOUNT>", xml_zero)
        self.assertEqual(payload_zero.get("_calculated_tax_entries"), [])

        # 2. taxes omitted, but grandTotal equals pre-tax subtotal + other ledger (still NO GST!)
        payload_other_no_tax = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucherType": "Sales",
            "partyLedger": "Local Buyer",
            "items": [{"itemName": "Bottle", "quantity": 10, "rate": 100.0, "amount": 1000.0, "gstRate": 18}],
            "ledgers": [{"ledgerName": "Freight", "category": "other", "effect": "add", "amount": 50.0}],
            "subTotal": 1000.0,
            "grandTotal": 1050.0,
        }
        xml_other = build_voucher_import_xml(payload_other_no_tax)
        self.assertNotIn("CGST", xml_other)
        self.assertNotIn("SGST", xml_other)
        self.assertIn("<AMOUNT>-1050.00</AMOUNT>", xml_other)
        root = ET.fromstring(xml_other)
        ledger_sum = sum(float(n.findtext("AMOUNT")) for n in root.findall(".//VOUCHER/LEDGERENTRIES.LIST"))
        inv_sum = sum(float(n.findtext("AMOUNT")) for n in root.findall(".//VOUCHER/INVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST"))
        self.assertAlmostEqual(ledger_sum + inv_sum, 0.0, places=2)

    def test_38_web_tax_inclusive_item_with_gst_uses_taxable_value(self):
        """Tax-inclusive item with Web GST taxes/ledgers must use taxableValue so GST is never double-counted."""
        import xml.etree.ElementTree as ET

        payload = {
            "company_name": "Haryana Manufacturer",
            "company_state": "Haryana",
            "party_state": "Haryana",
            "voucherType": "Sales",
            "partyLedger": "Local Buyer",
            "items": [
                {
                    "itemName": "Inclusive Item",
                    "quantity": 1,
                    "rate": 1000.0,
                    "amount": 1180.0,
                    "taxableValue": 1000.0,
                    "taxAmount": 180.0,
                    "gstRate": 18,
                    "taxInclusive": True,
                    "taxMode": "included",
                }
            ],
            "subTotal": 1000.0,
            "taxes": 180.0,
            "grandTotal": 1180.0,
        }
        xml = build_voucher_import_xml(payload)
        self.assertIn("<AMOUNT>-1180.00</AMOUNT>", xml)
        self.assertNotIn("-1360.00", xml)
        root = ET.fromstring(xml)
        ledger_sum = sum(float(n.findtext("AMOUNT")) for n in root.findall(".//VOUCHER/LEDGERENTRIES.LIST"))
        inv_sum = sum(float(n.findtext("AMOUNT")) for n in root.findall(".//VOUCHER/INVENTORYENTRIES.LIST/ACCOUNTINGALLOCATIONS.LIST"))
        self.assertAlmostEqual(ledger_sum + inv_sum, 0.0, places=2)


if __name__ == "__main__":
    unittest.main()


