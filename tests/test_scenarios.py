"""End-to-end scenario tests: every sample invoice runs through the real
pipeline (no mocks) and must reach the expected decision.

Run:  python -m pytest -q   (or: python tests/test_scenarios.py)
"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["STAGE_DELAY_MS"] = "0"
os.environ["USE_AI"] = os.environ.get("USE_AI", "off")
os.environ["AS_OF_DATE"] = "2026-11-26"
os.environ["VAR_DIR"] = tempfile.mkdtemp(prefix="ap-test-")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import db  # noqa: E402
from app.pipeline import runner  # noqa: E402

SAMPLES = ROOT / "samples"
MANIFEST = json.loads((SAMPLES / "manifest.json").read_text())


def run_file(name: str) -> dict:
    rid = runner.new_run(name, (SAMPLES / name).read_bytes(), "test")
    runner.process(rid)
    row = db.query("SELECT * FROM runs WHERE id=?", (rid,))[0]
    assert row["status"] == "completed", row["summary"]
    return json.loads(row["result_json"])


def codes(res):
    return {f["code"] for f in res["findings"]}


def test_all_samples_in_demo_order():
    db.reset()
    out = {}
    for s in MANIFEST:  # manifest order == demo order (1a before 1b matters)
        res = run_file(s["file"])
        out[s["file"]] = res
        print(f"{s['file']:42s} -> {res['decision']['decision']:13s} {res['decision']['headline']}")
        assert res["decision"]["decision"] == s["expected"], (s["file"], res["decision"])

    assert "THREE_WAY_MATCH" in codes(out["01_happy_path_apex.pdf"])
    assert "OVER_BILLED" in codes(out["03_split_po_overbilled_brightline.pdf"])
    scanned = out["04_scanned_no_po_delta.pdf"]
    assert scanned["document"]["method"] == "ocr"
    assert scanned["po"]["method"] == "inferred" and scanned["po"]["po_number"] == "PO-4500103"
    assert "DUPLICATE_INVOICE" in codes(out["05_duplicate_resubmission_apex.pdf"])
    assert "BANK_DETAILS_CHANGED" in codes(out["06_bank_details_changed_cobalt.pdf"])
    assert "TAX_INCLUSIVE" in codes(out["07_tax_inclusive_evergreen.pdf"])
    assert "PRICE_VARIANCE" in codes(out["08_price_variance_brightline.pdf"])
    assert "MISSING_REQUIRED_FIELDS" in codes(out["09_missing_fields_evergreen.pdf"])


def test_rerunning_same_invoice_is_caught():
    db.reset()
    assert run_file("01_happy_path_apex.pdf")["decision"]["decision"] == "APPROVED"
    again = run_file("01_happy_path_apex.pdf")
    assert again["decision"]["decision"] == "REJECTED"
    assert "DUPLICATE_FILE" in codes(again)


def test_split_order_independent():
    """Over-billing depends on PO state, not on which invoice is 'bad':
    if the 15-unit invoice arrives first it fits; the 40-unit one then overruns."""
    db.reset()
    assert run_file("03_split_po_overbilled_brightline.pdf")["decision"]["decision"] == "APPROVED"
    assert run_file("02_split_po_final_brightline.pdf")["decision"]["decision"] == "NEEDS_REVIEW"


if __name__ == "__main__":
    test_all_samples_in_demo_order()
    test_rerunning_same_invoice_is_caught()
    test_split_order_independent()
    print("ALL SCENARIOS PASS")
