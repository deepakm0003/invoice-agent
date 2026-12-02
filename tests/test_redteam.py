"""Red Team regression: generate N never-seen invoices with random planted
problems and require every one to be graded PASS (planted problems caught,
traps handled, no false alarms on clean invoices).

Run:  python tests/test_redteam.py [N]      (default 40)
"""
import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

os.environ.update(STAGE_DELAY_MS="0", USE_AI="off", AS_OF_DATE="2026-11-26", VAR_DIR=tempfile.mkdtemp(prefix="ap-rt-"))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import db, redteam  # noqa: E402
from app.pipeline import runner  # noqa: E402


def test_redteam(n: int = 40):
    db.reset()
    for f in ("01_happy_path_apex.pdf", "02_split_po_final_brightline.pdf"):  # give the ledger history to duplicate
        rid = runner.new_run(f, (ROOT / "samples" / f).read_bytes(), "test")
        runner.process(rid)
    failed = Counter()
    for seed in range(n):
        rid = redteam.launch(seed=seed, wait=True)
        rt = json.loads(db.query("SELECT redteam_json FROM runs WHERE id=?", (rid,))[0]["redteam_json"])
        if not rt["grade"]["passed"]:
            bad = [c for c in rt["grade"]["checks"] if not c["ok"]]
            print("FAIL seed", seed, rt["truth"]["mutations"], bad)
            failed.update(c["label"] for c in bad)
    s = redteam.scoreboard()["stats"]
    print(f"{s['passed']}/{s['invoices']} passed | caught {s['caught']}/{s['planted']} planted problems | "
          f"traps {s['traps_ok']}/{s['traps']} | false alarms {s['false_alarms']}/{s['clean']} clean invoices")
    assert not failed, dict(failed)


if __name__ == "__main__":
    test_redteam(int(sys.argv[1]) if len(sys.argv) > 1 else 40)
    print("RED TEAM PASS")
