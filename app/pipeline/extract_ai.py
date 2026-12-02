"""Claude-based extraction. Claude reads the PDF itself (text or scanned page
images) and returns a schema-validated JSON object via structured outputs.

The LLM is used ONLY to turn a messy document into structured fields. Every
decision downstream (matching, tolerances, approve/reject) is deterministic
code, so the outcome is explainable and auditable."""
from __future__ import annotations

import base64
import os
from typing import List, Optional

from pydantic import BaseModel, Field

from .. import config


class LineItem(BaseModel):
    sku: Optional[str] = Field(None, description="Vendor part number / SKU if printed, else null")
    description: str
    quantity: float
    unit_price: float
    amount: float


class InvoiceFields(BaseModel):
    vendor_name: Optional[str]
    vendor_tax_id: Optional[str] = Field(None, description="EIN / Tax ID of the vendor, e.g. 12-3456789")
    invoice_number: Optional[str] = Field(None, description="Exactly as printed. null if absent - never invent one")
    invoice_date: Optional[str] = Field(None, description="ISO YYYY-MM-DD, null if absent")
    due_date: Optional[str] = Field(None, description="ISO YYYY-MM-DD, null if absent")
    po_reference: Optional[str] = Field(None, description="Buyer purchase order number exactly as printed, null if absent")
    currency: Optional[str] = Field(None, description="ISO currency code, e.g. USD")
    subtotal: Optional[float] = Field(None, description="Pre-tax subtotal if printed, else null")
    tax_amount: Optional[float] = Field(None, description="Tax amount if printed as a separate line, else null")
    tax_rate_pct: Optional[float] = Field(None, description="Tax rate in percent if printed, e.g. 8.25")
    prices_include_tax: bool = Field(description="true if the invoice states that prices/amounts already include tax")
    total: Optional[float] = Field(None, description="Total amount payable")
    bank_account_last4: Optional[str] = Field(None, description="Last 4 digits of the remit-to bank account, null if absent")
    bank_change_notice: bool = Field(description="true if the invoice announces new/changed banking or remittance details")
    line_items: List[LineItem]


PROMPT = """You are the data-capture step of an accounts-payable process for {buyer}.
Extract the fields of the attached vendor invoice exactly as printed.

Rules:
- Do not guess or infer. If a field is not printed on the document, return null.
- Amounts are plain numbers (no currency symbols or thousands separators).
- Dates are ISO YYYY-MM-DD.
- If unit prices are stated to include tax, keep them as printed and set prices_include_tax=true.
- line_items are the billed goods/services rows only (not subtotal/tax/total rows)."""


def available() -> bool:
    if config.USE_AI == "off":
        return False
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


class AIExtractionError(Exception):
    pass


def extract(pdf_bytes: bytes) -> tuple[dict, dict]:
    """Returns (fields, meta). Raises AIExtractionError on any failure so the
    caller can fall back to the local extractor."""
    import anthropic

    client = anthropic.Anthropic(timeout=90.0, max_retries=2)
    try:
        response = client.messages.parse(
            model=config.CLAUDE_MODEL,
            max_tokens=16000,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                    "data": base64.standard_b64encode(pdf_bytes).decode()}},
                    {"type": "text", "text": PROMPT.format(buyer=config.BUYER_NAME)},
                ],
            }],
            output_format=InvoiceFields,
        )
    except anthropic.AuthenticationError as e:
        raise AIExtractionError("Claude API key rejected") from e
    except anthropic.RateLimitError as e:
        raise AIExtractionError("Claude API rate limited") from e
    except anthropic.APIStatusError as e:
        raise AIExtractionError(f"Claude API error {e.status_code}") from e
    except anthropic.APIConnectionError as e:
        raise AIExtractionError("Could not reach the Claude API") from e

    if response.stop_reason == "refusal":
        raise AIExtractionError("Claude declined the request")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise AIExtractionError("Claude response incomplete")

    fields = response.parsed_output.model_dump()
    meta = {"model": response.model, "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens}
    return fields, meta
