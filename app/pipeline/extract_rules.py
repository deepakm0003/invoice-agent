"""Deterministic field extraction from invoice text (text layer or OCR).

Built to tolerate the variation real vendors produce: different labels
("Invoice No" / "Bill No." / "Reference"), date formats, $ signs or not,
part numbers in their own column or inside the description, and OCR output
that drops spaces ("TotalDue", "November15,2026").
"""
from __future__ import annotations

import re
from datetime import datetime

AMT = r"(?:USD|US\$)?\s*\$?\s*(\d{1,3}(?:,\d{3})+(?:\.\d{2})|\d+\.\d{2})"
DATE_PATTERNS = [
    (r"\d{4}-\d{2}-\d{2}", ["%Y-%m-%d"]),
    (r"\d{1,2}/\d{1,2}/\d{4}", ["%m/%d/%Y"]),
    (r"[A-Za-z]{3,9}\.?\s*\d{1,2},?\s*\d{4}", ["%B %d %Y", "%b %d %Y"]),
    (r"\d{1,2}\s*[A-Za-z]{3,9}\.?,?\s*\d{4}", ["%d %b %Y", "%d %B %Y"]),
]
SKU_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")


def money(s: str | None) -> float | None:
    if s is None:
        return None
    try:
        return round(float(s.replace(",", "").replace("$", "").strip()), 2)
    except ValueError:
        return None


def parse_date(s: str) -> str | None:
    s = s.strip()
    # put spaces back where OCR removed them: "November15,2026" -> "November 15 2026"
    norm = re.sub(r"([A-Za-z])(\d)", r"\1 \2", s)
    norm = re.sub(r"(\d)([A-Za-z])", r"\1 \2", norm)
    norm = re.sub(r"[,.]", " ", norm)
    norm = re.sub(r"\s+", " ", norm).strip()
    for _pat, fmts in DATE_PATTERNS:
        for f in fmts:
            for candidate in (s, norm):
                try:
                    return datetime.strptime(candidate, f).date().isoformat()
                except ValueError:
                    pass
    return None


def find_date_after(label_re: str, text: str) -> str | None:
    for pat, _ in DATE_PATTERNS:
        m = re.search(label_re + r"\s*[:.]?\s*(" + pat + ")", text, re.I | re.M)
        if m:
            d = parse_date(m.group(1))
            if d:
                return d
    return None


def last_amount(line: str) -> float | None:
    found = re.findall(AMT, line)
    return money(found[-1]) if found else None


def line_value(lines: list[str], label_re: str, exclude_re: str | None = None) -> float | None:
    """Amount on the last line starting with the label (totals sit at the bottom)."""
    val = None
    for ln in lines:
        s = ln.strip()
        if re.match(label_re, s, re.I) and not (exclude_re and re.search(exclude_re, s, re.I)):
            v = last_amount(s)
            if v is not None:
                val = v
    return val


def extract(text: str) -> dict:
    lines = [l for l in text.splitlines() if l.strip()]
    out: dict = {}

    # vendor name: the letterhead is the first line; strip the document title
    header = lines[0] if lines else ""
    header = re.sub(r"\b(TAX\s*INVOICE|INVOICE)\b", "", header, flags=re.I).strip(" -|")
    out["vendor_name"] = header or None

    m = re.search(r"(?:EIN|Federal\s*Tax\s*ID|Tax\s*ID)\s*[:#]?\s*(\d{2}-\d{7})", text, re.I)
    out["vendor_tax_id"] = m.group(1) if m else None

    # invoice number
    num = None
    ID = r"((?=[A-Za-z0-9\-/]*\d)[A-Za-z0-9][A-Za-z0-9\-/]{2,})"  # an id must contain a digit ('with' is not an id)
    for pat in [r"invoice\s*(?:no\.?|number|#)\s*[:.#]?\s*" + ID,
                r"bill\s*no\.?\s*[:#]?\s*" + ID,
                r"^\s*reference\s*[:#]?\s*" + ID,
                r"inv\s*(?:no|#)\.?\s*[:#]?\s*" + ID]:
        m = re.search(pat, text, re.I | re.M)
        if m:
            num = m.group(1).strip()
            break
    out["invoice_number"] = num

    out["invoice_date"] = (find_date_after(r"invoice\s*date", text)
                           or find_date_after(r"date\s*of\s*issue", text)
                           or find_date_after(r"bill\s*date", text)
                           or find_date_after(r"^\s*date", text))
    out["due_date"] = find_date_after(r"due\s*date", text)

    m = re.search(r"\b(?:p\.?o\.?\s*(?:number|no\.?|#)?|purchase\s*order(?:\s*(?:number|no\.?|#))?|customer\s*po|your\s*reference)"
                  r"\s*[:#.]?\s*(?:p\.?o\.?|purchase\s*order)?[-\s#:]*(\d{6,8})\b", text, re.I)
    out["po_reference"] = m.group(1) if m else None

    out["currency"] = "USD" if re.search(r"USD|\$", text) else None

    out["subtotal"] = line_value(lines, r"(sub\s*-?\s*total|net\s*amount)")
    out["tax_amount"] = line_value(lines, r"(sales\s*tax|tax\s*@|tax\s*:|tax\b|vat\b|gst\b)", exclude_re=r"tax\s*id")
    out["total"] = (line_value(lines, r"(total\s*due|amount\s*due|balance\s*due|invoice\s*total|grand\s*total)")
                    or line_value(lines, r"total\b", exclude_re=r"sub\s*total"))

    m = re.search(r"(?:tax[^\n%]{0,12}?(\d{1,2}(?:\.\d{1,3})?)\s*%)|(?:(\d{1,2}(?:\.\d{1,3})?)\s*%[^\n]{0,20}tax)", text, re.I)
    out["tax_rate_pct"] = float(m.group(1) or m.group(2)) if m else None
    out["prices_include_tax"] = bool(re.search(
        r"(inclusive\s*of[^\n]{0,30}tax|prices?\s*include[^\n]{0,30}tax|tax\s*incl|incl\.?\s*tax)", text, re.I))

    m = re.search(r"(?:account|acct)\s*(?:no\.?|number|#)?\s*[:#]?\s*(?:ending\s*)?[Xx*\s]*(\d{4})\b", text, re.I)
    out["bank_account_last4"] = m.group(1) if m else None
    out["bank_change_notice"] = bool(re.search(
        r"new\s*bank(?:ing)?\s*details|changed?\s*(?:our\s*)?bank|updated?\s*(?:bank|remittance)|new\s*remit", text, re.I))

    out["line_items"] = _line_items(lines)
    return out


NUM_TOKEN = re.compile(r"^\d{1,3}(?:,\d{3})*(?:\.\d{1,4})?$|^\d+(?:\.\d{1,4})?$")
CURRENCY = re.compile(r"US\$|(?<![A-Za-z])(?:USD|EUR|GBP|INR|Rs\.?)(?![A-Za-z])|[$€£₹]")


def _parse_line(ln: str):
    """Find (description, qty, unit, amount) in a table row, whatever the column
    order ('Qty Price Total' or 'Price Qty Total'), with or without currency
    symbols, and with an optional trailing tax-% column. The row is accepted
    only if qty x unit = amount - that is what separates real line items from
    addresses, phone numbers and totals rows."""
    tokens = CURRENCY.sub(" ", ln).split()
    tail = []
    for t in reversed(tokens):
        if NUM_TOKEN.match(t) or re.fullmatch(r"\d{1,2}(?:\.\d+)?%", t):
            tail.append(t)
            if len(tail) == 4:
                break
        else:
            break
    tail.reverse()
    nums = [t for t in tail if not t.endswith("%")]
    if len(tokens) <= len(tail):
        return None
    if len(nums) == 2 and all("." in t for t in nums):
        # OCR often drops a lone single-digit quantity ("5"). If amount is an
        # exact whole multiple of the unit price, recover the quantity and say so.
        unit, amt = money(nums[0]), money(nums[1])
        if unit and amt and amt >= unit:
            q = amt / unit
            if abs(q - round(q)) < 0.001 and 1 <= round(q) <= 10000:
                desc = " ".join(tokens[:len(tokens) - len(tail)])
                return desc, float(round(q)), unit, amt, True
        return None
    if len(nums) < 3:
        return None
    ra, rb = nums[-3], nums[-2]
    a, b, amt = (money(x) for x in nums[-3:])
    if not a or not b or not amt or "." not in nums[-1]:
        return None
    if abs(a * b - amt) > max(0.05, amt * 0.002):
        return None
    # which of the two is the quantity? the one written without decimals,
    # else the whole number, else assume the usual 'Qty  Price' order
    if ("." in ra) != ("." in rb):
        qty, unit = (a, b) if "." not in ra else (b, a)
    elif float(a).is_integer() != float(b).is_integer():
        qty, unit = (a, b) if float(a).is_integer() else (b, a)
    else:
        qty, unit = a, b
    desc = " ".join(tokens[:len(tokens) - len(tail)] + nums[:-3])
    return desc, qty, unit, amt, False


def _line_items(lines: list[str]) -> list[dict]:
    items = []
    for ln in lines:
        parsed = _parse_line(ln.strip())
        if not parsed:
            continue
        desc, qty, unit, amt, qty_inferred = parsed
        desc = desc.strip(" -|")
        if not re.search(r"[A-Za-z]", desc) or re.match(r"(sub\s*total|total|tax|amount|balance)", desc, re.I):
            continue
        sku = None
        pn = re.search(r"\(?\s*P/?N[:\s]*([A-Z0-9][A-Z0-9\-]+)\s*\)?", desc)
        if pn:
            sku = pn.group(1)
            desc = (desc[:pn.start()] + desc[pn.end():]).strip()
        else:
            first = desc.split(" ", 1)
            if SKU_RE.fullmatch(first[0]) and len(first) > 1:
                sku, desc = first[0], first[1]
        item = dict(sku=sku, description=desc, quantity=qty, unit_price=unit, amount=amt)
        if qty_inferred:
            item["qty_inferred"] = True
        items.append(item)
    return items
