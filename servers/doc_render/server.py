"""Render and recalculate Office files for workers whose sandbox cannot run LibreOffice.

This server runs OUTSIDE the worker sandbox on files a worker wrote, so every input
is treated as hostile: it is limited to output/, copied to a private folder, checked,
and only the checked copy is given to LibreOffice. The checks reduce the risk of a
hostile document. They do not remove it.
"""
import os
import shutil
import signal
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

mcp = FastMCP("doc_render")

OUTPUT_ROOT = Path(__file__).resolve().parents[2] / "output"
TOPIC_AREAS = ("final_outputs", "intermediate_outputs")

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 300 * 1024 * 1024
MAX_MEMBERS = 5000
MAX_PAGES = 30
MAX_ERRORS_LISTED = 50
MAX_EMBEDDED = 50
TIMEOUT_SECONDS = 120
DPI = "80"

# suffix -> (part every real file of this type has, LibreOffice input filter)
FORMATS = {
    ".docx": ("word/document.xml", "MS Word 2007 XML"),
    ".pptx": ("ppt/presentation.xml", "Impress MS PowerPoint 2007 XML"),
    ".xlsx": ("xl/workbook.xml", "Calc Office Open XML"),
}
XML_SUFFIXES = (".xml", ".rels", ".vml", ".svg")
OTHER_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".emf", ".wmf",
    ".bin", ".xlsx", ".ttf", ".odttf", ".fntdata",
)
FORMULA_TAGS = {"f", "formula", "formula1", "formula2", "definedName"}
HYPERLINK_TAGS = {"hyperlink", "hlinkClick", "hlinkHover", "hlinkMouseOver"}
BLOCKED_CALLS = ("WEBSERVICE(", "DDE(", "RTD(", "IMAGE(")
BLOCKED_ADDRESSES = ("FILE:/", "'HTTP://", "'HTTPS://", "'FTP://")
BLOCKED_FIELDS = {"DDE", "DDEAUTO", "INCLUDEPICTURE", "INCLUDETEXT", "IMPORT", "LINK", "DATABASE", "RD"}

# Throwaway-profile settings: no macros, no link updates, always recalculate on load.
PROFILE_SETTINGS = (
    ("Common/Security/Scripting", "DisableMacrosExecution", "true"),
    ("Common/Security/Scripting", "MacroSecurityLevel", "3"),
    ("Common/Security/Scripting", "BlockUntrustedRefererLinks", "true"),
    ("Calc/Formula/Load", "OOXMLRecalcMode", "0"),
    ("Calc/Content/Update", "Link", "1"),
    ("Writer/Content/Update", "Link", "0"),
)


def refuse(reason: str):
    raise ToolError(f"Refused: {reason}")


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


# --------------------------------------------------------------------- paths


def locate(file_path: str) -> tuple[Path, str]:
    """Return (real path, topic) for a file inside output/, or refuse."""
    path = Path(file_path)
    if not path.is_absolute():
        path = OUTPUT_ROOT.parent / path
    if path.is_symlink():
        refuse("the file is a symlink")
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        refuse(f"file not found: {file_path}")
    # samefile, not string comparison: macOS paths may differ only in letter case.
    base = next((p for p in real.parents if p.samefile(OUTPUT_ROOT)), None)
    if base is None:
        refuse("only files inside the repository's output/ folder are accepted")
    parts = real.parts[len(base.parts):]
    if len(parts) < 3 or parts[0] not in TOPIC_AREAS:
        refuse("the file must be in output/final_outputs/<topic>/ or output/intermediate_outputs/<topic>/")
    if real.suffix.lower() not in FORMATS:
        refuse("only .docx, .pptx and .xlsx are accepted")
    if not real.is_file():
        refuse("not a regular file")
    return real, parts[1]


def build_folder(topic: str, kind: str, name: str) -> Path:
    """Make a new, empty folder under the topic's build/, never passing through a symlink."""
    folder = OUTPUT_ROOT
    for part in ("intermediate_outputs", topic, "build", kind, name):
        folder = folder / part
        if folder.is_symlink():
            refuse(f"symlink in the output folder path: {folder}")
        folder.mkdir(exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="run_", dir=folder))


def read_limited(path: Path) -> bytes:
    with path.open("rb") as handle:
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        refuse("the file is too large")
    return data


# ------------------------------------------------------------------- content


class NoDoctype(ET.TreeBuilder):
    """Office files never need a DOCTYPE; refusing it blocks entity attacks."""

    def doctype(self, name, pubid, system):
        refuse("an XML part declares a DOCTYPE")


def parse_xml(data: bytes) -> ET.Element:
    parser = ET.XMLParser(target=NoDoctype())
    try:
        parser.feed(data)
        return parser.close()
    except (ET.ParseError, ValueError, LookupError):
        refuse("an XML part cannot be parsed")


def read_parts(path: Path) -> dict[str, bytes]:
    """Unpack the package in memory, counting the bytes really read."""
    parts: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    try:
        with zipfile.ZipFile(path) as package:
            members = package.infolist()
            if len(members) > MAX_MEMBERS:
                refuse("too many parts in the package")
            for info in members:
                if info.is_dir():
                    continue
                # Office part names ignore case, and the checks look parts up that way.
                if info.filename.lower() in seen:
                    refuse(f"duplicate part name: {info.filename}")
                seen.add(info.filename.lower())
                with package.open(info) as member:
                    content = member.read(MAX_UNPACKED_BYTES - total + 1)
                total += len(content)
                if total > MAX_UNPACKED_BYTES:
                    refuse("the package unpacks to too much data")
                parts[info.filename] = content
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError):
        refuse("not a readable Office package")
    return parts


def used_only_as_hyperlink(rel_id: str, source: ET.Element | None) -> bool:
    if source is None:
        return False
    for element in source.iter():
        if local_name(element.tag) in HYPERLINK_TAGS:
            continue
        for key, value in element.attrib.items():
            if value == rel_id and ("relationships" in key or local_name(key) in ("relid", "href")):
                return False
    return True


def check_relationships(root: ET.Element, source: ET.Element | None):
    for element in root.iter():
        if local_name(element.tag) != "Relationship":
            continue
        # The label alone proves nothing: the document may load the same ID as an image.
        if element.get("Type", "").endswith("/hyperlink") and used_only_as_hyperlink(element.get("Id", ""), source):
            continue
        target = element.get("Target", "")
        external = element.get("TargetMode", "").lower() == "external"
        if external or "://" in target or target.lower().startswith(("file:", "\\\\")):
            refuse(f"external reference: {target[:100]}")


def unquoted(formula: str) -> str:
    """The formula without its "strings" and 'quoted names'."""
    code, quote, depth, escaped = [], "", 0, False
    for char in formula:
        if escaped:
            escaped = False
        elif quote:
            quote = "" if char == quote else quote
        elif depth and char == "'":
            escaped = True  # inside [column names] a lone ' escapes the next character
        elif char in "\"'":
            quote = char
        else:
            depth += (char == "[") - (char == "]")
            code.append(char)
    return "".join(code)


def check_formula(text: str):
    compact = "".join(text.split()).upper()
    # Calls and addresses count anywhere, so no quoting trick can hide them.
    # A pipe is common in labels, so it counts only outside quotes.
    if any(call in compact for call in BLOCKED_CALLS):
        refuse(f"formula that can reach outside the file: {text[:100]}")
    if any(address in compact for address in BLOCKED_ADDRESSES) or "|" in unquoted(compact):
        refuse(f"formula with an external reference: {text[:100]}")


def check_field(instruction: str):
    name = ""
    for char in instruction.lstrip():
        if not char.isalpha():
            break
        name += char
    if name.upper() in BLOCKED_FIELDS:
        refuse(f"document field that can reach outside the file: {name}")


def check_part(name: str, root: ET.Element, suffix: str):
    field = ""
    svg = name.lower().endswith(".svg") or local_name(root.tag) == "svg"
    for element in root.iter():
        tag = local_name(element.tag)
        if svg:
            for key, value in element.attrib.items():
                if local_name(key) == "href" and not value.startswith(("#", "data:")):
                    refuse("an SVG image links outside the file")
        elif suffix == ".xlsx" and tag in FORMULA_TAGS and element.text:
            check_formula(element.text)
        elif suffix == ".docx":
            if tag == "instrText":
                field += element.text or ""
            elif tag == "fldChar":
                check_field(field)
                field = ""
            elif tag == "fldSimple":
                for key, value in element.attrib.items():
                    if local_name(key) == "instr":
                        check_field(value)
    check_field(field)


def check_binary(name: str, content: bytes):
    """A part skipped by the XML checks must not turn out to be XML or a container."""
    # Skipping NULs and byte order marks also catches UTF-16 and UTF-32 text.
    head = content.lstrip(b"\x00\xef\xbb\xbf\xfe\xff \t\r\n")
    if head.startswith((b"<", b"\x4c\x6f\xa7\x94")):
        refuse(f"XML content under a binary name: {name}")
    if content.startswith((b"PK", b"\xd0\xcf\x11\xe0")):
        refuse(f"hidden package or embedded object: {name}")


def check_embedded(content: bytes):
    with tempfile.TemporaryDirectory(prefix="doc_render_") as folder:
        inner = Path(folder) / "embedded.xlsx"
        inner.write_bytes(content)
        check_package(inner, ".xlsx", embedded=True)


def check_package(path: Path, suffix: str, embedded: bool = False):
    parts = read_parts(path)
    workbooks = [name for name in parts if name.lower().endswith(".xlsx")]
    if len(workbooks) > MAX_EMBEDDED or (embedded and workbooks):
        refuse("too many or nested embedded workbooks")
    main_part = FORMATS[suffix][0]
    if "[Content_Types].xml" not in parts or main_part not in parts:
        refuse(f"the content is not a real {suffix} file")
    for name, content in parts.items():
        lower = name.lower()
        if lower.endswith("vbaproject.bin"):
            refuse("the file contains macros")
        if lower.startswith(("xl/externallinks/", "xl/querytables/")) or lower == "xl/connections.xml":
            refuse("the workbook links to outside data")
        if lower.endswith(XML_SUFFIXES):
            continue
        elif not lower.endswith(OTHER_SUFFIXES):
            refuse(f"unexpected part in the package: {name}")
        elif lower.endswith(".xlsx"):
            check_embedded(content)
        else:
            check_binary(name, content)
    roots = {name.lower(): parse_xml(content) for name, content in parts.items() if name.lower().endswith(XML_SUFFIXES)}
    for name, root in roots.items():
        if name.endswith(".rels"):
            # word/_rels/document.xml.rels describes word/document.xml
            source = name.removesuffix(".rels").replace("_rels/", "")
            check_relationships(root, roots.get(source))
        else:
            check_part(name, root, suffix)


# ------------------------------------------------------------------ programs


def program(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise ToolError(f"{name} is not installed or not on PATH")
    return found


def kill_group(group: int):
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run(command: list[str], work: Path):
    """Run a fixed command with a minimal environment; kill its whole group on timeout."""
    env = {"HOME": str(work), "TMPDIR": str(work), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
    with subprocess.Popen(
        command, cwd=work, env=env, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    ) as process:
        try:
            group = os.getpgid(process.pid)
        except ProcessLookupError:
            group = process.pid
        try:
            output, _ = process.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            kill_group(group)
            process.communicate()
            raise ToolError(f"{Path(command[0]).name} exceeded {TIMEOUT_SECONDS} seconds and was stopped")
        finally:
            kill_group(group)
    if process.returncode != 0:
        raise ToolError(f"{Path(command[0]).name} failed: {output.decode(errors='replace')[-500:]}")


def write_profile(profile: Path):
    items = "".join(
        f'<item oor:path="/org.openoffice.Office.{path}">'
        f'<prop oor:name="{name}" oor:op="fuse"><value>{value}</value></prop></item>'
        for path, name, value in PROFILE_SETTINGS
    )
    (profile / "user").mkdir(parents=True)
    (profile / "user" / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
        'xmlns:xs="http://www.w3.org/2001/XMLSchema">' + items + "</oor:items>",
        encoding="utf-8",
    )


def private_copy(data: bytes, suffix: str, work: Path) -> Path:
    """Check a private copy; LibreOffice is then given that same file."""
    source = work / f"input{suffix}"
    source.write_bytes(data)
    check_package(source, suffix)
    return source


def convert(source: Path, target: str, work: Path) -> Path:
    """Convert the checked copy with a throwaway LibreOffice profile."""
    profile = work / "profile"
    write_profile(profile)
    out = work / "converted"
    out.mkdir()
    run(
        [
            program("soffice"), f"-env:UserInstallation={profile.as_uri()}",
            "--headless", "--norestore", "--nolockcheck", "--nodefault",
            f"--infilter={FORMATS[source.suffix][1]}",
            "--convert-to", target, "--outdir", str(out), str(source),
        ],
        work,
    )
    result = out / f"input.{target}"
    if not result.is_file():
        raise ToolError("LibreOffice produced no output; the file may be damaged")
    return result


# ------------------------------------------------------------------- results


def formula_results(path: Path) -> tuple[int, list[dict]]:
    """Count formula cells and list those whose stored value is an error."""
    parts = read_parts(path)
    targets = {
        rel.get("Id"): rel.get("Target", "").lstrip("/").removeprefix("xl/")
        for rel in parse_xml(parts["xl/_rels/workbook.xml.rels"])
    }
    formulas, errors = 0, []
    for sheet in parse_xml(parts["xl/workbook.xml"]).iter():
        if local_name(sheet.tag) != "sheet":
            continue
        rel_id = next((v for k, v in sheet.attrib.items() if local_name(k) == "id"), None)
        part = parts.get("xl/" + targets.get(rel_id, ""))
        if part is None:
            continue
        for cell in parse_xml(part).iter():
            if local_name(cell.tag) != "c":
                continue
            children = {local_name(child.tag): child.text for child in cell}
            if "f" not in children:
                continue
            formulas += 1
            if cell.get("t") == "e":
                errors.append({"sheet": sheet.get("name"), "cell": cell.get("r"), "error": children.get("v")})
    return formulas, errors


# --------------------------------------------------------------------- tools


@mcp.tool
def render_document(file_path: str) -> dict:
    """Render a .docx, .pptx or .xlsx file under output/ to PNG page images.

    Args:
        file_path: Absolute path, or a path from the repository root such as
            output/final_outputs/<topic>/report.docx.
    """
    real, topic = locate(file_path)
    suffix = real.suffix.lower()
    data = read_limited(real)
    with tempfile.TemporaryDirectory(prefix="doc_render_") as folder:
        work = Path(folder).resolve()
        pdf = convert(private_copy(data, suffix, work), "pdf", work)
        run(
            [program("pdftoppm"), "-png", "-r", DPI, "-l", str(MAX_PAGES + 1), str(pdf), str(work / "page")],
            work,
        )
        pages = sorted(work.glob("page-*.png"))
        destination = build_folder(topic, "render", real.name)
        images = []
        for page in pages[:MAX_PAGES]:
            shutil.copyfile(page, destination / page.name)
            images.append(str(destination / page.name))
    return {"pages": images, "truncated": len(pages) > MAX_PAGES}


@mcp.tool
def recalculate_spreadsheet(file_path: str) -> dict:
    """Recalculate an .xlsx file under output/, save the values in it, and report formula errors.

    LibreOffice re-saves the whole workbook, so styling or Excel-only features may
    change. The original is copied to the topic's build/backup/ folder first.

    Args:
        file_path: Absolute path, or a path from the repository root.
    """
    real, topic = locate(file_path)
    if real.suffix.lower() != ".xlsx":
        refuse("only .xlsx can be recalculated")
    original = read_limited(real)
    with tempfile.TemporaryDirectory(prefix="doc_render_") as folder:
        work = Path(folder).resolve()
        result = convert(private_copy(original, ".xlsx", work), "xlsx", work)
        formulas, errors = formula_results(result)
        recalculated = read_limited(result)
    backup = build_folder(topic, "backup", real.name) / real.name
    backup.write_bytes(original)
    if read_limited(real) != original:
        raise ToolError("The file changed while it was being recalculated; run the tool again")
    # Stage beside the original so the final rename stays on one filesystem.
    with tempfile.TemporaryDirectory(prefix=".recalc_", dir=real.parent) as folder:
        staged = Path(folder) / real.name
        staged.write_bytes(recalculated)
        shutil.copymode(real, staged)
        staged.replace(real)
    return {
        "formulas": formulas,
        "error_count": len(errors),
        "errors": errors[:MAX_ERRORS_LISTED],
        "backup": str(backup),
    }


if __name__ == "__main__":
    mcp.run()
