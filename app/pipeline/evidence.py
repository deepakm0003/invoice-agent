"""Evidence: find WHERE on the page each extracted value was printed, so the
UI can draw a box around it. Every number the process acts on becomes
traceable to the exact spot on the document - and boxes turn amber/red when a
check fails on that value."""
from __future__ import annotations

import re
from datetime import date

MASK = re.compile(r"[Xx*]{2,}")


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _money_norm(s: str) -> str:
    return re.sub(r"[\s$,]|USD", "", s or "")


def _union(ws: list[dict]) -> dict:
    return {"page": ws[0]["p"], "box": [min(w["x0"] for w in ws), min(w["y0"] for w in ws),
                                        max(w["x1"] for w in ws), max(w["y1"] for w in ws)]}


def _find_phrase(words, target: str, used: set, last=False):
    """Consecutive words whose letters/digits spell the target (handles OCR
    boxes that merge several words, too)."""
    t = _compact(target)
    if len(t) < 3:
        return None
    hits = []
    for i in range(len(words)):
        if i in used:
            continue
        acc, idx = "", []
        for j in range(i, min(i + 10, len(words))):
            if words[j]["p"] != words[i]["p"]:
                break
            acc += _compact(words[j]["t"])
            idx.append(j)
            if acc == t or (j == i and t in acc and len(t) >= 5):
                hits.append(idx[:])
                break
            if not t.startswith(acc):
                break
    if not hits:
        return None
    idx = hits[-1] if last else hits[0]
    return idx


def _find_money(words, value: float, used: set, last=False):
    if value is None:
        return None
    pat = re.compile(r"(?<![\d.])" + re.escape(f"{value:.2f}") + r"(?!\d)")
    hits = [i for i, w in enumerate(words) if i not in used and pat.search(_money_norm(w["t"]))]
    if not hits:
        return None
    if last:
        return [hits[-1]]
    # same value twice on one row (qty 1: rate == amount) -> the amount column is the rightmost
    first = words[hits[0]]
    row = [i for i in hits if words[i]["p"] == first["p"] and abs(words[i]["y0"] - first["y0"]) < 0.006]
    return [max(row, key=lambda i: words[i]["x0"])]


def _find_last4(words, last4: str, used: set):
    for i, w in enumerate(words):
        if i not in used and w["t"].endswith(last4) and MASK.search(w["t"]):
            return [i]
    for i, w in enumerate(words):
        if i not in used and w["t"] == last4 and i > 0 and re.search(r"ending|acct|account|#|no", words[i - 1]["t"], re.I):
            return [i]
    return None


def _date_variants(iso: str) -> list[str]:
    d = date.fromisoformat(iso)
    fmts = ["%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y", "%Y-%m-%d", "%d/%m/%Y", "%B %d %Y"]
    out = [d.strftime(f) for f in fmts]
    out += [s.replace(" 0", " ") for s in out] + [d.strftime("%m/%d/%Y").lstrip("0").replace("/0", "/")]
    return out


def locate(inv: dict, words: list[dict]) -> list[dict]:
    used: set = set()
    ev = []

    def add(field, label, value, idx):
        if idx:
            used.update(idx)
            ev.append({"field": field, "label": label, "value": value, **_union([words[i] for i in idx]), "tone": "neutral"})

    if inv.get("vendor_name"):
        add("vendor_name", "Vendor", inv["vendor_name"], _find_phrase(words, inv["vendor_name"], used))
    if inv.get("invoice_number"):
        add("invoice_number", "Invoice no.", inv["invoice_number"], _find_phrase(words, inv["invoice_number"], used))
    if inv.get("invoice_date"):
        for v in _date_variants(inv["invoice_date"]):
            idx = _find_phrase(words, v, used)
            if idx:
                add("invoice_date", "Date", inv["invoice_date"], idx)
                break
    if inv.get("po_reference"):
        digits = re.sub(r"\D", "", inv["po_reference"])
        idx = next(([i] for i, w in enumerate(words) if i not in used and re.search(r"(?<!\d)" + digits + r"(?!\d)", w["t"])), None)
        add("po_reference", "PO ref", inv["po_reference"], idx)
    if inv.get("vendor_tax_id"):
        add("vendor_tax_id", "Tax ID", inv["vendor_tax_id"], _find_phrase(words, inv["vendor_tax_id"], used))
    for i, l in enumerate(inv.get("line_items") or []):
        add(f"line:{i}", f"Line {i + 1}", l["amount"], _find_money(words, l["amount"], used))
    if inv.get("tax_amount"):
        add("tax_amount", "Tax", inv["tax_amount"], _find_money(words, inv["tax_amount"], used, last=True))
    if inv.get("total") is not None:
        add("total", "Total", inv["total"], _find_money(words, inv["total"], used, last=True))
    if inv.get("bank_account_last4"):
        add("bank", "Bank acct", inv["bank_account_last4"], _find_last4(words, inv["bank_account_last4"], used))
    return ev


TONE_FOR = {
    "BANK_DETAILS_CHANGED": ("bank", "hold"), "BANK_CHANGE_NOTICE": ("bank", "hold"),
    "DUPLICATE_INVOICE": ("invoice_number", "reject"), "DUPLICATE_FILE": ("invoice_number", "reject"),
    "POSSIBLE_DUPLICATE": ("total", "review"), "TOTAL_MISMATCH": ("total", "review"), "SUBTOTAL_MISMATCH": ("total", "review"),
    "TOTAL_VARIANCE": ("total", "review"), "TAX_MISMATCH": ("tax_amount", "review"), "TAX_ID_MISMATCH": ("vendor_tax_id", "review"),
    "UNKNOWN_VENDOR": ("vendor_name", "review"), "VENDOR_BLOCKED": ("vendor_name", "reject"),
    "PO_VENDOR_MISMATCH": ("po_reference", "review"), "PO_NOT_OPEN": ("po_reference", "reject"),
    "FUTURE_DATED": ("invoice_date", "review"), "STALE_INVOICE": ("invoice_date", "review"),
    "ABOVE_APPROVAL_LIMIT": ("total", "review"),
}
RANK = {"neutral": 0, "ok": 1, "review": 2, "hold": 3, "reject": 4}


def apply_tones(ev: list[dict], findings: list[dict], recon_rows: list[dict] | None, decision: str) -> list[dict]:
    for e in ev:
        e["tone"] = "ok" if decision == "APPROVED" else "neutral"
        e["why"] = None

    def mark(field, tone, why):
        for e in ev:
            if e["field"] == field and RANK[tone] >= RANK[e["tone"]]:
                e["tone"], e["why"] = tone, why

    for f in findings:
        if f["code"] in TONE_FOR:
            field, tone = TONE_FOR[f["code"]]
            mark(field, tone, f["title"])
    for i, r in enumerate(recon_rows or []):
        if r.get("status") in ("review", "hold"):
            mark(f"line:{i}", r["status"], ", ".join(r.get("notes") or []))
    return ev
