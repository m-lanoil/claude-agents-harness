"""Tests for the doc_render server. soffice and pdftoppm are never started."""
import importlib.util
import sys
import time
import zipfile
from html import escape
from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError

SERVER_FILE = Path(__file__).resolve().parent.parent / "server.py"
spec = importlib.util.spec_from_file_location("doc_render_server", SERVER_FILE)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAIN = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml", ".xlsx": "xl/workbook.xml"}


def rels(type_name, target, mode="External"):
    return (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="r1" Type="{REL}/{type_name}" Target="{target}" TargetMode="{mode}"/>'
        "</Relationships>"
    )


def make(path, parts=None):
    content = {"[Content_Types].xml": "<Types/>", MAIN[path.suffix]: "<root/>"}
    content.update(parts or {})
    with zipfile.ZipFile(path, "w") as package:
        for name, text in content.items():
            package.writestr(name, text)
    return path


def workbook(value="3", kind=None):
    cell_type = f' t="{kind}"' if kind else ""
    return {
        "xl/workbook.xml": f'<workbook xmlns:r="{REL}"><sheets><sheet name="Data" r:id="r1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": rels("worksheet", "worksheets/sheet1.xml", "Internal"),
        "xl/worksheets/sheet1.xml": (
            f'<worksheet><sheetData><row><c r="A1"{cell_type}><f>1+2</f><v>{value}</v></c></row></sheetData></worksheet>'
        ),
    }


@pytest.fixture
def topic(tmp_path, monkeypatch):
    output = tmp_path / "output"
    folder = output / "final_outputs" / "topic"
    folder.mkdir(parents=True)
    (output / "intermediate_outputs").mkdir()
    monkeypatch.setattr(server, "OUTPUT_ROOT", output)
    return folder


@pytest.fixture
def fake_programs(monkeypatch):
    """Stand in for soffice and pdftoppm; record the commands they were given."""
    calls = []
    state = {"pages": 2, "xlsx": workbook()}

    def run(command, work):
        calls.append(command)
        if "pdftoppm" in command[0]:
            for number in range(1, state["pages"] + 1):
                Path(f"{command[-1]}-{number:02d}.png").write_bytes(b"png")
        else:
            target = command[command.index("--convert-to") + 1]
            out = Path(command[command.index("--outdir") + 1])
            if target == "pdf":
                (out / "input.pdf").write_bytes(b"pdf")
            else:
                make(out / "input.xlsx", state["xlsx"])

    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(server, "program", lambda name: f"/fake/{name}")
    return calls, state


# ----------------------------------------------------------------------- paths


def test_file_outside_output_is_refused(topic, tmp_path):
    with pytest.raises(ToolError, match="output/ folder"):
        server.locate(str(make(tmp_path / "a.docx")))


def test_symlinked_file_is_refused(topic, tmp_path):
    link = topic / "a.docx"
    link.symlink_to(make(tmp_path / "secret.docx"))
    with pytest.raises(ToolError, match="symlink"):
        server.locate(str(link))


def test_symlinked_folder_leading_outside_is_refused(topic, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    make(outside / "a.docx")
    (topic / "sub").symlink_to(outside)
    with pytest.raises(ToolError, match="output/ folder"):
        server.locate(str(topic / "sub" / "a.docx"))


@pytest.mark.parametrize("relative", ["loose.docx", "archive/topic/a.docx", "final_outputs/loose.docx"])
def test_file_outside_a_topic_folder_is_refused(topic, relative):
    path = server.OUTPUT_ROOT / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    with pytest.raises(ToolError, match="<topic>"):
        server.locate(str(path))


def test_other_suffix_is_refused(topic):
    (topic / "a.odt").write_bytes(b"x")
    with pytest.raises(ToolError, match="only .docx"):
        server.locate(str(topic / "a.odt"))


def test_relative_path_is_read_from_the_repository_root(topic):
    make(topic / "a.docx")
    real, name = server.locate("output/final_outputs/topic/a.docx")
    assert name == "topic" and real.name == "a.docx"


def test_symlinked_build_folder_is_refused(topic, tmp_path):
    folder = server.OUTPUT_ROOT / "intermediate_outputs" / "topic"
    folder.mkdir()
    (folder / "build").symlink_to(tmp_path)
    with pytest.raises(ToolError, match="symlink"):
        server.build_folder("topic", "render", "a.docx")
    assert not (tmp_path / "render").exists()


# --------------------------------------------------------------------- content


def check(topic, name, parts=None):
    path = make(topic / name, parts)
    server.check_package(path, path.suffix)


@pytest.mark.parametrize("suffix", MAIN)
def test_plain_package_is_accepted(topic, suffix):
    check(topic, f"a{suffix}")


def test_external_hyperlink_is_accepted(topic):
    body = f'<d xmlns:r="{REL}"><hyperlink r:id="r1"/></d>'
    parts = {"word/document.xml": body, "word/_rels/document.xml.rels": rels("hyperlink", "https://example.com")}
    check(topic, "a.docx", parts)


@pytest.mark.parametrize(
    "type_name, target, mode",
    [
        ("image", "https://example.com/a.png", "External"),
        ("attachedTemplate", "file:///tmp/a.dotx", "External"),
        ("image", "https://example.com/a.png", "Internal"),
    ],
)
def test_external_reference_is_refused(topic, type_name, target, mode):
    with pytest.raises(ToolError, match="external reference"):
        check(topic, "a.docx", {"word/_rels/document.xml.rels": rels(type_name, target, mode)})


@pytest.mark.parametrize(
    "formula",
    [
        '_xlfn.WEBSERVICE("http://example.com")',
        'webservice ("x")',
        'DDE("a";"b";"c")',
        "cmd|'/c calc'!A1",
        "'file:///etc/passwd'#$Sheet1.A1",
        'INDIRECT("\'http://example.com/a.ods\'#S.A1")',
    ],
)
def test_outward_formula_is_refused(topic, formula):
    sheet = f"<worksheet><c><f>{formula}</f></c></worksheet>"
    with pytest.raises(ToolError, match="formula"):
        check(topic, "a.xlsx", {"xl/worksheets/sheet1.xml": sheet})


@pytest.mark.parametrize("formula", ['A1&" | "&B1', 'HYPERLINK("https://example.com")'])
def test_ordinary_formula_is_accepted(topic, formula):
    sheet = f"<worksheet><c><f>{escape(formula, quote=False)}</f></c></worksheet>"
    check(topic, "a.xlsx", {"xl/worksheets/sheet1.xml": sheet})


@pytest.mark.parametrize(
    "body",
    [
        '<r><fldChar/><instrText>DDE</instrText><instrText>AUTO c</instrText><fldChar/></r>',
        '<r><instrText> includepicture "x" </instrText></r>',
        '<r><fldSimple instr="INCLUDETEXT x"/></r>',
    ],
)
def test_outward_document_field_is_refused(topic, body):
    with pytest.raises(ToolError, match="document field"):
        check(topic, "a.docx", {"word/document.xml": body})


def test_ordinary_field_is_accepted(topic):
    check(topic, "a.docx", {"word/document.xml": '<r><instrText>HYPERLINK "added"</instrText></r>'})


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_doctype_is_refused(topic, encoding):
    bomb = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><r>&a;</r>'.encode(encoding)
    with pytest.raises(ToolError, match="DOCTYPE"):
        check(topic, "a.docx", {"word/styles.xml": bomb})


@pytest.mark.parametrize(
    "name, message",
    [
        ("word/vbaProject.bin", "macros"),
        ("xl/externalLinks/externalLink1.xml", "outside data"),
        ("xl/connections.xml", "outside data"),
        ("word/page.html", "unexpected part"),
    ],
)
def test_unwanted_part_is_refused(topic, name, message):
    with pytest.raises(ToolError, match=message):
        check(topic, "a.docx", {name: "<r/>"})


def test_renamed_file_of_another_type_is_refused(topic):
    path = make(topic / "a.docx")
    renamed = path.rename(topic / "a.xlsx")
    with pytest.raises(ToolError, match="not a real"):
        server.check_package(renamed, ".xlsx")


def test_non_zip_content_is_refused(topic):
    (topic / "a.docx").write_text("<html></html>")
    with pytest.raises(ToolError, match="not a readable"):
        server.check_package(topic / "a.docx", ".docx")


def test_package_that_unpacks_too_large_is_refused(topic, monkeypatch):
    monkeypatch.setattr(server, "MAX_UNPACKED_BYTES", 1000)
    with pytest.raises(ToolError, match="too much data"):
        check(topic, "a.docx", {"word/media/a.bin": "x" * 5000})


# ----------------------------------------------------------------------- tools


def test_render_writes_pages_under_the_topic_build_folder(topic, fake_programs):
    result = server.render_document(str(make(topic / "a.docx")))
    pages = [Path(p) for p in result["pages"]]
    assert [p.name for p in pages] == ["page-01.png", "page-02.png"]
    expected = server.OUTPUT_ROOT / "intermediate_outputs" / "topic" / "build" / "render" / "a.docx"
    assert all(p.is_file() and p.parent.parent == expected for p in pages)
    assert result["truncated"] is False


def test_render_never_passes_the_original_file_to_soffice(topic, fake_programs):
    original = make(topic / "a.docx")
    server.render_document(str(original))
    calls, _ = fake_programs
    assert calls[0][-1].endswith("input.docx") and str(topic) not in calls[0][-1]
    assert "--infilter=MS Word 2007 XML" in calls[0]


def test_render_reports_truncation(topic, fake_programs, monkeypatch):
    monkeypatch.setattr(server, "MAX_PAGES", 1)
    result = server.render_document(str(make(topic / "a.docx")))
    assert len(result["pages"]) == 1 and result["truncated"] is True


def test_refused_file_starts_no_program(topic, fake_programs):
    bad = make(topic / "a.docx", {"word/vbaProject.bin": "x"})
    with pytest.raises(ToolError):
        server.render_document(str(bad))
    assert fake_programs[0] == []


def test_recalculate_replaces_the_file_keeps_a_backup_and_lists_errors(topic, fake_programs):
    path = make(topic / "a.xlsx", workbook(value="0"))
    original = path.read_bytes()
    fake_programs[1]["xlsx"] = workbook(value="#DIV/0!", kind="e")
    result = server.recalculate_spreadsheet(str(path))
    assert result["formulas"] == 1
    assert result["errors"] == [{"sheet": "Data", "cell": "A1", "error": "#DIV/0!"}]
    assert Path(result["backup"]).read_bytes() == original
    assert path.read_bytes() != original
    assert [p.name for p in topic.iterdir()] == ["a.xlsx"]


def test_recalculate_does_not_overwrite_a_file_changed_meanwhile(topic, fake_programs, monkeypatch):
    path = make(topic / "a.xlsx", workbook())
    fake = server.run

    def run_and_edit(command, work):
        fake(command, work)
        path.write_bytes(b"newer")

    monkeypatch.setattr(server, "run", run_and_edit)
    with pytest.raises(ToolError, match="changed"):
        server.recalculate_spreadsheet(str(path))
    assert path.read_bytes() == b"newer"


def test_recalculate_accepts_only_xlsx(topic, fake_programs):
    with pytest.raises(ToolError, match="only .xlsx"):
        server.recalculate_spreadsheet(str(make(topic / "a.docx")))


# -------------------------------------------------------------------- commands


def test_profile_disables_macros_and_forces_recalculation(tmp_path):
    server.write_profile(tmp_path / "profile")
    text = (tmp_path / "profile" / "user" / "registrymodifications.xcu").read_text()
    assert 'oor:name="DisableMacrosExecution" oor:op="fuse"><value>true' in text
    assert 'oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0' in text


def test_run_passes_a_minimal_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "do-not-leak")
    script = "import os, sys; sys.exit('SECRET_TOKEN' in os.environ)"
    server.run([sys.executable, "-c", script], tmp_path)


def test_run_stops_a_slow_command_and_its_children(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "TIMEOUT_SECONDS", 1)
    marker = tmp_path / "marker"
    child = f"import time, pathlib; time.sleep(2); pathlib.Path({str(marker)!r}).touch()"
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)"
    with pytest.raises(ToolError, match="exceeded"):
        server.run([sys.executable, "-c", parent], tmp_path)
    time.sleep(2.5)
    assert not marker.exists()


WEB = '<worksheet><c><f>WEBSERVICE("x")</f></c></worksheet>'


def package_bytes(tmp_path, parts):
    return make(tmp_path / "inner.xlsx", parts).read_bytes()


@pytest.mark.parametrize(
    "name, content",
    [
        ("xl/worksheets/sheet1.bin", WEB.encode()),
        ("xl/worksheets/sheet1.png", WEB.encode("utf-16")),
        ("xl/embeddings/oleObject1.bin", b"\xd0\xcf\x11\xe0rest"),
        ("xl/media/image1.png", b"PK\x03\x04rest"),
    ],
)
def test_hidden_or_embedded_content_under_a_binary_name_is_refused(topic, name, content):
    with pytest.raises(ToolError, match="binary name|hidden package"):
        check(topic, "a.xlsx", {name: content})


def test_hidden_or_embedded_formula_in_an_embedded_workbook_is_refused(topic, tmp_path):
    inner = package_bytes(tmp_path, {"xl/worksheets/sheet1.xml": WEB})
    with pytest.raises(ToolError, match="formula"):
        check(topic, "a.pptx", {"ppt/embeddings/chart.xlsx": inner})


def test_hidden_or_embedded_nesting_is_refused(topic, tmp_path):
    inner = package_bytes(tmp_path, {"xl/embeddings/deeper.xlsx": b"x"})
    with pytest.raises(ToolError, match="nested"):
        check(topic, "a.docx", {"word/embeddings/chart.xlsx": inner})


def test_plain_embedded_chart_workbook_and_binary_parts_are_accepted(topic, tmp_path):
    inner = package_bytes(tmp_path, {})
    check(topic, "a.pptx", {"ppt/embeddings/chart.xlsx": inner, "ppt/media/a.png": b"\x89PNG\r\n"})


@pytest.mark.parametrize(
    "body",
    [
        '<d xmlns:r="{rel}"><blip r:link="r1"/></d>',
        '<d xmlns:r="{rel}"><hyperlink r:id="r1"/><blip r:embed="r1"/></d>',
    ],
)
def test_mislabelled_hyperlink_used_to_load_content_is_refused(topic, body):
    parts = {
        "word/document.xml": body.format(rel=REL),
        "word/_rels/document.xml.rels": rels("hyperlink", "http://example.com/?d"),
    }
    with pytest.raises(ToolError, match="external reference"):
        check(topic, "a.docx", parts)


@pytest.mark.parametrize(
    "formula",
    ["'a\"b'!A1&WEBSERVICE(\"http://example.invalid\")", "'a\"b'!A1&cmd|'x'!A1"],
)
def test_quote_in_a_sheet_name_cannot_hide_a_call(topic, formula):
    sheet = f"<worksheet><c><f>{escape(formula, quote=False)}</f></c></worksheet>"
    with pytest.raises(ToolError, match="formula"):
        check(topic, "a.xlsx", {"xl/worksheets/sheet1.xml": sheet})


@pytest.mark.parametrize("instruction", ['INCLUDEPICTURE"http://example.invalid/a.png"', "DDEAUTO\\x"])
def test_field_name_without_a_space_after_it_is_refused(topic, instruction):
    with pytest.raises(ToolError, match="document field"):
        check(topic, "a.docx", {"word/document.xml": f"<r><instrText>{instruction}</instrText></r>"})


@pytest.mark.parametrize("formula", ['"Profile: "&A2', "'HTTP stats'!A1", "'FTP'!B2+1"])
def test_harmless_label_or_sheet_name_is_accepted(topic, formula):
    sheet = f"<worksheet><c><f>{escape(formula, quote=False)}</f></c></worksheet>"
    check(topic, "a.xlsx", {"xl/worksheets/sheet1.xml": sheet})


def test_followup_parts_differing_only_in_case_are_refused(topic):
    with pytest.raises(ToolError, match="duplicate part"):
        check(topic, "a.xlsx", {"xl/worksheets/Sheet1.xml": WEB, "xl/worksheets/sheet1.xml": "<worksheet/>"})


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le"])
def test_followup_padded_xml_under_a_binary_name_is_refused(topic, encoding):
    with pytest.raises(ToolError, match="binary name"):
        check(topic, "a.xlsx", {"xl/worksheets/sheet1.bin": (" " * 5000 + WEB).encode(encoding)})


@pytest.mark.parametrize(
    "formula",
    [
        'SUM(T[a\'#])+WEBSERVICE("x")',
        'SUM(T[a\'#])+WEBSERVICE("x")+SUM(T[b\'#])',
        "SUM(T[a'#])&cmd|'x'!A1",
    ],
)
def test_followup_escape_in_a_column_name_cannot_hide_a_call(topic, formula):
    sheet = f"<worksheet><c><f>{escape(formula, quote=False)}</f></c></worksheet>"
    with pytest.raises(ToolError, match="formula"):
        check(topic, "a.xlsx", {"xl/worksheets/sheet1.xml": sheet})
