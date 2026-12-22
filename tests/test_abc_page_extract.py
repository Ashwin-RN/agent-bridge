"""`abc page`'s reading of documents (`chat/pages/extract.py`): HTML, PDF, Word, Markdown and text as clean lines with
their headings and pages."""

from __future__ import annotations

import io
import zipfile

import pytest

from agent_bridge.chat.pages import extract
from agent_bridge.chat.pages.fetch import PageError


def pdf(*pages: list[str]) -> bytes:
    """A small PDF with one line of text per entry on each page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    kids = []
    for lines in pages:
        stream = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({line}) '" for line in lines) + " ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objects)} 0 R "
                       "/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = io.BytesIO(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{n} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def docx(body: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                         f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')
    return out.getvalue()


def test_html_keeps_headings_lists_tables_and_code_and_leaves_out_the_rest() -> None:
    page = """<html><head><title>The Guide</title><style>p{color:red}</style></head><body>
    <nav><a href="/">Home</a> <a href="/about">About</a></nav>
    <div class="sidebar">Popular posts</div>
    <h1>Guide</h1><p>Intro   text
    across lines.</p>
    <h2>Limits</h2><ul><li>Five retries</li><li>Ten seconds<ul><li>each</li></ul></li></ul>
    <table><tr><th>Name</th><th>Value</th></tr><tr><td>retries</td><td>5</td></tr>
    <tr><td>pause</td><td><p>2 s</p></td></tr></table>
    <pre><code>def f():
    return 1</code></pre>
    <script>alert('x')</script><p hidden>secret draft</p><span style="display: none">gone</span>
    <footer>Copyright</footer></body></html>"""
    doc = extract.read(page.encode(), "text/html", "utf-8", "https://x.example/guide")
    assert doc.title == "The Guide"
    assert doc.lines == ["# Guide", "Intro text across lines.", "## Limits", "- Five retries", "- Ten seconds",
                         "  - each", "| Name | Value |", "| retries | 5 |", "| pause | 2 s |", "```", "def f():",
                         "    return 1", "```"]
    assert doc.heads == [(0, 1, "Guide"), (2, 2, "Limits")]


def test_html_with_a_main_part_keeps_only_that_part() -> None:
    page = ("<html><body><div>Sign in to see more</div><main><h1>Article</h1><p>The body of it.</p></main>"
            "<div>Related links</div></body></html>")
    assert extract.read(page.encode(), "text/html", None, "").lines == ["# Article", "The body of it."]


def test_a_class_that_only_starts_with_a_left_out_word_is_kept() -> None:
    page = '<html class="sidebar-visible"><body><p>The whole book chapter.</p></body></html>'
    assert extract.read(page.encode(), "text/html", None, "").lines == ["The whole book chapter."]


def test_control_characters_and_escape_sequences_are_dropped() -> None:
    page = "<html><body><p>Safe \x1b[2J\x1b]0;title\x07text \u202eevil\u202c here.</p></body></html>"
    line = extract.read(page.encode(), "text/html", None, "").lines[0]
    assert "\x1b" not in line and "\x07" not in line and "\u202e" not in line
    assert line.startswith("Safe [2J]0;titletext evil here")


def test_a_pdf_is_read_page_by_page_with_its_page_numbers() -> None:
    doc = extract.read(pdf(["Introduction", "abc reads pages."], ["Results", "The answer is 42."]),
                       "application/pdf", None, "x.pdf")
    assert doc.kind == "pdf"
    assert doc.lines == ["Introduction", "abc reads pages.", "Results", "The answer is 42."]
    assert doc.pages == [(0, 1), (2, 2)]


def test_a_pdf_without_text_says_so() -> None:
    with pytest.raises(PageError, match="no text"):
        extract.read(pdf([]), "application/pdf", None, "scan.pdf")


def test_a_word_file_keeps_its_headings_lists_and_tables() -> None:
    w = "w:"
    body = (f"<{w}p><{w}pPr><{w}pStyle {w}val='Heading1'/></{w}pPr><{w}r><{w}t>Plan</{w}t></{w}r></{w}p>"
            f"<{w}p><{w}pPr><{w}numPr/></{w}pPr><{w}r><{w}t>First step</{w}t></{w}r></{w}p>"
            f"<{w}tbl><{w}tr><{w}tc><{w}p><{w}r><{w}t>Cost</{w}t></{w}r></{w}p></{w}tc>"
            f"<{w}tc><{w}p><{w}r><{w}t>12</{w}t></{w}r></{w}p></{w}tc></{w}tr></{w}tbl>")
    doc = extract.read(docx(body), "", None, "plan.docx")
    assert doc.lines == ["# Plan", "- First step", "| Cost | 12 |"]
    assert doc.heads == [(0, 1, "Plan")]


def test_markdown_keeps_its_headings_but_not_inside_code_and_plain_text_has_none() -> None:
    text = "# Top\n\n\n\nSome text.\n```\n# not a heading\n```\n## Next\n"
    doc = extract.read(text.encode(), "", None, "README.md")
    assert doc.heads == [(0, 1, "Top"), (6, 2, "Next")]
    assert doc.lines[1] == "" and doc.lines[2] == "Some text."
    assert extract.read(text.encode(), "text/plain", None, "notes.txt").heads == []


def test_the_numbered_headings_of_a_plain_text_document_are_its_headings() -> None:
    text = """Some Standard

   1.  Overview  . . . . . . . 1
     1.1.  Terms . . . . . . . 2

2. Copies ............... 3

3. Samples . . . . . . . . 4

1.  Overview

   Streams are cheap.

1.1.  Terms

   1.  a step of a list

   In the year

2026 it was written, in

12 parts of a paragraph
that goes on.

  2. Copies.

Appendix A.  Samples

A.1.  Decoding

   The end.
"""
    doc = extract.read(text.encode(), "text/plain", None, "standard.txt")
    assert [(level, heading) for _, level, heading in doc.heads] == [
        (1, "1. Overview"), (2, "1.1. Terms"), (1, "2. Copies."), (1, "Appendix A. Samples"), (2, "A.1. Decoding")]
    assert [doc.lines[line].split()[-1] for line, _, _ in doc.heads] == ["Overview", "Terms", "Copies.", "Samples", "Decoding"]
    assert not doc.title  # its first section is not what it is called
    steps = b"Steps:\n\n1. Open Settings.\n\n2. Click Save.\n\nDone.\n"  # a list, as no number has a second part
    assert not extract.read(steps, "text/plain", None, "steps.txt").heads


def test_a_long_paragraph_is_cut_into_lines_at_sentence_ends() -> None:
    sentence = "This sentence is about forty characters. "
    doc = extract.read(("<p>" + sentence * 30 + "</p>").encode(), "text/html", None, "")
    assert len(doc.lines) > 1 and all(len(line) <= extract.WRAP for line in doc.lines)
    assert all(line.endswith("characters.") for line in doc.lines)


def test_a_kind_of_file_abc_cannot_read_is_named() -> None:
    with pytest.raises(PageError, match="not image/png"):
        extract.read(b"\x89PNG\r\n\x1a\n\x00\x00", "image/png", None, "x.png")


def test_a_word_cut_across_two_lines_of_a_pdf_is_one_word_again() -> None:
    doc = extract.read(pdf(["No person shall be a Senator who has not at-", "tained the age of thirty."]),
                       "application/pdf", None, "x.pdf")
    assert doc.lines == ["No person shall be a Senator who has not attained", "the age of thirty."]


def test_a_table_row_too_long_to_show_is_cut_like_any_line() -> None:
    row = "| " + " | ".join(f"cell {n} holds a long value" for n in range(80)) + " |"
    doc = extract.read(row.encode(), "text/markdown", None, "")
    assert len(doc.lines) > 1 and all(len(line) <= extract.WRAP for line in doc.lines)


def test_a_pdf_bookmark_on_an_empty_last_page_is_left_out() -> None:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf(["Introduction", "abc reads pages."], []))))
    writer.add_outline_item(title="Appendix", page_number=1)
    out = io.BytesIO()
    writer.write(out)
    doc = extract.read(out.getvalue(), "application/pdf", None, "x.pdf")
    assert doc.lines == ["Introduction", "abc reads pages."] and doc.heads == []


def test_a_table_never_closed_keeps_its_rows_and_the_text_after_it() -> None:
    page = ("<html><body><p>Before it.</p><table><tr><td>Cost</td><td>12</td></tr>"
            "<p>After the table.</p></body></html>")
    assert extract.read(page.encode(), "text/html", None, "").lines == ["Before it.", "| Cost | 12 |",
                                                                         "After the table."]


def _zip_entry(data: bytearray) -> tuple[int, int]:
    """(where the central directory's entry starts, where the entry's compressed bytes start)."""
    local = data.find(b"PK\x03\x04")
    name, extra = int.from_bytes(data[local + 26:local + 28], "little"), int.from_bytes(data[local + 28:local + 30],
                                                                                         "little")
    return data.rfind(b"PK\x01\x02"), local + 30 + name + extra


@pytest.mark.parametrize("damage", ["encrypted", "corrupt"])
def test_a_word_file_locked_by_a_password_or_corrupt_is_refused_plainly(damage: str) -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", "<w:document>" + "text " * 200 + "</w:document>")
    data = bytearray(out.getvalue())
    central, start = _zip_entry(data)
    if damage == "encrypted":
        data[central + 8] |= 1  # the flag of an entry locked by a password
    else:
        data[start:start + 4] = b"\xff\xff\xff\xff"
    with pytest.raises(PageError, match="the Word file could not be read"):
        extract.read(bytes(data), "", None, "plan.docx")


def test_a_word_file_whose_header_understates_its_text_is_not_inflated_whole(
        monkeypatch: pytest.MonkeyPatch) -> None:
    import tracemalloc

    monkeypatch.setattr(extract, "MAX_DOCX_XML", 1_000_000)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"\0" * 30_000_000)
    data = bytearray(out.getvalue())
    central, _ = _zip_entry(data)
    data[central + 24:central + 28] = (10).to_bytes(4, "little")  # the size the header claims
    tracemalloc.start()
    try:
        with pytest.raises(PageError):
            extract.read(bytes(data), "", None, "plan.docx")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 10_000_000
