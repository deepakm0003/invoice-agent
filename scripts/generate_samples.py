"""Generate the procurement dataset (vendors, POs, receipts, invoice history)
and the sample invoice PDFs used for the demo.

Everything is generated from ONE spec below so the PDFs and the PO data can
never drift apart. Run:  python scripts/generate_samples.py
"""
from __future__ import annotations

import csv
import io
import json
import random
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SAMPLES = ROOT / "samples"

BUYER = ["Halden Robotics Inc.", "Attn: Accounts Payable", "2100 Riverside Drive, Suite 400", "Austin, TX 78741"]
TAX_RATE = Decimal("8.25")


def money(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def fmt(x, sign=False) -> str:
    s = f"{money(x):,.2f}"
    return f"${s}" if sign else s


# --------------------------------------------------------------------------
# Master data
# --------------------------------------------------------------------------
VENDORS = [
    dict(vendor_id="V001", name="Apex Industrial Supply Co.", aliases="Apex Industrial|Apex Industrial Supply",
         tax_id="74-2318840", status="active", payment_terms="Net 30", currency="USD",
         bank_name="First Lone Star Bank", bank_account_last4="4821", contact_email="billing@apexindustrial.example",
         address="880 Commerce Pkwy, Round Rock, TX 78664", phone="(512) 555-0142"),
    dict(vendor_id="V002", name="Brightline Electronics LLC", aliases="Brightline Electronics|Brightline",
         tax_id="47-1099254", status="active", payment_terms="Net 45", currency="USD",
         bank_name="Pacific Western Bank", bank_account_last4="1190", contact_email="ar@brightline.example",
         address="4410 Innovation Way, San Jose, CA 95134", phone="(408) 555-0199"),
    dict(vendor_id="V003", name="Cobalt Logistics Partners", aliases="Cobalt Logistics|Cobalt Logistics Partners LLC",
         tax_id="83-5521907", status="active", payment_terms="Net 15", currency="USD",
         bank_name="Texas Capital Bank", bank_account_last4="7735", contact_email="invoices@cobaltlogistics.example",
         address="1200 Freight Ln, Dallas, TX 75212", phone="(214) 555-0167"),
    dict(vendor_id="V004", name="Delta Precision Machining Inc.", aliases="Delta Precision|Delta Precision Machining",
         tax_id="61-7734120", status="active", payment_terms="Net 30", currency="USD",
         bank_name="Frost Bank", bank_account_last4="3302", contact_email="accounts@deltaprecision.example",
         address="77 Foundry Rd, San Antonio, TX 78219", phone="(210) 555-0110"),
    dict(vendor_id="V005", name="Evergreen Office Solutions", aliases="Evergreen Office|Evergreen Office Solutions Inc.",
         tax_id="20-4410985", status="active", payment_terms="Net 30", currency="USD",
         bank_name="Chase", bank_account_last4="5567", contact_email="billing@evergreenoffice.example",
         address="300 Congress Ave, Austin, TX 78701", phone="(512) 555-0188"),
    dict(vendor_id="V006", name="Fairview Packaging Corp", aliases="Fairview Packaging",
         tax_id="38-9920114", status="blocked", payment_terms="Net 30", currency="USD",
         bank_name="Wells Fargo", bank_account_last4="6604", contact_email="ar@fairviewpack.example",
         address="19 Mill St, Houston, TX 77002", phone="(713) 555-0135"),
]
V = {v["vendor_id"]: v for v in VENDORS}

# PO spec: lines are (sku, description, qty, unit_price, qty_received)
POS = [
    dict(po_number="PO-4500101", vendor_id="V001", issue_date="2026-11-03", tax_rate=TAX_RATE,
         owner="Maria Chen (Facilities)", status="open", lines=[
             ("HB-M8-50", "Hex bolts M8x50, zinc (box of 100)", 40, "18.50", 40),
             ("WSH-M8", "Flat washers M8 (box of 200)", 40, "6.25", 40),
             ("SAFE-GL-L", "Nitrile safety gloves, size L (case)", 15, "42.00", 15),
         ]),
    dict(po_number="PO-4500102", vendor_id="V002", issue_date="2026-10-01", tax_rate=TAX_RATE,
         owner="Arjun Mehta (Engineering)", status="open", lines=[
             ("BL-CTRL-200", "Servo motor controller BL-200", 100, "480.00", 100),
         ]),
    dict(po_number="PO-4500103", vendor_id="V004", issue_date="2026-10-22", tax_rate=TAX_RATE,
         owner="Arjun Mehta (Engineering)", status="open", lines=[
             ("DP-SHAFT-12", "Machined drive shaft 12mm", 25, "86.00", 25),
             ("DP-BRKT-A", "Mounting bracket type A", 50, "14.40", 50),
         ]),
    dict(po_number="PO-4500104", vendor_id="V003", issue_date="2026-10-28", tax_rate=Decimal("0"),
         owner="Lena Ortiz (Supply Chain)", status="open", lines=[
             ("FRT-LTL", "Inbound LTL freight Dallas to Austin (Oct 2026)", 1, "3200.00", 1),
             ("FRT-LIFT", "Liftgate and inside delivery", 1, "450.00", 1),
             ("FRT-FUEL", "Fuel surcharge", 1, "1200.00", 1),
         ]),
    dict(po_number="PO-4500105", vendor_id="V001", issue_date="2026-10-15", tax_rate=TAX_RATE,
         owner="Maria Chen (Facilities)", status="open", lines=[
             ("PJW-200", "Pallet jack replacement wheels", 6, "95.00", 6),
             ("SHV-72", "Steel shelving unit 72in", 4, "350.00", 4),
         ]),
    dict(po_number="PO-4500106", vendor_id="V005", issue_date="2026-11-01", tax_rate=TAX_RATE,
         owner="Maria Chen (Facilities)", status="open", lines=[
             ("EOS-CHR-ERG", "Ergonomic task chair", 12, "245.00", 12),
             ("EOS-DSK-STD", "Electric standing desk 60in", 6, "520.00", 6),
         ]),
    dict(po_number="PO-4500107", vendor_id="V004", issue_date="2026-11-05", tax_rate=TAX_RATE,
         owner="Arjun Mehta (Engineering)", status="open", lines=[
             ("DP-HSG-90", "Aluminium gearbox housing 90mm", 10, "287.00", 0),
         ]),
    dict(po_number="PO-4500108", vendor_id="V002", issue_date="2026-11-02", tax_rate=TAX_RATE,
         owner="Arjun Mehta (Engineering)", status="open", lines=[
             ("BL-SENS-40", "Inductive proximity sensor 40mm", 200, "32.00", 200),
         ]),
    dict(po_number="PO-4500109", vendor_id="V005", issue_date="2026-11-04", tax_rate=TAX_RATE,
         owner="Maria Chen (Facilities)", status="open", lines=[
             ("EOS-TNR-26A", "Printer toner cartridge 26A", 20, "89.00", 20),
             ("EOS-PPR-CS", "Copy paper, letter (case of 10 reams)", 30, "42.00", 30),
         ]),
    dict(po_number="PO-4500110", vendor_id="V004", issue_date="2026-11-12", tax_rate=TAX_RATE,
         owner="Arjun Mehta (Engineering)", status="open", lines=[
             ("DP-SHAFT-12", "Machined drive shaft 12mm", 100, "86.00", 0),
         ]),
]
PO = {p["po_number"]: p for p in POS}


def po_line(po_number, idx):
    return PO[po_number]["lines"][idx]


def invoice_lines(po_number, picks, price_override=None):
    """picks: list of (line_index, qty). Returns invoice line dicts."""
    out = []
    for idx, qty in picks:
        sku, desc, _q, price, _r = po_line(po_number, idx)
        p = Decimal(price_override.get(idx, price)) if price_override else Decimal(price)
        out.append(dict(sku=sku, description=desc, qty=qty, unit_price=money(p), amount=money(p * qty)))
    return out


def totals(lines, tax_rate):
    sub = sum((l["amount"] for l in lines), Decimal("0"))
    tax = money(sub * tax_rate / 100)
    return money(sub), tax, money(sub + tax)


# Historical invoices already in the AP ledger before the demo starts.
HISTORY = []


def add_history(vendor_id, number, date, po_number, picks, status):
    lines = invoice_lines(po_number, picks)
    sub, tax, total = totals(lines, PO[po_number]["tax_rate"])
    HISTORY.append(dict(vendor_id=vendor_id, invoice_number=number, invoice_date=date, po_number=po_number,
                        subtotal=str(sub), tax=str(tax), total=str(total), status=status,
                        lines=[dict(po_line=i + 1, qty=q, amount=str(l["amount"]))
                               for (i, q), l in zip(picks, lines)]))


add_history("V002", "BL-77810", "2026-10-20", "PO-4500102", [(0, 60)], "PAID")
add_history("V001", "AIS-20877", "2026-11-02", "PO-4500105", [(0, 6), (1, 4)], "APPROVED")


# --------------------------------------------------------------------------
# PDF templates (each vendor formats invoices differently)
# --------------------------------------------------------------------------
def tpl_classic(c: canvas.Canvas, inv: dict):
    """Apex / Delta style: grid table, 'Invoice No', PO without prefix."""
    v = V[inv["vendor_id"]]
    W, H = LETTER
    c.setFont("Helvetica-Bold", 17)
    c.drawString(0.75 * inch, H - 0.9 * inch, v["name"])
    c.setFont("Helvetica", 9)
    y = H - 1.12 * inch
    for line in [v["address"], f"Tel {v['phone']}  |  {v['contact_email']}", f"EIN {v['tax_id']}"]:
        c.drawString(0.75 * inch, y, line)
        y -= 12
    c.setFont("Helvetica-Bold", 24)
    c.drawRightString(W - 0.75 * inch, H - 0.95 * inch, "INVOICE")
    if inv.get("banner"):
        c.setFillColor(colors.HexColor("#b42318"))
        c.setFont("Helvetica-Bold", 10)
        c.drawRightString(W - 0.75 * inch, H - 1.2 * inch, inv["banner"])
        c.setFillColor(colors.black)
    c.setFont("Helvetica", 10)
    meta = []
    if inv.get("number"):
        meta.append(("Invoice No:", inv["number"]))
    if inv.get("date_str"):
        meta.append(("Invoice Date:", inv["date_str"]))
    if inv.get("due_str"):
        meta.append(("Due Date:", inv["due_str"]))
    if inv.get("po_str"):
        meta.append(("PO Number:", inv["po_str"]))
    meta.append(("Terms:", v["payment_terms"]))
    y = H - 1.5 * inch
    for k, val in meta:
        c.drawString(W - 3.2 * inch, y, k)
        c.drawRightString(W - 0.75 * inch, y, val)
        y -= 14
    c.setFont("Helvetica-Bold", 10)
    y0 = H - 2.35 * inch
    c.drawString(0.75 * inch, y0, "Bill To")
    c.setFont("Helvetica", 10)
    for i, l in enumerate(BUYER):
        c.drawString(0.75 * inch, y0 - 13 * (i + 1), l)
    # table
    y = H - 3.45 * inch
    cols = [0.75, 1.95, 5.15, 5.85, 6.85]
    c.setFillColor(colors.HexColor("#1f2937"))
    c.rect(0.7 * inch, y - 5, W - 1.4 * inch, 18, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 9.5)
    for x, h in zip(cols, ["Item", "Description", "Qty", "Unit Price", "Amount"]):
        if h in ("Qty", "Unit Price", "Amount"):
            c.drawRightString((x + 0.55) * inch if h != "Amount" else (W - 0.8 * inch), y, h)
        else:
            c.drawString(x * inch, y, h)
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9.5)
    y -= 22
    for l in inv["lines"]:
        c.drawString(cols[0] * inch, y, l["sku"])
        c.drawString(cols[1] * inch, y, l["description"])
        c.drawRightString((cols[2] + 0.55) * inch, y, str(l["qty"]))
        c.drawRightString((cols[3] + 0.55) * inch, y, fmt(l["unit_price"], True))
        c.drawRightString(W - 0.8 * inch, y, fmt(l["amount"], True))
        c.setStrokeColor(colors.HexColor("#d1d5db"))
        c.line(0.7 * inch, y - 6, W - 0.7 * inch, y - 6)
        y -= 20
    y -= 10
    rows = [("Subtotal", fmt(inv["subtotal"], True)),
            (f"Sales Tax ({inv['tax_rate']}%)", fmt(inv["tax"], True)),
            ("Total Due", fmt(inv["total"], True))]
    for i, (k, val) in enumerate(rows):
        c.setFont("Helvetica-Bold" if i == 2 else "Helvetica", 10.5 if i == 2 else 10)
        c.drawString(W - 3.2 * inch, y, k)
        c.drawRightString(W - 0.8 * inch, y, val)
        y -= 16
    c.setFont("Helvetica-Bold", 9)
    c.drawString(0.75 * inch, 1.5 * inch, "Remit payment by ACH to:")
    c.setFont("Helvetica", 9)
    c.drawString(0.75 * inch, 1.5 * inch - 12, f"{v['name']}  |  {inv['bank_name']}  |  Account No: XXXXXX{inv['bank_last4']}")
    c.drawString(0.75 * inch, 1.5 * inch - 24, "Please reference the invoice number with your payment. Thank you for your business.")


def tpl_modern(c: canvas.Canvas, inv: dict):
    """Brightline style: colour band, 'Bill No.', US dates, part no. inside description, no $ signs."""
    v = V[inv["vendor_id"]]
    W, H = LETTER
    c.setFillColor(colors.HexColor("#0e7490"))
    c.rect(0, H - 1.3 * inch, W, 1.3 * inch, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(0.75 * inch, H - 0.75 * inch, v["name"].upper())
    c.setFont("Helvetica", 9)
    c.drawString(0.75 * inch, H - 0.98 * inch, f"{v['address']}  -  {v['phone']}")
    c.setFont("Helvetica-Bold", 14)
    c.drawRightString(W - 0.75 * inch, H - 0.75 * inch, "TAX INVOICE")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 10)
    y = H - 1.75 * inch
    for k, val in [("Bill No.", inv["number"]), ("Date", inv["date_str"]), ("Customer PO", inv["po_str"]),
                   ("Payment Terms", v["payment_terms"])]:
        if val is None:
            continue
        c.setFont("Helvetica-Bold", 10)
        c.drawString(0.75 * inch, y, k)
        c.setFont("Helvetica", 10)
        c.drawString(2.0 * inch, y, val)
        y -= 14
    c.setFont("Helvetica-Bold", 10)
    c.drawString(4.6 * inch, H - 1.75 * inch, "Invoice To")
    c.setFont("Helvetica", 10)
    for i, l in enumerate(BUYER):
        c.drawString(4.6 * inch, H - 1.75 * inch - 13 * (i + 1), l)
    y = H - 3.0 * inch
    c.setStrokeColor(colors.HexColor("#0e7490"))
    c.setLineWidth(1.2)
    c.line(0.75 * inch, y + 14, W - 0.75 * inch, y + 14)
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(0.75 * inch, y, "Description")
    c.drawRightString(5.0 * inch, y, "Units")
    c.drawRightString(6.2 * inch, y, "Rate")
    c.drawRightString(W - 0.75 * inch, y, "Line Total")
    c.line(0.75 * inch, y - 6, W - 0.75 * inch, y - 6)
    c.setFont("Helvetica", 9.5)
    y -= 22
    for l in inv["lines"]:
        c.drawString(0.75 * inch, y, f"{l['description']} (P/N {l['sku']})")
        c.drawRightString(5.0 * inch, y, str(l["qty"]))
        c.drawRightString(6.2 * inch, y, fmt(l["unit_price"]))
        c.drawRightString(W - 0.75 * inch, y, fmt(l["amount"]))
        y -= 18
    y -= 14
    for i, (k, val) in enumerate([("Net Amount", fmt(inv["subtotal"])), (f"Tax @ {inv['tax_rate']}%", fmt(inv["tax"])),
                                  ("Invoice Total (USD)", fmt(inv["total"]))]):
        c.setFont("Helvetica-Bold" if i == 2 else "Helvetica", 10)
        c.drawString(4.4 * inch, y, k)
        c.drawRightString(W - 0.75 * inch, y, val)
        y -= 16
    c.setFont("Helvetica", 8.5)
    c.drawString(0.75 * inch, 1.3 * inch, f"Bank: {inv['bank_name']}   Acct # ending {inv['bank_last4']}   Federal Tax ID {v['tax_id']}")
    c.drawString(0.75 * inch, 1.3 * inch - 12, "Goods remain the property of Brightline Electronics LLC until paid in full.")


def tpl_letter(c: canvas.Canvas, inv: dict):
    """Cobalt / Evergreen style: letter-like, 'Reference', long-form dates, 'Amount due: USD x'."""
    v = V[inv["vendor_id"]]
    W, H = LETTER
    c.setFont("Times-Bold", 18)
    c.drawString(0.9 * inch, H - 0.95 * inch, v["name"])
    c.setFont("Times-Roman", 10)
    c.drawString(0.9 * inch, H - 1.15 * inch, f"{v['address']}  |  {v['contact_email']}")
    c.setStrokeColor(colors.HexColor("#9ca3af"))
    c.line(0.9 * inch, H - 1.27 * inch, W - 0.9 * inch, H - 1.27 * inch)
    c.setFont("Times-Bold", 13)
    c.drawString(0.9 * inch, H - 1.65 * inch, "Invoice")
    c.setFont("Times-Roman", 11)
    y = H - 1.9 * inch
    rows = []
    if inv.get("number"):
        rows.append(f"Reference: {inv['number']}")
    if inv.get("date_str"):
        rows.append(f"Date of issue: {inv['date_str']}")
    if inv.get("po_str"):
        rows.append(f"Your reference: {inv['po_str']}")
    rows.append("Prepared for: " + BUYER[0] + ", " + BUYER[3])
    for r in rows:
        c.drawString(0.9 * inch, y, r)
        y -= 15
    y -= 12
    c.setFont("Times-Bold", 11)
    c.drawString(0.9 * inch, y, "Service / Item")
    c.drawRightString(5.2 * inch, y, "Qty")
    c.drawRightString(6.3 * inch, y, "Rate")
    c.drawRightString(W - 0.9 * inch, y, "Amount")
    y -= 18
    c.setFont("Times-Roman", 11)
    for l in inv["lines"]:
        c.drawString(0.9 * inch, y, l["description"])
        c.drawRightString(5.2 * inch, y, str(l["qty"]))
        c.drawRightString(6.3 * inch, y, fmt(l["unit_price"]))
        c.drawRightString(W - 0.9 * inch, y, fmt(l["amount"]))
        y -= 16
    y -= 12
    c.line(4.2 * inch, y + 8, W - 0.9 * inch, y + 8)
    if inv.get("tax_inclusive"):
        c.setFont("Times-Bold", 12)
        c.drawString(4.2 * inch, y - 6, "Amount due:")
        c.drawRightString(W - 0.9 * inch, y - 6, f"USD {fmt(inv['total'])}")
        y -= 30
        c.setFont("Times-Italic", 10)
        c.drawString(0.9 * inch, y, f"All prices are inclusive of {inv['tax_rate']}% Texas sales tax.")
    else:
        for k, val in [("Subtotal:", fmt(inv["subtotal"])), ("Tax:", fmt(inv["tax"]))]:
            c.drawString(4.2 * inch, y - 6, k)
            c.drawRightString(W - 0.9 * inch, y - 6, val)
            y -= 16
        c.setFont("Times-Bold", 12)
        c.drawString(4.2 * inch, y - 8, "Amount due:")
        c.drawRightString(W - 0.9 * inch, y - 8, f"USD {fmt(inv['total'])}")
        y -= 30
    y -= 20
    if inv.get("bank_notice"):
        c.setFillColor(colors.HexColor("#fef3c7"))
        c.rect(0.85 * inch, y - 40, W - 1.7 * inch, 52, fill=1, stroke=0)
        c.setFillColor(colors.black)
        c.setFont("Times-Bold", 11)
        c.drawString(0.95 * inch, y - 2, "IMPORTANT - PLEASE NOTE OUR NEW BANKING DETAILS")
        c.setFont("Times-Roman", 10)
        c.drawString(0.95 * inch, y - 16, "We have moved our accounts. Please update your records and remit all future payments to the")
        c.drawString(0.95 * inch, y - 29, "account below. Questions? Contact our new AR desk at (469) 555-0911.")
        y -= 60
    c.setFont("Times-Roman", 10)
    c.drawString(0.9 * inch, 1.4 * inch, f"Payment details: {inv['bank_name']}, account number ****{inv['bank_last4']}")
    c.drawString(0.9 * inch, 1.4 * inch - 13, f"Terms: {v['payment_terms']}. Tax ID {v['tax_id']}.")


TEMPLATES = {"classic": tpl_classic, "modern": tpl_modern, "letter": tpl_letter}


def render_pdf(inv: dict) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    c.setTitle(f"Invoice {inv.get('number') or ''}")
    c.setAuthor(V[inv["vendor_id"]]["name"])
    TEMPLATES[inv["template"]](c, inv)
    c.showPage()
    c.save()
    return buf.getvalue()


def make_scanned(pdf_bytes: bytes, seed: int = 7) -> bytes:
    """Rasterise a PDF page, make it look photocopied, return an image-only PDF."""
    rnd = random.Random(seed)
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=160)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")
    img = img.rotate(-0.7, resample=Image.BICUBIC, expand=False, fillcolor=255)
    px = img.load()
    for _ in range(int(img.width * img.height * 0.002)):
        x, y = rnd.randrange(img.width), rnd.randrange(img.height)
        px[x, y] = rnd.choice([0, 60, 200])
    img = img.filter(ImageFilter.GaussianBlur(0.5))
    img = img.point(lambda p: int(p * 0.93 + 8))  # slightly grey paper
    out = io.BytesIO()
    img.convert("RGB").save(out, format="PDF", resolution=160)
    return out.getvalue()


# --------------------------------------------------------------------------
# Sample invoices
# --------------------------------------------------------------------------
def build(vendor_id, template, number, date_str, po_number, picks, *, po_str=None, price_override=None,
          tax_rate=None, tax_inclusive=False, bank_last4=None, bank_name=None, bank_notice=False, banner=None,
          due_str=None, omit_number=False, omit_date=False):
    v = V[vendor_id]
    rate = PO[po_number]["tax_rate"] if tax_rate is None else tax_rate
    lines = invoice_lines(po_number, picks, price_override)
    if tax_inclusive:
        for l in lines:
            l["unit_price"] = money(l["unit_price"] * (1 + rate / 100))
            l["amount"] = money(l["unit_price"] * l["qty"])
        total = money(sum(l["amount"] for l in lines))
        sub, tax = None, None
    else:
        sub, tax, total = totals(lines, rate)
    return dict(vendor_id=vendor_id, template=template, number=None if omit_number else number,
                date_str=None if omit_date else date_str, due_str=due_str, po_str=po_str,
                lines=lines, subtotal=sub, tax=tax, total=total, tax_rate=f"{rate:g}",
                tax_inclusive=tax_inclusive, bank_last4=bank_last4 or v["bank_account_last4"],
                bank_name=bank_name or v["bank_name"], bank_notice=bank_notice, banner=banner)


SAMPLES_SPEC = [
    dict(file="01_happy_path_apex.pdf", kind="happy", title="Happy path - clean invoice, exact PO match",
         expected="APPROVED",
         story="Apex invoice AIS-20931 for PO 4500101. Text PDF, every line matches PO price and quantity, goods fully received.",
         inv=build("V001", "classic", "AIS-20931", "18 Nov 2026", "PO-4500101", [(0, 40), (1, 40), (2, 15)],
                   po_str="4500101", due_str="18 Dec 2026")),
    dict(file="02_split_po_final_brightline.pdf", kind="edge", title="Edge 1a - split PO, final instalment",
         expected="APPROVED",
         story="PO-4500102 is for 100 controllers. 60 were already invoiced (BL-77810). This invoice bills the remaining 40, so it must be checked against the PO balance, not the full PO.",
         inv=build("V002", "modern", "BL-78044", "11/20/2026", "PO-4500102", [(0, 40)], po_str="PO-4500102")),
    dict(file="03_split_po_overbilled_brightline.pdf", kind="edge", title="Edge 1b - split PO, over-billed",
         expected="NEEDS_REVIEW",
         story="A third invoice against PO-4500102 for 15 more controllers. Run after 1a, the PO is already fully billed and received - the vendor is billing beyond the PO.",
         inv=build("V002", "modern", "BL-78102", "11/24/2026", "PO-4500102", [(0, 15)], po_str="PO-4500102")),
    dict(file="04_scanned_no_po_delta.pdf", kind="edge", title="Edge 2 - scanned image, no PO reference",
         expected="APPROVED",
         story="A photocopied invoice (no text layer) from Delta Precision with no PO number. Delta has three open POs, two with the identical $2,870 subtotal - the process must OCR it and infer the PO from line items, not just the amount.",
         scanned=True,
         inv=build("V004", "classic", "DPM-1187", "November 15, 2026", "PO-4500103", [(0, 25), (1, 50)],
                   po_str=None, due_str="December 15, 2026")),
    dict(file="05_duplicate_resubmission_apex.pdf", kind="edge", title="Edge 3 - near-duplicate resubmission",
         expected="REJECTED",
         story="Apex re-sends invoice AIS-20877 as a 'payment reminder' with the number reformatted as AIS-020877. An exact-match duplicate check would pay it twice.",
         inv=build("V001", "classic", "AIS-020877", "02 Nov 2026", "PO-4500105", [(0, 6), (1, 4)],
                   po_str="4500105", banner="PAYMENT REMINDER - 2ND NOTICE")),
    dict(file="06_bank_details_changed_cobalt.pdf", kind="edge", title="Edge 4 - bank details changed (fraud risk)",
         expected="ON_HOLD",
         story="Cobalt Logistics invoice matches its PO perfectly, but asks to pay a NEW bank account. This is the classic business-email-compromise pattern - perfect match, wrong destination.",
         inv=build("V003", "letter", "CLP-5521", "November 21, 2026", "PO-4500104", [(0, 1), (1, 1), (2, 1)],
                   po_str="Purchase Order 4500104", bank_last4="9917", bank_name="Meridian National Bank",
                   bank_notice=True)),
    dict(file="07_tax_inclusive_evergreen.pdf", kind="extra", title="Extra - tax-inclusive pricing",
         expected="APPROVED",
         story="Evergreen quotes unit prices INCLUDING 8.25% sales tax with no separate tax line. Naively every line looks 8% over PO price; the process must back the tax out first.",
         inv=build("V005", "letter", "EOS-3340", "November 19, 2026", "PO-4500106", [(0, 12), (1, 6)],
                   po_str="PO 4500106", tax_inclusive=True)),
    dict(file="08_price_variance_brightline.pdf", kind="extra", title="Extra - unit price above tolerance",
         expected="NEEDS_REVIEW",
         story="Brightline bills sensors at $34.10 against a PO price of $32.00 (+6.6%). Above the 2% tolerance, so it is routed to the PO owner with the exact variance.",
         inv=build("V002", "modern", "BL-78090", "11/22/2026", "PO-4500108", [(0, 200)], po_str="PO-4500108",
                   price_override={0: "34.10"})),
    dict(file="09_missing_fields_evergreen.pdf", kind="extra", title="Extra - missing invoice number and date",
         expected="REJECTED",
         story="Evergreen sent an invoice with no invoice number and no date. It cannot be posted or duplicate-checked, so it goes back to the vendor with a specific request.",
         inv=build("V005", "letter", None, None, "PO-4500109", [(0, 20), (1, 30)], po_str="PO 4500109",
                   omit_number=True, omit_date=True)),
]


def write_csv(path: Path, rows: list[dict]):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main():
    DATA.mkdir(exist_ok=True)
    SAMPLES.mkdir(exist_ok=True)

    write_csv(DATA / "vendors.csv", VENDORS)

    po_rows, line_rows, grn_rows = [], [], []
    for p in POS:
        lines = [dict(sku=s, description=d, qty=q, unit_price=money(pr), amount=money(Decimal(pr) * q))
                 for s, d, q, pr, _r in p["lines"]]
        sub, tax, total = totals(lines, p["tax_rate"])
        po_rows.append(dict(po_number=p["po_number"], vendor_id=p["vendor_id"], issue_date=p["issue_date"],
                            status=p["status"], currency="USD", tax_rate_pct=f"{p['tax_rate']:g}",
                            subtotal=str(sub), tax=str(tax), total=str(total), owner=p["owner"]))
        for i, (s, d, q, pr, rcv) in enumerate(p["lines"], start=1):
            line_rows.append(dict(po_number=p["po_number"], line_no=i, sku=s, description=d, qty=q,
                                  unit_price=str(money(pr)), amount=str(money(Decimal(pr) * q))))
            grn_rows.append(dict(po_number=p["po_number"], line_no=i, qty_received=rcv))
    write_csv(DATA / "purchase_orders.csv", po_rows)
    write_csv(DATA / "po_lines.csv", line_rows)
    write_csv(DATA / "goods_receipts.csv", grn_rows)
    (DATA / "invoice_history.json").write_text(json.dumps(HISTORY, indent=2))

    manifest = []
    for s in SAMPLES_SPEC:
        pdf = render_pdf(s["inv"])
        if s.get("scanned"):
            pdf = make_scanned(pdf)
        (SAMPLES / s["file"]).write_bytes(pdf)
        manifest.append(dict(file=s["file"], kind=s["kind"], title=s["title"], expected=s["expected"],
                             story=s["story"], scanned=bool(s.get("scanned"))))
        print(f"  wrote {s['file']:42s} total={s['inv']['total']}")
    (SAMPLES / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"Wrote data to {DATA} and {len(manifest)} samples to {SAMPLES}")


if __name__ == "__main__":
    main()
