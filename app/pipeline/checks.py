"""The deterministic AP control checks. Each check returns findings:

    severity: pass | info | review | hold | reject
    owner:    who has to act if it is not a pass
    action:   what they should do
    vendor_ask: what we need from the vendor (feeds the vendor email draft)
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from rapidfuzz import fuzz

from .. import config, db

R = config.RULES


def F(code, severity, title, detail="", owner=None, action=None, vendor_ask=None, stage=None) -> dict:
    return dict(code=code, severity=severity, title=title, detail=detail, owner=owner, action=action,
                vendor_ask=vendor_ask, stage=stage)


def usd(x) -> str:
    return "-" if x is None else f"${x:,.2f}"


# --------------------------------------------------------------------------
# 1. Validate the invoice on its own terms
# --------------------------------------------------------------------------
def validate(inv: dict) -> list[dict]:
    out = []
    tol = R["rounding_tolerance_abs"]

    missing = [label for key, label in [("invoice_number", "invoice number"), ("invoice_date", "invoice date"),
                                        ("total", "total amount")] if not inv.get(key)]
    if missing:
        out.append(F("MISSING_REQUIRED_FIELDS", "reject", f"Missing {', '.join(missing)}",
                     "An invoice without these cannot be posted to the ledger or checked for duplicates.",
                     owner="AP clerk", action="Return to vendor for a corrected invoice",
                     vendor_ask=f"Please re-issue the invoice showing the {' and '.join(missing)}."))
    else:
        out.append(F("REQUIRED_FIELDS", "pass", "Invoice number, date and total present"))

    items = inv.get("line_items") or []
    if not items:
        out.append(F("NO_LINE_ITEMS", "review", "No line items could be read",
                     "Cannot match quantities or prices to a PO without line items.",
                     owner="AP clerk", action="Key line items manually or request an itemised invoice"))

    guessed = [i + 1 for i, l in enumerate(items) if l.get("qty_inferred")]
    if guessed:
        out.append(F("QTY_RECOVERED", "info", f"Quantity not legible on line(s) {guessed} - derived from amount / unit price",
                     "OCR could not read the quantity; amount divided by unit price gives an exact whole number, so it was used."))

    bad_lines = [i + 1 for i, l in enumerate(items)
                 if abs(l["quantity"] * l["unit_price"] - l["amount"]) > max(0.05, abs(l["amount"]) * 0.002)]
    if bad_lines:
        out.append(F("LINE_MATH", "review", f"Line arithmetic wrong on line(s) {bad_lines}",
                     "Quantity x unit price does not equal the line amount.", owner="AP clerk",
                     action="Confirm with vendor which figure is correct",
                     vendor_ask=f"Line(s) {bad_lines}: quantity x unit price does not equal the amount shown."))

    lines_sum = round(sum(l["amount"] for l in items), 2)
    total, sub, tax = inv.get("total"), inv.get("subtotal"), inv.get("tax_amount")
    if inv.get("prices_include_tax"):
        if items and total is not None and abs(lines_sum - total) > tol:
            out.append(F("TOTAL_MISMATCH", "review", "Line items do not add up to the total",
                         f"Lines sum to {usd(lines_sum)}, invoice total is {usd(total)}.", owner="AP clerk",
                         action="Confirm the correct total with the vendor"))
        else:
            out.append(F("ARITHMETIC_OK", "pass", "Line items add up to the total (tax-inclusive prices)"))
    else:
        ok = True
        if sub is not None and items and abs(lines_sum - sub) > tol:
            ok = False
            out.append(F("SUBTOTAL_MISMATCH", "review", "Line items do not add up to the subtotal",
                         f"Lines sum to {usd(lines_sum)}, subtotal printed is {usd(sub)}.", owner="AP clerk",
                         action="Confirm the correct subtotal with the vendor"))
        base = sub if sub is not None else (lines_sum if items else None)
        if base is not None and total is not None and abs(base + (tax or 0) - total) > tol:
            ok = False
            out.append(F("TOTAL_MISMATCH", "review", "Subtotal + tax does not equal the total",
                         f"{usd(base)} + {usd(tax or 0)} = {usd(base + (tax or 0))}, but total is {usd(total)}.",
                         owner="AP clerk", action="Confirm the correct total with the vendor"))
        if ok and total is not None:
            out.append(F("ARITHMETIC_OK", "pass", "Lines, subtotal, tax and total are consistent"))

    today = config.as_of_date()
    if inv.get("invoice_date"):
        d = date.fromisoformat(inv["invoice_date"])
        if d > today + timedelta(days=1):
            out.append(F("FUTURE_DATED", "review", "Invoice is dated in the future", f"Invoice date {d}.",
                         owner="AP clerk", action="Confirm the date with the vendor"))
        elif (today - d).days > R["max_invoice_age_days"]:
            out.append(F("STALE_INVOICE", "review", f"Invoice is {(today - d).days} days old",
                         "Old invoices are a common duplicate / late-claim pattern.", owner="AP clerk",
                         action="Check whether this was already paid outside the system"))
        else:
            out.append(F("DATE_OK", "pass", f"Invoice date {d.strftime('%d %b %Y')} is current"))

    cur = inv.get("currency") or config.BASE_CURRENCY
    if cur != config.BASE_CURRENCY:
        out.append(F("FOREIGN_CURRENCY", "review", f"Invoice is in {cur}", "POs are issued in USD.",
                     owner="AP clerk", action="Apply FX policy before matching"))
    return out


# --------------------------------------------------------------------------
# 2. Vendor master check
# --------------------------------------------------------------------------
_SUFFIX = re.compile(r"\b(inc|llc|ltd|co|corp|corporation|company|limited)\b\.?", re.I)


def _norm_name(s: str) -> str:
    s = _SUFFIX.sub("", s or "")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def match_vendor(inv: dict) -> tuple[dict | None, dict, list[dict]]:
    findings = []
    name = inv.get("vendor_name") or ""
    tax_id = inv.get("vendor_tax_id")
    scored = []
    for v in db.MASTER.vendors.values():
        names = [v["name"]] + [a for a in v["aliases"].split("|") if a]
        score = max(fuzz.ratio(_norm_name(name), _norm_name(n)) for n in names) if name else 0
        scored.append((score, v))
    scored.sort(key=lambda t: -t[0])
    best_score, best = scored[0]
    by_tax = next((v for v in db.MASTER.vendors.values() if tax_id and v["tax_id"] == tax_id), None)

    info = {"name_on_invoice": name, "best_score": round(best_score), "method": None,
            "candidates": [{"vendor": v["name"], "score": round(s)} for s, v in scored[:3]]}

    vendor = None
    if by_tax and (by_tax is best or best_score < R["vendor_match_min_score"]):
        vendor, info["method"] = by_tax, "tax ID"
    elif best_score >= R["vendor_match_min_score"]:
        vendor, info["method"] = best, "name"
        if tax_id and best["tax_id"] != tax_id:
            findings.append(F("TAX_ID_MISMATCH", "review", "Tax ID on invoice differs from vendor master",
                              f"Invoice shows {tax_id}, master has {best['tax_id']}.", owner="Vendor master team",
                              action="Verify vendor identity before paying"))

    if not vendor:
        findings.append(F("UNKNOWN_VENDOR", "review", "Vendor not found in vendor master",
                          f"'{name}' does not match any approved vendor (best: {scored[0][1]['name']}, {round(best_score)}%).",
                          owner="Vendor master team", action="Onboard the vendor or identify the correct record"))
        return None, info, findings

    findings.append(F("VENDOR_MATCHED", "pass", f"Matched approved vendor {vendor['name']} ({vendor['vendor_id']})",
                      f"Matched by {info['method']}" + (f", name similarity {round(best_score)}%" if info["method"] == "name" else "")))
    if vendor["status"] != "active":
        findings.append(F("VENDOR_BLOCKED", "reject", f"Vendor status is '{vendor['status']}'",
                          "Payments to blocked vendors are not allowed.", owner="Vendor master team",
                          action="Do not pay; confirm vendor status with Procurement"))

    inv_acct = inv.get("bank_account_last4")
    if inv_acct and inv_acct != vendor["bank_account_last4"]:
        findings.append(F("BANK_DETAILS_CHANGED", "hold",
                          f"Remit-to bank account ****{inv_acct} does not match vendor master ****{vendor['bank_account_last4']}",
                          "Changed bank details on an invoice is the most common payment-fraud pattern (business email "
                          "compromise). The invoice itself may otherwise look perfect.",
                          owner="AP manager",
                          action=f"Call {vendor['name']} on the number in the vendor master ({vendor['phone']}), "
                                 "NOT the number on the invoice, to verify. Update master only via the vendor-change process."))
    elif inv.get("bank_change_notice"):
        findings.append(F("BANK_CHANGE_NOTICE", "hold", "Invoice announces new banking details",
                          "Even though the account shown matches, a bank-change request must be verified out of band.",
                          owner="AP manager", action=f"Verify with {vendor['name']} on {vendor['phone']}"))
    elif inv_acct:
        findings.append(F("BANK_OK", "pass", f"Remit-to account ****{inv_acct} matches vendor master"))
    return vendor, info, findings


# --------------------------------------------------------------------------
# 3. Duplicate detection
# --------------------------------------------------------------------------
def check_duplicates(inv: dict, vendor: dict, file_hash: str, run_id: str) -> tuple[list[dict], list[dict]]:
    findings, hits = [], []
    live = ",".join("?" * len(db.LIVE_STATUSES))

    same_file = db.query(f"SELECT * FROM ledger_invoices WHERE file_hash=? AND status IN ({live})"
                         " AND (run_id IS NULL OR run_id != ?)", (file_hash, *db.LIVE_STATUSES, run_id))
    norm = db.normalize_invoice_number(inv.get("invoice_number"))
    same_number = db.query(f"SELECT * FROM ledger_invoices WHERE vendor_id=? AND invoice_number_norm=? AND status IN ({live})"
                           " AND (run_id IS NULL OR run_id != ?)", (vendor["vendor_id"], norm, *db.LIVE_STATUSES, run_id)) if norm else []

    if same_file:
        h = same_file[0]
        hits.append(h)
        findings.append(F("DUPLICATE_FILE", "reject", "This exact file was already processed",
                          f"Identical document to invoice {h['invoice_number']} ({h['status']}).", owner="AP clerk",
                          action="Discard - already in the ledger"))
    elif same_number:
        h = same_number[0]
        hits.append(h)
        exact = (h["invoice_number"] or "").upper() == (inv.get("invoice_number") or "").upper()
        findings.append(F("DUPLICATE_INVOICE", "reject",
                          f"Duplicate of invoice {h['invoice_number']} already {h['status'].lower()}",
                          ("Same vendor and invoice number" if exact else
                           f"'{inv.get('invoice_number')}' is the same number as '{h['invoice_number']}' once formatting "
                           "and leading zeros are removed") +
                          f"; original dated {h['invoice_date']} for {usd(h['total'])}.",
                          owner="AP clerk", action="Reject; do not pay twice",
                          vendor_ask=f"Invoice {inv.get('invoice_number')} duplicates invoice {h['invoice_number']} which is "
                                     f"already {'paid' if h['status'] == 'PAID' else 'approved for payment'}. No further action needed."))
    else:
        # same amount from the same vendor within a short window, different number
        if inv.get("total") and inv.get("invoice_date"):
            d = date.fromisoformat(inv["invoice_date"])
            w = R["possible_duplicate_window_days"]
            near = db.query(f"SELECT * FROM ledger_invoices WHERE vendor_id=? AND ABS(total-?)<0.01 AND status IN ({live})"
                            " AND invoice_date BETWEEN ? AND ? AND (run_id IS NULL OR run_id != ?)",
                            (vendor["vendor_id"], inv["total"], *db.LIVE_STATUSES,
                             (d - timedelta(days=w)).isoformat(), (d + timedelta(days=w)).isoformat(), run_id))
            if near:
                h = near[0]
                hits.append(h)
                findings.append(F("POSSIBLE_DUPLICATE", "review", "Possible duplicate: same vendor and amount",
                                  f"Invoice {h['invoice_number']} for {usd(h['total'])} on {h['invoice_date']} has a "
                                  "different number but identical amount within "
                                  f"{w} days.", owner="AP clerk", action="Compare both documents before paying"))
        if not hits:
            findings.append(F("NO_DUPLICATE", "pass", "No duplicate found",
                              "Checked exact file, normalised invoice number, and same-amount-within-"
                              f"{R['possible_duplicate_window_days']}-days for this vendor."))
    return findings, hits


# --------------------------------------------------------------------------
# 4. PO matching (explicit reference or inference)
# --------------------------------------------------------------------------
def _line_similarity(il: dict, pl: dict) -> float:
    if il.get("sku") and il["sku"].upper() == pl["sku"].upper():
        return 1.0
    s = fuzz.token_set_ratio(il.get("description", "").lower(), pl["description"].lower())
    # OCR may drop spaces - compare compacted strings too
    s2 = fuzz.partial_ratio(re.sub(r"\W", "", il.get("description", "").lower()),
                            re.sub(r"\W", "", pl["description"].lower()))
    s = max(s, s2)
    return s / 100 if s >= R["line_match_min_score"] else 0.0


def map_lines(inv: dict, po: dict) -> list[tuple[dict, dict | None, float]]:
    used, out = set(), []
    for il in inv.get("line_items") or []:
        best, best_s = None, 0.0
        for pl in po["lines"]:
            if pl["line_no"] in used:
                continue
            s = _line_similarity(il, pl)
            if s > best_s:
                best, best_s = pl, s
        if best:
            used.add(best["line_no"])
        out.append((il, best, best_s))
    return out


def _score_po(inv: dict, po: dict, run_id: str) -> dict:
    mapped = map_lines(inv, po)
    n = max(1, len(mapped))
    coverage = sum(s for _, _, s in mapped) / n
    qty_fit = sum(1 for il, pl, s in mapped
                  if pl and il["quantity"] <= pl["qty"] - db.invoiced_qty(po["po_number"], pl["line_no"], run_id) + 1e-9) / n
    remaining = sum((pl["qty"] - db.invoiced_qty(po["po_number"], pl["line_no"], run_id)) * pl["unit_price"] for pl in po["lines"])
    inv_sub = sum(il["amount"] for il in inv.get("line_items") or [])
    if inv.get("prices_include_tax"):
        inv_sub = inv_sub / (1 + po["tax_rate_pct"] / 100)
    amount = 1 - min(1.0, abs(inv_sub - remaining) / max(remaining, 1.0))
    score = 0.6 * coverage + 0.25 * qty_fit + 0.15 * amount
    return {"po_number": po["po_number"], "score": round(score, 3), "line_match": round(coverage, 2),
            "qty_fit": round(qty_fit, 2), "amount_fit": round(amount, 2), "po_total": po["total"],
            "remaining_value": round(remaining, 2)}


def match_po(inv: dict, vendor: dict, run_id: str) -> tuple[dict | None, dict, list[dict]]:
    findings = []
    ref = inv.get("po_reference")
    info = {"reference_on_invoice": ref, "method": None, "confidence": None, "candidates": []}

    if ref:
        digits = re.sub(r"\D", "", ref)
        po = db.MASTER.pos.get(f"PO-{digits}")
        if po and po["vendor_id"] == vendor["vendor_id"]:
            info.update(method="explicit", confidence=1.0)
            findings.append(F("PO_FOUND", "pass", f"PO reference '{ref}' found: {po['po_number']}",
                              f"Issued {po['issue_date']} to {vendor['name']}, owner {po['owner']}."))
            if po["status"] != "open":
                findings.append(F("PO_NOT_OPEN", "reject", f"{po['po_number']} is {po['status']}",
                                  "Invoices cannot be booked against a closed PO.", owner="Procurement",
                                  action="Confirm whether a new PO is needed",
                                  vendor_ask=f"{po['po_number']} is closed; please confirm the correct PO."))
            return po, info, findings
        if po:
            findings.append(F("PO_VENDOR_MISMATCH", "review", f"{po['po_number']} belongs to a different vendor",
                              f"PO was issued to {db.MASTER.vendors[po['vendor_id']]['name']}.", owner="AP clerk",
                              action="Confirm the correct PO with the vendor"))
        else:
            findings.append(F("PO_NOT_FOUND", "info", f"PO reference '{ref}' not found in the PO system",
                              "Trying to infer the PO from the vendor's open POs instead."))
    else:
        findings.append(F("PO_MISSING", "info", "No PO number on the invoice",
                          "Inferring the PO from this vendor's open POs using line items, quantities and amount."))

    open_pos = [p for p in db.MASTER.pos.values() if p["vendor_id"] == vendor["vendor_id"] and p["status"] == "open"]
    cands = sorted((_score_po(inv, p, run_id) for p in open_pos), key=lambda c: -c["score"])
    info["candidates"] = cands
    if not cands:
        findings.append(F("NO_OPEN_PO", "review", f"{vendor['name']} has no open POs",
                          "Non-PO invoice - needs a budget owner to approve.", owner="Procurement",
                          action="Raise a retrospective PO or route for non-PO approval",
                          vendor_ask="Please quote our purchase order number on all invoices."))
        return None, info, findings

    top = cands[0]
    margin = top["score"] - (cands[1]["score"] if len(cands) > 1 else 0)
    info.update(confidence=top["score"], margin=round(margin, 3))
    if top["score"] >= R["po_inference_min_confidence"] and margin >= R["po_inference_min_margin"]:
        po = db.MASTER.pos[top["po_number"]]
        info["method"] = "inferred"
        findings.append(F("PO_INFERRED", "info", f"PO inferred: {po['po_number']} ({top['score']:.0%} confidence)",
                          f"Best of {len(cands)} open POs for this vendor; next best scored {top['score'] - margin:.0%}. "
                          f"Line match {top['line_match']:.0%}, quantity fit {top['qty_fit']:.0%}, amount fit {top['amount_fit']:.0%}.",
                          vendor_ask="Please quote our purchase order number on future invoices."))
        return po, info, findings

    # the items clearly belong to a PO, it just has nothing left to bill -> that is over-billing, say so
    by_items = max(cands, key=lambda c: (c["line_match"], c["score"]))
    if by_items["line_match"] >= 0.9 and by_items["qty_fit"] < 1:
        findings.append(F("OVER_BILLED", "review",
                          f"Items match {by_items['po_number']}, but it has no remaining quantity for them",
                          f"The billed items are on {by_items['po_number']} (line match {by_items['line_match']:.0%}), "
                          f"but the quantities exceed what is left on it (remaining value {usd(by_items['remaining_value'])}). "
                          "Likely billing beyond the PO, or a missing change order.",
                          owner=db.MASTER.pos[by_items["po_number"]]["owner"],
                          action="Confirm whether more was ordered; otherwise reject the excess",
                          vendor_ask=f"The items on this invoice match our PO {by_items['po_number']}, which is already fully invoiced. "
                                     "Please confirm the purchase order for this delivery."))
        info["method"] = None
        return None, info, findings
    findings.append(F("PO_AMBIGUOUS", "review", "Could not determine the PO with confidence",
                      f"Top candidate {top['po_number']} scored {top['score']:.0%} (margin {margin:.0%}).",
                      owner="AP clerk", action="Select the PO manually from the candidates",
                      vendor_ask="Please confirm which purchase order this invoice relates to."))
    return None, info, findings


# --------------------------------------------------------------------------
# 5. Line reconciliation - 3-way match (PO price, received qty, prior billing)
# --------------------------------------------------------------------------
def reconcile(inv: dict, po: dict, run_id: str) -> tuple[list[dict], list[dict], dict]:
    findings, rows = [], []
    rate = po["tax_rate_pct"]
    incl = bool(inv.get("prices_include_tax"))
    tol_pct = R["price_tolerance_pct"]
    expected_sub = 0.0
    po_owner = po["owner"]

    if incl:
        findings.append(F("TAX_INCLUSIVE", "info", f"Prices include tax - backed out {rate:g}% before comparing to PO",
                          "Without this step every line would look ~8% over the PO price."))

    for il, pl, sim in map_lines(inv, po):
        unit = il["unit_price"] / (1 + rate / 100) if incl else il["unit_price"]
        row = {"description": il["description"], "sku": il.get("sku"), "inv_qty": il["quantity"],
               "inv_unit": round(unit, 4), "po_line": None, "status": "ok", "notes": []}
        if not pl:
            row["status"] = "review"
            row["notes"].append("Not on PO")
            findings.append(F("LINE_NOT_ON_PO", "review", f"'{il['description']}' is not on {po['po_number']}",
                              "Billed item does not correspond to any PO line.", owner=po_owner,
                              action="Confirm the item was ordered; amend PO if so",
                              vendor_ask=f"'{il['description']}' is not on our PO {po['po_number']}."))
            rows.append(row)
            continue

        prev = db.invoiced_qty(po["po_number"], pl["line_no"], run_id)
        open_qty = pl["qty"] - prev
        billable = pl["qty_received"] - prev
        var_pct = (unit - pl["unit_price"]) / pl["unit_price"] * 100
        row.update(po_line=pl["line_no"], po_desc=pl["description"], po_qty=pl["qty"], po_unit=pl["unit_price"],
                   received=pl["qty_received"], prev_invoiced=prev, open_qty=open_qty, price_var_pct=round(var_pct, 2),
                   match_score=round(sim, 2))
        expected_sub += pl["unit_price"] * il["quantity"]

        if var_pct > tol_pct:
            over = (unit - pl["unit_price"]) * il["quantity"]
            row["status"] = "review"
            row["notes"].append(f"Price +{var_pct:.1f}%")
            findings.append(F("PRICE_VARIANCE", "review",
                              f"Line {pl['line_no']}: unit price {var_pct:+.1f}% vs PO (tolerance {tol_pct:g}%)",
                              f"Invoiced {usd(unit)} vs PO {usd(pl['unit_price'])} x {il['quantity']:g} = {usd(over)} over PO before tax.",
                              owner=po_owner, action="Approve the price change (amend PO) or request a credit note",
                              vendor_ask=f"'{pl['description']}' is invoiced at {usd(unit)} but our PO {po['po_number']} price is "
                                         f"{usd(pl['unit_price'])}. Please issue a credit note for {usd(over)} (plus tax) or a corrected invoice."))
        elif var_pct < -0.05:
            row["notes"].append(f"Price {var_pct:.1f}% (favourable)")
        elif abs(var_pct) > 0.05:
            row["notes"].append(f"Price {var_pct:+.2f}% (within tolerance)")

        if il["quantity"] > open_qty + 1e-9:
            row["status"] = "review"
            row["notes"].append("Exceeds PO balance")
            prev_list = ", ".join(f"{i['invoice_number']} ({i['status'].lower()})" for i in db.po_invoices(po["po_number"])
                                  if i["status"] in db.CONSUMING_STATUSES and i["run_id"] != run_id)
            findings.append(F("OVER_BILLED", "review",
                              f"Line {pl['line_no']}: billing {il['quantity']:g} but only {max(open_qty, 0):g} left on the PO",
                              f"PO ordered {pl['qty']:g}; {prev:g} already invoiced" + (f" ({prev_list})" if prev_list else "") +
                              ". The vendor is billing beyond the PO.", owner=po_owner,
                              action="Reject the excess or raise a change order if more was genuinely ordered",
                              vendor_ask=f"PO {po['po_number']} line {pl['line_no']} ({pl['description']}) has {max(open_qty, 0):g} units "
                                         f"remaining but this invoice bills {il['quantity']:g}. Please send a credit note or confirm the order reference."))
        elif il["quantity"] > billable + 1e-9:
            row["status"] = "hold" if row["status"] == "ok" else row["status"]
            row["notes"].append("Not yet received")
            findings.append(F("NOT_RECEIVED", "hold",
                              f"Line {pl['line_no']}: billing {il['quantity']:g} but only {max(billable, 0):g} received and not yet invoiced",
                              "3-way match: we only pay for goods that have been received.", owner="Receiving / warehouse",
                              action="Hold until the goods receipt is posted, then re-run"))
        rows.append(row)

    # totals: what should this invoice be, priced at PO terms?
    expected_total = round(expected_sub * (1 + rate / 100), 2)
    inv_total = inv.get("total") or 0.0
    diff = round(inv_total - expected_total, 2)
    totals = {"expected_subtotal": round(expected_sub, 2), "expected_total": expected_total, "invoice_total": inv_total,
              "difference": diff, "tax_rate_pct": rate}
    if not inv.get("prices_include_tax") and inv.get("tax_amount") is not None:
        base = inv.get("subtotal") or sum(l["amount"] for l in inv.get("line_items") or [])
        exp_tax = round(base * rate / 100, 2)
        if abs(exp_tax - inv["tax_amount"]) > R["rounding_tolerance_abs"]:
            findings.append(F("TAX_MISMATCH", "review", f"Tax charged {usd(inv['tax_amount'])}, expected {usd(exp_tax)} at {rate:g}%",
                              "Tax rate differs from the rate on the PO.", owner="Tax team",
                              action="Confirm tax treatment", vendor_ask=f"Please confirm the tax rate; our PO is taxed at {rate:g}%."))

    has_line_issue = any(f["severity"] in ("review", "hold") for f in findings)
    tol_abs = max(R["rounding_tolerance_abs"], expected_total * R["total_tolerance_pct"] / 100)
    if not has_line_issue:
        if abs(diff) <= tol_abs:
            findings.append(F("THREE_WAY_MATCH", "pass",
                              f"3-way match: price, quantity received and amount agree with {po['po_number']}",
                              f"Expected {usd(expected_total)}, invoiced {usd(inv_total)}"
                              + (f" (difference {usd(diff)}, within tolerance)" if abs(diff) >= 0.01 else "") + "."))
        else:
            findings.append(F("TOTAL_VARIANCE", "review", f"Invoice total differs from PO-priced total by {usd(diff)}",
                              f"Expected {usd(expected_total)}, invoiced {usd(inv_total)}.", owner=po_owner,
                              action="Review charges not explained by line items"))
    return rows, findings, totals
