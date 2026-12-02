# LedgerLens: AP invoice agent (Zamp ASA case study, PS-1)

**🔗 Live app: https://ledgerlens-0r3p.onrender.com**

> Hosted on Render's free plan: if nobody has used it for 15 minutes, the first visit takes about a minute to wake up. Click **Reset demo** (top right) before trying the scenarios.

Takes a vendor invoice PDF and turns it into a **reasoned decision**: *Approved*, *Needs review*, *On hold* or *Rejected*. Every step in between shows up live in the UI.

```
PDF ─► Receive ─► Read (text layer / OCR) ─► Extract fields ─► Validate ─► Verify vendor
    ─► Duplicate check ─► Match PO (quoted or inferred) ─► 3-way match ─► Decision + owner + vendor email
```

* **Red Team mode**: creates *brand-new* invoices that nobody has seen, with a random vendor, PO, layout and quantities. It plants fraud, errors or awkward-but-legitimate traps in them (price creep, over-billing, swapped bank account, re-sent old invoice, look-alike vendor, wrong totals, missing number, scanned copy, missing PO, tax-inclusive prices). The process only sees the PDF, while the generator knows what it planted, so every run is **graded automatically**. Use "Surprise me" for one invoice, or "Stress test" for 10 in a row. Current record: **100/100 unseen invoices passed: 98/98 planted problems caught, 41/41 traps handled, 0 false alarms**.
* **Evidence boxes**: every value the process acts on is boxed on the invoice image where it was printed. This works on scanned images too. Boxes turn amber or red on the exact value that failed a check, such as the swapped bank account or the overpriced line. Hover any field in the pipeline to spotlight it on the page, or use "Enlarge" for a full-size view.
* **Live run view**: each of the 9 stages streams in as it runs (Server-Sent Events). You can expand any stage to see what it read, what it compared, and why.
* **Decision path**: a map of the 9 stages on every run, coloured pass / review / hold / fail. The stages that decided the outcome are marked **Decisive**, with their path to the decision highlighted. Click a stage to open its checks.
* **Review queue**: one page for every invoice that needs a person (on hold first, then needs review), with the reason, owner and amount. Approve or reject inline with a required audit note. A menu badge and a pop-up announce each new arrival.
* **Dashboard**: outcomes, touchless rate, value approved or stopped, exception reasons, the review queue by owner, and the full run history.
* **Purchase orders**: the procurement data the process matches against, with billing progress. This is where split invoices become visible.
* **How it decides**: the process map, every threshold, and the vendor master, written in plain English for a non-technical buyer.
* **Human in the loop**: an invoice in *Needs review* or *On hold* can be approved or rejected in the UI. The reviewer must add a note, which is kept for the audit trail.
* **AP mailbox**: any PDF saved to `var/inbox/` is picked up automatically, the same way an emailed invoice would be.

## Run it

```powershell
cd invoice-agent
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000. On the **Process** page, run the scenarios in order, or click **Run all demo scenarios** on the Dashboard. Use **Reset demo** to start again from a clean ledger.

**AI extraction (optional).** Set `ANTHROPIC_API_KEY` and Claude (`claude-opus-5-5` by default; override it with `CLAUDE_MODEL`) will read each PDF, scanned pages included, into a fixed schema. The local parser still runs on every invoice and cross-checks the total, invoice number and bank account. Without a key, the local parser and OCR do the extraction. **The decision logic is the same in both modes.**

Tests:

```powershell
.venv\Scripts\python tests\test_scenarios.py      # the 9 demo scenarios, re-submission, order dependency
.venv\Scripts\python tests\test_ai_path.py        # Claude extraction path, cross-check, API-failure fallback (fake client, no key needed)
.venv\Scripts\python tests\test_redteam.py 100    # 100 never-seen invoices with planted problems, all must be graded PASS
```

Regenerate the test data (POs, vendors, receipts, ledger history and the 9 PDFs) from one spec:

```powershell
.venv\Scripts\python scripts\generate_samples.py
```

## Scenarios

| # | Scenario | What makes it hard | Expected |
|---|---|---|---|
| HP | Apex, clean text PDF | n/a | Approved |
| 1a | Brightline, final split instalment (40 of 100) | must check against the **PO balance**, not the full PO | Approved |
| 1b | Brightline, a further 15 units on the same PO | PO is already fully billed; the vendor is **over-billing** | Needs review |
| 2 | Delta, **scanned image, no PO number** | OCR. Two open POs have the *identical* $2,870 subtotal, so the PO must be inferred from line items, not from the amount | Approved (PO inferred) |
| 3 | Apex "payment reminder", `AIS-020877` | **near-duplicate** of already-approved `AIS-20877`; an exact-match check would pay it twice | Rejected |
| 4 | Cobalt, perfect PO match, **new bank account** | classic payment-fraud pattern; everything else is correct | On hold |
| + | Evergreen, prices **include tax** | naive matching flags every line +8.25% | Approved |
| + | Brightline, unit price +6.6% | above the 2% tolerance, so it goes to the PO owner with a credit-note email | Needs review |
| + | Evergreen, no invoice number or date | cannot be posted or duplicate-checked | Rejected + vendor email |

See [docs/DECISIONS.md](docs/DECISIONS.md) for the design choices and assumptions, and [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) for the 5-minute demo.

## Layout

```
app/
  main.py               FastAPI: API, SSE stream, inbox watcher, static UI
  config.py             every business threshold in one place
  db.py                 SQLite ledger + run history; CSV master data (vendors, POs, receipts)
  pipeline/
    runner.py           orchestrates the 9 stages, emits live events, books to the ledger
    document.py         PDF text layer, or local OCR (RapidOCR) for scans
    extract_ai.py       Claude structured-output extraction (optional)
    extract_rules.py    deterministic extractor, tolerant of layouts and OCR
    checks.py           validation, vendor, duplicates, PO match/inference, 3-way match
    decision.py         findings -> decision, owner, next actions, vendor email
    evidence.py         locates each extracted value on the page (text layer or OCR boxes)
  redteam.py            generates unseen invoices with planted problems and grades the result
static/                 UI (plain HTML/CSS/JS, no build step)
data/                   procurement system: vendors, POs, PO lines, goods receipts, invoice history
samples/                9 invoice PDFs + manifest
scripts/generate_samples.py
tests/test_scenarios.py
```
