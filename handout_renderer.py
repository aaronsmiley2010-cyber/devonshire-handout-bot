"""
PDF renderer for the Devonshire post-visit client handout.

Visual identity is Design A — the Gallup-inspired editorial layout that
matches the existing devonshire-client-handouts skill (charcoal text on
white, single red accent, "VISIT HIGHLIGHTS" callout, "WHEN TO CALL US"
warning box).

The handout is always authored by Dr. Aaron Smiley at Devonshire
Veterinary Clinic — those values are hard-coded as brand constants and
never come from the model.

Usage:
    from handout_renderer import render_handout
    pdf_bytes = render_handout(handout_dict)
    # or
    pdf_path = render_handout(handout_dict, output_path="/tmp/x.pdf")

Schema for handout_dict (all required unless marked optional):
    title           str   — "What we found with Buddy today"
    subtitle        str   — one-line diagnosis or visit summary
    patient_name    str   — pet's first name (optional)
    owner_lastname  str   — owner's last name (optional)
    intro           str   — 2-4 sentence warm opener
    key_points      list[str] — 3-5 short bullets
    body_sections   list[{heading, content}]
                          content = str OR list[str] (bullets)
    red_flags       list[str] — call-us-now warning bullets
    closing         str   — 2-3 sentence reassuring closer
"""

from __future__ import annotations

import datetime as _dt
import io
import sys
from pathlib import Path
from typing import Optional, Union

from reportlab.lib.colors import HexColor, black, white
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)


# ---------- Brand constants — DO NOT let the model override these ----------

CLINIC_NAME = "DEVONSHIRE VETERINARY CLINIC"
CLINIC_NAME_TITLE = "Devonshire Veterinary Clinic"
CLINIC_PHONE = "765-644-3628"
BYLINE_AUTHOR = "Aaron Smiley, DVM"

ACCENT_RED = HexColor("#C8102E")
TEXT_PRIMARY = HexColor("#2B2B2B")
TEXT_HEADLINE = HexColor("#1A1A1A")
TEXT_MUTED = HexColor("#666666")
TEXT_DISABLED = HexColor("#929292")
RULE_GRAY = HexColor("#D9D9D9")
RULE_DARK = HexColor("#1A1A1A")
CALLOUT_BG = HexColor("#F6F4F0")

CONTENT_WIDTH = 6.5 * inch  # 8.5 - 2*1.0 margin


# ---------- Helpers --------------------------------------------------------


def _today_str() -> str:
    """Format today as 'May 6, 2026' (no leading zero on day)."""
    if sys.platform == "win32":
        return _dt.date.today().strftime("%B %#d, %Y")
    return _dt.date.today().strftime("%B %-d, %Y")


def _build_styles():
    base = getSampleStyleSheet()
    return {
        "masthead": ParagraphStyle("Masthead", parent=base["Normal"],
            fontName="Helvetica-Bold", fontSize=10, leading=12,
            textColor=ACCENT_RED, alignment=TA_LEFT),
        "masthead_meta": ParagraphStyle("MM", parent=base["Normal"],
            fontName="Helvetica", fontSize=8.5, leading=10,
            textColor=TEXT_DISABLED, alignment=TA_RIGHT),
        "eyebrow": ParagraphStyle("Eyebrow", parent=base["Normal"],
            fontName="Helvetica-Bold", fontSize=9, leading=11,
            textColor=ACCENT_RED, spaceAfter=10),
        "headline": ParagraphStyle("Headline", parent=base["Title"],
            fontName="Helvetica-Bold", fontSize=26, leading=30,
            textColor=TEXT_HEADLINE, alignment=TA_LEFT, spaceAfter=8),
        "deck": ParagraphStyle("Deck", parent=base["Normal"],
            fontName="Helvetica", fontSize=14, leading=20,
            textColor=TEXT_PRIMARY, spaceAfter=14),
        "byline": ParagraphStyle("Byline", parent=base["Normal"],
            fontName="Helvetica", fontSize=9.5, leading=12,
            textColor=TEXT_MUTED, spaceAfter=4),
        "personalization": ParagraphStyle("P", parent=base["Normal"],
            fontName="Helvetica-Oblique", fontSize=10, leading=13,
            textColor=TEXT_MUTED, spaceAfter=14),
        "h2": ParagraphStyle("H2", parent=base["Heading2"],
            fontName="Helvetica-Bold", fontSize=14, leading=18,
            textColor=TEXT_HEADLINE, spaceBefore=16, spaceAfter=6),
        "body": ParagraphStyle("Body", parent=base["BodyText"],
            fontName="Helvetica", fontSize=11, leading=16,
            textColor=TEXT_PRIMARY, spaceAfter=8),
        "bullet": ParagraphStyle("Bullet", parent=base["BodyText"],
            fontName="Helvetica", fontSize=11, leading=15.5,
            textColor=TEXT_PRIMARY, leftIndent=14, bulletIndent=2,
            spaceAfter=4),
        "callout_eyebrow": ParagraphStyle("CE", parent=base["Normal"],
            fontName="Helvetica-Bold", fontSize=9, leading=11,
            textColor=ACCENT_RED, spaceAfter=8),
        "callout_heading": ParagraphStyle("CH", parent=base["Heading3"],
            fontName="Helvetica-Bold", fontSize=13, leading=16,
            textColor=TEXT_HEADLINE, spaceAfter=6),
        "callout_body": ParagraphStyle("CB", parent=base["BodyText"],
            fontName="Helvetica", fontSize=10.5, leading=15,
            textColor=TEXT_PRIMARY, leftIndent=12, spaceAfter=4),
        "closing": ParagraphStyle("Closing", parent=base["BodyText"],
            fontName="Helvetica", fontSize=11, leading=16,
            textColor=TEXT_PRIMARY, spaceBefore=14, spaceAfter=4),
        "signoff": ParagraphStyle("Signoff", parent=base["Normal"],
            fontName="Helvetica-Bold", fontSize=9, leading=12,
            textColor=ACCENT_RED, alignment=TA_LEFT),
    }


def _masthead(styles):
    left = Paragraph(
        f'<font color="#C8102E"><b>{CLINIC_NAME}</b></font>',
        styles["masthead"],
    )
    right = Paragraph(_today_str(), styles["masthead_meta"])
    t = Table([[left, right]], colWidths=[CONTENT_WIDTH * 0.55,
                                          CONTENT_WIDTH * 0.45])
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, -1), 1.5, RULE_DARK),
    ]))
    return t


def _thin_rule(space_before=8, space_after=14):
    rule = Table([[""]], colWidths=[CONTENT_WIDTH], rowHeights=[0.001 * inch])
    rule.setStyle(TableStyle([
        ("LINEABOVE", (0, 0), (-1, -1), 0.5, RULE_GRAY),
        ("TOPPADDING", (0, 0), (-1, -1), space_before),
        ("BOTTOMPADDING", (0, 0), (-1, -1), space_after),
    ]))
    return rule


def _highlights_box(items, styles):
    flow = [
        Paragraph("VISIT HIGHLIGHTS", styles["callout_eyebrow"]),
        Paragraph("What to remember", styles["callout_heading"]),
    ]
    for it in items:
        flow.append(Paragraph(it, styles["callout_body"], bulletText="•"))
    t = Table([[flow]], colWidths=[CONTENT_WIDTH])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CALLOUT_BG),
        ("LEFTPADDING", (0, 0), (-1, -1), 18),
        ("RIGHTPADDING", (0, 0), (-1, -1), 18),
        ("TOPPADDING", (0, 0), (-1, -1), 14),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 14),
        ("LINEABOVE", (0, 0), (-1, 0), 2, black),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, black),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return KeepTogether(t)


def _warning_box(items, styles):
    flow = [
        Paragraph("WHEN TO CALL US", styles["callout_eyebrow"]),
        Paragraph(f"Call right away at {CLINIC_PHONE} if you see…",
                  styles["callout_heading"]),
    ]
    for it in items:
        flow.append(Paragraph(it, styles["callout_body"], bulletText="•"))
    t = Table([[flow]], colWidths=[CONTENT_WIDTH])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), white),
        ("LEFTPADDING", (0, 0), (-1, -1), 18),
        ("RIGHTPADDING", (0, 0), (-1, -1), 18),
        ("TOPPADDING", (0, 0), (-1, -1), 14),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 14),
        ("LINEABOVE", (0, 0), (-1, 0), 0.5, RULE_GRAY),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE_GRAY),
        ("LINEBEFORE", (0, 0), (0, -1), 3, ACCENT_RED),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return KeepTogether(t)


def _footer(canvas, doc):
    canvas.saveState()
    width, _ = LETTER
    canvas.setStrokeColor(RULE_GRAY)
    canvas.setLineWidth(0.5)
    canvas.line(1.0 * inch, 0.6 * inch, width - 1.0 * inch, 0.6 * inch)
    canvas.setFont("Helvetica-Bold", 8)
    canvas.setFillColor(ACCENT_RED)
    canvas.drawString(1.0 * inch, 0.42 * inch, CLINIC_NAME)
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(TEXT_MUTED)
    offset = (1.0 * inch
              + canvas.stringWidth(CLINIC_NAME, "Helvetica-Bold", 8)
              + 8)
    canvas.drawString(offset, 0.42 * inch, f"|  {CLINIC_PHONE}")
    canvas.drawRightString(
        width - 1.0 * inch, 0.42 * inch,
        f"Page {canvas.getPageNumber()}",
    )
    canvas.restoreState()


# ---------- Schema validation ----------------------------------------------


REQUIRED_FIELDS = ["title", "subtitle", "intro", "key_points",
                   "body_sections", "red_flags", "closing"]


def _validate(handout: dict) -> None:
    missing = [k for k in REQUIRED_FIELDS
               if k not in handout or handout[k] in (None, "", [])]
    if missing:
        raise ValueError(f"Missing required handout fields: {missing}")
    if not isinstance(handout["key_points"], list) or not handout["key_points"]:
        raise ValueError("key_points must be a non-empty list")
    if not isinstance(handout["body_sections"], list) or not handout["body_sections"]:
        raise ValueError("body_sections must be a non-empty list")
    for s in handout["body_sections"]:
        if "heading" not in s or "content" not in s:
            raise ValueError("each body_section needs 'heading' and 'content'")
    if not isinstance(handout["red_flags"], list):
        raise ValueError("red_flags must be a list")


# ---------- Public renderer ------------------------------------------------


def render_handout(
    handout: dict,
    output_path: Optional[Union[str, Path]] = None,
) -> Union[bytes, Path]:
    """Render a handout to PDF.

    If output_path is provided, write the PDF there and return the Path.
    Otherwise return the PDF bytes.
    """
    _validate(handout)
    styles = _build_styles()

    if output_path is not None:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        buffer = str(target)
    else:
        buffer = io.BytesIO()

    doc = BaseDocTemplate(
        buffer,
        pagesize=LETTER,
        leftMargin=1.0 * inch, rightMargin=1.0 * inch,
        topMargin=0.85 * inch, bottomMargin=0.85 * inch,
        title=handout["title"],
        author=BYLINE_AUTHOR,
    )
    frame = Frame(
        doc.leftMargin, doc.bottomMargin,
        doc.width, doc.height,
        id="content",
        leftPadding=0, rightPadding=0,
        topPadding=0, bottomPadding=0,
    )
    doc.addPageTemplates([
        PageTemplate(id="default", frames=[frame], onPage=_footer)
    ])

    story = []

    # Masthead
    story.append(_masthead(styles))
    story.append(Spacer(1, 0.18 * inch))

    # Eyebrow + Headline + Deck
    story.append(Paragraph(
        "CLIENT EDUCATION  /  POST-VISIT SUMMARY",
        styles["eyebrow"],
    ))
    story.append(Paragraph(handout["title"], styles["headline"]))
    story.append(Paragraph(handout["subtitle"], styles["deck"]))

    # Byline — always Dr. Smiley + Devonshire, hard-coded
    byline_text = (
        f"By {BYLINE_AUTHOR}, {CLINIC_NAME_TITLE}"
        f"  &nbsp;&nbsp;|&nbsp;&nbsp;  {_today_str()}"
    )
    story.append(Paragraph(byline_text, styles["byline"]))
    story.append(_thin_rule(space_before=8, space_after=14))

    # Personalization line (only if names present)
    if handout.get("patient_name"):
        pet = handout["patient_name"]
        owner = handout.get("owner_lastname")
        if owner:
            line = f"Prepared for {pet} and the {owner} family."
        else:
            line = f"Prepared for {pet}."
        story.append(Paragraph(line, styles["personalization"]))

    # Intro lede
    story.append(Paragraph(handout["intro"], styles["body"]))

    # Visit Highlights box
    story.append(Spacer(1, 0.04 * inch))
    story.append(_highlights_box(handout["key_points"], styles))

    # Body sections
    for section in handout["body_sections"]:
        story.append(Paragraph(section["heading"], styles["h2"]))
        content = section["content"]
        if isinstance(content, list):
            for item in content:
                story.append(Paragraph(item, styles["bullet"], bulletText="•"))
        else:
            for para in str(content).split("\n\n"):
                para = para.strip()
                if para:
                    story.append(Paragraph(para, styles["body"]))

    # Warning box
    if handout.get("red_flags"):
        story.append(Spacer(1, 0.16 * inch))
        story.append(_warning_box(handout["red_flags"], styles))

    # Closing
    if handout.get("closing"):
        story.append(Paragraph(handout["closing"], styles["closing"]))

    # Sign-off footer line
    story.append(Spacer(1, 0.12 * inch))
    story.append(_thin_rule(space_before=4, space_after=6))
    story.append(Paragraph(
        f'{CLINIC_NAME}  &nbsp;&nbsp;|&nbsp;&nbsp;  '
        f'<font color="#666666">{CLINIC_PHONE}</font>',
        styles["signoff"],
    ))

    doc.build(story)

    if output_path is not None:
        return Path(buffer)
    return buffer.getvalue()
