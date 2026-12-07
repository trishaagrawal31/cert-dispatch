"""Small shared helpers with no external service dependencies."""
from __future__ import annotations

import re


def clean_filename(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .") or "Certificate"


def preview(text: str) -> str:
    return " ".join(text.split())[:500]
