"""Editable PDF document model.

The PDF is kept open in memory (a live pymupdf.Document) and every edit is
applied to it directly. Undo/redo stores whole-document snapshots
(doc.tobytes()), so any operation — page insert/delete/reorder, annotations,
raster edits — is undoable the same way.

Coordinates: the UI works in *render pixels* of a page rendered at `zoom`
(= dpi / 72) with the page's rotation applied (what the user sees).
`to_page()` converts them to PyMuPDF's unrotated page coordinates.

Erasing has two strategies:
  * NATIVE  — rotation 0, no crop, one dominant upright image (scans/photos):
    the embedded image is edited at full resolution (background fill /
    inpaint / colour) and swapped in; text, vector art and small overlay
    images (e.g. CamScanner watermark) in the area are removed as well.
  * VECTOR  — everything else: true PDF redaction with a fill colour
    (removes text, covered vector art and image pixels under the area).
"""
from __future__ import annotations

import io
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass

import cv2
import numpy as np
import pymupdf
from PIL import Image

from . import fonts, imageops

KIND_NATIVE = "native"
KIND_VECTOR = "vector"

BG_KEEP = "keep"        # image as is
BG_REMOVE = "remove"    # background -> transparent
BG_BLEND = "blend"      # keep pixels, Multiply blend with the page (white disappears)

UNDO_BUDGET = 600 * 1024 * 1024     # bytes of snapshots kept for undo
UNDO_MIN_STEPS = 5


@dataclass
class PageInfo:
    kind: str
    xref: int = 0
    img_rect: pymupdf.Rect | None = None
    img_size: tuple[int, int] = (0, 0)     # W, H of the embedded image
    ext: str = "png"
    gray: bool = False
    bpc: int = 8

    @property
    def native_dpi(self) -> float:
        if self.kind != KIND_NATIVE or not self.img_rect:
            return 0.0
        return self.img_size[0] / (self.img_rect.width / 72.0)


def _pix_to_rgb(pix: pymupdf.Pixmap) -> np.ndarray:
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if pix.colorspace is None:
        raise ValueError("stencil mask")
    if pix.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)
    arr = arr[:, : pix.width * pix.n].reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        arr = np.repeat(arr, 3, axis=2)
    return np.array(arr, dtype=np.uint8, copy=True, order="C")


def _rgb01(color) -> tuple[float, float, float]:
    return tuple(max(0.0, min(1.0, c / 255.0)) for c in color[:3])


def encode_image(arr: np.ndarray, kind: str = "color", jpeg: bool = True, quality: int = 92) -> bytes:
    """Encode an RGB array: kind 'bw' -> 1-bit PNG, 'gray' -> 8-bit gray."""
    buf = io.BytesIO()
    if kind == "bw":
        im = Image.fromarray(arr[:, :, 0]).point(lambda v: 255 if v >= 128 else 0).convert("1")
        im.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    im = Image.fromarray(arr[:, :, 0]) if kind == "gray" else Image.fromarray(arr)
    if jpeg:
        im.save(buf, format="JPEG", quality=quality, subsampling=0, optimize=True)
    else:
        im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _is_gray(img: np.ndarray) -> bool:
    return bool((img[:, :, 0] == img[:, :, 1]).all() and (img[:, :, 1] == img[:, :, 2]).all())


class PdfModel:
    # ================================================================ open
    def __init__(self, doc: pymupdf.Document, path: str | None = None, title: str | None = None,
                 password: str | None = None):
        self.doc = doc
        self.path = path
        self.title = title or (os.path.basename(path) if path else "Chưa đặt tên.pdf")
        self.vector_dpi = 150
        # security applied on save: None = no encryption
        self.security: dict | None = None
        if password:
            self.security = {"user_pw": password, "owner_pw": password,
                             "permissions": -1}
        self._undo: list[tuple[bytes, int]] = []
        self._redo: list[tuple[bytes, int]] = []
        self._ver_counter = 0
        self.version = 0
        self.saved_version = 0 if path else -1
        self._info: dict[int, PageInfo] = {}
        self._img_usage: dict[int, int] | None = None
        self._raster: dict[int, tuple[int, np.ndarray]] = {}   # page -> (xref, working image)
        self._stamp_src: dict[int, tuple[bytes, dict]] = {}    # stamp xref -> (original image, style)

    @classmethod
    def open(cls, path: str, password: str | None = None) -> "PdfModel":
        with open(path, "rb") as f:
            data = f.read()
        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.needs_pass:
            if not password or not doc.authenticate(password):
                raise PermissionError("PDF có mật khẩu")
            # work on a decrypted copy; encryption is re-applied on save
            doc = pymupdf.open(stream=doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE), filetype="pdf")
        else:
            password = None
        return cls(doc, path, password=password)

    @classmethod
    def from_document(cls, doc: pymupdf.Document, title: str) -> "PdfModel":
        if not doc.is_pdf:
            doc = pymupdf.open("pdf", doc.convert_to_pdf())
        m = cls(doc, None, title=title)
        return m

    def close(self):
        self.doc.close()

    # ================================================================ state
    @property
    def page_count(self) -> int:
        return self.doc.page_count

    @property
    def modified(self) -> bool:
        return self.version != self.saved_version

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def _invalidate(self, keep_raster: int | None = None):
        self._info.clear()
        self._img_usage = None
        if keep_raster is None:
            self._raster.clear()
        else:
            self._raster = {k: v for k, v in self._raster.items() if k == keep_raster}

    def _snapshot(self) -> bytes:
        return self.doc.tobytes(garbage=0, deflate=False)

    def _trim_undo(self):
        total = sum(len(b) for b, _ in self._undo)
        while len(self._undo) > UNDO_MIN_STEPS and total > UNDO_BUDGET:
            b, _ = self._undo.pop(0)
            total -= len(b)

    @contextmanager
    def edit(self, keep_raster: int | None = None):
        """Checkpoint for undo; rolls back automatically if the body raises."""
        snap = self._snapshot()
        try:
            yield
        except Exception:
            self._load(snap)
            raise
        self._undo.append((snap, self.version))
        self._redo.clear()
        self._trim_undo()
        self._ver_counter += 1
        self.version = 1_000_000 + self._ver_counter
        self._invalidate(keep_raster)

    def _load(self, data: bytes):
        self.doc.close()
        self.doc = pymupdf.open(stream=data, filetype="pdf")
        self._invalidate()

    def undo(self) -> bool:
        if not self._undo:
            return False
        snap, ver = self._undo.pop()
        self._redo.append((self._snapshot(), self.version))
        self._load(snap)
        self.version = ver
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        snap, ver = self._redo.pop()
        self._undo.append((self._snapshot(), self.version))
        self._load(snap)
        self.version = ver
        return True

    # ================================================================ page info
    def _usage(self) -> dict[int, int]:
        if self._img_usage is None:
            use: dict[int, int] = {}
            for i in range(self.page_count):
                for item in self.doc.get_page_images(i, full=True):
                    use[item[0]] = use.get(item[0], 0) + 1
            self._img_usage = use
        return self._img_usage

    def info(self, i: int) -> PageInfo:
        inf = self._info.get(i)
        if inf is None:
            inf = self._detect(i)
            self._info[i] = inf
        return inf

    def _detect(self, i: int) -> PageInfo:
        page = self.doc[i]
        vector = PageInfo(KIND_VECTOR)
        if page.rotation % 360 != 0:
            return vector
        mb, cb = page.mediabox, page.cropbox
        if max(abs(mb.x0 - cb.x0), abs(mb.y0 - cb.y0), abs(mb.x1 - cb.x1), abs(mb.y1 - cb.y1)) > 1:
            return vector
        area = abs(page.rect)
        best = None
        for item in page.get_images(full=True):
            xref = item[0]
            try:
                placements = page.get_image_rects(xref, transform=True)
            except Exception:
                continue
            if len(placements) != 1:
                continue
            rect, mat = placements[0]
            upright = abs(mat.b) < 1e-3 and abs(mat.c) < 1e-3 and mat.a > 0 and mat.d > 0
            cover = abs(rect & page.rect) / area if area else 0
            if upright and cover >= 0.5 and (best is None or cover > best[2]):
                best = (xref, pymupdf.Rect(rect), cover)
        if best is None or self._usage().get(best[0], 0) != 1:
            return vector
        xref, rect, _ = best
        try:
            info = self.doc.extract_image(xref) or {}
            pix = pymupdf.Pixmap(self.doc, xref)
            if pix.colorspace is None:
                return vector
            return PageInfo(KIND_NATIVE, xref, rect, (pix.width, pix.height),
                            ext=(info.get("ext") or "png").lower(),
                            gray=(pix.n - pix.alpha) == 1, bpc=int(info.get("bpc") or 8))
        except Exception:
            return vector

    def display_dpi(self, i: int) -> int:
        inf = self.info(i)
        if inf.kind == KIND_NATIVE:
            return int(max(72, min(300, round(inf.native_dpi))))
        return self.vector_dpi

    # ================================================================ render
    def render(self, i: int, dpi: int | None = None) -> tuple[np.ndarray, float]:
        dpi = dpi or self.display_dpi(i)
        pix = self.doc[i].get_pixmap(dpi=dpi, alpha=False, colorspace=pymupdf.csRGB, annots=True)
        return _pix_to_rgb(pix), dpi / 72.0

    def thumbnail(self, i: int, max_side: int = 180) -> np.ndarray:
        page = self.doc[i]
        s = max_side / max(page.rect.width, page.rect.height)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(s, s), alpha=False, colorspace=pymupdf.csRGB)
        return _pix_to_rgb(pix)

    def page_size(self, i: int) -> tuple[float, float]:
        r = self.doc[i].rect
        return r.width, r.height

    # ================================================================ coords
    def to_page(self, i: int, x: float, y: float, zoom: float) -> pymupdf.Point:
        return pymupdf.Point(x / zoom, y / zoom) * self.doc[i].derotation_matrix

    def rect_to_page(self, i: int, x0, y0, x1, y1, zoom: float) -> pymupdf.Rect:
        page = self.doc[i]
        r = pymupdf.Rect(x0 / zoom, y0 / zoom, x1 / zoom, y1 / zoom) * page.derotation_matrix
        r.normalize()
        return r

    def rect_to_px(self, i: int, rect: pymupdf.Rect, zoom: float) -> pymupdf.Rect:
        r = pymupdf.Rect(rect) * self.doc[i].rotation_matrix
        r.normalize()
        return r * zoom

    # ================================================================ raster
    def _working_raster(self, i: int) -> np.ndarray:
        inf = self.info(i)
        cached = self._raster.get(i)
        if cached and cached[0] == inf.xref:
            return cached[1]
        arr = _pix_to_rgb(pymupdf.Pixmap(self.doc, inf.xref))
        self._raster[i] = (inf.xref, arr)
        return arr

    def _write_raster(self, i: int, arr: np.ndarray, kind: str | None = None):
        inf = self.info(i)
        if kind is None:
            if inf.bpc == 1 and inf.gray:
                kind = "bw"
            elif inf.gray or _is_gray(arr):
                kind = "gray" if inf.gray else "color"
            else:
                kind = "color"
        jpeg = inf.ext in ("jpeg", "jpg", "jpx", "jp2") and kind != "bw"
        data = encode_image(arr, kind, jpeg=jpeg)
        page = self.doc[i]
        page.replace_image(inf.xref, stream=data)
        # replace_image may give the image a new xref: re-detect and re-key the cache
        self._info.pop(i, None)
        self._img_usage = None
        new = self.info(i)
        self._raster = {i: (new.xref, arr)} if new.kind == KIND_NATIVE else {}

    def _px_to_image_affine(self, i: int, zoom: float) -> np.ndarray:
        """2x3 matrix mapping render px -> embedded image px (native pages)."""
        inf = self.info(i)
        W, H = inf.img_size
        r = inf.img_rect
        sx, sy = W / r.width, H / r.height
        return np.array([[sx / zoom, 0, -r.x0 * sx], [0, sy / zoom, -r.y0 * sy]], np.float64)

    # ================================================================ erase
    def erase(self, i: int, mask: np.ndarray, zoom: float, method: str,
              color=(255, 255, 255), render: np.ndarray | None = None):
        """Erase the masked area (mask in render px of page i)."""
        if mask is None or not mask.any():
            return False
        inf = self.info(i)
        if inf.kind == KIND_NATIVE:
            with self.edit(keep_raster=i):
                self._erase_native(i, mask, zoom, method, color)
        else:
            with self.edit():
                self._erase_vector(i, mask, zoom, method, color, render)
        return True

    def _erase_native(self, i, mask, zoom, method, color):
        inf = self.info(i)
        W, H = inf.img_size
        A = self._px_to_image_affine(i, zoom)
        img_mask = cv2.warpAffine(mask, A, (W, H), flags=cv2.INTER_NEAREST)
        # nearest-neighbour upscaling leaves stair steps; close the gaps
        scale = max(A[0, 0], A[1, 1])
        if scale > 1.2:
            k = int(np.ceil(scale)) | 1
            img_mask = cv2.dilate(img_mask, np.ones((k, k), np.uint8))
        arr = self._working_raster(i)
        if img_mask.any():
            imageops.erase(arr, img_mask, method, color)
            self._write_raster(i, arr)
        self._remove_overlays(i, mask, zoom)

    def _page_rects(self, i, mask, zoom, tile=4):
        return [self.rect_to_page(i, *r, zoom) for r in imageops.mask_to_rects(mask, tile)]

    def _remove_overlays(self, i, mask, zoom):
        """Remove text / vector art / small images lying in the erased area."""
        page = self.doc[i]
        rects = self._page_rects(i, mask, zoom, tile=6)
        if not rects:
            return
        inf = self.info(i)
        # small overlay images (logos, watermarks) mostly inside the area
        usage = self._usage()
        for item in page.get_images(full=True):
            xref = item[0]
            if xref == inf.xref or usage.get(xref, 0) != 1:
                continue
            for ir in page.get_image_rects(xref):
                a = abs(ir)
                if a <= 0:
                    continue
                inside = sum(abs(ir & r) for r in rects)
                if inside >= 0.5 * a:
                    page.delete_image(xref)
                    break
        for r in rects:
            page.add_redact_annot(r, fill=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)

    def _erase_vector(self, i, mask, zoom, method, color, render):
        page = self.doc[i]
        if render is None:
            render, _ = self.render(i, int(round(zoom * 72)))
        added = 0
        for (x0, y0, x1, y1), sub in imageops.component_masks(mask):
            if method == imageops.FILL_COLOR:
                fill = color
            else:
                pad = 8
                X0, Y0 = max(0, x0 - pad), max(0, y0 - pad)
                X1, Y1 = min(mask.shape[1], x1 + pad), min(mask.shape[0], y1 + pad)
                local = np.zeros((Y1 - Y0, X1 - X0), np.uint8)
                local[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = sub
                fill = imageops.ring_color(render[Y0:Y1, X0:X1], local)
            comp = np.zeros((y1 - y0, x1 - x0), np.uint8)
            comp[sub] = 255
            for rx0, ry0, rx1, ry1 in imageops.mask_to_rects(comp, tile=3):
                r = self.rect_to_page(i, x0 + rx0, y0 + ry0, x0 + rx1, y0 + ry1, zoom)
                page.add_redact_annot(r, fill=_rgb01(fill), cross_out=False)
                added += 1
        if added:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                                  text=pymupdf.PDF_REDACT_TEXT_REMOVE)

    # ================================================================ scan tools
    def deskew(self, pages: list[int]) -> dict[int, float]:
        """Straighten native scan pages. Returns {page: angle} for pages changed."""
        todo = {}
        for i in pages:
            if self.info(i).kind != KIND_NATIVE:
                continue
            arr = self._working_raster(i)
            a = imageops.estimate_skew(arr)
            if abs(a) >= 0.1:
                todo[i] = (a, arr)
        if not todo:
            return {}
        with self.edit():
            for i, (a, arr) in todo.items():
                self._write_raster(i, imageops.rotate_image(arr, a))
        return {i: a for i, (a, _) in todo.items()}

    def enhance(self, pages: list[int], mode: str) -> list[int]:
        native = [i for i in pages if self.info(i).kind == KIND_NATIVE]
        if not native:
            return []
        with self.edit():
            for i in native:
                out, kind = imageops.enhance(self._working_raster(i), mode)
                self._write_raster(i, out, kind)
        return native

    # ================================================================ page ops
    def insert_blank(self, at: int, size: tuple[float, float] | None = None) -> int:
        if size is None:
            ref = self.doc[min(max(at - 1, 0), self.page_count - 1)] if self.page_count else None
            size = (ref.rect.width, ref.rect.height) if ref else pymupdf.paper_size("a4")
        with self.edit():
            self.doc.new_page(at, width=size[0], height=size[1])
        return at

    def insert_pdf(self, at: int, path: str, from_page: int = 0, to_page: int = -1,
                   password: str | None = None) -> int:
        src = pymupdf.open(path)
        if src.needs_pass and not src.authenticate(password or ""):
            raise PermissionError("PDF nguồn có mật khẩu")
        if not src.is_pdf:
            src = pymupdf.open("pdf", src.convert_to_pdf())
        to_page = src.page_count - 1 if to_page < 0 else to_page
        with self.edit():
            self.doc.insert_pdf(src, from_page=from_page, to_page=to_page, start_at=at)
        return to_page - from_page + 1

    def insert_pdf_pages(self, at: int, path: str, pages: list[int] | None = None,
                         password: str | None = None) -> int:
        """Insert selected pages (0-based, any order) of another PDF/XPS/EPUB file."""
        src = pymupdf.open(path)
        if src.needs_pass and not src.authenticate(password or ""):
            raise PermissionError("PDF nguồn có mật khẩu")
        if not src.is_pdf:
            src = pymupdf.open("pdf", src.convert_to_pdf())
        if pages is not None:
            src.select(pages)
        with self.edit():
            self.doc.insert_pdf(src, start_at=at)
        return src.page_count

    def insert_images(self, at: int, paths: list[str], page_size="fit", margin_mm=0.0) -> int:
        from . import convert
        with self.edit():
            return convert.add_image_pages(self.doc, paths, at=at, page_size=page_size,
                                           margin_mm=margin_mm)

    def insert_document(self, at: int, src: pymupdf.Document) -> int:
        with self.edit():
            self.doc.insert_pdf(src, start_at=at)
        return src.page_count

    def delete_pages(self, pages: list[int]):
        pages = sorted(set(pages))
        if not pages or len(pages) >= self.page_count:
            raise ValueError("Không thể xóa hết tất cả các trang")
        with self.edit():
            self.doc.delete_pages(pages)

    def rotate_pages(self, pages: list[int], delta: int):
        with self.edit():
            for i in pages:
                p = self.doc[i]
                p.set_rotation((p.rotation + delta) % 360)

    def duplicate_page(self, i: int):
        with self.edit():
            self.doc.fullcopy_page(i, i + 1 if i + 1 < self.page_count else -1)

    def reorder(self, order: list[int]):
        if sorted(order) != list(range(self.page_count)) or order == list(range(self.page_count)):
            return
        with self.edit():
            self.doc.select(order)

    def crop(self, pages: list[int], rect_px, zoom: float, ref_page: int):
        """Crop pages to the rect drawn (render px of ref_page)."""
        r = self.rect_to_page(ref_page, *rect_px, zoom)
        with self.edit():
            for i in pages:
                p = self.doc[i]
                off = p.cropbox_position
                rr = (r + (off.x, off.y, off.x, off.y)) & p.mediabox
                if rr.is_empty or rr.width < 10 or rr.height < 10:
                    continue
                p.set_cropbox(rr)

    def reset_crop(self, pages: list[int]):
        with self.edit():
            for i in pages:
                p = self.doc[i]
                p.set_cropbox(p.mediabox)

    def extract(self, pages: list[int]) -> pymupdf.Document:
        out = pymupdf.open()
        out.insert_pdf(self.doc)
        out.select(sorted(pages))
        return out

    # ================================================================ annotations
    def _annot_style(self, a, color, width=None, opacity=1.0, fill=None):
        a.set_colors(stroke=_rgb01(color), fill=_rgb01(fill) if fill else None)
        if width is not None:
            a.set_border(width=width)
        a.set_opacity(opacity)
        a.update()

    def add_ink(self, i, strokes_px, zoom, color, width_pt, opacity=1.0):
        pts = [[tuple(self.to_page(i, x, y, zoom)) for x, y in s] for s in strokes_px if len(s) >= 2]
        if not pts:
            return
        with self.edit():
            page = self.doc[i]
            a = page.add_ink_annot(pts)
            self._annot_style(a, color, width_pt, opacity)

    def add_highlight(self, i, rect_px, zoom, color=(255, 230, 0), opacity=0.5):
        r = self.rect_to_page(i, *rect_px, zoom)
        with self.edit():
            page = self.doc[i]
            a = page.add_highlight_annot(r)
            a.set_colors(stroke=_rgb01(color))
            a.set_opacity(opacity)
            a.update()

    def add_shape(self, i, kind, p0, p1, zoom, color, width_pt, opacity=1.0, fill=None):
        with self.edit():
            page = self.doc[i]
            if kind == "arrow":
                a = page.add_line_annot(self.to_page(i, *p0, zoom), self.to_page(i, *p1, zoom))
                a.set_line_ends(pymupdf.PDF_ANNOT_LE_NONE, pymupdf.PDF_ANNOT_LE_OPEN_ARROW)
            else:
                r = self.rect_to_page(i, p0[0], p0[1], p1[0], p1[1], zoom)
                a = page.add_rect_annot(r) if kind == "rect" else page.add_circle_annot(r)
            self._annot_style(a, color, width_pt, opacity, fill)

    def add_note(self, i, pt_px, zoom, text, color=(255, 210, 0)):
        with self.edit():
            page = self.doc[i]
            a = page.add_text_annot(self.to_page(i, *pt_px, zoom), text, icon="Note")
            a.set_colors(stroke=_rgb01(color))
            a.update()

    def annots(self, i, zoom) -> list[tuple[int, str, tuple[float, float, float, float]]]:
        out = []
        page = self.doc[i]
        for a in page.annots() or []:
            if a.type[0] in (pymupdf.PDF_ANNOT_POPUP, pymupdf.PDF_ANNOT_LINK, pymupdf.PDF_ANNOT_WIDGET):
                continue
            r = self.rect_to_px(i, a.rect, zoom)
            out.append((a.xref, a.type[1], (r.x0, r.y0, r.x1, r.y1)))
        return out

    def annot_content(self, i, xref) -> str:
        page = self.doc[i]
        a = page.load_annot(xref)
        return a.info.get("content", "") if a else ""

    def set_annot_content(self, i, xref, text):
        with self.edit():
            page = self.doc[i]
            a = page.load_annot(xref)
            a.set_info(content=text)
            a.update()

    def delete_annot(self, i, xref):
        with self.edit():
            page = self.doc[i]
            page.delete_annot(page.load_annot(xref))

    def move_annot(self, i, xref, dx_px, dy_px, zoom) -> bool:
        page = self.doc[i]
        d = pymupdf.Point(dx_px / zoom, dy_px / zoom) * pymupdf.Matrix(page.derotation_matrix.a,
                                                                       page.derotation_matrix.b,
                                                                       page.derotation_matrix.c,
                                                                       page.derotation_matrix.d, 0, 0)
        a = page.load_annot(xref)
        if a is None:
            return False
        with self.edit():
            page = self.doc[i]
            a = page.load_annot(xref)
            t = a.type[0]
            if t == pymupdf.PDF_ANNOT_INK:
                style = (a.colors, a.border.get("width", 1), a.opacity, a.info)
                strokes = [[(x + d.x, y + d.y) for x, y in s] for s in a.vertices]
                page.delete_annot(a)
                a = page.add_ink_annot(strokes)
                a.set_colors(stroke=style[0].get("stroke"))
                a.set_border(width=style[1])
                a.set_opacity(style[2])
                a.set_info(style[3])
            elif t in (pymupdf.PDF_ANNOT_LINE, pymupdf.PDF_ANNOT_POLY_LINE, pymupdf.PDF_ANNOT_POLYGON):
                a.set_vertices([(x + d.x, y + d.y) for x, y in a.vertices])
            elif t == pymupdf.PDF_ANNOT_HIGHLIGHT:
                r = a.rect + (d.x, d.y, d.x, d.y)
                info = (a.colors, a.opacity)
                page.delete_annot(a)
                a = page.add_highlight_annot(r)
                a.set_colors(stroke=info[0].get("stroke"))
                a.set_opacity(info[1])
            else:
                a.set_rect(a.rect + (d.x, d.y, d.x, d.y))
            a.update()
        return True

    # ================================================================ content
    def add_text(self, i, rect_px, zoom, text, fontsize=14, color=(0, 0, 0), bold=False,
                 align=0, opacity=1.0):
        page = self.doc[i]
        x0, y0, x1, y1 = rect_px
        if x1 - x0 < 10:
            x1 = x0 + 260 * zoom
        # extend downwards so the whole text fits; the visible box is just a guide
        vis_h = page.rect.height * zoom
        y1 = max(y1, min(vis_h, y0 + 2000 * zoom))
        r = self.rect_to_page(i, x0, y0, x1, y1, zoom)
        with self.edit():
            name = fonts.register(page, bold)
            rc = page.insert_textbox(r, text, fontname=name, fontsize=fontsize, color=_rgb01(color),
                                     align=align, rotate=page.rotation, fill_opacity=opacity)
            if rc < 0:
                raise ValueError("Khung chữ quá nhỏ cho nội dung này")

    def add_image(self, i, rect_px, zoom, data: bytes, bg=BG_KEEP, opacity: float = 1.0,
                  movable: bool = True, strength: int = 50) -> int | None:
        """Place an image on top of the page.

        bg: BG_KEEP / BG_REMOVE (background -> transparent) / BG_BLEND (Multiply with page).
        movable=True: as an image Stamp annotation (can be moved / resized / restyled
        later with the Select tool; prints like page content). Returns its xref.
        movable=False: burnt into the page content.
        """
        if bg is True or bg is False:          # backwards compatible bool "remove white"
            bg = BG_REMOVE if bg else BG_KEEP
        r = self.rect_to_page(i, *rect_px, zoom)
        stream = prepare_image(data, bg, opacity, strength)
        with self.edit():
            page = self.doc[i]
            if not movable:
                page.insert_image(r, stream=stream, keep_proportion=True, rotate=page.rotation, overlay=True)
                return None
            xref = self._add_stamp(page, r, stream, bg == BG_BLEND)
        self._stamp_src[xref] = (data, {"bg": bg, "opacity": opacity, "strength": strength})
        return xref

    @staticmethod
    def _add_stamp(page, rect, stream: bytes, blend: bool) -> int:
        if page.rotation % 360:
            # stamp images are drawn in unrotated page space: pre-rotate so they look upright
            im = Image.open(io.BytesIO(stream)).rotate(page.rotation % 360, expand=True)
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            stream = buf.getvalue()
        a = page.add_stamp_annot(rect, stamp=stream)
        a.set_info(content="", title="Ảnh")
        if blend:
            a.set_blendmode(pymupdf.PDF_BM_Multiply)
        a.update()
        return a.xref

    def image_style(self, xref) -> dict | None:
        src = self._stamp_src.get(xref)
        return dict(src[1]) if src else None

    def _stamp_image_bytes(self, i, xref) -> bytes:
        """Original bytes of an image stamp (session cache, else read from its appearance)."""
        if xref in self._stamp_src:
            return self._stamp_src[xref][0]
        import re
        kind, val = self.doc.xref_get_key(xref, "AP/N")
        if kind != "xref":
            raise ValueError("Chú thích này không phải ảnh")
        apx = int(val.split()[0])
        _, res = self.doc.xref_get_key(apx, "Resources/XObject")
        m = re.search(r"(\d+) 0 R", res or "")
        if not m:
            raise ValueError("Chú thích này không phải ảnh")
        imx = int(m.group(1))
        pix = pymupdf.Pixmap(self.doc, imx)
        kind, sm = self.doc.xref_get_key(imx, "SMask")
        if kind == "xref":
            pix = pymupdf.Pixmap(pix, pymupdf.Pixmap(self.doc, int(sm.split()[0])))
        data = pix.tobytes("png")
        rot = self.doc[i].rotation % 360
        if rot:                       # undo the pre-rotation done when it was inserted
            im = Image.open(io.BytesIO(data)).rotate(-rot, expand=True)
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            data = buf.getvalue()
        return data

    def restyle_image(self, i, xref, bg=BG_KEEP, opacity=1.0, strength=50) -> int:
        """Re-process an inserted image (background / blend / opacity), same place & size."""
        data = self._stamp_image_bytes(i, xref)
        stream = prepare_image(data, bg, opacity, strength)
        with self.edit():
            page = self.doc[i]
            a = page.load_annot(xref)
            rect = pymupdf.Rect(a.rect)
            page.delete_annot(a)
            new = self._add_stamp(page, rect, stream, bg == BG_BLEND)
            a2 = page.load_annot(new)
            if abs(a2.rect.width - rect.width) > 0.5 or abs(a2.rect.height - rect.height) > 0.5:
                a2.set_rect(rect)
                a2.update()
        self._stamp_src[new] = (data, {"bg": bg, "opacity": opacity, "strength": strength})
        return new

    def resize_annot(self, i, xref, rect_px, zoom) -> bool:
        """Give an annotation a new bounding box (render px of page i)."""
        new = self.rect_to_page(i, *rect_px, zoom)
        with self.edit():
            page = self.doc[i]
            a = page.load_annot(xref)
            if a is None:
                raise ValueError("Không tìm thấy chú thích")
            t = a.type[0]
            old = a.rect
            sx = new.width / old.width if old.width else 1
            sy = new.height / old.height if old.height else 1

            def tr(x, y):
                return (new.x0 + (x - old.x0) * sx, new.y0 + (y - old.y0) * sy)

            if t == pymupdf.PDF_ANNOT_INK:
                style = (a.colors, a.border.get("width", 1), a.opacity, a.info)
                strokes = [[tr(x, y) for x, y in st] for st in a.vertices]
                page.delete_annot(a)
                a = page.add_ink_annot(strokes)
                a.set_colors(stroke=style[0].get("stroke"))
                a.set_border(width=style[1])
                a.set_opacity(style[2])
                a.set_info(style[3])
            elif t in (pymupdf.PDF_ANNOT_LINE, pymupdf.PDF_ANNOT_POLY_LINE, pymupdf.PDF_ANNOT_POLYGON):
                a.set_vertices([tr(x, y) for x, y in a.vertices])
            elif t == pymupdf.PDF_ANNOT_HIGHLIGHT:
                info = (a.colors, a.opacity)
                page.delete_annot(a)
                a = page.add_highlight_annot(new)
                a.set_colors(stroke=info[0].get("stroke"))
                a.set_opacity(info[1])
            else:
                a.set_rect(new)
            a.update()
        return True

    def watermark(self, pages, text=None, image: bytes | None = None, fontsize=60, color=(200, 0, 0),
                  opacity=0.25, angle=45, scale=0.5, overlay=True):
        f = fonts.get_font(True)
        with self.edit():
            for i in pages:
                page = self.doc[i]
                W, H = page.rect.width, page.rect.height
                c_vis = pymupdf.Point(W / 2, H / 2)
                c = c_vis * page.derotation_matrix
                if text:
                    fs = fontsize
                    tw = f.text_length(text, fontsize=fs)
                    unrot_w = H if page.rotation % 180 else W
                    limit = 0.95 * unrot_w
                    if tw > limit:
                        fs *= limit / tw
                        tw = f.text_length(text, fontsize=fs)
                    w = pymupdf.TextWriter(page.rect, opacity=opacity, color=_rgb01(color))
                    w.append(c + (-tw / 2, fs * 0.35), text, font=f, fontsize=fs)
                    w.write_text(page, morph=(c, pymupdf.Matrix(page.rotation + angle)), overlay=overlay)
                if image:
                    stream = prepare_image(image, BG_KEEP, opacity)
                    im = Image.open(io.BytesIO(stream))
                    iw, ih = im.size
                    s = scale * min(W / iw, H / ih)
                    vis = pymupdf.Rect(c_vis.x - iw * s / 2, c_vis.y - ih * s / 2,
                                       c_vis.x + iw * s / 2, c_vis.y + ih * s / 2)
                    r = vis * page.derotation_matrix
                    r.normalize()
                    page.insert_image(r, stream=stream, keep_proportion=True,
                                      rotate=page.rotation, overlay=overlay)

    def page_numbers(self, pages, fmt="{n}/{N}", position="bottom-center", fontsize=10,
                     margin=24, start=1, color=(0, 0, 0)):
        total = len(pages) + start - 1
        align = {"left": 0, "center": 1, "right": 2}[position.split("-")[1]]
        with self.edit():
            for k, i in enumerate(pages):
                page = self.doc[i]
                W, H = page.rect.width, page.rect.height
                h = fontsize * 2.2
                y0 = margin if position.startswith("top") else H - margin - h
                vis = pymupdf.Rect(margin, y0, W - margin, y0 + h)
                r = vis * page.derotation_matrix
                r.normalize()
                name = fonts.register(page)
                page.insert_textbox(r, fmt.format(n=start + k, N=total), fontname=name,
                                    fontsize=fontsize, color=_rgb01(color), align=align,
                                    rotate=page.rotation)

    def ocr(self, pages, lang="vie+eng", dpi=300, skip_with_text=True, progress=None) -> dict[int, int]:
        from . import convert
        done = {}
        with self.edit():
            for k, i in enumerate(pages):
                if progress and not progress(k, len(pages), f"OCR trang {i + 1}"):
                    break
                page = self.doc[i]
                if skip_with_text and page.get_text("text").strip() and len(page.get_text("words")) > 20:
                    continue
                done[i] = convert.ocr_page(page, lang, dpi)
        return done

    # ================================================================ optimise
    def compress(self, dpi: int = 150, quality: int = 75, gray: bool = False) -> None:
        with self.edit():
            self.doc.rewrite_images(dpi_threshold=int(dpi * 1.15), dpi_target=dpi, quality=quality,
                                    lossy=True, lossless=True, bitonal=False, set_to_gray=gray)

    def estimated_size(self) -> int:
        return len(self.doc.tobytes(garbage=3, deflate=True))

    # ================================================================ save
    def save(self, path: str):
        kw = dict(garbage=3, deflate=True)
        if self.security:
            s = self.security
            kw.update(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw=s.get("owner_pw") or s.get("user_pw"),
                      user_pw=s.get("user_pw") or "", permissions=s.get("permissions", -1))
        try:
            self.doc.subset_fonts()
        except Exception:
            pass
        d = os.path.dirname(os.path.abspath(path)) or "."
        fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=d)
        os.close(fd)
        try:
            self.doc.save(tmp, **kw)
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        self.path = path
        self.title = os.path.basename(path)
        self.saved_version = self.version


def prepare_image(data: bytes, bg=BG_KEEP, opacity=1.0, strength: int = 50) -> bytes:
    """Normalise an image for insertion: EXIF orientation, background removal, opacity."""
    if bg is True:
        bg = BG_REMOVE
    elif bg is False or bg is None:
        bg = BG_KEEP
    im = Image.open(io.BytesIO(data))
    from PIL import ImageOps
    im = ImageOps.exif_transpose(im)
    if bg != BG_REMOVE and opacity >= 1.0 and im.format == "JPEG" and im.mode in ("RGB", "L"):
        return data
    if bg == BG_REMOVE:
        rgba = imageops.remove_background(np.asarray(im.convert("RGB")), strength)
    else:
        rgba = np.asarray(im.convert("RGBA")).copy()
    if opacity < 1.0:
        rgba[:, :, 3] = (rgba[:, :, 3].astype(np.float32) * opacity).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
