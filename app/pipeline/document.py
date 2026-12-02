"""Read a PDF into text. Uses the embedded text layer when there is one and
falls back to OCR (RapidOCR, runs locally - no external service) for scans."""
from __future__ import annotations

import hashlib
import os
import threading
from dataclasses import dataclass, field

import numpy as np
import pdfplumber
import pymupdf

_ocr_engine = None
# Memory: one OCR call peaks at ~600 MB on a full-quality page (the text detector runs on
# the whole page image, so its memory grows with the image's area). On a host with less
# RAM, set OCR_MAX_SIDE_PX (e.g. 1400 -> ~380 MB peak) at some cost in reading accuracy:
# 99/100 on the Red Team at 1400 vs 100/100 at full quality. Unset = full quality.
OCR_MAX_SIDE_PX = int(os.getenv("OCR_MAX_SIDE_PX", "0")) or None
# One OCR at a time: two in parallel would double the peak.
_ocr_lock = threading.Lock()


def _ocr():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR()
    return _ocr_engine


@dataclass
class DocText:
    text: str
    method: str                 # text-layer | ocr
    pages: int
    chars: int
    ocr_confidence: float | None = None
    ocr_lines: int = 0
    notes: list[str] = field(default_factory=list)
    words: list[dict] = field(default_factory=list)       # {t, p, x0, y0, x1, y1} - coords as 0..1 of the page
    table_rows: list[str] = field(default_factory=list)   # rows from detected tables (fallback for line items)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def page_count(data: bytes) -> int:
    with pymupdf.open(stream=data, filetype="pdf") as d:
        return d.page_count


def read_pdf(data: bytes) -> DocText:
    words, rows = [], []
    with pdfplumber.open(__import__("io").BytesIO(data)) as pdf:
        pages = len(pdf.pages)
        text = "\n".join((p.extract_text() or "") for p in pdf.pages)
        if len(text.strip()) >= 40:
            for pi, p in enumerate(pdf.pages):
                W, H = float(p.width), float(p.height)
                for w in p.extract_words():
                    words.append({"t": w["text"], "p": pi, "x0": w["x0"] / W, "y0": w["top"] / H,
                                  "x1": w["x1"] / W, "y1": w["bottom"] / H})
                try:
                    for tbl in p.extract_tables():
                        for r in tbl:
                            cells = [str(c).replace("\n", " ").strip() for c in r if c not in (None, "")]
                            if cells:
                                rows.append(" ".join(cells))
                except Exception:
                    pass
    # A real text layer has plenty of characters; a scan has none (or a few
    # stray ones from a scanner stamp).
    if len(text.strip()) >= 40:
        return DocText(text=text, method="text-layer", pages=pages, chars=len(text), words=words, table_rows=rows)
    return _ocr_pdf(data, pages)


def _ocr_pdf(data: bytes, pages: int) -> DocText:
    with _ocr_lock:
        return _ocr_pdf_locked(data, pages)


def _ocr_pdf_locked(data: bytes, pages: int) -> DocText:
    engine = _ocr()
    all_lines, confs, words = [], [], []
    with pymupdf.open(stream=data, filetype="pdf") as d:
        for page in d:
            if OCR_MAX_SIDE_PX:
                zoom = min(200 / 72, OCR_MAX_SIDE_PX / max(page.rect.width, page.rect.height))
                pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
            else:
                pix = page.get_pixmap(dpi=200)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            result, _ = engine(img)
            W, H = pix.width, pix.height
            del img, pix
            for box, txt, conf in result or []:
                confs.append(float(conf))
                xs, ys = [q[0] for q in box], [q[1] for q in box]
                words.append({"t": txt, "p": page.number, "x0": min(xs) / W, "y0": min(ys) / H,
                              "x1": max(xs) / W, "y1": max(ys) / H})
            all_lines.extend(_group_lines(result or []))
    text = "\n".join(all_lines)
    return DocText(text=text, method="ocr", pages=pages, chars=len(text),
                   ocr_confidence=round(sum(confs) / len(confs), 3) if confs else 0.0,
                   ocr_lines=len(all_lines), words=words,
                   notes=["No text layer found - document is a scanned image, OCR applied."])


def _group_lines(result) -> list[str]:
    """OCR returns word boxes; rebuild reading-order lines by clustering on the
    vertical centre (tolerant of a slightly skewed scan)."""
    items = []
    for box, txt, _conf in result:
        ys = [p[1] for p in box]
        xs = [p[0] for p in box]
        items.append(((min(ys) + max(ys)) / 2, min(xs), max(ys) - min(ys), txt))
    items.sort(key=lambda t: t[0])
    rows: list[list] = []
    for it in items:
        if rows:
            row = rows[-1]
            yc = sum(r[0] for r in row) / len(row)
            h = max(r[2] for r in row)
            if abs(it[0] - yc) <= max(10, 0.6 * h):
                row.append(it)
                continue
        rows.append([it])
    return [" ".join(t[3] for t in sorted(r, key=lambda t: t[1])) for r in rows]
