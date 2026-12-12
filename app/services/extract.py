"""Read the text out of an uploaded resume (PDF or DOCX). The file itself is never stored."""
from __future__ import annotations

import io
import re
import zipfile


class ExtractError(Exception):
    """The upload could not be read. The message is safe to show to the user."""


def sniff(data: bytes) -> str | None:
    """Identify the file by its first bytes, not by the name or content type the browser sent."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "word/document.xml" in z.namelist():
                    return "docx"
        except zipfile.BadZipFile:
            return None
    return None


# Bullet glyphs as PDF and Word extraction actually returns them (symbol fonts, private-use code points, DEL).
_BULLET_GLYPHS = re.compile(r"^[ \t]*[\x7f\uf0b7\uf0a7\uf0d8\u2022\u25cf\u25cb\u25a0\u25aa\u25ab\u25e6\u2023\u2043\u27a2\u2794\u2192\u2713\u2714\u2756\u00b7\u00bb][ \t]*", re.MULTILINE)


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = _BULLET_GLYPHS.sub("- ", text)  # one plain bullet style, so later parsing sees bullets as bullets
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExtractError("That PDF is password protected. Remove the password or paste the text instead.")
        if len(reader.pages) > 20:
            raise ExtractError("That PDF has more than 20 pages. Upload just your resume.")
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except ExtractError:
        raise
    except (PdfReadError, ValueError, KeyError, OSError) as e:
        raise ExtractError("We could not read that PDF. Try exporting it again, or paste the text instead.") from e


def _docx(data: bytes) -> str:
    import docx
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = docx.Document(io.BytesIO(data))
    except (PackageNotFoundError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise ExtractError("We could not read that DOCX file. Try saving it again, or paste the text instead.") from e
    lines = []
    for p in document.paragraphs:
        # Word stores list bullets as formatting, not text. Put a marker back so bullets stay bullets.
        ppr = p._p.pPr
        is_list = (p.style is not None and (p.style.name or "").lower().startswith("list")) or (ppr is not None and ppr.numPr is not None)
        lines.append(f"- {p.text}" if is_list and p.text.strip() else p.text)
    # Resumes built with tables keep their content in cells, which paragraphs alone would miss.
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            unique = [c for i, c in enumerate(cells) if c and c not in cells[:i]]
            if unique:
                lines.append("  ".join(unique))
    return "\n".join(lines)


def extract_text(data: bytes, max_bytes: int) -> str:
    if not data:
        raise ExtractError("That file is empty.")
    if len(data) > max_bytes:
        raise ExtractError(f"File is larger than {max_bytes // (1024 * 1024)} MB.")
    kind = sniff(data)
    if kind is None:
        raise ExtractError("Upload a PDF or DOCX file.")
    text = _tidy(_pdf(data) if kind == "pdf" else _docx(data))
    if len(text) < 20:
        raise ExtractError("No text found. If it is a scan, paste your resume text instead.")
    return text
