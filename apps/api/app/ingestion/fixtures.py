"""Deterministic offline fixtures for the ingestion check and tests.

The PDF builder hand-rolls minimal text PDFs (Latin-1 text only) so fixtures
are byte-stable without a PDF authoring dependency. ``None`` stands for a
blank page. HTML and notes fixtures exercise headings, lists, wrapped lines,
and mixed scripts.
"""

from __future__ import annotations

from collections.abc import Sequence

HTML_ARTICLE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Photosynthesis Basics</title></head>
<body>
<nav><a href="/home">Home</a> <a href="/archive">Archive</a></nav>
<article>
<h1>Photosynthesis Basics</h1>
<p>Photosynthesis converts light into chemical energy.</p>
<p>It happens in two stages: light-dependent reactions and the Calvin cycle.</p>
<h2>Key Inputs</h2>
<ul>
<li>Sunlight</li>
<li>Water</li>
<li>Carbon dioxide</li>
</ul>
<p>Plants release oxygen as a byproduct.</p>
</article>
<aside class="comments">
<p>Reader comment: great post!</p>
</aside>
<footer><a href="/privacy">Privacy</a></footer>
</body>
</html>
"""

SAMPLE_NOTES = (
    "Photosynthesis converts light into chemical energy.\r\n"
    "It happens in chloroplasts.\r\n"
    "\r\n"
    "   \r\n"
    "प्रकाश संश्लेषण में पौधे सूर्य के प्रकाश का उपयोग करते हैं।\r\n"
    "यह दो चरणों में होता है।\r\n"
    "\r\n"
    "Mixed scripts stay intact: light + प्रकाश."
)


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_text_pdf(pages: Sequence[str | None]) -> bytes:
    """Build a minimal multi-page text PDF; ``None`` pages are blank."""
    for page in pages:
        if page is not None:
            page.encode("latin-1")
    objects: list[bytes] = []
    page_refs: list[str] = []
    # Object 1: catalog, object 2: page tree, object 3: font.
    first_page_obj = 4
    for index in range(len(pages)):
        page_obj = first_page_obj + index * 2
        content_obj = page_obj + 1
        page_refs.append(f"{page_obj} 0 R")
    objects.append(b"<</Type /Catalog /Pages 2 0 R>>")
    kids = " ".join(page_refs)
    objects.append(f"<</Type /Pages /Kids [{kids}] /Count {len(pages)}>>".encode("ascii"))
    objects.append(b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>")
    for page_number, page in enumerate(pages):
        page_obj = first_page_obj + page_number * 2
        content_obj = page_obj + 1
        objects.append(
            f"<</Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources <</Font <</F1 3 0 R>>>> /Contents {content_obj} 0 R>>".encode("ascii")
        )
        if page is None:
            stream = b""
        else:
            lines = ["BT /F1 12 Tf 72 720 Td"]
            for position, line in enumerate(page.split("\n")):
                if position:
                    lines.append("0 -14 Td")
                lines.append(f"({_escape_pdf_text(line)}) Tj")
            lines.append("ET")
            stream = "\n".join(lines).encode("latin-1")
        objects.append(
            b"<</Length " + str(len(stream)).encode("ascii") + b">>\nstream\n" + stream + b"\nendstream"
        )
    body = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(body))
        body.extend(f"{number} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref = len(body)
    body.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        body.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    body.extend(
        f"trailer\n<</Size {len(objects) + 1} /Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(body)
