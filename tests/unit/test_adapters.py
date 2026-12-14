"""Adapters on small files shaped like real exports."""

from decimal import Decimal
from pathlib import Path

from audit_engine.domain.enums import VoucherType
from audit_engine.domain.gstin import build_gstin
from audit_engine.domain.models import Client
from audit_engine.ingestion.adapters import tally_daybook, tally_xml

CLIENT = Client(
    client_id="C1", name="Test Co", gstins=(build_gstin("27", "AAACT1234Q"),), state_code="27"
)

DAYBOOK = """Test Co
Plot 12, MIDC
Day Book
1-Apr-25 to 30-Apr-25
Date,Particulars,Vch Type,Vch No.,Debit Amount,Credit Amount
,,,,Inwards Qty,Outwards Qty
02-Apr-25,Mehta Traders,Purchase,1,,11800.00
03-Apr-25,HDFC Bank,Payment,1,11800.00,
"""

XML = """<ENVELOPE><BODY><IMPORTDATA><REQUESTDATA>
<TALLYMESSAGE xmlns:UDF="TallyUDF">
 <VOUCHER VCHTYPE="Purchase">
  <DATE>20250402</DATE><VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME><VOUCHERNUMBER>1</VOUCHERNUMBER>
  <PARTYLEDGERNAME>Mehta Traders</PARTYLEDGERNAME><REFERENCE>MT-55</REFERENCE>
  <ALLLEDGERENTRIES.LIST><LEDGERNAME>Mehta Traders</LEDGERNAME>
   <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><ISPARTYLEDGER>Yes</ISPARTYLEDGER><AMOUNT>11800.00</AMOUNT></ALLLEDGERENTRIES.LIST>
  <ALLLEDGERENTRIES.LIST><LEDGERNAME>Consumables</LEDGERNAME>
   <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
  <ALLLEDGERENTRIES.LIST><LEDGERNAME>Input CGST @ 9%</LEDGERNAME>
   <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-900.00</AMOUNT></ALLLEDGERENTRIES.LIST>
  <ALLLEDGERENTRIES.LIST><LEDGERNAME>Input SGST @ 9%</LEDGERNAME>
   <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-900.00</AMOUNT></ALLLEDGERENTRIES.LIST>
 </VOUCHER>
 <VOUCHER VCHTYPE="Purchase">
  <DATE>20250403</DATE><VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME><VOUCHERNUMBER>2</VOUCHERNUMBER>
  <PARTYLEDGERNAME>Mehta Traders</PARTYLEDGERNAME>
  <ALLLEDGERENTRIES.LIST><LEDGERNAME>Mehta Traders</LEDGERNAME>
   <AMOUNT>500.00</AMOUNT></ALLLEDGERENTRIES.LIST>
  <ALLLEDGERENTRIES.LIST><LEDGERNAME>Consumables</LEDGERNAME>
   <AMOUNT>-400.00</AMOUNT></ALLLEDGERENTRIES.LIST>
 </VOUCHER>
</TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>
"""


def test_condensed_daybook_with_real_header(tmp_path: Path) -> None:
    path = tmp_path / "daybook.csv"
    path.write_text(DAYBOOK, encoding="utf-8")
    result = tally_daybook.load(path, CLIENT)
    assert not result.quarantine
    purchase, payment = result.vouchers
    assert purchase.voucher_type is VoucherType.PURCHASE_INVOICE
    assert purchase.amount == Decimal("11800.00")
    assert not purchase.has_line_detail  # condensed mode has no GST split
    assert payment.voucher_type is VoucherType.PAYMENT
    assert {v.client_id for v in result.vouchers} == {"C1"}


def test_tally_xml_folds_gst_and_quarantines_unbalanced(tmp_path: Path) -> None:
    path = tmp_path / "vouchers.xml"
    path.write_text(XML, encoding="utf-8")
    result = tally_xml.load(path, CLIENT)
    (voucher,) = result.vouchers
    (line,) = voucher.lines
    assert line.gst_rate == Decimal(18)
    assert line.cgst == line.sgst == Decimal(900)
    assert voucher.invoice_no == "MT-55"
    assert len(result.quarantine) == 1
    assert "balance" in result.quarantine[0].reason.lower()
