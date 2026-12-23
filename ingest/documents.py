"""PDF, Word and text files to passages, tables and figures, each tied to its page."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from ingest.graph import DCT, EV, KG, XSD, Lit, Review, digest, file_sha256, slug
from ingest.resolve import Gazetteer
from ingest.vision import Vision

MAX_CHARS = 1200
# Bijoy-era fonts store Bangla as Latin characters, so the extracted text is nonsense.
_LEGACY_BANGLA_FONT = re.compile(r"(Sutonny|[a-z]MJ\b)")
_CAPTION = re.compile(r"^\s*((?:Figure|Fig\.?|Map|Photo|চিত্র|ছবি|মানচিত্র)\s*[\d০-৯][^\n]{0,200})", re.I | re.M)


@dataclass
class Page:
    number: int | None
    text: str = ""
    tables: list[str] = field(default_factory=list)
    scan: bytes | None = None  # page image, when the text layer is missing or unusable
    scan_reason: str = ""
    figures: list[bytes] = field(default_factory=list)


def parse_document(path: Path) -> list[Page]:
    """Pure parsing with no KG or model access, so it can run in a worker process."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _parse_pdf(path)
    if suffix == ".docx":
        return _parse_docx(path)
    if suffix in (".txt", ".md"):
        return [Page(None, path.read_text(encoding="utf-8-sig"))]
    raise ValueError(f"Unsupported document type '{suffix}'")


def _png(image) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "PNG")
    return buffer.getvalue()


def _table_text(rows: list[list[str | None]]) -> str:
    lines = [" | ".join(" ".join((c or "").split()) for c in row) for row in rows]
    return "\n".join(line for line in lines if line.strip(" |"))


def _parse_pdf(path: Path) -> list[Page]:
    import pdfplumber

    pages: list[Page] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            out = Page(page.page_number)
            size = page.width * page.height
            pictures = [
                i for i in page.images if (i["x1"] - i["x0"]) * (i["bottom"] - i["top"]) > 0.02 * size
            ]
            chars = page.chars
            legacy = sum(1 for c in chars if _LEGACY_BANGLA_FONT.search(c["fontname"]))
            text = page.extract_text() or ""
            if legacy > 0.2 * max(len(chars), 1):
                out.scan_reason = "legacy Bangla font"
            elif text.count("(cid:") > 5:
                out.scan_reason = "unreadable font encoding"
            elif len(text.strip()) < 30 and pictures:
                out.scan_reason = "scanned page"
            if out.scan_reason:
                out.scan = _png(page.to_image(resolution=200).original)
            else:
                tables = page.find_tables()
                out.tables = [t for t in (_table_text(t.extract()) for t in tables) if t]
                boxes = [t.bbox for t in tables]
                body = page.filter(lambda o: not any(
                    x0 <= (o["x0"] + o["x1"]) / 2 <= x1 and top <= (o["top"] + o["bottom"]) / 2 <= bottom
                    for x0, top, x1, bottom in boxes
                )) if boxes else page
                out.text = body.extract_text() or ""
                px0, ptop, px1, pbottom = page.bbox
                for i in pictures:
                    box = (max(i["x0"], px0), max(i["top"], ptop), min(i["x1"], px1), min(i["bottom"], pbottom))
                    if box[0] < box[2] and box[1] < box[3]:
                        out.figures.append(_png(page.crop(box).to_image(resolution=150).original))
            pages.append(out)
            page.close()
    return pages


def _parse_docx(path: Path) -> list[Page]:
    from docx import Document
    from docx.table import Table
    from PIL import Image

    doc = Document(str(path))
    out = Page(None)
    paragraphs = []
    for block in doc.iter_inner_content():
        if isinstance(block, Table):
            out.tables.append(_table_text([[c.text for c in row.cells] for row in block.rows]))
        elif block.text.strip():
            paragraphs.append(block.text.strip())
    out.text = "\n\n".join(paragraphs)
    for rel in doc.part.rels.values():
        if "image" in rel.reltype and not rel.is_external:
            try:
                out.figures.append(_png(Image.open(io.BytesIO(rel.target_part.blob))))
            except OSError:  # EMF and WMF drawings
                continue
    return [out]


def chunk(text: str, limit: int = MAX_CHARS) -> list[str]:
    """Split on paragraphs, then sentences (including the Bangla danda), then length."""
    pieces: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if len(paragraph) <= limit:
            pieces.append(paragraph)
            continue
        for sentence in re.split(r"(?<=[.!?।])\s+", paragraph):
            while len(sentence) > limit:
                cut = sentence.rfind(" ", limit // 2, limit)
                cut = cut if cut > 0 else limit
                pieces.append(sentence[:cut])
                sentence = sentence[cut:].lstrip()
            pieces.append(sentence)
    chunks: list[str] = []
    for piece in filter(None, pieces):
        if chunks and len(chunks[-1]) + len(piece) + 1 <= limit:
            chunks[-1] += "\n" + piece
        else:
            chunks.append(piece)
    return chunks


@dataclass
class Passage:
    iri: str
    text: str
    mentions: dict[str, str]


def add_document(
    kg: KG, path: Path, rel: str, title: str, pages: list[Page], gazetteer: Gazetteer | None,
    vision: Vision | None, media_dir: Path, review: Review,
) -> list[Passage]:
    doc_id = slug(rel)
    file, passage_file = f"abox/documents/{doc_id}.ttl", f"abox/passages/{doc_id}.ttl"
    doc = kg.entity(file, kg.abox("documents", doc_id), EV + "SourceFile", title,
                    (EV + "fileName", Lit(rel)), (EV + "sha256", Lit(file_sha256(path))))
    passages: list[Passage] = []

    def add_passage(text: str, page: int | None, method: str, what: str = "") -> None:
        number = len(passages) + 1
        iri = kg.abox(f"passages/{doc_id}", f"p{page or 0}-{number}")
        mentions, unclear = gazetteer.find(text) if gazetteer else ({}, set())
        for name in unclear:
            review.add("ambiguous_mention", rel, f"'{name}' fits several places; not linked", page=page)
        where = f"p. {page}" if page else f"part {number}"
        kg.entity(passage_file, iri, EV + "Passage", f"{title}, {where}{what}",
                  (EV + "text", Lit(text)), (EV + "page", Lit(str(page), XSD + "integer") if page else None),
                  (EV + "extractionMethod", Lit(method)), (DCT + "isPartOf", doc),
                  *((EV + "mentions", m) for m in mentions.values()))
        passages.append(Passage(iri, text, mentions))

    figures = 0
    for page in pages:
        text, method = page.text, "text layer"
        if page.scan is not None:
            text = vision.ocr(page.scan) if vision else ""
            method = f"vision model {vision.model}" if vision else ""
            if not text:
                review.add("needs_ocr", rel, f"No text taken: {page.scan_reason}", page=page.number)
        for part in chunk(text):
            add_passage(part, page.number, method)
        for table in page.tables:
            # Repeat the header row so that every part of a long table can be read alone.
            header, _, body = table.partition("\n")
            for part in chunk(body, MAX_CHARS - min(len(header), 400)) or [""]:
                add_passage(f"{header}\n{part}".strip(), page.number, "table", " (table)")
        captions = _CAPTION.findall(page.text)
        for image in page.figures:
            figures += 1
            name = f"{doc_id}-{figures}-{digest(image, size=8)}.png"
            media_dir.mkdir(parents=True, exist_ok=True)
            (media_dir / name).write_bytes(image)
            # Only pair a caption with a picture when there is no choice to make.
            caption = captions[0].strip() if len(captions) == len(page.figures) == 1 else ""
            description = vision.describe(image) if vision else ""
            where = f"p. {page.number}" if page.number else f"image {figures}"
            kg.entity(file, kg.abox("figures", f"{doc_id}-{figures}"), EV + "Figure",
                      caption or f"Figure in {title}, {where}",
                      (EV + "caption", Lit(caption) if caption else None),
                      (EV + "description", Lit(description) if description else None),
                      (EV + "extractionMethod", Lit(f"vision model {vision.model}") if description else None),
                      (EV + "page", Lit(str(page.number), XSD + "integer") if page.number else None),
                      (EV + "fileName", Lit(name)), (DCT + "isPartOf", doc))
    if not passages and not figures:
        review.add("nothing_extracted", rel, "The document gave no text and no figures")
    return passages
