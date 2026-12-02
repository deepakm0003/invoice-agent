"""Exercises the Claude extraction path WITHOUT calling the API: the SDK's
messages.parse is replaced by a fake that returns what Claude would return.
Proves the wiring (structured output -> pipeline -> cross-check -> decision)
and the fallback when the API fails.

Run:  python tests/test_ai_path.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

os.environ.update(STAGE_DELAY_MS="0", USE_AI="on", AS_OF_DATE="2026-11-26", VAR_DIR=tempfile.mkdtemp(prefix="ap-ai-"),
                  ANTHROPIC_API_KEY="test-key-not-real")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import anthropic  # noqa: E402

from app import db  # noqa: E402
from app.pipeline import extract_ai, runner  # noqa: E402

HAPPY = dict(vendor_name="Apex Industrial Supply Co.", vendor_tax_id="74-2318840", invoice_number="AIS-20931",
             invoice_date="2026-11-18", due_date="2026-12-18", po_reference="4500101", currency="USD", subtotal=1620.0,
             tax_amount=133.65, tax_rate_pct=8.25, prices_include_tax=False, total=1753.65, bank_account_last4="4821",
             bank_change_notice=False,
             line_items=[dict(sku="HB-M8-50", description="Hex bolts M8x50, zinc (box of 100)", quantity=40, unit_price=18.5, amount=740.0),
                         dict(sku="WSH-M8", description="Flat washers M8 (box of 200)", quantity=40, unit_price=6.25, amount=250.0),
                         dict(sku="SAFE-GL-L", description="Nitrile safety gloves, size L (case)", quantity=15, unit_price=42.0, amount=630.0)])


def fake_parse(fields, calls):
    def parse(self, **kw):
        calls.append(kw)
        assert kw["model"] and kw["output_format"] is extract_ai.InvoiceFields
        assert kw["messages"][0]["content"][0]["type"] == "document"
        return SimpleNamespace(stop_reason="end_turn", parsed_output=extract_ai.InvoiceFields(**fields), model=kw["model"],
                               usage=SimpleNamespace(input_tokens=1800, output_tokens=420))
    return parse


def run(name):
    rid = runner.new_run(name, (ROOT / "samples" / name).read_bytes(), "test")
    runner.process(rid)
    return json.loads(db.query("SELECT result_json FROM runs WHERE id=?", (rid,))[0]["result_json"])


def test_claude_extraction_drives_pipeline():
    db.reset()
    calls = []
    anthropic.resources.messages.Messages.parse = fake_parse(HAPPY, calls)
    r = run("01_happy_path_apex.pdf")
    assert calls, "Claude was not called"
    assert r["extraction"]["method"] == "claude"
    assert r["decision"]["decision"] == "APPROVED"
    assert "CROSS_CHECK_OK" in {f["code"] for f in r["findings"]}


def test_cross_check_catches_misread_total():
    db.reset()
    anthropic.resources.messages.Messages.parse = fake_parse({**HAPPY, "total": 1573.65}, [])  # digits transposed
    r = run("01_happy_path_apex.pdf")
    codes = {f["code"] for f in r["findings"]}
    assert "EXTRACTION_DISAGREEMENT" in codes and r["decision"]["decision"] != "APPROVED"


def test_api_failure_falls_back_to_local_parser():
    db.reset()

    def boom(self, **kw):
        raise anthropic.APIConnectionError(request=None)
    anthropic.resources.messages.Messages.parse = boom
    r = run("01_happy_path_apex.pdf")
    assert r["extraction"]["method"] == "rules"
    assert "AI_FALLBACK" in {f["code"] for f in r["findings"]}
    assert r["decision"]["decision"] == "APPROVED"


if __name__ == "__main__":
    test_claude_extraction_drives_pipeline()
    test_cross_check_catches_misread_total()
    test_api_failure_falls_back_to_local_parser()
    print("AI PATH TESTS PASS")
