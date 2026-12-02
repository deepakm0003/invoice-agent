# Design decisions and assumptions

Written so I can defend each choice in the interview.

## 1. Process map

| # | Stage | Input → output | Decision points |
|---|---|---|---|
| 1 | Receive | PDF (upload / mailbox / sample) → file + SHA-256 fingerprint | n/a |
| 2 | Read | PDF → text | Is there a text layer? If not, it is a scan → run OCR. OCR confidence < 80% → review |
| 3 | Extract | text / PDF → fixed schema (vendor, number, dates, PO ref, lines, subtotal, tax, total, bank last 4, "prices include tax", "bank change notice") | AI available? AI result disagrees with the parser on a money-critical field → review |
| 4 | Validate | fields → findings | Number / date / total missing → **reject**. Arithmetic doesn't add up → review. Future-dated or > 180 days old → review |
| 5 | Vendor | name / tax ID → vendor master record | Unknown → review. Blocked → **reject**. Bank account differs or a "new bank details" notice → **hold** |
| 6 | Duplicates | vendor + number + amount + file hash → ledger hits | Same file or same *normalised* number → **reject**. Same amount within 10 days → review |
| 7 | Match PO | PO ref or vendor's open POs → PO | Ref found → use it. Missing or not found → score candidates → confident? use it : review |
| 8 | 3-way match | invoice lines × PO lines × goods receipts × prior invoices | Price > +2% → review. Qty > PO balance → review (over-billed). Qty > received-not-billed → **hold** (not received) |
| 9 | Decide | all findings → one decision | Worst severity wins. A match over $25k still → review (Controller). Inferred PO over $10k → review |

## 2. Key choices

**AI reads the document; rules make the decision.** An LLM is the right tool for turning a messy PDF into structured data: it handles any layout and any scan. It is the wrong tool for deciding whether to pay $20,000. Matching, tolerances and approvals are deterministic code, so the same invoice always gets the same decision, every decision can be traced to a specific finding, and finance can audit it. Every threshold lives in `app/config.py` and is shown on the "How it decides" page.

**Two independent readers.** With an API key set, Claude extracts the fields and the local parser runs as well. If they disagree on the total, the invoice number or the bank account, the invoice goes to review instead of trusting either one. Cross-checking costs very little and catches extraction errors on exactly the fields that move money.

**Works without AI.** With no API key, the local parser plus local OCR handles all 9 scenarios. This was deliberate, so a demo can't break because of network, API rate limits or a missing key. It also shows the extraction layer can be swapped out.

**Severity model, not a single score.** Findings are `pass / info / review / hold / reject`, and the most severe one decides. That gives four outcomes that each mean something different to the AP team:
- *Rejected*: cannot be paid as sent. Goes back to the vendor.
- *On hold*: must not be paid until something outside the invoice happens (a verification call, a goods receipt).
- *Needs review*: a person must make a judgement call. Routed to a specific owner (PO owner, Controller, vendor master team).
- *Approved*: posted to the ledger and scheduled.

**Every exception gets an owner and an action.** "Needs review" on its own isn't useful. Each finding says who has to act and what they should do. For example, the PO owner is asked to approve the price change or request a credit note. Where the vendor needs to act, an email is drafted from the specific findings.

**The ledger is stateful.** Each processed invoice is written to the AP ledger, so later invoices are checked against it. That is what makes split billing and duplicate detection real, not just simulated. It's also why scenario 1b depends on 1a.

## 3. Why these edge cases

| Edge case | The naive approach fails because… | What the process does |
|---|---|---|
| **Split PO / over-billing** | It compares the invoice to the *full* PO value, so every partial invoice "fits" | Tracks ordered, received and billed-so-far per PO line; billing beyond the balance goes to the PO owner |
| **Scanned, no PO** | No text to read, and matching on the amount alone is ambiguous (PO-4500103 and PO-4500107 both have a $2,870 subtotal) | OCR, then scores every open PO for the vendor on line match (60%), quantity fit (25%) and amount fit (15%). Requires ≥80% confidence and a ≥20-point lead over the runner-up |
| **Near-duplicate** | `AIS-020877` ≠ `AIS-20877` as strings, so an exact-match check pays twice | Normalises numbers (removes punctuation and leading zeros) and also checks same file hash and same vendor + amount within 10 days |
| **Changed bank details** | The invoice matches the PO perfectly, so a pure 3-way match approves it | Compares the remit-to account with the vendor master and also flags "new bank details" wording. Holds the invoice and says to call the vendor on the **vendor-master phone number**, not the one on the invoice. Deliberately drafts *no* email, because replying to the fraudster is the failure mode |

The extra scenarios (tax-inclusive pricing, price variance, missing fields) cover the other variations the brief mentions: tax embedded vs separate, amounts close but not exact, and critical information missing.

## 3b. Red Team mode: proving it works on inputs I didn't prepare

Any demo with hand-made files raises the question "does it only work on those?" Red Team mode answers it. It generates a fresh invoice (random vendor, PO, layout, quantities and date), plants 0–3 problems in it, and keeps the ground truth away from the pipeline. Each run is then graded on three things:
- **Attacks/errors caught**: was the planted problem flagged by the right check?
- **Traps handled**: did a legitimate-but-awkward invoice (scan, no PO, tax-inclusive) avoid a false alarm? A missing PO counts as handled only if the process inferred the *right* PO or stopped for a human. Guessing wrong fails.
- **Decision**: was payment stopped when something was planted, and approved when nothing was?

Red Team also found real weaknesses in my first version, which I then fixed:
1. The parser read "Please reference the **invoice number with** your payment" as invoice number "with". Fix: an ID must contain a digit.
2. OCR drops a lone single-digit quantity ("5") on scans. Fix: if amount ÷ unit price is an exact whole number, recover the quantity and *say so* on the invoice (`QTY_RECOVERED`).
3. Over-billing combined with a missing PO was reported as "ambiguous PO". Fix: if the items clearly belong to one PO that has nothing left to bill, call it what it is, over-billing.

After the fixes: **100/100 unseen invoices pass; 98/98 planted problems caught; 0 false alarms on 26 clean invoices** (`tests/test_redteam.py 100`).

## 3c. Evidence boxes

Each extracted value is located on the page, from text-layer word coordinates or OCR boxes, and drawn as a box. When a check fails on a value, its box turns amber or red. That turns "trust me, the AI read it" into "here is exactly where it read it", which is what an auditor or AP manager needs before trusting automation. Across the 9 demo invoices, 100% of extracted values are located, including on the scan.

## 4. Assumptions (made rather than asked, as the guide suggests)

- One buyer entity (Halden Robotics Inc.), USD only. Another currency → review.
- Sales tax 8.25% on goods POs; freight is not taxed. The rate comes from the PO.
- Price tolerance is **+2% per unit price** (being billed less than the PO price is noted, not blocked); total tolerance is 0.5% / $1 for rounding.
- Auto-approval limit is $25,000 (the second approver is the Controller). Auto-approval on an *inferred* PO is limited to $10,000.
- Goods receipts are available per PO line (3-way match). Service POs are "received" via a service confirmation.
- Consumption of the PO balance counts invoices that are *approved / paid*. Invoices that are pending review don't reserve quantity. A reviewer approving one later updates the ledger.
- Duplicate checks ignore invoices that were *rejected*, because a corrected resubmission of a rejected invoice is legitimate.
- "Today" for date checks is the system date (it can be pinned with `AS_OF_DATE` for reproducible demos).
- Email intake is simulated with a watched folder (`var/inbox`). Connecting a real mailbox (IMAP / Gmail API) is plumbing, not logic.

## 5. What I'd build next

1. **Real mailbox intake** (Gmail/Outlook API) and an ERP connector instead of CSVs.
2. **Learning from reviewers**: record each override so a vendor that always rounds tax differently, for example, can have its tolerance tuned per vendor.
3. **Per-field confidence** from the extractor, shown on the document as highlighted bounding boxes.
4. **Credit notes and multi-currency**, plus line-level partial approval (pay the matched lines, dispute the rest).
5. **Role-based review queue** with SLAs and escalation.
