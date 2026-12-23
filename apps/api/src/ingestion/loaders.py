import io
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from .packages import PackageError, open_package, read_epub, read_pptx, read_xlsx

_CONTENT_TYPES = {
    "application/pdf": "pdf",
    "application/x-pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/epub+zip": "epub",
    "text/markdown": "markdown",
    "text/x-markdown": "markdown",
    "text/plain": "text",
}

_EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".pptx": "pptx",
    ".xlsx": "xlsx",
    ".epub": "epub",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".text": "text",
}

_PACKAGES = frozenset({"docx", "pptx", "xlsx", "epub"})

_DECODINGS = ("utf-8-sig", "utf-8", "big5", "gb18030")

SUPPORTED_FORMATS = frozenset({"pdf", "docx", "pptx", "xlsx", "epub", "markdown", "text"})


class UnsupportedFormatError(ValueError):
    def __init__(self, filename: str | None, content_type: str | None) -> None:
        super().__init__(
            f"unsupported document format (filename={filename!r}, content_type={content_type!r}); "
            f"supported: pdf, docx, pptx, xlsx, epub, txt, md"
        )
        self.filename = filename
        self.content_type = content_type


class DocumentParseError(ValueError):
    pass


class ScannedPdfError(DocumentParseError):
    """A PDF with no text layer on any page, while OCR is off."""


@dataclass(slots=True)
class LoadedDocument:
    title: str
    text: str
    format: str
    # PDFs only: the text of every page, and the indexes of pages without a text layer.
    page_texts: tuple[str, ...] = ()
    scanned_pages: tuple[int, ...] = ()
    # PDFs and slides: (offset in text, page number) of every page that has text.
    page_starts: tuple[tuple[int, int], ...] = ()


def detect_format(filename: str | None = None, content_type: str | None = None) -> str:
    if content_type:
        base = content_type.split(";")[0].strip().lower()
        if base in _CONTENT_TYPES:
            return _CONTENT_TYPES[base]

    if filename:
        suffix = PurePosixPath(filename).suffix.lower()
        if suffix in _EXTENSIONS:
            return _EXTENSIONS[suffix]

    raise UnsupportedFormatError(filename, content_type)


def decode_text(data: bytes) -> str:
    for encoding in _DECODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def load_document(
    data: bytes,
    filename: str | None = None,
    content_type: str | None = None,
    *,
    allow_scanned: bool = False,
) -> LoadedDocument:
    """Read an uploaded file into plain text.

    A PDF whose pages all lack a text layer is rejected as scanned unless ``allow_scanned`` is
    set, in which case the caller is expected to OCR ``scanned_pages``.
    """
    document_format = detect_format(filename, content_type)
    page_texts: tuple[str, ...] = ()
    scanned_pages: tuple[int, ...] = ()
    page_starts: tuple[tuple[int, int], ...] = ()

    if document_format == "pdf":
        pages, embedded_title = _read_pdf(data)
        page_texts = tuple(pages)
        scanned_pages = tuple(index for index, page in enumerate(pages) if not page.strip())
        if pages and len(scanned_pages) == len(pages) and not allow_scanned:
            raise ScannedPdfError(
                f"none of the {len(pages)} page(s) has a text layer; this looks like a scanned "
                "PDF, which needs OCR (set OCR_ENABLED=true with a vision-capable model)"
            )
        text, page_starts = join_pages(pages)
    elif document_format in _PACKAGES:
        try:
            text, page_starts, embedded_title = _read_package(document_format, data)
        except PackageError as exc:
            raise DocumentParseError(f"could not read {document_format}: {exc}") from exc
    else:
        text = _clean(decode_text(data))
        embedded_title = _markdown_heading(text) if document_format == "markdown" else None

    return LoadedDocument(
        title=_pick_title(embedded_title, filename, text),
        text=text,
        format=document_format,
        page_texts=page_texts,
        scanned_pages=scanned_pages,
        page_starts=page_starts,
    )


def join_pages(pages: Sequence[str]) -> tuple[str, tuple[tuple[int, int], ...]]:
    """The text of all pages, and (offset, page number) where each page with text begins."""
    kept = [(number, page) for number, page in enumerate(pages, start=1) if page.strip()]
    text = _clean("\n\n".join(page for _, page in kept))
    starts: list[tuple[int, int]] = []
    offset = 0
    for number, page in kept:
        # Cleaning only drops whitespace, so a page is its own cleaned text, whose leading
        # spaces survive unless it comes first.
        cleaned = _clean(page)
        offset = text.index(cleaned, offset)
        starts.append((offset, number))
        offset += len(cleaned)
    return text, tuple(starts)


def _read_pdf(data: bytes) -> tuple[list[str], str | None]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
    except PdfReadError as exc:
        raise DocumentParseError(f"could not read pdf: {exc}") from exc

    title: str | None = None
    try:
        metadata = reader.metadata
        if metadata and metadata.title:
            title = metadata.title.strip() or None
    except Exception:
        title = None

    return pages, title


def _read_package(
    document_format: str, data: bytes
) -> tuple[str, tuple[tuple[int, int], ...], str | None]:
    if document_format == "pptx":
        # A slide is what a reader calls a page: a citation can then say which one.
        return *join_pages(read_pptx(data)), None
    if document_format == "xlsx":
        return _clean(read_xlsx(data)), (), None
    if document_format == "epub":
        text, title = read_epub(data)
        return _clean(text), (), title
    return _read_docx(data), (), None


def _read_docx(data: bytes) -> str:
    import docx2txt

    open_package(data).close()
    try:
        return _clean(docx2txt.process(io.BytesIO(data)) or "")
    except Exception as exc:
        raise DocumentParseError(f"could not read docx: {exc}") from exc


def _clean(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    cleaned: list[str] = []
    blank = 0
    for line in lines:
        if line:
            blank = 0
            cleaned.append(line)
            continue
        blank += 1
        if blank < 2:
            cleaned.append("")
    return "\n".join(cleaned).strip()


def _markdown_heading(text: str) -> str | None:
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                return heading
        if stripped:
            break
    return None


def _first_line(text: str) -> str | None:
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped:
            return stripped[:200]
    return None


def _pick_title(embedded: str | None, filename: str | None, text: str) -> str:
    if embedded:
        return embedded[:200]
    if filename:
        stem = PurePosixPath(filename).stem.strip()
        if stem:
            return stem[:200]
    return _first_line(text) or "Untitled"
