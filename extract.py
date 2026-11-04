"""Ekstraksi materi jadi Markdown.

Markdown dipilih daripada plain text karena nyimpen struktur: heading, list,
tabel. Itu yang bikin hasilnya kebaca buat agent, bukan cuma buat grep.
"""

import contextlib
import io
from pathlib import Path

SUPPORTED = {".pdf", ".docx", ".pptx", ".xlsx", ".csv", ".txt", ".md"}


def extract_markdown(path):
    """Balikin Markdown dari file.

    None kalau tipe file nggak didukung. Exception kalau tipe didukung tapi
    gagal dibaca — biar pemanggil bisa laporin file mana yang rusak.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        return None

    if suffix == ".pdf":
        return _pdf(path)
    if suffix == ".docx":
        return _docx(path)
    if suffix == ".pptx":
        return _pptx(path)
    if suffix == ".xlsx":
        return _xlsx(path)
    if suffix == ".csv":
        return _csv(path)
    return path.read_text(encoding="utf-8", errors="replace")


def _quiet(function, *args, **kwargs):
    """pymupdf4llm nulis log progres ke stdout. Bungkam biar output CLI bersih."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        return function(*args, **kwargs)


def _pdf(path):
    import pymupdf4llm

    pymupdf4llm.use_layout(True)
    markdown = _quiet(pymupdf4llm.to_markdown, str(path), use_ocr=False)

    # PDF hasil scan nggak punya text layer, jadi hasilnya kosong. Baru di sini
    # OCR dipakai — mahal, cuma kalau memang perlu.
    if len(markdown.strip()) < 50:
        markdown = _quiet(pymupdf4llm.to_markdown, str(path), use_ocr=True)
    return markdown


def _docx(path):
    from docx import Document

    document = Document(str(path))
    parts = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue
        style = (paragraph.style.name or "").lower()
        if style.startswith("heading"):
            level = "".join(char for char in style if char.isdigit()) or "1"
            parts.append(f"{'#' * min(int(level), 6)} {text}")
        elif "list" in style:
            parts.append(f"- {text}")
        else:
            parts.append(text)

    for table in document.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        parts.append(_table(rows))

    return "\n\n".join(part for part in parts if part)


def _pptx(path):
    from pptx import Presentation
    from pptx.enum.shapes import PP_PLACEHOLDER

    presentation = Presentation(str(path))
    parts = []
    for index, slide in enumerate(presentation.slides, 1):
        title = ""
        body = []
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            text = shape.text_frame.text.strip()
            if not text:
                continue
            is_title = shape.is_placeholder and shape.placeholder_format.type in (
                PP_PLACEHOLDER.TITLE,
                PP_PLACEHOLDER.CENTER_TITLE,
            )
            if is_title and not title:
                title = text
            else:
                body.append(text)

        parts.append(f"## Slide {index}" + (f": {title}" if title else ""))
        parts.extend(body)

    return "\n\n".join(parts)


def _xlsx(path):
    from openpyxl import load_workbook

    workbook = load_workbook(str(path), read_only=True, data_only=True)
    parts = []
    for sheet in workbook.worksheets:
        rows = []
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if cell is None else str(cell) for cell in row]
            if any(cell.strip() for cell in cells):
                rows.append(cells)
        if rows:
            parts.append(f"## {sheet.title}")
            parts.append(_table(rows))
    workbook.close()
    return "\n\n".join(parts)


def _csv(path):
    import csv

    with path.open(encoding="utf-8", errors="replace", newline="") as handle:
        rows = [row for row in csv.reader(handle) if any(cell.strip() for cell in row)]
    return _table(rows) if rows else ""


def _table(rows):
    """List of list -> tabel Markdown."""
    if not rows:
        return ""

    # Buang kolom kosong di ujung kanan. XLSX sering balikin puluhan kolom
    # kosong karena max_column-nya ikut lebar sheet, bukan lebar data.
    trimmed = []
    for row in rows:
        cells = list(row)
        while cells and not cells[-1].strip():
            cells.pop()
        trimmed.append(cells)

    width = max((len(row) for row in trimmed), default=0)
    if width == 0:
        return ""

    padded = [row + [""] * (width - len(row)) for row in trimmed]

    def escape(cell):
        return cell.replace("|", "\\|").replace("\n", " ").strip()

    header = [escape(cell) for cell in padded[0]]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in padded[1:]:
        lines.append("| " + " | ".join(escape(cell) for cell in row) + " |")
    return "\n".join(lines)
