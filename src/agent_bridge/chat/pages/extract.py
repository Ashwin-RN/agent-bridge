"""A page or document as clean lines of text with their places: headings, and pages for a PDF.

HTML becomes Markdown-like lines: `#` headings, `- ` list items, `| a | b |` table rows, fenced code; scripts, styles,
navigation, footers, asides, forms and hidden parts are left out, and when the page marks its main part (`<main>`)
only that part is kept. A PDF is read page by page (pypdf), its bookmarks taken as headings, and a word cut across two
of its lines is put together again. A Word file (.docx) is read from its XML, its heading styles taken as headings.
Markdown keeps its own headings; plain text has the numbered ones that stand alone on a line (`19.8.  STREAM Frames`), if any number has a second part. A line longer than `WRAP` characters (a table row: twice that)
is cut at a sentence end, else a space, so a place is never far from its text and no line is long. Control characters (an escape sequence's first byte too) and the
characters that reorder text are dropped.
"""

from __future__ import annotations

import codecs
import io
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from xml.etree import ElementTree

from agent_bridge.chat.pages.fetch import PageError

WRAP = 400
MAX_DOCX_XML = 64 * 1024 * 1024
_UNSEEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b\u202a-\u202e\u2066-\u2069\ufeff]")
_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
# a numbered heading of plain text; one further in is an item of a list or of the contents
_SECTION = re.compile(r"^(?!.*(?:\. ?){4}) {0,2}(?:Appendix [A-Z]|[A-Z](?=\.\d)|\d{1,3})((?:\.\d{1,3})*)\.? +\S.{0,90}$")
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9._-]+)""", re.IGNORECASE)
_SENTENCE = re.compile(r"[.!?;:]\s")
_BROKEN = re.compile(r"[a-z]-$")  # a PDF line ending in a word cut at its end
_NUMBERED = re.compile(r"^[\d.\s]+")  # a heading's number: `3.2.1 `

SKIP = frozenset({"script", "style", "noscript", "template", "svg", "nav", "footer", "aside", "form", "button",
                  "iframe", "select", "canvas", "dialog", "object"})
BLOCKS = frozenset({"p", "div", "section", "article", "header", "main", "blockquote", "dl", "dt", "dd", "figure",
                    "figcaption", "caption", "address", "details", "summary", "hr", "br", "ul", "ol", "center"})
VOID = frozenset({"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "track",
                  "wbr", "param"})
# Parts of a page that are not its content, by a class or id sites commonly give them: the word itself, or ending a
# longer one (`mw-editsection`), never starting one (`sidebar-visible` is a state of the whole page).
NOT_CONTENT = ("navbox", "sidebar", "breadcrumb", "breadcrumbs", "editsection", "noprint", "skip-link",
               "visually-hidden", "sr-only")
TEXT_TYPES = ("application/json", "application/xml", "application/javascript", "application/x-yaml")
MARKDOWN_NAMES = (".md", ".markdown", ".mdx")


@dataclass
class Doc:
    title: str
    kind: str  # html, pdf, docx, markdown, text
    lines: list[str]
    heads: list[tuple[int, int, str]] = field(default_factory=list)  # (line index, level, heading)
    pages: list[tuple[int, int]] = field(default_factory=list)  # (line index, page number)

    @property
    def chars(self) -> int:
        return sum(len(line) + 1 for line in self.lines)


def read(body: bytes, content_type: str, charset: str | None, name: str) -> Doc:
    """The document in `body`, by its type, else by its first bytes, else by its name's ending."""
    lower = name.lower().split("?", 1)[0]
    head = body[:1024].lstrip().lower()
    if body.startswith(b"%PDF-") or content_type == "application/pdf":
        return from_pdf(body)
    if body.startswith(b"PK") and ("wordprocessingml" in content_type or lower.endswith(".docx")):
        return from_docx(body)
    if content_type in ("text/html", "application/xhtml+xml") or head.startswith((b"<!doctype html", b"<html")):
        return from_html(decode(body, charset, html=True))
    if content_type == "text/markdown" or lower.endswith(MARKDOWN_NAMES):
        return from_markdown(decode(body, charset), "", "markdown")
    plain = not content_type and b"\x00" not in body[:8192]  # a file of no known kind that is not binary
    if content_type.startswith("text/") or content_type in TEXT_TYPES or plain:
        return from_markdown(decode(body, charset), "", "text")
    raise PageError(f"abc reads web pages, PDF, Word (.docx), Markdown and plain text, not "
                    f"{content_type or 'this kind of file'}")


def decode(body: bytes, charset: str | None, *, html: bool = False) -> str:
    """Text by its byte order mark, else the charset the server gave, else an HTML page's own `<meta>`, else UTF-8."""
    for bom, name in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if body.startswith(bom):
            return body.decode(name, errors="replace")
    if not charset and html and (found := _META_CHARSET.search(body[:4096])):
        charset = found.group(1).decode("ascii")
    try:
        return body.decode(codecs.lookup(charset or "utf-8").name, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def clean(text: str) -> str:
    return _UNSEEN.sub("", text.replace("\t", " "))


def wrap(line: str) -> list[str]:
    """`line` in pieces of at most `WRAP` characters, cut after a sentence's end where there is one."""
    out = []
    while len(line) > WRAP:
        cut = max((m.end() for m in _SENTENCE.finditer(line, 0, WRAP)), default=0) or line.rfind(" ", 0, WRAP) + 1
        cut = cut if cut > WRAP // 4 else WRAP
        out.append(line[:cut].rstrip())
        line = line[cut:].lstrip()
    out.append(line)
    return out


def from_markdown(text: str, title: str, kind: str) -> Doc:
    lines: list[str] = []
    heads: list[tuple[int, int, str]] = []
    fenced = False
    given = text.splitlines()
    for n, raw in enumerate(given):
        line = clean(raw).rstrip()
        if not line and (not lines or not lines[-1]):
            continue
        if line.lstrip().startswith("```"):
            fenced = not fenced
        heading = None if fenced or kind == "text" else _HEADING.match(line)
        if heading:
            heads.append((len(lines), len(heading.group(1)), heading.group(2).strip(" #")))
        elif (kind == "text" and (not lines or not lines[-1]) and not "".join(given[n + 1:n + 2]).strip()
              and (section := _SECTION.match(line))):
            heads.append((len(lines), min(1 + section.group(1).count("."), 6), " ".join(line.split())))
        lines.extend([line] if line.startswith("|") and len(line) <= 2 * WRAP else wrap(line))
    while lines and not lines[-1]:
        lines.pop()
    if kind == "text" and all(level == 1 for _, level, _ in heads):
        heads = []  # a list, as far as can be told
    return Doc(" ".join(clean(title).split()) or (heads[0][2] if heads and kind != "text" else ""), kind, lines, heads)


def from_html(text: str) -> Doc:
    parser = _Html()
    parser.feed(text)
    parser.close()
    return from_markdown("\n".join(parser.result()), " ".join(parser.title.split()), "html")


class _Html(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[tuple[str, bool]] = []  # (line, inside the page's main part)
        self.buf: list[str] = []
        self.prefix = ""
        self.title = ""
        self.in_title = False
        self.skipping: list = []  # [tag, depth] of the part being left out: only its own tag is counted
        self.main = 0  # depth inside the page's <main>
        self.lists: list[str] = []
        self.pre = 0
        self.tables: list[list[list[str]]] = []  # rows of cells of each open table; a table in a cell is text
        self.cell = False  # a cell of the outer table is open

    def _flush(self) -> None:
        if self.pre:  # code keeps its own lines and spaces until the end of its block
            return
        if self.tables:  # a block inside a table's cell: the cell's text goes on
            self.buf.append(" ")
            return
        text = " ".join("".join(self.buf).split())
        self.buf = []
        if text:
            self.out.append((self.prefix + text, self.main > 0))
        self.prefix = ""

    def _emit(self, line: str) -> None:
        self.out.append((line, self.main > 0))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skipping:
            self.skipping[1] += tag == self.skipping[0]
            return
        found = dict(attrs)
        marks = f"{found.get('class') or ''} {found.get('id') or ''}".lower().split()
        if tag in SKIP or "hidden" in found or found.get("aria-hidden") == "true" or any(
                mark == word or mark.endswith(("-" + word, "_" + word)) for mark in marks for word in NOT_CONTENT) \
                or "display:none" in (found.get("style") or "").replace(" ", "") \
                or found.get("role") in ("navigation", "search", "contentinfo", "complementary"):
            if tag not in VOID:
                self.skipping = [tag, 1]
            return
        if tag == "title":
            self.in_title = True
        elif tag == "main":
            self.main += 1
        if tag in BLOCKS or tag == "li" or re.fullmatch(r"h[1-6]", tag):
            self._flush()
        if self.tables:
            if len(self.tables) == 1 and tag in ("tr", "td", "th"):
                self._close_cell()
                if tag == "tr":
                    self.tables[-1].append([])
                else:
                    self.cell = True
                    self.buf = []
            elif tag == "table":
                self.tables.append([])
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.prefix = "#" * int(tag[1]) + " "
        elif tag in ("ul", "ol"):
            self.lists.append(tag)
        elif tag == "li":
            self.prefix = "  " * max(0, len(self.lists) - 1) + "- "
        elif tag == "pre":
            self._flush()
            self.pre += 1
            if self.pre == 1:
                self._emit("```")
        elif tag == "table":
            self._flush()
            self.tables.append([])
        elif tag == "img" and found.get("alt"):
            self.buf.append(f" {found['alt']} ")

    def _close_cell(self) -> None:
        """The text gathered since the open cell began, as that cell of the table's last row."""
        if self.cell:
            if not self.tables[-1]:
                self.tables[-1].append([])
            self.tables[-1][-1].append(" ".join("".join(self.buf).split()).replace("|", "/"))
            self.buf = []
            self.cell = False

    def _end_table(self) -> None:
        self._close_cell()
        for row in self.tables.pop():
            if any(row):
                self._emit("| " + " | ".join(row) + " |")

    def handle_endtag(self, tag: str) -> None:
        if self.skipping:
            self.skipping[1] -= tag == self.skipping[0]
            if not self.skipping[1]:
                self.skipping = []
            return
        if self.tables:
            if tag == "table" and len(self.tables) > 1:
                self.tables.pop()
            elif len(self.tables) == 1 and tag == "table":
                self._end_table()
                self.buf = []
            elif len(self.tables) == 1 and tag in ("tr", "td", "th"):
                self._close_cell()
            return
        if tag == "title":
            self.in_title = False
        elif tag == "pre" and self.pre:
            self.pre -= 1
            if self.pre == 0:
                for line in "".join(self.buf).strip("\n").splitlines():
                    self._emit(line.rstrip())
                self.buf = []
                self._emit("```")
        elif tag in ("ul", "ol") and self.lists:
            self.lists.pop()
        if tag in BLOCKS or tag == "li" or re.fullmatch(r"h[1-6]", tag):
            self._flush()
        if tag == "main" and self.main:
            self.main -= 1

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
        elif not self.skipping:
            self.buf.append(data)

    def result(self) -> list[str]:
        if self.tables:  # a table never closed: its rows, then the text after them
            del self.tables[1:]
            self._end_table()
        self._flush()
        if any(inside for _, inside in self.out):
            return [line for line, inside in self.out if inside]
        return [line for line, _ in self.out]


def from_pdf(data: bytes) -> Doc:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt("")
        lines: list[str] = []
        pages: list[tuple[int, int]] = []
        for number, page in enumerate(reader.pages, 1):
            pages.append((len(lines), number))
            for raw in (page.extract_text() or "").splitlines():
                line = " ".join(clean(raw).split())
                if lines and _BROKEN.search(lines[-1]) and line[:1].islower():  # `at-` / `tained`: one word again
                    rest, _, line = line.partition(" ")
                    lines[-1] = lines[-1][:-1] + rest
                if line:
                    lines.extend(wrap(line))
        title = " ".join(clean(str((reader.metadata or {}).get("/Title") or "")).split())
    except (PyPdfError, ValueError, KeyError, TypeError) as exc:
        raise PageError(f"the PDF could not be read ({exc})") from None
    if not lines:
        raise PageError("the PDF has no text in it (a scan, perhaps); abc does not read images")
    bounds = [line for line, _ in pages] + [len(lines)]
    heads = [(_found(lines, title_, bounds[page], bounds[page + 1]), level, title_)
             for level, title_, page in _bookmarks(reader)
             if page + 1 < len(bounds) and bounds[page] < len(lines)]  # not of empty pages at the end
    return Doc(title, "pdf", lines, sorted(heads, key=lambda head: head[0]), pages)


def _found(lines: list[str], heading: str, start: int, end: int) -> int:
    """The line of its page a bookmark's heading is on; the page's first line when it is not seen there."""
    wanted = " ".join(heading.lower().split())
    return next((n for n in range(start, end) if wanted and _NUMBERED.sub("", lines[n].lower()).startswith(wanted)),
                start)


def _bookmarks(reader: object) -> list[tuple[int, str, int]]:
    """(level, title, page index) of a PDF's bookmarks; none when they cannot be read, as is common in real files."""
    found: list[tuple[int, str, int]] = []

    def walk(items: list, level: int) -> None:  # type: ignore[type-arg]
        for item in items:
            if isinstance(item, list):
                walk(item, level + 1)
            else:
                page = reader.get_destination_page_number(item)  # type: ignore[attr-defined]
                if page is not None and page >= 0:
                    found.append((level, " ".join(clean(str(item.title)).split()), page))

    try:
        walk(reader.outline, 1)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - a broken outline is not a broken PDF: its text still reads
        return []
    return sorted(found, key=lambda one: one[2])


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def from_docx(data: bytes) -> Doc:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive, archive.open("word/document.xml") as part:
            xml = part.read(MAX_DOCX_XML + 1)  # never more, whatever size the file says it has
        if len(xml) > MAX_DOCX_XML:
            raise PageError("the Word file's text is too big to read")
        root = ElementTree.fromstring(xml)
    except (zipfile.BadZipFile, KeyError, RuntimeError, zlib.error, ElementTree.ParseError) as exc:
        raise PageError(f"the Word file could not be read ({exc})") from None
    body = root.find(f"{_W}body")
    lines: list[str] = []
    for part in body if body is not None else []:
        if part.tag == f"{_W}p":
            text = _docx_text(part)
            style = part.find(f"{_W}pPr/{_W}pStyle")
            name = (style.get(f"{_W}val") or "") if style is not None else ""
            level = re.fullmatch(r"(?i)heading\s?(\d)", name)
            if text and (level or name.lower() == "title"):
                text = "#" * (int(level.group(1)) if level else 1) + " " + text
            elif text and part.find(f"{_W}pPr/{_W}numPr") is not None:
                text = "- " + text
            lines.append(text)
        elif part.tag == f"{_W}tbl":
            for row in part.iter(f"{_W}tr"):
                cells = [" ".join(_docx_text(p) for p in cell.iter(f"{_W}p")).replace("|", "/").strip()
                         for cell in row.findall(f"{_W}tc")]
                if any(cells):
                    lines.append("| " + " | ".join(cells) + " |")
    return from_markdown("\n".join(lines), "", "docx")


def _docx_text(paragraph: ElementTree.Element) -> str:
    parts = []
    for node in paragraph.iter():
        if node.tag == f"{_W}t" and node.text:
            parts.append(node.text)
        elif node.tag in (f"{_W}tab", f"{_W}br"):
            parts.append(" ")
    return " ".join("".join(parts).split())
