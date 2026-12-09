"""Plain text of a deliverable or source, for the quote checker and coordinator acceptance.

.docx, .pptx and .xlsx are read with the standard library; .pdf needs `pdftotext` (Poppler).
Any other file is read as text. Paragraphs are separated by blank lines.
"""
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

DOCUMENT_SUFFIXES = {".docx", ".pptx", ".xlsx", ".pdf"}

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


class ExtractionError(Exception):
    """The file is a document type whose text could not be read."""


def _numbered(archive, pattern):
    """Archive members matching pattern, ordered by the number in their name."""
    found = [(int(m[1]), name) for name in archive.namelist() if (m := re.fullmatch(pattern, name))]
    return [name for _, name in sorted(found)]


def _xml(archive, name):
    return ElementTree.fromstring(archive.read(name))


def _docx(archive):
    names = ["word/document.xml"]
    names += [n for n in ("word/footnotes.xml", "word/endnotes.xml") if n in archive.namelist()]
    for name in names:
        for paragraph in _xml(archive, name).iter(f"{W}p"):
            parts = []
            for node in paragraph.iter():
                if node.tag == f"{W}t":
                    parts.append(node.text or "")
                elif node.tag in (f"{W}tab", f"{W}br"):
                    parts.append(" ")
            style = paragraph.find(f"{W}pPr/{W}pStyle")
            quoted = style is not None and "Quote" in style.get(f"{W}val", "")
            yield ("> " if quoted else "") + "".join(parts)


def _pptx(archive):
    names = _numbered(archive, r"ppt/slides/slide(\d+)\.xml")
    names += _numbered(archive, r"ppt/notesSlides/notesSlide(\d+)\.xml")
    for name in names:
        for paragraph in _xml(archive, name).iter(f"{A}p"):
            parts = []
            for node in paragraph.iter():
                if node.tag == f"{A}t":
                    parts.append(node.text or "")
                elif node.tag == f"{A}br":
                    parts.append(" ")
            yield "".join(parts)


def _xlsx(archive):
    """Sheet names, then cells. A workbook with no cell text still counts as empty."""
    cells = [value for value in _cells(archive) if value.strip()]
    if cells and "xl/workbook.xml" in archive.namelist():
        yield from (sheet.get("name", "") for sheet in _xml(archive, "xl/workbook.xml").iter(f"{S}sheet"))
    yield from cells


def _cells(archive):
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        for item in _xml(archive, "xl/sharedStrings.xml").iter(f"{S}si"):
            shared.append("".join(node.text or "" for node in item.iter(f"{S}t")))
    for name in _numbered(archive, r"xl/worksheets/sheet(\d+)\.xml"):
        for cell in _xml(archive, name).iter(f"{S}c"):
            value = cell.findtext(f"{S}v")
            if cell.get("t") == "s" and value is not None:
                yield shared[int(value)]
            elif cell.get("t") == "inlineStr":
                yield "".join(node.text or "" for node in cell.iter(f"{S}t"))
            elif value is not None:
                yield value


def _pdf(path):
    if shutil.which("pdftotext") is None:
        raise ExtractionError("pdftotext is not installed (install Poppler)")
    proc = subprocess.run(["pdftotext", str(path), "-"], capture_output=True, timeout=120)
    if proc.returncode != 0:
        raise ExtractionError(f"pdftotext failed (exit {proc.returncode})")
    return proc.stdout.decode("utf-8", errors="replace")


def read_text(path, errors="strict"):
    """Return the text of path. `errors` applies to plain-text files only.

    Raises ExtractionError for a document that is damaged or holds no text (e.g. a scanned
    PDF), so that an unreadable file is never mistaken for one with nothing to check.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in DOCUMENT_SUFFIXES:
        return path.read_text(encoding="utf-8", errors=errors)
    try:
        if suffix == ".pdf":
            text = _pdf(path)
        else:
            reader = {".docx": _docx, ".pptx": _pptx, ".xlsx": _xlsx}[suffix]
            with zipfile.ZipFile(path) as archive:
                text = "\n\n".join(p for p in reader(archive) if p.strip())
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"could not read {suffix} file: {type(exc).__name__}: {exc}") from exc
    if not text.strip():
        raise ExtractionError(f"no text found in {suffix} file")
    return text
