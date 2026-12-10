"""Verifiable credentials: unique IDs, QR codes, PDF stamping and a public registry.

Everything here runs locally and is free: QR codes are drawn with the `qrcode`
library (no external QR API ever sees student data), stamping uses reportlab +
pypdf, and the registry is a static JSON file you can host on GitHub Pages.
"""
from __future__ import annotations

import hashlib
import io
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping

import qrcode
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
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
    border = 4
    finder_starts = (
        (border, border),
        (border, len(modules) - border - 7),
        (len(modules) - border - 7, border),
    )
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
                in_finder = any(
                    start_row <= row_index < start_row + 7
                    and start_column <= column_index < start_column + 7
                    for start_row, start_column in finder_starts
                )
                inset = 0 if in_finder else max(1, box_size // 12)
                draw.rectangle(
                    (
                        left + inset,
                        top + inset,
                        left + box_size - inset - 1,
                        top + box_size - inset - 1,
                    ),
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
) -> None:
    """Overlay a transparent QR onto one page of a PDF.

    x_mm / y_mm anchor the lower-left of the old white-tile placement area;
    pad_mm keeps the QR in its existing position while leaving the page visible.
    """
    reader = PdfReader(str(src))
    page = reader.pages[page_index]
    w = float(page.mediabox.width)
    h = float(page.mediabox.height)

    overlay_buf = io.BytesIO()
    c = canvas.Canvas(overlay_buf, pagesize=(w, h))
    c.drawImage(
        ImageReader(io.BytesIO(make_qr_png(url, foreground_color=qr_color))),
        (x_mm + pad_mm) * mm,
        (y_mm + pad_mm) * mm,
        size_mm * mm,
        size_mm * mm,
        mask="auto",
    )
    c.save()
    overlay_buf.seek(0)

    page.merge_page(PdfReader(overlay_buf).pages[0])
    writer = PdfWriter()
    for p in reader.pages:
        writer.add_page(p)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    with open(tmp, "wb") as f:
        writer.write(f)
    tmp.replace(dst)  # safe when src == dst


def _key(credential_id: str) -> str:
    return hashlib.sha256(credential_id.strip().upper().encode()).hexdigest()


def build_registry(rows: Iterable[Mapping[str, str]], out_path: Path) -> int:
    """Write registry.json for the verification page; return how many records.

    Keys are SHA-256 hashes of the credential IDs, so the public file can't be
    browsed as a list of students. Public records contain only validity status,
    not names, courses, issue dates, or contact details. Only rows with Status
    'Sent' or 'Revoked' are published.
    """
    records: dict[str, dict[str, str]] = {}
    for r in rows:
        cid = (r.get("Credential ID") or "").strip()
        status = (r.get("Status") or "").strip()
        if not cid or status not in {"Sent", "Revoked"}:
            continue
        records[_key(cid)] = {"status": "revoked" if status == "Revoked" else "valid"}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {"issuer": "AI & Robotics Center", "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "records": records},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    return len(records)
