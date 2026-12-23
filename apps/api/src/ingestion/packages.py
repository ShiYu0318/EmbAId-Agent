"""Read PPTX, XLSX and EPUB files as Markdown (#271).

All three are ZIP archives of XML. An upload is untrusted: a few kilobytes can expand to
gigabytes, and XML can define entities that do the same. The limits are checked against the
archive's directory before anything is unpacked. Links to other files, macros and embedded
objects are never followed or run.
"""

import io
import posixpath
import re
import zipfile
from collections.abc import Iterator
from datetime import date, datetime, time
from typing import Any
from urllib.parse import unquote

from lxml import etree

MAX_ENTRIES = 10_000
MAX_ENTRY_BYTES = 50_000_000
MAX_TOTAL_BYTES = 200_000_000
MAX_CELLS = 300_000

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_OPF = "{http://www.idpf.org/2007/opf}"
_ENC = "{http://www.w3.org/2001/04/xmlenc#}"
_TITLES = {"title", "ctrTitle"}
# Repeated on every slide and never part of what it says.
_FURNITURE = {"dt", "ftr", "hdr", "sldNum"}
_WHITESPACE = re.compile(r"\s+")


class PackageError(ValueError):
    """The archive is damaged, protected, or larger than an upload may expand to."""


def open_package(data: bytes) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        # Password-protected Office files are not ZIP archives either.
        raise PackageError("the file is damaged or password-protected") from exc
    entries = archive.infolist()
    if (
        len(entries) > MAX_ENTRIES
        or any(entry.file_size > MAX_ENTRY_BYTES for entry in entries)
        or sum(entry.file_size for entry in entries) > MAX_TOTAL_BYTES
    ):
        raise PackageError("the file expands to more than an upload may hold")
    if any(entry.flag_bits & 0x1 for entry in entries):
        raise PackageError("the file is password-protected")
    return archive


def _xml(archive: zipfile.ZipFile, name: str) -> Any:
    try:
        data = archive.read(name)
    except (KeyError, zipfile.BadZipFile, NotImplementedError, OSError) as exc:
        raise PackageError(f"{name} is missing or damaged") from exc
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        return etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        raise PackageError(f"{name} is not valid XML") from exc


def _line(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def _row(cells: list[str]) -> str:
    return " | ".join(cell for cell in cells if cell)


def _labelled(header: list[str], cells: list[str]) -> str:
    """One row that still makes sense when a chunk starts in the middle of the table."""
    return "; ".join(
        f"{header[index]}: {cell}" if index < len(header) and header[index] else cell
        for index, cell in enumerate(cells)
        if cell
    )


def _table(rows: list[list[str]]) -> str:
    rows = [row for row in rows if any(row)]
    if not rows:
        return ""
    if len(rows) == 1:
        return _row(rows[0])
    return "\n".join([_row(rows[0]), *(_labelled(rows[0], row) for row in rows[1:])])


# --- PowerPoint ---------------------------------------------------------------


def _paragraphs(shape: Any) -> str:
    lines = []
    for paragraph in shape.iter(f"{_A}p"):
        runs = [
            " " if node.tag == f"{_A}br" else node.text or ""
            for node in paragraph.iter(f"{_A}t", f"{_A}br")
        ]
        if line := _line("".join(runs)):
            lines.append(line)
    return "\n".join(lines)


def _slide(root: Any, number: int) -> str:
    title, body = "", []
    # A newer shape is stored next to a fallback for older versions with the same text.
    for fallback in list(root.iter(f"{_MC}Fallback")):
        fallback.getparent().remove(fallback)
    for node in root.iter(f"{_P}sp", f"{_A}tbl"):
        if node.tag == f"{_A}tbl":
            body.append(
                _table(
                    [
                        [_line(_paragraphs(cell)) for cell in row.iter(f"{_A}tc")]
                        for row in node.iter(f"{_A}tr")
                    ]
                )
            )
            continue
        placeholder = node.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
        kind = placeholder.get("type") if placeholder is not None else None
        if kind in _FURNITURE:
            continue
        text = _paragraphs(node)
        if kind in _TITLES and text and not title:
            title = _line(text)
        else:
            body.append(text)
    content = [part for part in body if part]
    if not title and not content:
        return ""
    return "\n\n".join([f"## {title or f'Slide {number}'}", *content])


def read_pptx(data: bytes) -> list[str]:
    """One text per slide, in presentation order; hidden and empty slides are blank.

    Speaker notes are left out: they are written for the presenter and often hold remarks that
    were never meant for a website's visitors.
    """
    with open_package(data) as archive:
        relations = {
            item.get("Id"): item.get("Target", "")
            for item in _xml(archive, "ppt/_rels/presentation.xml.rels").iter(f"{_REL}Relationship")
            if item.get("TargetMode") != "External"
        }
        slides = []
        ids = _xml(archive, "ppt/presentation.xml").iter(f"{_P}sldId")
        for number, item in enumerate(ids, start=1):
            target = relations.get(item.get(f"{_R}id"))
            if not target:
                raise PackageError("a slide is missing")
            root = _xml(archive, posixpath.normpath(posixpath.join("/ppt", target)).lstrip("/"))
            slides.append("" if root.get("show") in {"0", "false"} else _slide(root, number))
        return slides


# --- Excel --------------------------------------------------------------------


def _cell(cell: Any) -> str:
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.isoformat(" ", "minutes") if value.time() != time() else str(value.date())
    if isinstance(value, date | time):
        return value.isoformat()
    if isinstance(value, int | float):
        percent = "%" in str(cell.number_format or "")
        return f"{value * 100 if percent else value:.15g}" + ("%" if percent else "")
    return _line(str(value))


def _sheet(rows: Iterator[tuple[Any, ...]], budget: list[int]) -> str:
    lines: list[str] = []
    header: list[str] | None = None
    for row in rows:
        budget[0] -= len(row)
        if budget[0] < 0:
            raise PackageError("the workbook has more cells than an upload may hold")
        cells = [_cell(cell) for cell in row]
        filled = [cell for cell in row if cell.value is not None]
        if not filled:
            continue
        if header is None and len(filled) > 1:
            # Rows above the table hold one cell: a title or a note.
            header = cells if all(isinstance(cell.value, str) for cell in filled) else []
            lines.append(_row(cells))
        else:
            lines.append(_labelled(header, cells) if header else _row(cells))
    return "\n".join(lines)


def read_xlsx(data: bytes) -> str:
    """Every visible sheet as a section, with the column names repeated on each row.

    Formulas give the value Excel last saved. A workbook written by a program that never
    calculated them has none, and those cells are empty.
    """
    from openpyxl import load_workbook

    with open_package(data) as archive:
        for name in archive.namelist():
            if name.endswith((".xml", ".rels")) and _declares_entities(archive, name):
                raise PackageError("the workbook declares XML entities")
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    except Exception as exc:  # openpyxl raises many types for damaged files
        raise PackageError(f"could not read the workbook ({type(exc).__name__})") from exc
    budget = [MAX_CELLS]
    sections = []
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state == "visible" and (text := _sheet(sheet.iter_rows(), budget)):
                sections.append(f"## {_line(sheet.title)}\n\n{text}")
    except PackageError:
        raise
    except Exception as exc:
        raise PackageError(f"could not read a worksheet ({type(exc).__name__})") from exc
    finally:
        book.close()
    return "\n\n".join(sections)


def _declares_entities(archive: zipfile.ZipFile, name: str) -> bool:
    """Office never writes a DTD, so one means the file was made to misbehave."""
    with archive.open(name) as part:
        head = part.read(4096)
    # The declaration must come before the root element, in the file's own encoding.
    return b"<!DOCTYPE" in head.replace(b"\0", b"").upper()


# --- EPUB ---------------------------------------------------------------------

_BLOCKS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "tr", "pre", "blockquote", "dt", "dd"]


def _chapter(markup: bytes) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(markup, "lxml")
    for node in soup(["script", "style", "nav", "head"]):
        node.decompose()
    for node in soup("br"):
        node.replace_with(" ")
    lines = []
    for node in soup.find_all(_BLOCKS):
        if node.name not in {"tr"} and node.find(_BLOCKS):
            continue  # its blocks are listed on their own
        if node.name != "tr" and node.find_parent("tr"):
            continue
        if node.name == "tr":
            text = _row([_line(cell.get_text(" ")) for cell in node.find_all(["td", "th"])])
        else:
            text = _line(node.get_text())
        if text:
            lines.append(f"{'#' * int(node.name[1])} {text}" if node.name[0] == "h" else text)
    return "\n\n".join(lines) or _line(soup.get_text(" "))


def read_epub(data: bytes) -> tuple[str, str | None]:
    """The chapters in reading order, and the book's title."""
    with open_package(data) as archive:
        container = _xml(archive, "META-INF/container.xml")
        roots = [node.get("full-path") for node in container.iter("{*}rootfile")]
        if not roots or not roots[0]:
            raise PackageError("the book has no content list")
        package = _xml(archive, roots[0])
        folder = posixpath.dirname(roots[0])
        protected = set()
        if "META-INF/encryption.xml" in archive.namelist():
            references = _xml(archive, "META-INF/encryption.xml").iter(f"{_ENC}CipherReference")
            protected = {unquote(node.get("URI", "")) for node in references}

        items = {
            node.get("id"): node
            for node in package.iter(f"{_OPF}item")
            if node.get("media-type") == "application/xhtml+xml"
            and "nav" not in (node.get("properties") or "").split()
        }
        chapters = []
        for reference in package.iter(f"{_OPF}itemref"):
            item = items.get(reference.get("idref"))
            if item is None or reference.get("linear") == "no":
                continue
            name = posixpath.normpath(posixpath.join(folder, unquote(item.get("href", ""))))
            if name in protected:
                raise PackageError("the book is copy-protected")
            try:
                chapters.append(_chapter(archive.read(name)))
            except (KeyError, zipfile.BadZipFile) as exc:
                raise PackageError(f"{name} is missing or damaged") from exc
        titles = package.iter("{http://purl.org/dc/elements/1.1/}title")
        title = next((_line(node.text) for node in titles if node.text), None)
        return "\n\n".join(chapter for chapter in chapters if chapter), title
