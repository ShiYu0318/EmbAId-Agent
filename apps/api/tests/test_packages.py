"""PowerPoint, Excel and EPUB uploads (#271)."""

import io
import zipfile
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from src.ingestion import packages
from src.ingestion.chunking import chunk_text
from src.ingestion.loaders import DocumentParseError, load_document

NS = (
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


def _archive(files: dict[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _shape(text: str, kind: str | None = None) -> str:
    placeholder = f'<p:ph type="{kind}"/>' if kind else ""
    paragraphs = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in text.split("\n"))
    return (
        f"<p:sp><p:nvSpPr><p:nvPr>{placeholder}</p:nvPr></p:nvSpPr>"
        f"<p:txBody>{paragraphs}</p:txBody></p:sp>"
    )


def _table(rows: list[list[str]]) -> str:
    cells = "".join(
        "<a:tr>" + "".join(f"<a:tc><a:p><a:t>{c}</a:t></a:p></a:tc>" for c in row) + "</a:tr>"
        for row in rows
    )
    return f"<p:graphicFrame><a:graphic><a:tbl>{cells}</a:tbl></a:graphic></p:graphicFrame>"


def build_pptx(slides: list[str], order: list[int] | None = None, extra: str = "") -> bytes:
    order = order or list(range(1, len(slides) + 1))
    files: dict[str, str | bytes] = {
        "ppt/presentation.xml": f"<p:presentation {NS}><p:sldIdLst>"
        + "".join(f'<p:sldId id="{255 + n}" r:id="rId{n}"/>' for n in order)
        + "</p:sldIdLst></p:presentation>",
        "ppt/_rels/presentation.xml.rels": "<Relationships "
        'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{n}" Target="slides/slide{n}.xml"/>'
            for n in range(1, len(slides) + 1)
        )
        + "</Relationships>",
    }
    for number, body in enumerate(slides, start=1):
        files[f"ppt/slides/slide{number}.xml"] = f"<p:sld {NS} {extra}>{body}</p:sld>"
    return _archive(files)


def test_slides_follow_the_presentation_and_keep_tables_readable() -> None:
    data = build_pptx(
        [
            _shape("學雜費說明", "ctrTitle")
            + _shape("教務處 製作", "subTitle")
            + _shape("3", "sldNum"),
            _shape("收費標準", "title")
            + _table([["學院", "學費"], ["資電", "17,000"], ["文", "16,000"]]),
            _shape("Refunds are paid\nwithin 30 days."),
        ],
        order=[1, 3, 2],
    )
    loaded = load_document(data, filename="fees.pptx")

    assert loaded.text == (
        "## 學雜費說明\n\n教務處 製作\n\n"
        "## Slide 2\n\nRefunds are paid\nwithin 30 days.\n\n"
        "## 收費標準\n\n學院 | 學費\n學院: 資電; 學費: 17,000\n學院: 文; 學費: 16,000"
    )
    assert loaded.title == "fees"
    # A slide is a page, so a citation can say "p. 3".
    assert [page for _, page in loaded.page_starts] == [1, 2, 3]


def test_hidden_slides_and_fallback_copies_are_left_out() -> None:
    assert (
        load_document(build_pptx([_shape("draft")], extra='show="0"'), filename="a.pptx").text == ""
    )
    modern = (
        f"<mc:AlternateContent><mc:Choice>{_shape('Once')}</mc:Choice>"
        f"<mc:Fallback>{_shape('Once')}</mc:Fallback></mc:AlternateContent>"
    )
    assert load_document(build_pptx([modern]), filename="a.pptx").text.count("Once") == 1


def _workbook(fill) -> bytes:
    book = Workbook()
    fill(book)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_every_row_of_a_sheet_carries_its_column_names() -> None:
    def fill(book: Workbook) -> None:
        sheet = book.active
        sheet.title = "獎學金"
        sheet.append(["115 學年度獎學金一覽"])
        sheet.append([])
        sheet.append(["名稱", "金額", "截止日", "名額比例"])
        sheet.append(["書卷獎", 5000, date(2026, 3, 15), 0.05])
        sheet["D4"].number_format = "0%"
        sheet.append(["清寒", 12000.5, datetime(2026, 4, 1, 17, 0), None])
        hidden = book.create_sheet("內部備註")
        hidden.append(["不公開"])
        hidden.sheet_state = "hidden"

    text = load_document(_workbook(fill), filename="s.xlsx").text
    assert text == (
        "## 獎學金\n\n115 學年度獎學金一覽\n名稱 | 金額 | 截止日 | 名額比例\n"
        "名稱: 書卷獎; 金額: 5000; 截止日: 2026-03-15; 名額比例: 5%\n"
        "名稱: 清寒; 金額: 12000.5; 截止日: 2026-04-01 17:00"
    )


def test_a_chunk_from_the_middle_of_a_long_sheet_can_be_understood() -> None:
    def fill(book: Workbook) -> None:
        book.active.append(["系所", "分機"])
        for number in range(400):
            book.active.append([f"第 {number} 系", 57000 + number])

    chunks = chunk_text(load_document(_workbook(fill), filename="s.xlsx").text)
    assert len(chunks) > 5
    assert all("系所" in chunk and "分機" in chunk for chunk in chunks)


def test_rows_of_numbers_are_not_taken_for_column_names() -> None:
    text = load_document(
        _workbook(lambda book: [book.active.append(row) for row in ([1, 2], [3, 4])]),
        filename="s.xlsx",
    ).text
    assert text == "## Sheet\n\n1 | 2\n3 | 4"


CONTAINER = (
    '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
    '<rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
)
OPF = """<package xmlns="http://www.idpf.org/2007/opf"
 xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>住宿手冊</dc:title></metadata>
<manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="b" href="text/two%20b.xhtml" media-type="application/xhtml+xml"/>
<item id="a" href="text/one.xhtml" media-type="application/xhtml+xml"/>
</manifest>
<spine><itemref idref="nav"/><itemref idref="a"/><itemref idref="b"/></spine></package>"""


def build_epub(**extra: str) -> bytes:
    return _archive(
        {
            "META-INF/container.xml": CONTAINER,
            "OEBPS/content.opf": OPF,
            "OEBPS/nav.xhtml": "<html><body><nav><p>目錄</p></nav></body></html>",
            "OEBPS/text/one.xhtml": "<!DOCTYPE html><html><head><title>x</title></head><body>"
            "<h1>第一章</h1><div><p>門禁時間為<b>午夜</b>。</p><ul><li>請刷卡</li></ul></div>"
            "<script>alert(1)</script></body></html>",
            "OEBPS/text/two b.xhtml": "<html><body><h2>費用</h2><table><tr><th>房型</th>"
            "<th>月租</th></tr><tr><td><p>雙人</p></td><td>2,500</td></tr></table></body></html>",
            **extra,
        }
    )


def test_chapters_follow_the_reading_order_of_the_book() -> None:
    loaded = load_document(build_epub(), filename="book.epub")
    assert loaded.title == "住宿手冊"
    assert loaded.text == (
        "# 第一章\n\n門禁時間為午夜。\n\n請刷卡\n\n## 費用\n\n房型 | 月租\n\n雙人 | 2,500"
    )


def test_a_copy_protected_book_is_refused() -> None:
    encryption = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData><enc:CipherData>'
        '<enc:CipherReference URI="OEBPS/text/one.xhtml"/></enc:CipherData></enc:EncryptedData>'
        "</encryption>"
    )
    with pytest.raises(DocumentParseError, match="copy-protected"):
        load_document(build_epub(**{"META-INF/encryption.xml": encryption}), filename="b.epub")


@pytest.mark.parametrize("name", ["a.pptx", "a.xlsx", "a.epub", "a.docx"])
@pytest.mark.parametrize(
    "data",
    [b"\xd0\xcf\x11\xe0 encrypted office file", b"PK\x03\x04 cut off", _archive({"x": "y"})],
)
def test_damaged_and_protected_files_fail_as_unreadable(name: str, data: bytes) -> None:
    with pytest.raises(DocumentParseError):
        load_document(data, filename=name)


@pytest.mark.parametrize("name", ["a.pptx", "a.xlsx", "a.epub", "a.docx"])
def test_a_zip_bomb_is_refused_before_it_expands(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(packages, "MAX_TOTAL_BYTES", 1_000_000)
    bomb = _archive({f"part{n}.xml": b"0" * 400_000 for n in range(3)})
    assert len(bomb) < 5_000
    with pytest.raises(DocumentParseError, match="expands to more"):
        load_document(bomb, filename=name)


def test_a_sheet_with_too_many_cells_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(packages, "MAX_CELLS", 50)
    data = _workbook(lambda book: [book.active.append(["a"] * 10) for _ in range(20)])
    with pytest.raises(DocumentParseError, match="more cells"):
        load_document(data, filename="a.xlsx")


def test_xml_entities_are_never_expanded(tmp_path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET")
    doctype = f'<!DOCTYPE x [<!ENTITY leak SYSTEM "file://{secret}">]>'
    slides = zipfile.ZipFile(io.BytesIO(build_pptx([_shape("&leak;")])))
    files = {name: slides.read(name) for name in slides.namelist()}
    files["ppt/slides/slide1.xml"] = doctype.encode() + files["ppt/slides/slide1.xml"]
    assert "SECRET" not in load_document(_archive(files), filename="a.pptx").text

    book = zipfile.ZipFile(io.BytesIO(_workbook(lambda book: book.active.append(["a", "b"]))))
    files = {name: book.read(name) for name in book.namelist()}
    sheet = files["xl/worksheets/sheet1.xml"].decode()
    for encoding in ("utf-8", "utf-16"):
        files["xl/worksheets/sheet1.xml"] = (doctype + sheet).encode(encoding)
        with pytest.raises(DocumentParseError, match="entities"):
            load_document(_archive(files), filename="a.xlsx")
