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
from pypdf import PdfReader, PdfWriter
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

# Crockford base32 without I, L, O, U: easy to read aloud and type, no 0/O mix-ups.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_credential_id(prefix: str, existing: Iterable[str], length: int = 6) -> str:
    """Return a unique, non-sequential ID such as ARC-2026-7K3QX9.

    Random (not sequential) so nobody can walk the registry by guessing
    ARC-2026-0001, 0002, ... and harvest student names.
    """
    taken = {e.strip().upper() for e in existing if e}
    year = datetime.now(timezone.utc).year
    while True:
        suffix = "".join(secrets.choice(_ALPHABET) for _ in range(length))
        cid = f"{prefix.strip().upper()}-{year}-{suffix}"
        if cid not in taken:
            return cid


def verify_url(base_url: str, credential_id: str) -> str:
    """The ID goes in the #fragment, so it is never sent to the web server's logs."""
    return f"{base_url.rstrip('/')}/#{credential_id}"


def make_qr_png(data: str, box_size: int = 12) -> bytes:
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=box_size,
        border=2,  # quiet zone in modules; the white tile adds more
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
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
) -> None:
    """Overlay a QR (on a white tile) onto one page of a PDF.

    x_mm / y_mm are the tile's bottom-left corner, measured from the page's
    bottom-left. The white tile keeps the code scannable on dark designs,
    since many phone readers fail on light-on-dark QR codes.
    """
    reader = PdfReader(str(src))
    page = reader.pages[page_index]
    w = float(page.mediabox.width)
    h = float(page.mediabox.height)

    overlay_buf = io.BytesIO()
    c = canvas.Canvas(overlay_buf, pagesize=(w, h))
    tile = (size_mm + 2 * pad_mm) * mm
    c.setFillColorRGB(1, 1, 1)
    c.roundRect(x_mm * mm, y_mm * mm, tile, tile, 1.2 * mm, stroke=0, fill=1)
    c.drawImage(
        ImageReader(io.BytesIO(make_qr_png(url))),
        (x_mm + pad_mm) * mm,
        (y_mm + pad_mm) * mm,
        size_mm * mm,
        size_mm * mm,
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
    browsed as a list of students: a record is only readable by someone who
    already holds that certificate's ID. Only rows with Status 'Sent' or
    'Revoked' are published, so a certificate verifies only once issued.
    """
    records: dict[str, dict[str, str]] = {}
    for r in rows:
        cid = (r.get("Credential ID") or "").strip()
        status = (r.get("Status") or "").strip()
        if not cid or status not in {"Sent", "Revoked"}:
            continue
        records[_key(cid)] = {
            "name": (r.get("Student Name") or "").strip(),
            "course": (r.get("Course") or "").strip(),
            "issued": (r.get("Timestamp") or "")[:10],
            "status": "revoked" if status == "Revoked" else "valid",
        }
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
