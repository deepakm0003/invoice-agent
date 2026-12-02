# 5-minute demo script

**Before recording:** click **Reset demo** (top right). Open the Process page. Close other tabs.

| Time | Do | Say (roughly) |
|---|---|---|
| 0:00–0:30 | Show the Process page | "AP teams open every invoice PDF, find the PO in a spreadsheet, check the numbers and decide. This process does that end to end. AI reads the document; explicit rules make the decision, so every decision can be explained and audited." |
| 0:30–1:30 | **Run the happy path** (Apex) | Point at each stage as it streams in: "It reads the text layer, extracts the fields and line items, checks that the arithmetic adds up, matches the vendor by tax ID, confirms there's no duplicate, finds the PO quoted on the invoice…" Expand **3-way match**: "price against the PO, quantity against what the warehouse received, and against what's already been billed. All match, so it's approved and scheduled for payment." |
| 1:30–2:15 | **Run 1a, then 1b** (Brightline split PO) | "This PO is for 100 controllers; 60 were billed last month. 1a bills the last 40: approved, because it's checked against the *remaining balance*." Run 1b: "Now they bill 15 more. Nothing is left on the PO, so it goes to the PO owner, Arjun, with the history." Open **Purchase orders** to show the PO at 100% billed. |
| 2:15–3:00 | **Run 2** (scanned Delta, no PO) | "This is a photocopy: no text and no PO number. It runs OCR, then scores all three of Delta's open POs. Two of them have the *exact same* $2,870 value, so the amount alone can't decide. The line items can: 100% vs 48%. Inferred PO, approved, and the vendor is asked to quote the PO next time." |
| 3:00–3:30 | **Run 3** (duplicate) | "The vendor re-sent an old invoice as a 'payment reminder' and changed the number from 20877 to 020877. Exact matching would pay it twice. Normalised matching catches it: rejected." |
| 3:30–4:15 | **Run 4** (Cobalt bank change) | "Everything matches the PO perfectly, but the bank account is new. That's the classic payment-fraud pattern. It's held, assigned to the AP manager, with an instruction to call the number *in our vendor master*. It deliberately doesn't draft an email, because replying to the fraudster is exactly the mistake." Optional: type a note and reject it, to show the human in the loop. |
| 4:15–4:45 | **Red Team** → select *Bank account swapped* + *Scanned copy* + *Price creep* → Generate | "You might be wondering whether it only works on files I prepared. So let's attack it. This invoice was just generated: random vendor, random PO, scanned, with a swapped bank account and a 5% price creep hidden inside. The process only sees the PDF." Watch it run, then point at the Red Team card: all caught, PASSED. Open **⤢ Enlarge**: "and here's exactly where on the page it found each problem." Then flash the Red Team scoreboard: "100 out of 100 unseen invoices." |
| 4:45–5:00 | **Dashboard** (quick) | "Every run ends up here: touchless rate, value stopped, and who owns the open queue. Next I'd add a real mailbox, an ERP connector, and learning from reviewer overrides." |
| (if time) | **How it decides** | "Every run: touchless rate, value approved, payments stopped, why invoices stopped, and who owns the queue. The rules page shows every threshold in plain English, and it all lives in one config file. Next I'd add a real mailbox, an ERP connector, and learning from reviewer overrides." |

## Live interview order

Reset → HP → 1a → 1b → 2 → 3 → 4 → (extras if asked: tax-inclusive, price variance + vendor email, missing fields) → Dashboard.

Extras worth having ready:
- **Re-run the happy path**: it's rejected as a duplicate (same file hash). This shows the ledger has state.
- **Run 1b before 1a** (after a reset): 1b is approved and then 1a gets flagged. The logic depends on the PO state, not on which invoice is "the bad one".
- **Drop the PDF into `var/inbox/`** to show mailbox intake.
- **Upload an unseen invoice** (with an API key set): Claude extracts it. An unknown vendor → *Needs review*, routed to the vendor-master team.

**Interview power move:** let the interviewer pick the Red Team chips. They choose the attack, the invoice is generated on the spot, and the process handles it live. Before the interview, run **Stress test** a few times so the scoreboard shows a big sample.

## Likely questions

- *Isn't Red Team just testing your own generator?* The generator and the pipeline share nothing but the PDF. The pipeline never sees the ground truth. Red Team also found 3 real bugs in my own parser, which is exactly what it's for. With an API key, Claude does the reading, and Red Team then tests Claude too.

- *Why not let the LLM decide?* Decisions about money must be consistent and auditable. The LLM does the part rules are bad at (messy documents); rules do the part an LLM is bad at (consistency, thresholds, traceability).
- *What if extraction is wrong?* Arithmetic validation (lines → subtotal → tax → total) catches most misreads. In AI mode a second, independent parser cross-checks the total, invoice number and bank account. If they disagree, the invoice goes to a human.
- *How do you set the tolerances?* With the AP and finance owners. They're in one config file. Next step: tune them per vendor from reviewer overrides.
- *Scale?* Each invoice is independent apart from the ledger lookups. It runs in about 1 s without the display pacing (`STAGE_DELAY_MS=0`); OCR adds about 5 s per scanned page.
