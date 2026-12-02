"""Central configuration. Every business threshold lives here so the rules are
visible in one place (and shown on the Rules page of the UI)."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
SAMPLES_DIR = ROOT / "samples"
STATIC_DIR = ROOT / "static"
VAR_DIR = Path(os.getenv("VAR_DIR", ROOT / "var"))
UPLOAD_DIR = VAR_DIR / "uploads"
DB_PATH = VAR_DIR / "ap.db"

BUYER_NAME = "Halden Robotics Inc."
BASE_CURRENCY = "USD"

# --- AI extraction -------------------------------------------------------
# If ANTHROPIC_API_KEY is set, Claude reads the PDF; otherwise the local
# rule-based extractor (pdfplumber text layer / OCR) is used. Both produce the
# same schema, and the decision logic downstream is identical and deterministic.
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
USE_AI = os.getenv("USE_AI", "auto")  # auto | on | off

# --- Business rules ------------------------------------------------------
RULES = {
    "price_tolerance_pct": 2.0,          # unit price may exceed PO price by up to 2%
    "rounding_tolerance_abs": 1.00,      # $ tolerance for arithmetic / tax rounding
    "total_tolerance_pct": 0.5,          # invoice total vs expected (tax-inclusive back-out)
    "auto_approve_limit": 25000.00,      # above this, a second approver (Controller) is required
    "inferred_po_auto_approve_limit": 10000.00,  # inferred PO + above this => human confirms
    "po_inference_min_confidence": 0.80,
    "po_inference_min_margin": 0.20,
    "vendor_match_min_score": 85,
    "line_match_min_score": 70,
    "possible_duplicate_window_days": 10,
    "max_invoice_age_days": 180,
}


def as_of_date() -> date:
    """'Today' for date checks. Overridable so demos are reproducible."""
    v = os.getenv("AS_OF_DATE")
    return date.fromisoformat(v) if v else date.today()


# Small pause between stages so a human can follow the live run view.
# Purely presentational; set STAGE_DELAY_MS=0 to run at full speed.
STAGE_DELAY_MS = int(os.getenv("STAGE_DELAY_MS", "450"))
