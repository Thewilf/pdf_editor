"""Unicode (Vietnamese-capable) font lookup for text, watermark, page numbers, OCR."""
from __future__ import annotations

import os
from functools import lru_cache

import pymupdf

_SYSTEM_CANDIDATES = {
    False: ["/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/arial.ttf"],
    True: ["/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
           "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
           "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
           "C:/Windows/Fonts/arialbd.ttf"],
}


@lru_cache(maxsize=None)
def get_font(bold: bool = False) -> pymupdf.Font:
    """Noto Sans from pymupdf-fonts, else a system TTF, else Helvetica (no Vietnamese)."""
    try:
        f = pymupdf.Font("notosbo" if bold else "notos")
        if f.has_glyph(ord("ữ")):
            return f
    except Exception:
        pass
    for path in _SYSTEM_CANDIDATES[bold]:
        if os.path.exists(path):
            try:
                return pymupdf.Font(fontfile=path)
            except Exception:
                continue
    return pymupdf.Font("hebo" if bold else "helv")


def font_name(bold: bool = False) -> str:
    """Resource name used when registering the font on a page."""
    return "VnSansB" if bold else "VnSans"


def register(page: pymupdf.Page, bold: bool = False) -> str:
    name = font_name(bold)
    page.insert_font(fontname=name, fontbuffer=get_font(bold).buffer)
    return name
