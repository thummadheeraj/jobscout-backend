"""Render a tailored resume as DOCX or PDF, in one of three single-column, ATS-friendly templates.

Both formats are built from the same `Style` so a template looks the same either way. Text is real text
(no images, no tables for layout), which is what applicant tracking systems parse most reliably.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from xml.sax.saxutils import escape

from app.models import Resume

ACCENT = (0xFF, 0x42, 0x00)
INK = (0x1C, 0x1B, 0x17)
GREY = (0x55, 0x55, 0x55)


@dataclass(frozen=True)
class Style:
    serif: bool
    center_header: bool
    accent_headings: bool
    shaded_headings: bool
    base: float  # body font size in points
    name: float  # name font size
    gap: float  # space before each section, in points
    margin: float  # page margin in inches


STYLES: dict[str, Style] = {
    "classic": Style(serif=True, center_header=True, accent_headings=False, shaded_headings=False, base=10.5, name=20, gap=10, margin=0.8),
    "modern": Style(serif=False, center_header=False, accent_headings=True, shaded_headings=False, base=10.5, name=20, gap=10, margin=0.8),
    "compact": Style(serif=False, center_header=False, accent_headings=False, shaded_headings=True, base=9.5, name=16, gap=6, margin=0.6),
}


def _sections(r: Resume) -> list[tuple[str, list]]:
    """The resume as (heading, content) pairs, skipping empty sections."""
    out: list[tuple[str, list]] = []
    if r.summary.strip():
        out.append(("Summary", [r.summary.strip()]))
    if r.skills:
        out.append(("Skills", [", ".join(r.skills)]))
    if r.experience:
        out.append(("Experience", r.experience))
    if r.education:
        out.append(("Education", list(r.education)))
    for s in r.sections:
        if s.lines:
            out.append((s.title.strip().title() or "More", list(s.lines)))
    return out


# ── DOCX ──
def to_docx(resume: Resume, template: str = "classic") -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    st = STYLES.get(template, STYLES["classic"])
    font = "Georgia" if st.serif else "Calibri"
    doc = Document()
    for section in doc.sections:
        section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Inches(st.margin)
    normal = doc.styles["Normal"]
    normal.font.name = font
    normal.font.size = Pt(st.base)
    normal.font.color.rgb = RGBColor(*INK)
    normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.space_before = Pt(0)

    def para(text: str = "", *, size: float | None = None, bold: bool = False, italic: bool = False, color=None, align=None, before: float = 0, after: float = 0):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(before)
        p.paragraph_format.space_after = Pt(after)
        if align:
            p.alignment = align
        if text:
            run = p.add_run(text)
            run.bold, run.italic = bold, italic
            run.font.name = font
            if size:
                run.font.size = Pt(size)
            if color:
                run.font.color.rgb = RGBColor(*color)
        return p

    def rule(p, color: str = "1C1B17") -> None:
        """A thin line under a paragraph (a real paragraph border, not a drawing)."""
        borders = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", color)):
            bottom.set(qn(k), v)
        borders.append(bottom)
        p._p.get_or_add_pPr().append(borders)

    def shade(p, fill: str = "E4E4E0") -> None:
        shd = OxmlElement("w:shd")
        for k, v in (("w:val", "clear"), ("w:color", "auto"), ("w:fill", fill)):
            shd.set(qn(k), v)
        p._p.get_or_add_pPr().append(shd)

    center = WD_ALIGN_PARAGRAPH.CENTER if st.center_header else None
    if resume.name:
        para(resume.name, size=st.name, bold=True, align=center)
    if resume.contact:
        para(resume.contact, size=st.base - 1, color=GREY, align=center, after=2)

    for title, content in _sections(resume):
        heading = para(title.upper(), size=st.base, bold=True, color=ACCENT if st.accent_headings else INK, before=st.gap, after=3)
        if st.shaded_headings:
            shade(heading)
        else:
            rule(heading, "DDDDDD" if st.accent_headings else "1C1B17")
        for item in content:
            if isinstance(item, str):
                para(item, after=1)
                continue
            head = ", ".join(x for x in (item.role, item.company) if x)
            p = para(head, bold=True, before=4)
            if item.period:
                run = p.add_run(f"   {item.period}")
                run.italic = True
                run.font.color.rgb = RGBColor(*GREY)
            for bullet in item.bullets:
                b = doc.add_paragraph(bullet, style="List Bullet")
                b.paragraph_format.space_after = Pt(0)
                for run in b.runs:
                    run.font.name = font
                    run.font.size = Pt(st.base)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


# ── PDF ──
def to_pdf(resume: Resume, template: str = "classic") -> bytes:
    from reportlab.lib.colors import Color, HexColor
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import HRFlowable, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer

    st = STYLES.get(template, STYLES["classic"])
    regular, bold, italic = ("Times-Roman", "Times-Bold", "Times-Italic") if st.serif else ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique")
    ink, grey, accent = (Color(*(c / 255 for c in rgb)) for rgb in (INK, GREY, ACCENT))
    align = TA_CENTER if st.center_header else TA_LEFT
    lead = st.base * 1.32

    body = ParagraphStyle("body", fontName=regular, fontSize=st.base, leading=lead, textColor=ink)
    name_style = ParagraphStyle("name", fontName=bold, fontSize=st.name, leading=st.name * 1.2, textColor=ink, alignment=align, spaceAfter=4)
    contact_style = ParagraphStyle("contact", fontName=regular, fontSize=st.base - 1, leading=lead, textColor=grey, alignment=align)
    heading_style = ParagraphStyle(
        "heading", fontName=bold, fontSize=st.base, leading=lead, textColor=accent if st.accent_headings else ink,
        spaceBefore=st.gap, spaceAfter=2, backColor=HexColor("#E4E4E0") if st.shaded_headings else None, borderPadding=(1, 3, 1, 3) if st.shaded_headings else 0,
    )
    job_style = ParagraphStyle("job", parent=body, spaceBefore=4)

    def t(text: str) -> str:
        return escape(text)

    story: list = []
    if resume.name:
        story.append(Paragraph(t(resume.name), name_style))
    if resume.contact:
        story.append(Paragraph(t(resume.contact), contact_style))

    for title, content in _sections(resume):
        story.append(Paragraph(t(title.upper()), heading_style))
        if not st.shaded_headings:
            story.append(HRFlowable(width="100%", thickness=0.6, color=HexColor("#DDDDDD") if st.accent_headings else ink, spaceAfter=3))
        else:
            story.append(Spacer(1, 3))
        for item in content:
            if isinstance(item, str):
                story.append(Paragraph(t(item), body))
                continue
            head = ", ".join(x for x in (item.role, item.company) if x)
            period = f'&nbsp;&nbsp;&nbsp;<font name="{italic}" color="#555555">{t(item.period)}</font>' if item.period else ""
            story.append(Paragraph(f'<font name="{bold}">{t(head)}</font>{period}', job_style))
            if item.bullets:
                story.append(
                    ListFlowable(
                        [ListItem(Paragraph(t(b), body), leftIndent=12) for b in item.bullets],
                        bulletType="bullet", start="•", leftIndent=12, bulletFontSize=st.base, bulletOffsetY=0,
                    )
                )

    buffer = io.BytesIO()
    margin = st.margin * inch
    doc = SimpleDocTemplate(
        buffer, pagesize=LETTER, leftMargin=margin, rightMargin=margin, topMargin=margin, bottomMargin=margin,
        title=f"{resume.name} Resume".strip() or "Resume", author=resume.name or "",
    )
    doc.build(story or [Paragraph("", body)])
    return buffer.getvalue()


MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


def render(resume: Resume, fmt: str, template: str = "classic") -> bytes:
    if fmt == "docx":
        return to_docx(resume, template)
    if fmt == "pdf":
        return to_pdf(resume, template)
    raise ValueError(f"Unsupported format: {fmt}")
