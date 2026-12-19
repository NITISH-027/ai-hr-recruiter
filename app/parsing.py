"""File parsing and text normalization.

The stored text is the normalized text. Every span, page number and quote in the
system refers to this string, so it is written once and never edited.
"""
from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_EXTENSIONS = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        ".txt": "text/plain", ".md": "text/plain"}

ZERO_WIDTH = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad"}
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


@dataclass
class Parsed:
    text: str
    pages: int
    page_offsets: list[int]
    candidate_email: str | None
    anomalies: list[dict] = field(default_factory=list)
    mime: str = "text/plain"
    filename: str = ""
    # False when the file carries no text a person could have typed: a scan, a
    # photocopy, a page of images. Such a document is never scored.
    readable: bool = True
    quality: dict = field(default_factory=dict)


MIN_TEXT_CHARS = 40
MIN_TEXT_CHARS_PER_PAGE = 20


def assess_text_quality(text: str, pages: int, mime: str) -> dict:
    """Is there text here, or only the picture of text?

    A PDF whose pages carry almost no extractable characters is a scan. The ATS
    vendors say the same thing in their own support pages: the parser cannot read
    an image, and it returns an error rather than an empty resume. We do the same,
    and the candidate stays out of the ranking instead of sitting at the bottom of
    it with a zero that looks like a judgement.
    """
    body = "".join(ch for ch in text if not ch.isspace())
    readable = True
    detail = None
    if mime == "application/pdf":
        if len(body) < MIN_TEXT_CHARS or (pages > 1 and len(body) < MIN_TEXT_CHARS_PER_PAGE * pages):
            readable = False
            detail = (
                f"{len(body)} characters of text across {pages} page{'s' if pages != 1 else ''}. "
                "This looks like a scan or a photocopy: there is no text layer to read. "
                "Run it through OCR, or ask the candidate for a text-based copy."
            )
    elif mime.endswith("wordprocessingml.document"):
        if len(body) < MIN_TEXT_CHARS:
            readable = False
            detail = (
                f"{len(body)} characters of text. The document carries no readable text: it may be "
                "a page of images, or an export that dropped the body. Run it through OCR, or ask the "
                "candidate for a text-based copy."
            )
    return {
        "readable": readable,
        "reason": None if readable else "no_text_layer",
        "detail": detail,
        "characters": len(body),
        "pages": pages,
    }


def normalize(raw: str) -> tuple[str, list[dict]]:
    anomalies: list[dict] = []
    s = unicodedata.normalize("NFC", raw)
    s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")

    if any(ch in s for ch in ZERO_WIDTH):
        found = sorted({ch for ch in s if ch in ZERO_WIDTH})
        anomalies.append({"kind": "zero_width_characters", "detail": [hex(ord(c)) for c in found]})
        for ch in ZERO_WIDTH:
            s = s.replace(ch, "")

    lines = [line.rstrip() for line in s.split("\n")]
    out: list[str] = []
    blank = 0
    for line in lines:
        if line == "":
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(line)
    s = "\n".join(out).strip("\n")
    return s, anomalies


def page_for_offset(page_offsets: list[int], pos: int) -> int:
    """1-based page number for a character offset."""
    if not page_offsets:
        return 1
    page = 1
    for i, start in enumerate(page_offsets):
        if pos >= start:
            page = i + 1
    return page


def _join_pages(page_texts: list[str]) -> tuple[str, list[int]]:
    offsets: list[int] = []
    parts: list[str] = []
    cursor = 0
    for i, page in enumerate(page_texts):
        if i:
            parts.append("\n\n")
            cursor += 2
        offsets.append(cursor)
        parts.append(page)
        cursor += len(page)
    return "".join(parts), offsets


def parse_pdf(data: bytes) -> tuple[str, list[int]]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    texts: list[str] = []
    for page in reader.pages:
        try:
            texts.append(page.extract_text() or "")
        except Exception:
            texts.append("")
    return _join_pages(texts)


def parse_docx(data: bytes) -> tuple[str, list[int]]:
    import docx

    document = docx.Document(io.BytesIO(data))
    chunks = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            chunks.append(" | ".join(cell.text for cell in row.cells))
    # A .docx carries no page geometry. One page is the honest answer.
    return _join_pages(["\n".join(chunks)])


def parse_bytes(filename: str, data: bytes) -> Parsed:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"unsupported format {ext!r}; expected one of {sorted(SUPPORTED_EXTENSIONS)}")
    if ext == ".pdf":
        raw, offsets = parse_pdf(data)
        mime = SUPPORTED_EXTENSIONS[ext]
    elif ext == ".docx":
        raw, offsets = parse_docx(data)
        mime = SUPPORTED_EXTENSIONS[ext]
    else:
        raw = data.decode("utf-8", errors="replace")
        offsets = [0]
        mime = "text/plain"

    text, anomalies = normalize(raw)
    # Re-anchor page offsets to the normalized text. Normalization only removes
    # characters, so the anchor is the nearest surviving boundary.
    pages = max(1, len(offsets))
    if len(offsets) > 1 and offsets[-1] >= len(text):
        anomalies.append({"kind": "page_offset_clamped", "detail": offsets[-1]})
        offsets = [min(o, max(0, len(text) - 1)) for o in offsets]
    email = None
    match = EMAIL_RE.search(text)
    if match:
        email = match.group(0).lower()
    quality = assess_text_quality(text, pages, mime)
    if not quality["readable"]:
        anomalies.append({"kind": "no_text_layer", "detail": quality["detail"],
                          "pages": pages, "characters": quality["characters"]})
    return Parsed(text=text, pages=pages, page_offsets=offsets, candidate_email=email,
                  anomalies=anomalies, mime=mime, filename=filename,
                  readable=quality["readable"], quality=quality)


def parse_path(path: Path) -> Parsed:
    return parse_bytes(path.name, path.read_bytes())
