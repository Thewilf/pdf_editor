"""Conversions: images -> PDF, PDF -> images, merge, split, OCR (Tesseract)."""
from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
from typing import Callable

import pymupdf
from PIL import Image, ImageOps

from . import fonts

Progress = Callable[[int, int, str], bool] | None   # (done, total, msg) -> keep going?

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif")
PAGE_SIZES = {"fit": None, "A4": pymupdf.paper_size("a4"), "A5": pymupdf.paper_size("a5"),
              "Letter": pymupdf.paper_size("letter")}


def _tick(progress: Progress, done, total, msg) -> bool:
    return True if progress is None else bool(progress(done, total, msg))


def is_image(path: str) -> bool:
    return path.lower().endswith(IMAGE_EXTS)


# ------------------------------------------------------------------ images -> pdf
def _image_frames(path: str):
    """Yield (stream bytes, width px, height px, dpi) for each frame (multi-page TIFF)."""
    with open(path, "rb") as f:
        raw = f.read()
    im = Image.open(io.BytesIO(raw))
    n = getattr(im, "n_frames", 1)
    for k in range(n):
        im.seek(k)
        fr = ImageOps.exif_transpose(im.copy())
        dpi = fr.info.get("dpi", (0, 0))[0] or 0
        unchanged = (n == 1 and im.format == "JPEG" and fr.size == im.size
                     and im.getexif().get(0x0112, 1) in (0, 1) and im.mode in ("RGB", "L"))
        if unchanged:
            yield raw, fr.width, fr.height, dpi
            continue
        if fr.mode not in ("RGB", "L", "1", "RGBA"):
            fr = fr.convert("RGBA" if "A" in fr.mode or "transparency" in fr.info else "RGB")
        buf = io.BytesIO()
        if fr.mode in ("RGB", "L") and im.format == "JPEG":
            fr.save(buf, format="JPEG", quality=92)
        else:
            fr.save(buf, format="PNG", optimize=True)
        yield buf.getvalue(), fr.width, fr.height, dpi


def add_image_pages(doc: pymupdf.Document, paths: list[str], at: int = -1, page_size: str = "fit",
                    margin_mm: float = 0, default_dpi: int = 150, progress: Progress = None) -> int:
    """Append/insert one page per image (frame). Returns number of pages added."""
    added = 0
    pos = doc.page_count if at < 0 else at
    margin = margin_mm * 72 / 25.4
    for k, path in enumerate(paths):
        if not _tick(progress, k, len(paths), os.path.basename(path)):
            break
        for stream, w, h, dpi in _image_frames(path):
            dpi = dpi if dpi and dpi >= 50 else default_dpi
            iw, ih = w * 72 / dpi, h * 72 / dpi
            size = PAGE_SIZES.get(page_size)
            if size is None:
                pw, ph = iw + 2 * margin, ih + 2 * margin
            else:
                pw, ph = size
                if (iw > ih) != (pw > ph):        # auto orientation
                    pw, ph = ph, pw
            page = doc.new_page(pos, width=pw, height=ph)
            page.insert_image(pymupdf.Rect(margin, margin, pw - margin, ph - margin),
                              stream=stream, keep_proportion=True)
            pos += 1
            added += 1
    _tick(progress, len(paths), len(paths), "")
    return added


def images_to_pdf(paths: list[str], page_size="fit", margin_mm=0.0, progress: Progress = None) -> pymupdf.Document:
    doc = pymupdf.open()
    add_image_pages(doc, paths, page_size=page_size, margin_mm=margin_mm, progress=progress)
    return doc


# ------------------------------------------------------------------ pdf -> images
def export_images(doc: pymupdf.Document, pages: list[int], out_dir: str, base: str,
                  fmt: str = "png", dpi: int = 200, jpeg_quality: int = 90,
                  progress: Progress = None) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    width = len(str(doc.page_count))
    out = []
    for k, i in enumerate(pages):
        if not _tick(progress, k, len(pages), f"Trang {i + 1}"):
            break
        pix = doc[i].get_pixmap(dpi=dpi, alpha=False)
        path = os.path.join(out_dir, f"{base}_{str(i + 1).zfill(width)}.{fmt}")
        if fmt in ("jpg", "jpeg"):
            pix.save(path, jpg_quality=jpeg_quality)
        else:
            pix.save(path)
        out.append(path)
    _tick(progress, len(pages), len(pages), "")
    return out


# ------------------------------------------------------------------ merge / split
def merge(paths: list[str], progress: Progress = None, passwords: dict | None = None) -> pymupdf.Document:
    out = pymupdf.open()
    for k, path in enumerate(paths):
        if not _tick(progress, k, len(paths), os.path.basename(path)):
            break
        if is_image(path):
            add_image_pages(out, [path])
            continue
        src = pymupdf.open(path)
        if src.needs_pass and not src.authenticate((passwords or {}).get(path, "")):
            raise PermissionError(f"{os.path.basename(path)} có mật khẩu")
        if not src.is_pdf:
            src = pymupdf.open("pdf", src.convert_to_pdf())
        out.insert_pdf(src)
    _tick(progress, len(paths), len(paths), "")
    return out


def parse_ranges(text: str, page_count: int) -> list[list[int]]:
    """'1-3, 5, 8-' -> [[0,1,2],[4],[7..n-1]] (1-based input, 0-based output)."""
    groups = []
    for part in re.split(r"[,;]\s*", text.strip()):
        if not part:
            continue
        m = re.fullmatch(r"\s*(\d*)\s*(?:-\s*(\d*)\s*)?", part)
        if not m:
            raise ValueError(f"Khoảng trang không hợp lệ: '{part}'")
        a, b = m.group(1), m.group(2)
        start = int(a) if a else 1
        if "-" in part:
            end = int(b) if b else page_count
        else:
            end = start
        if not (1 <= start <= end <= page_count):
            raise ValueError(f"Khoảng trang ngoài phạm vi 1–{page_count}: '{part}'")
        groups.append(list(range(start - 1, end)))
    if not groups:
        raise ValueError("Chưa nhập khoảng trang")
    return groups


def split(doc: pymupdf.Document, groups: list[list[int]], out_dir: str, base: str,
          progress: Progress = None) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    out = []
    for k, g in enumerate(groups):
        if not _tick(progress, k, len(groups), f"Phần {k + 1}"):
            break
        part = pymupdf.open()
        for i in g:
            part.insert_pdf(doc, from_page=i, to_page=i)
        name = f"{base}_p{g[0] + 1}" + (f"-{g[-1] + 1}" if len(g) > 1 else "") + ".pdf"
        path = os.path.join(out_dir, name)
        part.save(path, garbage=3, deflate=True)
        out.append(path)
    _tick(progress, len(groups), len(groups), "")
    return out


# ------------------------------------------------------------------ OCR
def tesseract_path() -> str | None:
    return shutil.which("tesseract")


def tesseract_langs() -> list[str]:
    exe = tesseract_path()
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=20)
    except Exception:
        return []
    lines = (r.stdout + r.stderr).splitlines()
    return [ln.strip() for ln in lines if ln.strip() and " " not in ln.strip() and ln.strip() != "osd"]


def _ocr_words(png_path: str, lang: str):
    exe = tesseract_path()
    r = subprocess.run([exe, png_path, "stdout", "-l", lang, "--psm", "3", "tsv"],
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "tesseract lỗi")
    rows = csv.DictReader(io.StringIO(r.stdout), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in rows:
        try:
            if row["level"] != "5" or not row["text"].strip() or float(row["conf"]) < 0:
                continue
            yield (row["text"].strip(), int(row["left"]), int(row["top"]),
                   int(row["width"]), int(row["height"]))
        except (KeyError, ValueError, TypeError):
            continue


def ocr_page(page: pymupdf.Page, lang: str = "vie+eng", dpi: int = 300) -> int:
    """Add an invisible, searchable text layer to the page. Returns word count."""
    pix = page.get_pixmap(dpi=dpi, alpha=False, colorspace=pymupdf.csGRAY)
    with tempfile.TemporaryDirectory() as td:
        png = os.path.join(td, "page.png")
        pix.save(png)
        words = list(_ocr_words(png, lang))
    if not words:
        return 0
    f = fonts.get_font()
    s = 72.0 / dpi
    rot = page.rotation % 360
    D = page.derotation_matrix
    if rot == 0:
        tw = pymupdf.TextWriter(page.rect)
    else:
        name = fonts.register(page)
    for text, x, y, w, h in words:
        wpt, hpt = w * s, h * s
        unit = f.text_length(text, fontsize=1) or 1
        fs = max(2.0, min(wpt / unit, hpt * 1.4))
        origin = pymupdf.Point(x * s, (y + h) * s - 0.2 * hpt)
        if rot == 0:
            try:
                tw.append(origin, text, font=f, fontsize=fs)
            except Exception:
                continue
        else:
            page.insert_text(origin * D, text, fontname=name, fontsize=fs, rotate=rot, render_mode=3)
    if rot == 0:
        tw.write_text(page, render_mode=3)
    return len(words)
