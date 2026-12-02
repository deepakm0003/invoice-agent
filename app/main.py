"""HTTP API + static UI.

Run locally:  uvicorn app.main:app --reload --port 8000
"""
from __future__ import annotations

import asyncio
import json
import shutil
import threading
import time
from collections import Counter

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db
from . import redteam
from .pipeline import extract_ai, runner

app = FastAPI(title="LedgerLens - AP invoice agent")

# The UI may be hosted separately (Vercel) from this API (Render). ALLOWED_ORIGINS is a
# comma-separated list, e.g. "https://ledgerlens.vercel.app"; "*" allows any origin.
import os
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",") if o.strip()],
    allow_origin_regex=os.getenv("ALLOWED_ORIGIN_REGEX") or None,
    allow_methods=["*"],
    allow_headers=["*"],
)
INBOX = config.VAR_DIR / "inbox"


@app.on_event("startup")
def _startup():
    db.conn()
    redteam._ensure_column()
    INBOX.mkdir(parents=True, exist_ok=True)
    (INBOX / "processed").mkdir(exist_ok=True)
    threading.Thread(target=_watch_inbox, daemon=True).start()


def _watch_inbox():
    """Simulates the AP mailbox: any PDF dropped in var/inbox is picked up
    and processed exactly like an upload."""
    while True:
        try:
            for f in sorted(INBOX.glob("*.pdf")):
                data = f.read_bytes()
                rid = runner.new_run(f.name, data, "email inbox")
                shutil.move(str(f), str(INBOX / "processed" / f"{rid}_{f.name}"))
                runner.start(rid)
        except Exception as e:  # keep watching
            print("inbox watcher:", e)
        time.sleep(2)


# ---------------------------------------------------------------- meta
@app.get("/api/health")
def health():
    return {"ok": True, "ai_extraction": extract_ai.available(), "model": config.CLAUDE_MODEL if extract_ai.available() else None,
            "ocr": "RapidOCR (local)", "as_of": config.as_of_date().isoformat(), "inbox": str(INBOX)}


@app.get("/api/rules")
def rules():
    return {"rules": config.RULES, "stage_delay_ms": config.STAGE_DELAY_MS}


@app.get("/api/samples")
def samples():
    return json.loads((config.SAMPLES_DIR / "manifest.json").read_text())


@app.get("/api/samples/{name}")
def sample_file(name: str):
    path = (config.SAMPLES_DIR / name).resolve()
    if path.parent != config.SAMPLES_DIR.resolve() or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf")


@app.post("/api/reset")
def reset():
    db.reset()
    runner.LIVE.clear()
    return {"ok": True}


# ---------------------------------------------------------------- runs
@app.post("/api/runs")
async def create_run(file: UploadFile = File(...)):
    data = await file.read()
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "Please upload a PDF invoice")
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(400, "File too large (15 MB max)")
    rid = runner.new_run(file.filename or "upload.pdf", data, "upload")
    runner.start(rid)
    return {"run_id": rid}


class SampleReq(BaseModel):
    file: str


@app.post("/api/runs/sample")
def create_sample_run(req: SampleReq):
    names = {s["file"] for s in samples()}
    if req.file not in names:
        raise HTTPException(404, "Unknown sample")
    rid = runner.new_run(req.file, (config.SAMPLES_DIR / req.file).read_bytes(), "sample")
    runner.start(rid)
    return {"run_id": rid}


LIST_COLS = ("id, created_at, source, filename, status, decision, final_status, assignee, summary, vendor_name, "
             "invoice_number, invoice_date, total, currency, po_number, po_method, extraction_method, duration_ms")


@app.get("/api/runs")
def list_runs(limit: int = 200):
    return db.query(f"SELECT {LIST_COLS} FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    rows = db.query("SELECT * FROM runs WHERE id=?", (run_id,))
    if not rows:
        raise HTTPException(404)
    r = rows[0]
    r["result"] = json.loads(r.pop("result_json") or "null")
    r["review"] = json.loads(r.pop("review_json") or "null")
    r["redteam"] = json.loads(r.pop("redteam_json", None) or "null")
    r.pop("file_path", None)
    return r


@app.get("/api/runs/{run_id}/file")
def run_file(run_id: str):
    rows = db.query("SELECT file_path, filename FROM runs WHERE id=?", (run_id,))
    if not rows:
        raise HTTPException(404)
    return FileResponse(rows[0]["file_path"], media_type="application/pdf")


@app.get("/api/runs/{run_id}/page/{n}.png")
def run_page(run_id: str, n: int):
    """The invoice page as an image - the UI draws evidence boxes on top of it."""
    rows = db.query("SELECT file_path FROM runs WHERE id=?", (run_id,))
    if not rows:
        raise HTTPException(404)
    out = config.UPLOAD_DIR / f"{run_id}_p{n}.png"
    if not out.exists():
        import pymupdf
        with pymupdf.open(rows[0]["file_path"]) as d:
            if n < 0 or n >= d.page_count:
                raise HTTPException(404)
            d[n].get_pixmap(dpi=110).save(str(out))
    return FileResponse(out, media_type="image/png")


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str):
    """Server-Sent Events: one message per pipeline event, live."""
    async def gen():
        sent = 0
        while True:
            live = runner.LIVE.get(run_id)
            if live is None:  # finished before the server restarted - send a snapshot
                yield f"data: {json.dumps({'type': 'snapshot'})}\n\n"
                return
            events = live["events"]
            while sent < len(events):
                yield f"data: {json.dumps(events[sent], default=str)}\n\n"
                sent += 1
            if live["done"] and sent >= len(events):
                return
            await asyncio.sleep(0.1)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class ReviewReq(BaseModel):
    action: str          # approve | reject
    reviewer: str = "AP reviewer"
    note: str = ""


@app.post("/api/runs/{run_id}/review")
def review(run_id: str, req: ReviewReq):
    rows = db.query("SELECT final_status FROM runs WHERE id=?", (run_id,))
    if not rows:
        raise HTTPException(404)
    if rows[0]["final_status"] not in ("NEEDS_REVIEW", "ON_HOLD"):
        raise HTTPException(400, "Only invoices awaiting review can be actioned")
    if req.action not in ("approve", "reject"):
        raise HTTPException(400, "action must be approve or reject")
    if not req.note.strip():
        raise HTTPException(400, "A note is required for the audit trail")
    status = "APPROVED" if req.action == "approve" else "REJECTED"
    runner.set_final_status(run_id, status, req.reviewer, req.note.strip())
    return get_run(run_id)


# ---------------------------------------------------------------- dashboard
@app.get("/api/stats")
def stats():
    runs = db.query("SELECT * FROM runs WHERE status='completed'")
    decisions = Counter(r["decision"] for r in runs)
    finals = Counter(r["final_status"] for r in runs)
    exceptions, by_stage = Counter(), Counter()
    titles = {}
    for r in runs:
        res = json.loads(r["result_json"] or "{}")
        for f in {f["code"]: f for f in res.get("findings", [])}.values():  # count each reason once per invoice
            if f["severity"] in ("review", "hold", "reject"):
                exceptions[f["code"]] += 1
                titles[f["code"]] = f["severity"]
    queue = Counter(r["assignee"] or "Unassigned" for r in runs if r["final_status"] in ("NEEDS_REVIEW", "ON_HOLD"))
    value = lambda st: round(sum(r["total"] or 0 for r in runs if r["final_status"] == st), 2)  # noqa: E731
    n = len(runs)
    return {
        "processed": n,
        "errors": len(db.query("SELECT id FROM runs WHERE status='error'")),
        "decisions": dict(decisions),
        "final": dict(finals),
        "touchless_rate": round(decisions.get("APPROVED", 0) / n, 3) if n else None,
        "value": {s: value(s) for s in ("APPROVED", "NEEDS_REVIEW", "ON_HOLD", "REJECTED")},
        "prevented": round(sum(r["total"] or 0 for r in runs if r["decision"] in ("REJECTED", "ON_HOLD")), 2),
        "avg_ms": round(sum(r["duration_ms"] or 0 for r in runs) / n) if n else None,
        "exceptions": [{"code": c, "count": k, "severity": titles[c]} for c, k in exceptions.most_common()],
        "queue": [{"assignee": a, "count": k} for a, k in queue.most_common()],
    }


@app.get("/api/pos")
def purchase_orders():
    out = []
    for po in db.MASTER.pos.values():
        lines = []
        for l in po["lines"]:
            inv = db.invoiced_qty(po["po_number"], l["line_no"])
            lines.append({**l, "qty_invoiced": inv})
        ordered = sum(l["qty"] * l["unit_price"] for l in po["lines"])
        billed = sum(l["qty_invoiced"] * l["unit_price"] for l in lines)
        out.append({**{k: v for k, v in po.items() if k != "lines"}, "lines": lines,
                    "vendor_name": db.MASTER.vendors[po["vendor_id"]]["name"],
                    "billed_pct": round(billed / ordered, 3) if ordered else 0,
                    "invoices": db.po_invoices(po["po_number"])})
    return out


# ---------------------------------------------------------------- red team
@app.get("/api/redteam")
def redteam_board():
    return {**redteam.scoreboard(), "mutations": redteam.MUTATIONS,
            "conflicts": [sorted(c) for c in redteam.CONFLICTS]}


class RedTeamReq(BaseModel):
    mutations: list[str] | None = None   # None = surprise me
    seed: int | None = None


@app.post("/api/redteam")
def redteam_run(req: RedTeamReq):
    try:
        return {"run_id": redteam.launch(req.mutations, req.seed)}
    except ValueError as e:
        raise HTTPException(400, str(e))


class BatchReq(BaseModel):
    count: int = 10


@app.post("/api/redteam/batch")
def redteam_batch(req: BatchReq):
    try:
        redteam.run_batch(max(1, min(req.count, 50)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/vendors")
def vendors():
    return list(db.MASTER.vendors.values())


app.mount("/", StaticFiles(directory=config.STATIC_DIR, html=True), name="static")
