"""Orchestrates one invoice through the pipeline and emits a live event per
stage (consumed by the UI over Server-Sent Events)."""
from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from pathlib import Path

from .. import config, db
from . import checks, decision as decision_mod, document, evidence, extract_ai, extract_rules

STAGES = [
    ("intake", "Receive invoice"),
    ("read", "Read document"),
    ("extract", "Extract fields"),
    ("validate", "Validate invoice"),
    ("vendor", "Verify vendor"),
    ("duplicates", "Duplicate check"),
    ("po_match", "Match purchase order"),
    ("reconcile", "3-way match"),
    ("decision", "Decision"),
]
STATUS_FOR = {0: "ok", 1: "ok", 2: "review", 3: "hold", 4: "fail"}

# live event buffers, keyed by run id
LIVE: dict[str, dict] = {}
_live_lock = threading.Lock()


def emit(run_id: str, event: dict):
    event["ts"] = time.time()
    with _live_lock:
        LIVE.setdefault(run_id, {"events": [], "done": False})["events"].append(event)


def new_run(filename: str, data: bytes, source: str) -> str:
    run_id = uuid.uuid4().hex[:10]
    path = config.UPLOAD_DIR / f"{run_id}.pdf"
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    db.execute("INSERT INTO runs (id, created_at, source, filename, file_path, file_hash, status) VALUES (?,?,?,?,?,?,?)",
               (run_id, db.now_iso(), source, filename, str(path), document.sha256(data), "running"))
    with _live_lock:
        LIVE[run_id] = {"events": [], "done": False}
    return run_id


def start(run_id: str):
    threading.Thread(target=process, args=(run_id,), daemon=True).start()


class Stage:
    def __init__(self, ctx: "Ctx", key: str):
        self.ctx, self.key = ctx, key
        self.title = dict(STAGES)[key]
        self.summary, self.kv, self.table, self.findings, self.status = "", [], None, [], None
        self.evidence = None

    def __enter__(self):
        self.t0 = time.perf_counter()
        emit(self.ctx.run_id, {"type": "stage_started", "key": self.key, "title": self.title})
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc:
            return False
        for f in self.findings:
            f["stage"] = f.get("stage") or self.key
        self.ctx.findings.extend(self.findings)
        if not self.status:
            worst = max((decision_mod.RANK[f["severity"]] for f in self.findings), default=0)
            self.status = STATUS_FOR[worst]
        elapsed = (time.perf_counter() - self.t0) * 1000
        if config.STAGE_DELAY_MS and elapsed < config.STAGE_DELAY_MS:
            time.sleep((config.STAGE_DELAY_MS - elapsed) / 1000)
        out = {"key": self.key, "title": self.title, "status": self.status, "summary": self.summary,
               "kv": self.kv, "table": self.table, "findings": self.findings, "ms": round(elapsed),
               "evidence": self.evidence}
        self.ctx.stages.append(out)
        emit(self.ctx.run_id, {"type": "stage_completed", "stage": out})
        return False


class Ctx:
    def __init__(self, run_id):
        self.run_id, self.findings, self.stages = run_id, [], []

    def stage(self, key):
        return Stage(self, key)

    def skip(self, key, why):
        out = {"key": key, "title": dict(STAGES)[key], "status": "skipped", "summary": why, "kv": [], "table": None,
               "findings": [], "ms": 0}
        self.stages.append(out)
        emit(self.run_id, {"type": "stage_completed", "stage": out})


def _fmt_money(x):
    return checks.usd(x)


def process(run_id: str):
    t_start = time.perf_counter()
    run = db.query("SELECT * FROM runs WHERE id=?", (run_id,))[0]
    ctx = Ctx(run_id)
    emit(run_id, {"type": "run_started", "run_id": run_id, "filename": run["filename"],
                  "stages": [{"key": k, "title": t} for k, t in STAGES]})
    try:
        result = _pipeline(ctx, run)
        result["duration_ms"] = round((time.perf_counter() - t_start) * 1000)
        d = result["decision"]
        inv, vendor, po = result["extracted"], result.get("vendor_record"), result.get("po_record")
        db.execute("UPDATE runs SET status='completed', decision=?, final_status=?, assignee=?, summary=?, vendor_id=?, vendor_name=?,"
                   " invoice_number=?, invoice_date=?, total=?, currency=?, po_number=?, po_method=?, extraction_method=?,"
                   " duration_ms=?, result_json=? WHERE id=?",
                   (d["decision"], d["decision"], d["assignee"], d["headline"], vendor and vendor["vendor_id"],
                    vendor["name"] if vendor else inv.get("vendor_name"), inv.get("invoice_number"), inv.get("invoice_date"),
                    inv.get("total"), inv.get("currency") or "USD", po and po["po_number"], result["po"].get("method"),
                    result["extraction"]["method"], result["duration_ms"], json.dumps(_public(result), default=str), run_id))
        _book(run_id, run, result)
        emit(run_id, {"type": "run_completed", "run_id": run_id, "decision": d, "duration_ms": result["duration_ms"]})
    except Exception as e:  # never leave a run hanging in the UI
        traceback.print_exc()
        db.execute("UPDATE runs SET status='error', summary=?, result_json=? WHERE id=?",
                   (f"Processing error: {e}", json.dumps({"stages": ctx.stages, "error": str(e)}), run_id))
        emit(run_id, {"type": "run_error", "run_id": run_id, "error": str(e)})
    finally:
        with _live_lock:
            LIVE.setdefault(run_id, {"events": []})["done"] = True


def _public(result: dict) -> dict:
    return {k: v for k, v in result.items() if k not in ("vendor_record", "po_record")}


def _pipeline(ctx: Ctx, run: dict) -> dict:
    data = Path(run["file_path"]).read_bytes()
    res: dict = {"run_id": ctx.run_id, "filename": run["filename"]}

    # 1 -------------------------------------------------------------- intake
    with ctx.stage("intake") as s:
        pages = document.page_count(data)
        s.summary = f"{run['filename']} received ({len(data) / 1024:.0f} KB, {pages} page{'s' if pages != 1 else ''})"
        s.kv = [["Source", run["source"]], ["File", run["filename"]], ["Size", f"{len(data) / 1024:.1f} KB"],
                ["Pages", pages], ["SHA-256", run["file_hash"][:16] + "..."]]

    # 2 -------------------------------------------------------------- read
    with ctx.stage("read") as s:
        doc = document.read_pdf(data)
        res["document"] = {"method": doc.method, "chars": doc.chars, "ocr_confidence": doc.ocr_confidence,
                           "text": doc.text, "pages": doc.pages}
        if doc.method == "ocr":
            s.summary = f"Scanned image detected - OCR read {doc.ocr_lines} lines (avg confidence {doc.ocr_confidence:.0%})"
            s.findings.append(checks.F("SCANNED_DOCUMENT", "info", "No text layer: scanned document, OCR applied",
                                       f"Average OCR confidence {doc.ocr_confidence:.0%}."))
            if doc.ocr_confidence < 0.80:
                s.findings.append(checks.F("LOW_OCR_CONFIDENCE", "review", "OCR confidence is low",
                                           "Extracted values may be wrong.", owner="AP clerk",
                                           action="Verify extracted fields against the image"))
        else:
            s.summary = f"Machine-readable PDF - {doc.chars} characters of text"
        s.kv = [["Method", "OCR (local RapidOCR)" if doc.method == "ocr" else "PDF text layer"],
                ["Characters", doc.chars]] + ([["OCR confidence", f"{doc.ocr_confidence:.0%}"]] if doc.ocr_confidence else [])
        s.table = {"title": "Text preview", "preview": "\n".join(doc.text.splitlines()[:14])}

    # 3 -------------------------------------------------------------- extract
    with ctx.stage("extract") as s:
        rules_fields = extract_rules.extract(doc.text)
        if not rules_fields["line_items"] and doc.table_rows:
            # unfamiliar layout: fall back to rows of tables detected on the page
            rules_fields["line_items"] = extract_rules._line_items(doc.table_rows)
        method, meta, inv = "rules", {}, rules_fields
        if extract_ai.available():
            try:
                inv, meta = extract_ai.extract(data)
                method = "claude"
            except extract_ai.AIExtractionError as e:
                s.findings.append(checks.F("AI_FALLBACK", "info", f"Claude extraction unavailable ({e})",
                                           "Fell back to the local rule-based extractor."))
        if method == "claude":
            _cross_check(inv, rules_fields, s)
        res["extracted"] = inv
        res["extraction"] = {"method": method, **meta}
        found = [k for k in ("vendor_name", "invoice_number", "invoice_date", "po_reference", "total") if inv.get(k)]
        s.summary = (f"{'Claude (' + meta.get('model', '') + ')' if method == 'claude' else 'Rule-based parser'}"
                     f" extracted {len(inv.get('line_items') or [])} line items; {len(found)}/5 key fields present")
        s.kv = [["Extractor", f"Claude {meta.get('model')}" if method == "claude" else "Rule-based (regex + layout)"],
                ["Vendor", inv.get("vendor_name")], ["Invoice no.", inv.get("invoice_number")],
                ["Invoice date", inv.get("invoice_date")], ["Due date", inv.get("due_date")],
                ["PO reference", inv.get("po_reference")], ["Subtotal", _fmt_money(inv.get("subtotal"))],
                ["Tax", _fmt_money(inv.get("tax_amount")) + (f" ({inv['tax_rate_pct']:g}%)" if inv.get("tax_rate_pct") else "")],
                ["Total", _fmt_money(inv.get("total"))], ["Prices include tax", "yes" if inv.get("prices_include_tax") else "no"],
                ["Remit-to account", f"****{inv['bank_account_last4']}" if inv.get("bank_account_last4") else None],
                ["Bank change notice", "YES" if inv.get("bank_change_notice") else "no"]]
        s.table = {"title": "Line items", "columns": ["SKU", "Description", "Qty", "Unit price", "Amount"],
                   "rows": [[l.get("sku") or "-", l["description"], f"{l['quantity']:g}", _fmt_money(l["unit_price"]),
                             _fmt_money(l["amount"])] for l in inv.get("line_items") or []],
                   "row_fields": [f"line:{i}" for i in range(len(inv.get("line_items") or []))]}
        if meta.get("input_tokens"):
            s.kv.append(["Tokens", f"{meta['input_tokens']} in / {meta['output_tokens']} out"])
        # where on the page each value was printed
        res["evidence"] = evidence.locate(inv, doc.words)
        s.evidence = res["evidence"]
        for row in s.kv:
            f = {"Vendor": "vendor_name", "Invoice no.": "invoice_number", "Invoice date": "invoice_date",
                 "PO reference": "po_reference", "Tax": "tax_amount", "Total": "total", "Remit-to account": "bank"}.get(row[0])
            if f:
                row.append(f)

    # 4 -------------------------------------------------------------- validate
    with ctx.stage("validate") as s:
        s.findings = checks.validate(inv)
        bad = [f for f in s.findings if f["severity"] not in ("pass", "info")]
        s.summary = "Invoice is complete and internally consistent" if not bad else f"{len(bad)} issue(s): " + "; ".join(f["title"] for f in bad)

    # 5 -------------------------------------------------------------- vendor
    with ctx.stage("vendor") as s:
        vendor, vinfo, s.findings = checks.match_vendor(inv)
        res["vendor"] = {**vinfo, "vendor_id": vendor and vendor["vendor_id"], "name": vendor and vendor["name"],
                         "status": vendor and vendor["status"]}
        res["vendor_record"] = vendor
        if vendor:
            s.summary = f"{vendor['name']} ({vendor['vendor_id']}) - {vendor['status']}, matched by {vinfo['method']}"
            s.kv = [["Name on invoice", vinfo["name_on_invoice"]], ["Vendor master", f"{vendor['name']} ({vendor['vendor_id']})"],
                    ["Match", f"{vinfo['method']} ({vinfo['best_score']}%)"], ["Status", vendor["status"]],
                    ["Terms", vendor["payment_terms"]],
                    ["Bank on file", f"{vendor['bank_name']} ****{vendor['bank_account_last4']}"],
                    ["Bank on invoice", f"****{inv['bank_account_last4']}" if inv.get("bank_account_last4") else "not shown"]]
        else:
            s.summary = "Vendor not found in vendor master"
            s.table = {"title": "Closest vendors", "columns": ["Vendor", "Similarity"],
                       "rows": [[c["vendor"], f"{c['score']}%"] for c in vinfo["candidates"]]}

    if not vendor:
        for k in ("duplicates", "po_match", "reconcile"):
            ctx.skip(k, "Skipped - vendor not identified")
        res.update(po={"method": None}, reconciliation=None, duplicates=[])
        po = None
    else:
        # 6 ---------------------------------------------------------- duplicates
        with ctx.stage("duplicates") as s:
            s.findings, hits = checks.check_duplicates(inv, vendor, run["file_hash"], ctx.run_id)
            res["duplicates"] = hits
            s.summary = s.findings[0]["title"]
            if hits:
                s.table = {"title": "Matching ledger entries", "columns": ["Invoice", "Date", "Total", "PO", "Status"],
                           "rows": [[h["invoice_number"], h["invoice_date"], _fmt_money(h["total"]), h["po_number"], h["status"]] for h in hits]}

        # 7 ---------------------------------------------------------- PO match
        with ctx.stage("po_match") as s:
            po, pinfo, s.findings = checks.match_po(inv, vendor, ctx.run_id)
            res["po"] = {**pinfo, "po_number": po and po["po_number"]}
            res["po_record"] = po
            if po:
                s.summary = (f"{po['po_number']} " + ("(quoted on invoice)" if pinfo["method"] == "explicit"
                                                       else f"inferred with {pinfo['confidence']:.0%} confidence"))
                s.kv = [["PO", po["po_number"]], ["Issued", po["issue_date"]], ["Owner", po["owner"]],
                        ["PO value", _fmt_money(po["total"])], ["Match method", pinfo["method"]]]
            else:
                s.summary = "No PO could be matched"
            if pinfo["candidates"]:
                s.table = {"title": "Open POs considered", "columns": ["PO", "Score", "Line match", "Qty fit", "Amount fit", "Remaining value"],
                           "rows": [[c["po_number"], f"{c['score']:.0%}", f"{c['line_match']:.0%}", f"{c['qty_fit']:.0%}",
                                     f"{c['amount_fit']:.0%}", _fmt_money(c["remaining_value"])] for c in pinfo["candidates"]],
                           "highlight": 0 if po else None}

        # 8 ---------------------------------------------------------- reconcile
        if po:
            with ctx.stage("reconcile") as s:
                rows, s.findings, totals = checks.reconcile(inv, po, ctx.run_id)
                res["reconciliation"] = {"rows": rows, "totals": totals}
                issues = [f for f in s.findings if f["severity"] in ("review", "hold", "reject")]
                s.summary = (f"All {len(rows)} line(s) match PO price, received quantity and remaining balance"
                             if not issues else f"{len(issues)} exception(s): " + "; ".join(f["title"] for f in issues))
                s.table = {"title": f"Invoice vs {po['po_number']} vs goods receipt",
                           "columns": ["Line", "Item", "Qty billed", "Ordered", "Received", "Billed before", "Price", "PO price", "Var", "Result"],
                           "rows": [[r["po_line"] or "-", r.get("po_desc") or r["description"], f"{r['inv_qty']:g}",
                                     f"{r.get('po_qty', 0):g}" if r["po_line"] else "-",
                                     f"{r.get('received', 0):g}" if r["po_line"] else "-",
                                     f"{r.get('prev_invoiced', 0):g}" if r["po_line"] else "-",
                                     _fmt_money(r["inv_unit"]), _fmt_money(r.get("po_unit")) if r["po_line"] else "-",
                                     f"{r['price_var_pct']:+.2f}%" if r.get("price_var_pct") is not None else "-",
                                     ", ".join(r["notes"]) or "OK"] for r in rows],
                           "row_status": [r["status"] for r in rows],
                           "row_fields": [f"line:{i}" for i in range(len(rows))]}
                s.kv = [["Expected total (PO prices)", _fmt_money(totals["expected_total"])],
                        ["Invoice total", _fmt_money(totals["invoice_total"])],
                        ["Difference", _fmt_money(totals["difference"])]]
        else:
            ctx.skip("reconcile", "Skipped - no PO matched")
            res["reconciliation"] = None

    # 9 -------------------------------------------------------------- decision
    with ctx.stage("decision") as s:
        d = decision_mod.decide(inv, vendor, po, res.get("po", {}), ctx.findings)
        # findings added by the decision step (approval matrix) belong to this stage
        s.findings = [f for f in ctx.findings if f.get("stage") == "decision"]
        ctx.findings = [f for f in ctx.findings if f.get("stage") != "decision"]
        s.status = {"APPROVED": "ok", "NEEDS_REVIEW": "review", "ON_HOLD": "hold", "REJECTED": "fail"}[d["decision"]]
        s.summary = d["headline"]
        s.kv = [["Decision", d["label"]], ["Assigned to", d["assignee"] or "-"]]
        res["decision"] = d
        res["evidence"] = evidence.apply_tones(res.get("evidence", []), ctx.findings + s.findings,
                                               (res.get("reconciliation") or {}).get("rows"), d["decision"])
        s.evidence = res["evidence"]
    res["findings"] = ctx.findings
    res["stages"] = ctx.stages
    return res


def _cross_check(ai: dict, rules: dict, s: Stage):
    """Independent second read: if the local parser read a different value for
    a money-critical field, flag it rather than trust either blindly."""
    diffs = []
    if rules.get("total") is not None and ai.get("total") is not None and abs(rules["total"] - ai["total"]) > 0.01:
        diffs.append(("total", ai["total"], rules["total"]))
    if rules.get("invoice_number") and ai.get("invoice_number") and \
            db.normalize_invoice_number(rules["invoice_number"]) != db.normalize_invoice_number(ai["invoice_number"]):
        diffs.append(("invoice_number", ai["invoice_number"], rules["invoice_number"]))
    if rules.get("bank_account_last4") and ai.get("bank_account_last4") and rules["bank_account_last4"] != ai["bank_account_last4"]:
        diffs.append(("bank_account_last4", ai["bank_account_last4"], rules["bank_account_last4"]))
    for field, a, r in diffs:
        s.findings.append(checks.F("EXTRACTION_DISAGREEMENT", "review", f"Two readers disagree on {field}",
                                   f"Claude read '{a}', the text parser read '{r}'.", owner="AP clerk",
                                   action="Check the value on the document"))
    if not diffs and (rules.get("total") or rules.get("invoice_number")):
        s.findings.append(checks.F("CROSS_CHECK_OK", "pass", "Cross-check: local parser agrees on total and invoice number"))


def _book(run_id: str, run: dict, result: dict):
    """Record the processed invoice in the AP ledger so later invoices see it
    (duplicate detection, PO balance consumption)."""
    inv, vendor, po = result["extracted"], result.get("vendor_record"), result.get("po_record")
    if not vendor:
        return
    cur = db.execute(
        "INSERT INTO ledger_invoices (run_id, vendor_id, invoice_number, invoice_number_norm, invoice_date, total, po_number,"
        " status, file_hash, source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, vendor["vendor_id"], inv.get("invoice_number"), db.normalize_invoice_number(inv.get("invoice_number")),
         inv.get("invoice_date"), inv.get("total"), po and po["po_number"], result["decision"]["decision"],
         run["file_hash"], "process", db.now_iso()))
    if po and result.get("reconciliation"):
        for r in result["reconciliation"]["rows"]:
            if r["po_line"]:
                db.execute("INSERT INTO ledger_lines VALUES (?,?,?,?,?)",
                           (cur.lastrowid, po["po_number"], r["po_line"], r["inv_qty"], round(r["inv_qty"] * r["inv_unit"], 2)))


def set_final_status(run_id: str, status: str, reviewer: str, note: str):
    db.execute("UPDATE runs SET final_status=?, review_json=? WHERE id=?",
               (status, json.dumps({"status": status, "reviewer": reviewer, "note": note, "at": db.now_iso()}), run_id))
    db.execute("UPDATE ledger_invoices SET status=? WHERE run_id=?", (status, run_id))
