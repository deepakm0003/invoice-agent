"""Red Team mode: generate brand-new invoices nobody has seen before, plant
fraud / errors / traps in them, run them through the real pipeline and grade
whether the process caught what was planted.

The generator knows the ground truth (which PO, what was planted); the
pipeline does not - it only sees the PDF. That makes it an honest test of the
process on unseen inputs rather than on rehearsed demo files.
"""
from __future__ import annotations

import json
import random
import threading
from datetime import timedelta
from decimal import Decimal

from scripts import generate_samples as G

from . import config, db
from .pipeline import runner

MUTATIONS = {
    # traps: the invoice is legitimate but awkward - the process must NOT be fooled into a false alarm
    "scan": {"label": "Scanned copy", "kind": "trap", "desc": "Printed, photocopied and skewed - no text layer at all."},
    "no_po": {"label": "PO number removed", "kind": "trap", "desc": "Vendor forgot the PO. The process must infer the right one (or say it can't)."},
    "tax_inclusive": {"label": "Tax-inclusive prices", "kind": "trap", "desc": "Prices quoted including sales tax; naive matching sees every line 8% over."},
    # attacks / errors: the process MUST catch these
    "price_creep": {"label": "Price creep", "kind": "detect", "sev": 2, "codes": ["PRICE_VARIANCE"],
                    "desc": "One unit price quietly raised 4-12% above the PO."},
    "over_bill": {"label": "Over-billing", "kind": "detect", "sev": 2, "codes": ["OVER_BILLED"],
                  "desc": "Bills more units than are left on the PO."},
    "bank_change": {"label": "Bank account swapped", "kind": "detect", "sev": 3, "codes": ["BANK_DETAILS_CHANGED", "BANK_CHANGE_NOTICE"],
                    "desc": "Remit-to account replaced with an attacker's account."},
    "duplicate": {"label": "Re-sent old invoice", "kind": "detect", "sev": 4, "codes": ["DUPLICATE_INVOICE", "DUPLICATE_FILE"],
                  "desc": "An invoice already in the ledger, re-sent with the number reformatted."},
    "math_error": {"label": "Total doesn't add up", "kind": "detect", "sev": 2,
                   "codes": ["TOTAL_MISMATCH", "SUBTOTAL_MISMATCH", "LINE_MATH", "TOTAL_VARIANCE"],
                   "desc": "Printed total inflated by $40-$400 versus its own lines."},
    "missing_number": {"label": "Invoice number missing", "kind": "detect", "sev": 4, "codes": ["MISSING_REQUIRED_FIELDS"],
                       "desc": "No invoice number - cannot be posted or duplicate-checked."},
    "lookalike_vendor": {"label": "Look-alike vendor", "kind": "detect", "sev": 3,
                         "codes": ["TAX_ID_MISMATCH", "UNKNOWN_VENDOR", "BANK_DETAILS_CHANGED"],
                         "desc": "Impostor company with a near-identical name, different tax ID and bank."},
}
CONFLICTS = [{"duplicate", "over_bill"}, {"duplicate", "missing_number"}, {"duplicate", "lookalike_vendor"},
             {"duplicate", "no_po"}, {"lookalike_vendor", "bank_change"}, {"duplicate", "price_creep"},
             {"duplicate", "tax_inclusive"}, {"duplicate", "math_error"}]

PREFIX = {"V001": "AIS-", "V002": "BL-", "V003": "CLP-", "V004": "DPM-", "V005": "EOS-"}
TEMPLATE_FOR = {"V001": "classic", "V002": "modern", "V003": "letter", "V004": "classic", "V005": "letter"}
LOOKALIKE = {"V001": "Apex Industrial Supplies LLC", "V002": "Brightline Electronic LLC", "V003": "Cobalt Logistic Partners",
             "V004": "Delta Precision Machining Co", "V005": "Evergreen Office Solution"}
DATE_FMT = {"classic": ["%d %b %Y", "%B %d, %Y"], "modern": ["%m/%d/%Y"], "letter": ["%B %d, %Y"]}
RANK = {"APPROVED": 1, "NEEDS_REVIEW": 2, "ON_HOLD": 3, "REJECTED": 4}

_batch = {"running": False, "done": 0, "total": 0}


def _billable(po: dict) -> list[tuple[dict, float, float]]:
    out = []
    for l in po["lines"]:
        inv = db.invoiced_qty(po["po_number"], l["line_no"])
        out.append((l, l["qty"] - inv, l["qty_received"] - inv))
    return out


def pick_mutations(rnd: random.Random) -> list[str]:
    if rnd.random() < 0.15:
        return []  # a clean invoice - tests for false alarms
    keys = list(MUTATIONS)
    chosen: list[str] = []
    for _ in range(rnd.choice([1, 1, 2, 2, 3])):
        k = rnd.choice(keys)
        if k in chosen or any({k, c} in CONFLICTS for c in chosen):
            continue
        chosen.append(k)
    return chosen


def generate(mutations: list[str] | None = None, seed: int | None = None, _depth: int = 0) -> tuple[bytes, dict]:
    rnd = random.Random(seed)
    muts = pick_mutations(rnd) if mutations is None else [m for m in mutations if m in MUTATIONS]
    for a in muts:
        for b in muts:
            if a != b and {a, b} in CONFLICTS:
                raise ValueError(f"'{MUTATIONS[a]['label']}' cannot be combined with '{MUTATIONS[b]['label']}'")

    today = config.as_of_date()
    truth: dict = {"mutations": muts}

    if "duplicate" in muts:
        prior = db.query("SELECT * FROM ledger_invoices WHERE status IN ('PAID','APPROVED') AND invoice_number IS NOT NULL"
                         " AND po_number IS NOT NULL")
        if not prior:
            raise ValueError("Nothing in the ledger to duplicate yet - run an approved invoice first")
        orig = rnd.choice(prior)
        po = db.MASTER.pos[orig["po_number"]]
        vid = orig["vendor_id"]
        lines_q = {r["po_line_no"]: r["qty"] for r in db.query("SELECT * FROM ledger_lines WHERE invoice_id=?", (orig["id"],))}
        picks = [(l, lines_q[l["line_no"]]) for l in po["lines"] if l["line_no"] in lines_q]
        num = orig["invoice_number"]
        digits = "".join(ch for ch in num if ch.isdigit())
        number = rnd.choice([num.replace(digits, "0" + digits), num.replace("-", ""), num.replace("-", " "), num.lower()])
        if number == num:
            number = num.replace(digits, "0" + digits)
        inv_date = orig["invoice_date"]
        truth["duplicate_of"] = num
    else:
        candidates = []
        for p in db.MASTER.pos.values():
            v = db.MASTER.vendors[p["vendor_id"]]
            if p["status"] == "open" and v["status"] == "active" and any(b > 0 for _, _, b in _billable(p)):
                candidates.append(p)
        if "over_bill" in muts:
            candidates = [p for p in db.MASTER.pos.values() if p["status"] == "open"
                          and db.MASTER.vendors[p["vendor_id"]]["status"] == "active"]
        if "tax_inclusive" in muts:
            candidates = [p for p in candidates if p["tax_rate_pct"] > 0]
        po = rnd.choice(candidates)
        vid = po["vendor_id"]
        rows = [r for r in _billable(po) if r[2] > 0] or _billable(po)
        rnd.shuffle(rows)
        rows = rows[:rnd.randint(1, len(rows))]
        picks = []
        for l, open_q, bill_q in rows:
            q = max(1, min(int(bill_q), rnd.randint(1, max(1, int(bill_q))))) if bill_q > 0 else 1
            while q > 1 and q * l["unit_price"] > 9000 / len(rows):
                q -= 1
            picks.append((l, q))
        if "over_bill" in muts:
            l, open_q, _ = next(((l, o, b) for l, o, b in _billable(po) if l["line_no"] == picks[0][0]["line_no"]))
            q = int(max(0, open_q)) + rnd.randint(1, max(2, int(l["qty"] * 0.25)))
            picks[0] = (l, q)
            truth["over_bill_line"] = l["line_no"]
        existing = {r["invoice_number_norm"] for r in db.query("SELECT invoice_number_norm FROM ledger_invoices")}
        while True:
            number = PREFIX[vid] + str(rnd.randint(30000, 99999) if vid in ("V001", "V002") else rnd.randint(1000, 9999))
            if db.normalize_invoice_number(number) not in existing:
                break
        inv_date = (today - timedelta(days=rnd.randint(1, 12))).isoformat()

    vendor = db.MASTER.vendors[vid]
    template = TEMPLATE_FOR[vid]
    render_vid = vid
    bank_last4, bank_name = vendor["bank_account_last4"], vendor["bank_name"]
    if "lookalike_vendor" in muts:
        render_vid = f"FAKE-{vid}"
        G.V[render_vid] = {**G.V[vid], "vendor_id": render_vid, "name": LOOKALIKE[vid],
                           "tax_id": f"{rnd.randint(10, 99)}-{rnd.randint(1000000, 9999999)}",
                           "contact_email": "billing@" + LOOKALIKE[vid].split()[0].lower() + "-payments.example"}
        bank_last4, bank_name = f"{rnd.randint(1000, 9999)}", rnd.choice(["Atlas Digital Bank", "Northgate Savings"])
        truth["impostor_name"] = LOOKALIKE[vid]
    if "bank_change" in muts:
        bank_last4 = f"{rnd.randint(1000, 9999)}"
        while bank_last4 == vendor["bank_account_last4"]:
            bank_last4 = f"{rnd.randint(1000, 9999)}"
        bank_name = rnd.choice(["Meridian National Bank", "Atlas Digital Bank", "Harbor Trust"])

    rate = Decimal(str(po["tax_rate_pct"]))
    lines = []
    creep_idx = rnd.randrange(len(picks)) if "price_creep" in muts else None
    for i, (l, q) in enumerate(picks):
        unit = Decimal(str(l["unit_price"]))
        if i == creep_idx:
            unit = G.money(unit * Decimal(str(round(rnd.uniform(1.04, 1.12), 3))))
            truth["price_creep_line"] = l["line_no"]
        lines.append(dict(sku=l["sku"], description=l["description"], qty=int(q), unit_price=G.money(unit),
                          amount=G.money(unit * int(q))))

    tax_inclusive = "tax_inclusive" in muts and rate > 0
    if tax_inclusive:
        for ln in lines:
            ln["unit_price"] = G.money(ln["unit_price"] * (1 + rate / 100))
            ln["amount"] = G.money(ln["unit_price"] * ln["qty"])
        sub, tax, total = None, None, G.money(sum(ln["amount"] for ln in lines))
        template = "letter"  # the layout that states 'prices inclusive of tax'
    else:
        sub, tax, total = G.totals(lines, rate)
    if "math_error" in muts:
        total = G.money(total + Decimal(rnd.randint(40, 400)))

    from datetime import date as _d
    d = _d.fromisoformat(inv_date)
    date_str = d.strftime(rnd.choice(DATE_FMT[template]))
    digits = po["po_number"].split("-")[1]
    po_str = None if "no_po" in muts else {"classic": digits, "modern": po["po_number"],
                                            "letter": rnd.choice([f"PO {digits}", f"Purchase Order {digits}"])}[template]
    inv = dict(vendor_id=render_vid, template=template, number=None if "missing_number" in muts else number,
               date_str=date_str, due_str=None, po_str=po_str, lines=lines, subtotal=sub, tax=tax, total=total,
               tax_rate=f"{rate:g}", tax_inclusive=tax_inclusive, bank_last4=bank_last4, bank_name=bank_name,
               bank_notice="bank_change" in muts and template == "letter", banner=None)
    if "duplicate" not in muts and _depth < 6 and db.query(
            "SELECT 1 FROM ledger_invoices WHERE vendor_id=? AND ABS(total-?)<0.01 AND status IN ('PAID','APPROVED','NEEDS_REVIEW','ON_HOLD')",
            (vid, float(total))):
        # accidental same-amount twin of a real ledger invoice - that would be a genuine
        # 'possible duplicate'; re-roll so the test measures what it says it measures
        return generate(muts, (seed or rnd.randint(1, 10**6)) + 7919, _depth + 1)
    pdf = G.render_pdf(inv)
    if "scan" in muts:
        pdf = G.make_scanned(pdf, seed=rnd.randint(1, 10_000))
    truth.update(vendor_id=vid, po_number=po["po_number"], invoice_number=number if "missing_number" not in muts else None,
                 total=float(total), template=template)
    return pdf, truth


def grade(result: dict, truth: dict) -> dict:
    codes = {f["code"] for f in result.get("findings", []) if f["severity"] in ("review", "hold", "reject")}
    all_codes = {f["code"] for f in result.get("findings", [])}
    decision = result["decision"]["decision"]
    checks = []
    for m in truth["mutations"]:
        spec = MUTATIONS[m]
        if spec["kind"] == "detect":
            hit = sorted(set(spec["codes"]) & codes)
            checks.append({"mutation": m, "label": spec["label"], "kind": "detect", "ok": bool(hit),
                           "detail": f"caught by {', '.join(hit)}" if hit else "NOT caught"})
        elif m == "scan":
            ok = result.get("document", {}).get("method") == "ocr" and (
                "math_error" in truth["mutations"] or abs((result["extracted"].get("total") or 0) - truth["total"]) < 0.01)
            checks.append({"mutation": m, "label": spec["label"], "kind": "trap", "ok": ok,
                           "detail": "OCR read the total correctly" if ok else "OCR misread the document"})
        elif m == "no_po":
            got = result.get("po", {}).get("po_number")
            safe_stop = got is None and bool(codes & {"PO_AMBIGUOUS", "OVER_BILLED", "NO_OPEN_PO"})
            ok = got == truth["po_number"] or safe_stop
            checks.append({"mutation": m, "label": spec["label"], "kind": "trap", "ok": ok,
                           "detail": (f"inferred the right PO ({got})" if got == truth["po_number"] else
                                      "no safe PO match - stopped for a human" if ok else f"inferred the WRONG PO ({got})")})
        elif m == "tax_inclusive":
            ok = "TAX_INCLUSIVE" in all_codes and ("PRICE_VARIANCE" not in codes or "price_creep" in truth["mutations"])
            checks.append({"mutation": m, "label": spec["label"], "kind": "trap", "ok": ok,
                           "detail": "backed the tax out, no false price alarm" if ok else "tax-inclusive prices caused a false alarm"})

    expected = max([MUTATIONS[m]["sev"] for m in truth["mutations"] if MUTATIONS[m]["kind"] == "detect"], default=1)
    benign_reviews = {"PO_AMBIGUOUS", "INFERRED_PO_LIMIT", "ABOVE_APPROVAL_LIMIT", "LOW_OCR_CONFIDENCE", "POSSIBLE_DUPLICATE"}
    if expected == 1:
        decision_ok = decision == "APPROVED" or (decision == "NEEDS_REVIEW" and codes <= benign_reviews)
        dec_detail = "clean invoice approved" if decision == "APPROVED" else (
            "sent to review for a legitimate reason" if decision_ok else f"FALSE ALARM: {', '.join(sorted(codes))}")
    else:
        decision_ok = RANK[decision] >= expected
        dec_detail = f"stopped as {decision.replace('_', ' ').lower()}" if decision_ok else f"let through as {decision}"
    checks.append({"mutation": "decision", "label": "Payment stopped" if expected > 1 else "No false alarm",
                   "kind": "decision", "ok": decision_ok, "detail": dec_detail})
    return {"passed": all(c["ok"] for c in checks), "checks": checks, "expected_min": expected, "decision": decision}


def _ensure_column():
    cols = {r["name"] for r in db.query("PRAGMA table_info(runs)")}
    if "redteam_json" not in cols:
        db.execute("ALTER TABLE runs ADD COLUMN redteam_json TEXT")


def launch(mutations: list[str] | None = None, seed: int | None = None, wait: bool = False) -> str:
    _ensure_column()
    pdf, truth = generate(mutations, seed)
    name = "redteam_" + ("_".join(truth["mutations"]) or "clean") + ".pdf"
    rid = runner.new_run(name, pdf, "red team")
    db.execute("UPDATE runs SET redteam_json=? WHERE id=?", (json.dumps({"truth": truth}), rid))

    def work():
        runner.process(rid)
        row = db.query("SELECT result_json, status FROM runs WHERE id=?", (rid,))[0]
        g = grade(json.loads(row["result_json"]), truth) if row["status"] == "completed" else \
            {"passed": False, "checks": [{"label": "Pipeline", "ok": False, "detail": "processing error"}]}
        db.execute("UPDATE runs SET redteam_json=? WHERE id=?", (json.dumps({"truth": truth, "grade": g}), rid))
        runner.emit(rid, {"type": "redteam_graded", "grade": g})

    if wait:
        work()
    else:
        threading.Thread(target=work, daemon=True).start()
    return rid


def run_batch(count: int):
    if _batch["running"]:
        raise ValueError("A batch is already running")
    _batch.update(running=True, done=0, total=count)

    def work():
        try:
            for _ in range(count):
                try:
                    launch(wait=True)
                except ValueError:
                    launch(mutations=[], wait=True)
                _batch["done"] += 1
        finally:
            _batch["running"] = False
    threading.Thread(target=work, daemon=True).start()


def scoreboard() -> dict:
    _ensure_column()
    rows = db.query("SELECT id, created_at, filename, status, decision, final_status, vendor_name, invoice_number, total,"
                    " duration_ms, redteam_json FROM runs WHERE source='red team' ORDER BY created_at DESC, rowid DESC")
    runs, planted, caught, traps, traps_ok, clean, false_alarm = [], 0, 0, 0, 0, 0, 0
    for r in rows:
        rt = json.loads(r.pop("redteam_json") or "{}")
        r["truth"], r["grade"] = rt.get("truth"), rt.get("grade")
        runs.append(r)
        g = r["grade"]
        if not g:
            continue
        for c in g["checks"]:
            if c["kind"] == "detect":
                planted += 1
                caught += c["ok"]
            elif c["kind"] == "trap":
                traps += 1
                traps_ok += c["ok"]
        if g.get("expected_min") == 1:
            clean += 1
            false_alarm += not next(c["ok"] for c in g["checks"] if c["kind"] == "decision")
    graded = [r for r in runs if r["grade"]]
    return {"runs": runs, "batch": dict(_batch),
            "stats": {"invoices": len(graded), "passed": sum(r["grade"]["passed"] for r in graded),
                      "planted": planted, "caught": caught, "traps": traps, "traps_ok": traps_ok,
                      "clean": clean, "false_alarms": false_alarm}}
