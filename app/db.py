"""Storage.

* Master data (vendors, POs, PO lines, goods receipts) is read from CSV - this
  stands in for the company's procurement system and is read-only.
* The AP ledger (invoices already booked) and the run history live in SQLite.
"""
from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    source TEXT,
    filename TEXT,
    file_path TEXT,
    file_hash TEXT,
    status TEXT,              -- running | completed | error
    decision TEXT,            -- APPROVED | NEEDS_REVIEW | ON_HOLD | REJECTED (what the process decided)
    final_status TEXT,        -- decision, or the human override after review
    assignee TEXT,
    summary TEXT,
    vendor_id TEXT,
    vendor_name TEXT,
    invoice_number TEXT,
    invoice_date TEXT,
    total REAL,
    currency TEXT,
    po_number TEXT,
    po_method TEXT,
    extraction_method TEXT,
    duration_ms INTEGER,
    result_json TEXT,
    review_json TEXT
);
CREATE TABLE IF NOT EXISTS ledger_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    vendor_id TEXT,
    invoice_number TEXT,
    invoice_number_norm TEXT,
    invoice_date TEXT,
    total REAL,
    po_number TEXT,
    status TEXT,              -- PAID | APPROVED | NEEDS_REVIEW | ON_HOLD | REJECTED
    file_hash TEXT,
    source TEXT,              -- history | process
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS ledger_lines (
    invoice_id INTEGER,
    po_number TEXT,
    po_line_no INTEGER,
    qty REAL,
    amount REAL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        config.VAR_DIR.mkdir(parents=True, exist_ok=True)
        config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
        if _conn.execute("SELECT COUNT(*) FROM ledger_invoices").fetchone()[0] == 0:
            _seed_ledger(_conn)
    return _conn


def execute(sql: str, params=()):
    with _lock:
        cur = conn().execute(sql, params)
        conn().commit()
        return cur


def query(sql: str, params=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, params).fetchall()]


def normalize_invoice_number(n: str | None) -> str | None:
    """'AIS-020877', 'AIS 20877', 'ais20877' -> 'AIS20877'.
    Strips punctuation/spaces and leading zeros inside digit groups."""
    if not n:
        return None
    import re
    s = re.sub(r"[^A-Za-z0-9]", "", n.upper())
    parts = re.findall(r"[A-Z]+|\d+", s)
    return "".join(p.lstrip("0") or "0" if p.isdigit() else p for p in parts)


def _seed_ledger(c: sqlite3.Connection):
    history = json.loads((config.DATA_DIR / "invoice_history.json").read_text())
    for h in history:
        cur = c.execute(
            "INSERT INTO ledger_invoices (run_id, vendor_id, invoice_number, invoice_number_norm, invoice_date, total,"
            " po_number, status, file_hash, source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (None, h["vendor_id"], h["invoice_number"], normalize_invoice_number(h["invoice_number"]),
             h["invoice_date"], float(h["total"]), h["po_number"], h["status"], None, "history", now_iso()))
        for l in h["lines"]:
            c.execute("INSERT INTO ledger_lines VALUES (?,?,?,?,?)",
                      (cur.lastrowid, h["po_number"], l["po_line"], l["qty"], float(l["amount"])))
    c.commit()


def reset():
    """Wipe runs + ledger back to the seeded state (used before a demo)."""
    with _lock:
        c = conn()
        c.executescript("DELETE FROM runs; DELETE FROM ledger_invoices; DELETE FROM ledger_lines;")
        _seed_ledger(c)
        shutil.rmtree(config.UPLOAD_DIR, ignore_errors=True)
        config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------
# Master data (procurement system) - loaded from CSV
# --------------------------------------------------------------------------
def _read_csv(name: str) -> list[dict]:
    with (config.DATA_DIR / name).open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


class MasterData:
    def __init__(self):
        self.vendors = {v["vendor_id"]: v for v in _read_csv("vendors.csv")}
        self.pos = {}
        for p in _read_csv("purchase_orders.csv"):
            p["tax_rate_pct"] = float(p["tax_rate_pct"])
            for k in ("subtotal", "tax", "total"):
                p[k] = float(p[k])
            p["lines"] = []
            self.pos[p["po_number"]] = p
        for l in _read_csv("po_lines.csv"):
            l["line_no"] = int(l["line_no"])
            l["qty"] = float(l["qty"])
            l["unit_price"] = float(l["unit_price"])
            l["amount"] = float(l["amount"])
            l["qty_received"] = 0.0
            self.pos[l["po_number"]]["lines"].append(l)
        for g in _read_csv("goods_receipts.csv"):
            for l in self.pos[g["po_number"]]["lines"]:
                if l["line_no"] == int(g["line_no"]):
                    l["qty_received"] += float(g["qty_received"])


MASTER = MasterData()

CONSUMING_STATUSES = ("PAID", "APPROVED")
LIVE_STATUSES = ("PAID", "APPROVED", "NEEDS_REVIEW", "ON_HOLD")


def invoiced_qty(po_number: str, line_no: int, exclude_run: str | None = None) -> float:
    rows = query(
        "SELECT COALESCE(SUM(l.qty),0) AS q FROM ledger_lines l JOIN ledger_invoices i ON i.id=l.invoice_id"
        f" WHERE l.po_number=? AND l.po_line_no=? AND i.status IN ({','.join('?'*len(CONSUMING_STATUSES))})"
        " AND (i.run_id IS NULL OR i.run_id != ?)",
        (po_number, line_no, *CONSUMING_STATUSES, exclude_run or ""))
    return float(rows[0]["q"])


def po_invoices(po_number: str) -> list[dict]:
    return query("SELECT * FROM ledger_invoices WHERE po_number=? ORDER BY invoice_date", (po_number,))
