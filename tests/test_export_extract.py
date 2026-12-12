import io
import zipfile

import pytest

from app.services.export import STYLES, render
from app.services.extract import ExtractError, extract_text, sniff
from app.services.resume_parse import parse_resume

MB5 = 5 * 1024 * 1024
FACTS = ("Priya Sharma", "Acme Corp", "38%", "2M requests", "Beta Labs", "UT Austin", "Resume Matcher", "priya@example.com")


@pytest.mark.parametrize("template", sorted(STYLES))
@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_every_template_exports_and_reads_back(template, fmt, resume_text):
    data = render(parse_resume(resume_text), fmt, template)
    assert sniff(data) == fmt
    text = extract_text(data, MB5)
    for fact in FACTS:
        assert fact in text, f"{fact!r} missing from {template}.{fmt}"


def test_special_characters_do_not_break_the_pdf():
    r = parse_resume("A & B <Co>\na@b.co\n\nEXPERIENCE\nEngineer, R&D <Labs> (2020 - 2021)\n- Used C++ & \"quotes\" <b>not bold</b> 100% — café\n")
    text = extract_text(render(r, "pdf", "modern"), MB5)
    assert "R&D <Labs>" in text and "<b>not bold</b>" in text


def test_empty_resume_still_renders():
    from app.models import Resume

    assert sniff(render(Resume(), "pdf")) == "pdf"
    assert sniff(render(Resume(), "docx")) == "docx"


def test_unknown_template_falls_back_and_unknown_format_fails(resume_text):
    r = parse_resume(resume_text)
    assert sniff(render(r, "pdf", "nope")) == "pdf"
    with pytest.raises(ValueError):
        render(r, "rtf")


def test_pdf_is_single_page_for_a_normal_resume(resume_text):
    from pypdf import PdfReader

    for template in STYLES:
        assert len(PdfReader(io.BytesIO(render(parse_resume(resume_text), "pdf", template))).pages) == 1


@pytest.mark.parametrize("template", sorted(STYLES))
@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_exported_file_parses_back_to_the_same_resume(template, fmt, resume_text):
    """Export, upload again, parse: the structure must survive. This is what an ATS does with our files."""
    original = parse_resume(resume_text)
    again = parse_resume(extract_text(render(original, fmt, template), MB5))
    assert again.name == original.name
    assert [(x.role, x.company, x.period, x.bullets) for x in again.experience] == [(x.role, x.company, x.period, x.bullets) for x in original.experience]
    assert again.skills == original.skills and again.education == original.education


@pytest.mark.parametrize("glyph", ["\x7f", "", "●", "➢", "•", "▪"])
def test_odd_bullet_glyphs_from_real_pdfs_are_normalised(glyph):
    from app.services.extract import _tidy

    text = _tidy(f"EXPERIENCE\nEngineer, Acme (2020 - 2021)\n{glyph} Built a thing\n {glyph}Shipped it\n")
    assert parse_resume("X Y\n\n" + text).experience[0].bullets == ["Built a thing", "Shipped it"]


# ── extraction ──
@pytest.mark.parametrize(
    "data, message",
    [
        (b"", "empty"),
        (b"just some text pretending to be a file", "PDF or DOCX"),
        (b"MZ\x90\x00 an exe", "PDF or DOCX"),
        (b"%PDF-1.7 broken", "could not read that PDF"),
        (b"x" * (MB5 + 1), "larger than 5 MB"),
    ],
)
def test_bad_uploads_get_a_clear_message(data, message):
    with pytest.raises(ExtractError, match=message):
        extract_text(data, MB5)


def test_a_zip_that_is_not_a_docx_is_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("evil.txt", "hello")
    with pytest.raises(ExtractError, match="PDF or DOCX"):
        extract_text(buf.getvalue(), MB5)


def test_docx_tables_are_read():
    import docx

    doc = docx.Document()
    doc.add_paragraph("Jane Doe")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Skills"
    table.cell(0, 1).text = "Python, Go and a long tail of other things"
    buf = io.BytesIO()
    doc.save(buf)
    text = extract_text(buf.getvalue(), MB5)
    assert "Jane Doe" in text and "Python, Go" in text


def test_scanned_pdf_with_no_text_is_reported():
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.rect(10, 10, 100, 100)
    c.save()
    with pytest.raises(ExtractError, match="No text found"):
        extract_text(buf.getvalue(), MB5)
