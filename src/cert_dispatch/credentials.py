"""Verifiable credentials: unique IDs, QR codes, and PDF stamping.

Everything here runs locally and is free: QR codes are drawn with the `qrcode`
library (no external QR service ever sees student data), and stamping uses
reportlab + pypdf.
"""
from __future__ import annotations

import io
import secrets
from datetime import datetime, timezone
from typing import Iterable

import qrcode
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

# Crockford base32 without I, L, O, U: easy to read aloud and type, no 0/O mix-ups.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_SUFFIX_LENGTH = 26


def new_credential_id(prefix: str, existing: Iterable[str]) -> str:
    """Return a unique ID with 130 random bits, such as ARC-2026-<26 chars>."""
    taken = {e.strip().upper() for e in existing if e}
    year = datetime.now(timezone.utc).year
    while True:
        suffix = "".join(secrets.choice(_ALPHABET) for _ in range(_SUFFIX_LENGTH))
        cid = f"{prefix.strip().upper()}-{year}-{suffix}"
        if cid not in taken:
            return cid


def verify_url(base_url: str, credential_id: str) -> str:
    """The ID goes in the #fragment, so it is never sent to the web server's logs."""
    return f"{base_url.rstrip('/')}/#{credential_id}"


def make_qr_png(
    data: str,
    box_size: int = 12,
    foreground_color: str = "WHITE",
) -> bytes:
    colors = {
        "WHITE": (255, 255, 255, 255),
        "BLACK": (0, 0, 0, 255),
    }
    color_name = foreground_color.strip().upper()
    if color_name not in colors:
        raise ValueError("QR foreground color must be WHITE or BLACK.")

    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=4,
    )
    qr.add_data(data)
    qr.make(fit=True)
    modules = qr.get_matrix()
    img = Image.new(
        "RGBA",
        (len(modules[0]) * box_size, len(modules) * box_size),
        (0, 0, 0, 0),
    )
    draw = ImageDraw.Draw(img)
    for row_index, row in enumerate(modules):
        for column_index, module in enumerate(row):
            if module:
                left = column_index * box_size
                top = row_index * box_size
                draw.rectangle(
                    (left, top, left + box_size - 1, top + box_size - 1),
                    fill=colors[color_name],
                )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def stamp_pdf(
    src: Path,
    dst: Path,
    url: str,
    *,
    x_mm: float,
    y_mm: float,
    size_mm: float,
    pad_mm: float = 1.5,
    page_index: int = 0,
    qr_color: str = "WHITE",
    draw_qr: bool = True,
    y_from_top: bool = False,
) -> None:
    """Add a QR, its clickable link, or both to one PDF page.

    x_mm / y_mm anchor the lower-left of the old white-tile placement area;
    pad_mm keeps the QR in its existing position while leaving the page visible.
    Set draw_qr=False when the page already contains a Canva-generated QR.
    Set y_from_top=True when y_mm measures that anchor from the top edge.
    """
    reader = PdfReader(str(src))
    page = reader.pages[page_index]
    w = float(page.mediabox.width)
    h = float(page.mediabox.height)

    qr_left = (x_mm + pad_mm) * mm
    y_anchor = h / mm - y_mm if y_from_top else y_mm
    qr_bottom = (y_anchor + pad_mm) * mm
    qr_size = size_mm * mm
    overlay_page = None
    if draw_qr:
        overlay_buf = io.BytesIO()
        c = canvas.Canvas(overlay_buf, pagesize=(w, h))
        c.drawImage(
            ImageReader(io.BytesIO(make_qr_png(url, foreground_color=qr_color))),
            qr_left,
            qr_bottom,
            qr_size,
            qr_size,
            mask="auto",
        )
        c.save()
        overlay_buf.seek(0)
        overlay_page = PdfReader(overlay_buf).pages[0]

    writer = PdfWriter()
    for p in reader.pages:
        writer.add_page(p)
    if overlay_page is not None:
        writer.pages[page_index].merge_page(overlay_page)
    writer.add_annotation(
        page_index,
        Link(
            rect=(qr_left, qr_bottom, qr_left + qr_size, qr_bottom + qr_size),
            url=url,
        ),
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    with open(tmp, "wb") as f:
        writer.write(f)
    tmp.replace(dst)  # safe when src == dst
