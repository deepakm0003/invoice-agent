"""Turn findings into one decision with an explanation, an owner, next
actions and (where useful) a draft email to the vendor."""
from __future__ import annotations

from .. import config
from .checks import F, usd

RANK = {"pass": 0, "info": 1, "review": 2, "hold": 3, "reject": 4}
DECISION_FOR = {0: "APPROVED", 1: "APPROVED", 2: "NEEDS_REVIEW", 3: "ON_HOLD", 4: "REJECTED"}
LABEL = {"APPROVED": "Approved for payment", "NEEDS_REVIEW": "Needs human review",
         "ON_HOLD": "On hold", "REJECTED": "Rejected"}


def decide(inv: dict, vendor: dict | None, po: dict | None, po_info: dict, findings: list[dict]) -> dict:
    R = config.RULES
    worst = max((RANK[f["severity"]] for f in findings), default=0)
    total = inv.get("total") or 0

    # approval-matrix rules apply only to invoices that would otherwise auto-approve
    if worst <= 1 and total > R["auto_approve_limit"]:
        findings.append(F("ABOVE_APPROVAL_LIMIT", "review", f"{usd(total)} is above the {usd(R['auto_approve_limit'])} auto-approval limit",
                          "Everything matched, but policy requires a second approver at this amount.", owner="Controller",
                          action="Second approval required", stage="decision"))
        worst = 2
    if worst <= 1 and po_info.get("method") == "inferred" and total > R["inferred_po_auto_approve_limit"]:
        findings.append(F("INFERRED_PO_LIMIT", "review", "PO was inferred and amount is above the inferred-PO limit",
                          f"Auto-approval on an inferred PO is capped at {usd(R['inferred_po_auto_approve_limit'])}.",
                          owner="AP clerk", action="Confirm the inferred PO", stage="decision"))
        worst = 2

    decision = DECISION_FOR[worst]
    blocking = sorted([f for f in findings if RANK[f["severity"]] >= 2], key=lambda f: -RANK[f["severity"]])
    assignee = blocking[0]["owner"] if blocking else None
    if assignee and po and assignee == po["owner"]:
        assignee = f"{po['owner']} - PO owner"

    actions, seen = [], set()
    for f in blocking:
        key = (f["owner"], f["action"])
        if f["action"] and key not in seen:
            seen.add(key)
            actions.append({"owner": f["owner"], "action": f["action"], "severity": f["severity"]})
    if decision == "APPROVED":
        actions.append({"owner": "System", "action": f"Post to ledger and schedule payment ({vendor['payment_terms'] if vendor else 'per terms'}"
                        + (f", due {inv['due_date']}" if inv.get("due_date") else "") + ")", "severity": "pass"})

    vname = vendor["name"] if vendor else (inv.get("vendor_name") or "Unknown vendor")
    ponum = po["po_number"] if po else "no PO"
    if decision == "APPROVED":
        notes = [f["title"] for f in findings if f["severity"] == "info" and f["code"] in ("PO_INFERRED", "TAX_INCLUSIVE")]
        headline = f"Approved: {usd(total)} to {vname}, matched to {ponum}."
        reasons = ["All control checks passed."] + notes
    else:
        more = len({f["code"] for f in blocking}) - 1
        headline = f"{blocking[0]['title']}." + (f" (+{more} more issue{'s' if more > 1 else ''})" if more > 0 else "")
        reasons = [f["title"] + (f" - {f['detail']}" if f["detail"] else "") for f in blocking]

    email = None
    asks = [f["vendor_ask"] for f in findings if f.get("vendor_ask") and RANK[f["severity"]] >= 2]
    fraud_hold = any(f["code"] in ("BANK_DETAILS_CHANGED", "BANK_CHANGE_NOTICE") for f in findings)
    if asks and vendor and not fraud_hold:
        num = inv.get("invoice_number") or "(no number)"
        body = [f"Hello {vname} accounts team,", "",
                f"We have received your invoice {num} for {usd(total)}"
                + (f" referencing {ponum}" if po else "") + ". Before we can process it we need the following:", ""]
        body += [f"  {i}. {a}" for i, a in enumerate(dict.fromkeys(asks), 1)]
        body += ["", "Please reply to this email with the corrected document.", "",
                 "Thank you,", f"Accounts Payable, {config.BUYER_NAME}"]
        email = {"to": vendor["contact_email"], "subject": f"Invoice {num} - action needed",
                 "body": "\n".join(body),
                 "note": "Sent to the contact on the vendor master, not the address on the invoice."}
    elif fraud_hold and vendor:
        email = {"to": None, "subject": None, "body": None,
                 "note": f"No email drafted: bank-detail changes must be verified by phone using the vendor-master "
                         f"number ({vendor['phone']}), never by replying to the invoice."}

    return {"decision": decision, "label": LABEL[decision], "headline": headline, "reasons": reasons,
            "assignee": assignee, "next_actions": actions, "vendor_email": email}
