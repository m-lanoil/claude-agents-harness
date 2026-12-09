import subprocess
import zipfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


@pytest.fixture
def dt(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT_DIR))
    import doc_text

    return doc_text


@pytest.fixture
def cg(dt):
    import check_grounding

    return check_grounding


def package(path, members):
    with zipfile.ZipFile(path, "w") as archive:
        for name, xml in members.items():
            archive.writestr(name, xml)
    return path


def docx(path, body):
    return package(path, {"word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>"})


def para(*runs, style=None):
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return "<w:p>" + props + "".join(f"<w:r><w:t>{r}</w:t></w:r>" for r in runs) + "</w:p>"


def test_docx_joins_runs_and_separates_paragraphs(dt, tmp_path):
    path = docx(tmp_path / "a.docx", para("Key ", "Findings") + para("Second"))
    assert dt.read_text(path) == "Key Findings\n\nSecond"


def test_docx_quote_style_becomes_a_blockquote(dt, tmp_path):
    path = docx(tmp_path / "a.docx", para("quoted words", style="IntenseQuote"))
    assert dt.read_text(path) == "> quoted words"


def test_pptx_reads_slides_in_number_order(dt, tmp_path):
    def slide(text):
        return f"<p {A}><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p>"

    path = package(
        tmp_path / "a.pptx",
        {"ppt/slides/slide10.xml": slide("ten"), "ppt/slides/slide2.xml": slide("two")},
    )
    assert dt.read_text(path) == "two\n\nten"


def test_xlsx_reads_shared_inline_and_numeric_cells(dt, tmp_path):
    path = package(
        tmp_path / "a.xlsx",
        {
            "xl/sharedStrings.xml": f"<sst {S}><si><t>shared</t></si></sst>",
            "xl/worksheets/sheet1.xml": f'<worksheet {S}><c t="s"><v>0</v></c>'
            '<c t="inlineStr"><is><t>inline</t></is></c><c><v>42</v></c></worksheet>',
        },
    )
    assert dt.read_text(path) == "shared\n\ninline\n\n42"


def test_pdf_uses_pdftotext(dt, tmp_path, monkeypatch):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-")
    monkeypatch.setattr(dt.shutil, "which", lambda name: "/usr/bin/pdftotext")
    monkeypatch.setattr(dt.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, b"from pdf\n", b""))
    assert dt.read_text(path) == "from pdf\n"


def test_pdf_without_pdftotext_is_an_error(dt, tmp_path, monkeypatch):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-")
    monkeypatch.setattr(dt.shutil, "which", lambda name: None)
    with pytest.raises(dt.ExtractionError, match="not installed"):
        dt.read_text(path)


@pytest.mark.parametrize("name", ["damaged.docx", "damaged.pptx", "damaged.xlsx"])
def test_damaged_document_is_an_error(dt, tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"not a zip")
    with pytest.raises(dt.ExtractionError):
        dt.read_text(path)


def test_document_with_no_text_is_an_error(dt, tmp_path):
    with pytest.raises(dt.ExtractionError, match="no text"):
        dt.read_text(docx(tmp_path / "a.docx", "<w:p/>"))


def test_checker_finds_an_unsupported_quote_in_a_docx(cg, tmp_path, capsys):
    deliverable = docx(tmp_path / "a.docx", para('It says "this appears in ', 'no source" here.'))
    (tmp_path / "kb").mkdir()
    (tmp_path / "kb" / "kb_x.md").write_text("unrelated", encoding="utf-8")
    assert cg.main([str(deliverable), "--kb", str(tmp_path / "kb")]) == 1
    assert "this appears in no source" in capsys.readouterr().out


def test_checker_refuses_a_damaged_document(cg, tmp_path, capsys):
    deliverable = tmp_path / "a.docx"
    deliverable.write_bytes(b"not a zip")
    (tmp_path / "kb").mkdir()
    assert cg.main([str(deliverable), "--kb", str(tmp_path / "kb")]) == 2
    assert "could not read" in capsys.readouterr().out


def test_pptx_line_break_separates_words(dt, tmp_path):
    xml = f"<p {A}><a:p><a:r><a:t>Key</a:t></a:r><a:br/><a:r><a:t>Findings</a:t></a:r></a:p></p>"
    assert dt.read_text(package(tmp_path / "a.pptx", {"ppt/slides/slide1.xml": xml})) == "Key Findings"


def workbook_members(cells):
    return {
        "xl/workbook.xml": f'<workbook {S}><sheets><sheet name="Assumptions"/></sheets></workbook>',
        "xl/worksheets/sheet1.xml": f"<worksheet {S}>{cells}</worksheet>",
    }


def test_xlsx_reads_sheet_names(dt, tmp_path):
    path = package(tmp_path / "a.xlsx", workbook_members("<c><v>42</v></c>"))
    assert dt.read_text(path) == "Assumptions\n\n42"


def test_xlsx_sheet_names_alone_are_still_no_text(dt, tmp_path):
    with pytest.raises(dt.ExtractionError, match="no text"):
        dt.read_text(package(tmp_path / "a.xlsx", workbook_members("")))
