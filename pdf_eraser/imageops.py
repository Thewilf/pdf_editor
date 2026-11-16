"""Pure image operations (numpy / OpenCV) — no Qt, no PDF.

All images are RGB uint8 arrays of shape (H, W, 3); masks are uint8 (H, W)
with 0 = keep, 255 = selected.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

FILL_BACKGROUND = "background"   # median colour of the ring around each region
FILL_INPAINT = "inpaint"         # OpenCV Telea inpainting
FILL_COLOR = "color"             # fixed user colour

SHAPE_CONTOUR = "contour"        # erase only the object's own pixels (+pad)
SHAPE_BBOX = "bbox"              # erase the whole bounding box (+pad)


# --------------------------------------------------------------------------
# Object detection
# --------------------------------------------------------------------------
@dataclass
class DetectParams:
    threshold: int = 0          # 0 = automatic (Otsu), else 1..254 on gray
    merge: int = 5              # dilation (px) used to group nearby blobs
    min_area: int = 30          # min bbox area (px^2) of an object
    max_frac: float = 0.85      # ignore objects whose bbox covers > this of page
    color_sat: int = 60         # saturation above which a pixel counts as ink
    normalize_bg: bool = False  # flatten uneven illumination before threshold


@dataclass
class DetectedObject:
    label: int
    x: int
    y: int
    w: int
    h: int

    @property
    def area(self) -> int:
        return self.w * self.h

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h


@dataclass
class Detection:
    binary: np.ndarray                    # ink pixels (uint8 0/255)
    labels: np.ndarray                    # int32 component labels (merged)
    objects: list[DetectedObject] = field(default_factory=list)

    def object_at(self, px: float, py: float) -> int | None:
        """Index of the smallest object whose bbox contains the point."""
        best, best_area = None, None
        for i, o in enumerate(self.objects):
            if o.contains(px, py) and (best_area is None or o.area < best_area):
                best, best_area = i, o.area
        return best

    def objects_in_rect(self, x0, y0, x1, y1, fully_inside=True) -> list[int]:
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        out = []
        for i, o in enumerate(self.objects):
            if fully_inside:
                hit = o.x >= x0 and o.y >= y0 and o.x + o.w <= x1 and o.y + o.h <= y1
            else:
                hit = not (o.x + o.w < x0 or o.x > x1 or o.y + o.h < y0 or o.y > y1)
            if hit:
                out.append(i)
        return out


def _estimate_background(gray: np.ndarray, div: int = 25) -> np.ndarray:
    """Smooth illumination estimate (works on a downscaled copy for speed).

    Dark features smaller than ~1/div of the image are treated as content.
    """
    h, w = gray.shape
    scale = min(1.0, 1000.0 / max(h, w))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))),
                       interpolation=cv2.INTER_AREA)
    k = max(15, (min(small.shape) // div) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
    bg = cv2.medianBlur(bg, 5)
    return cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR)


def ink_mask(img: np.ndarray, p: DetectParams) -> np.ndarray:
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    if p.normalize_bg:
        bg = _estimate_background(gray)
        gray = cv2.divide(gray, np.maximum(bg, 1), scale=255)
    if p.threshold <= 0:
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    else:
        _, binary = cv2.threshold(gray, p.threshold, 255, cv2.THRESH_BINARY_INV)
    if p.color_sat > 0:
        sat = cv2.cvtColor(img, cv2.COLOR_RGB2HSV)[:, :, 1]
        binary |= np.where(sat >= p.color_sat, 255, 0).astype(np.uint8)
    # drop isolated speckles
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return binary


def detect_objects(img: np.ndarray, p: DetectParams | None = None) -> Detection:
    p = p or DetectParams()
    h, w = img.shape[:2]
    binary = ink_mask(img, p)
    if p.merge > 0:
        k = 2 * p.merge + 1
        grouped = cv2.dilate(binary, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    else:
        grouped = binary
    n, labels, stats, _ = cv2.connectedComponentsWithStats(grouped, connectivity=8)
    page_area = float(h * w)
    objects: list[DetectedObject] = []
    for lab in range(1, n):
        x, y, bw, bh, _ = stats[lab]
        # stats are for the dilated blob — shrink back by the merge margin
        if p.merge > 0:
            x2, y2 = min(w, x + bw - p.merge), min(h, y + bh - p.merge)
            x, y = min(w - 1, x + p.merge), min(h - 1, y + p.merge)
            bw, bh = max(1, x2 - x), max(1, y2 - y)
        if bw * bh < p.min_area or bw * bh > p.max_frac * page_area:
            continue
        objects.append(DetectedObject(int(lab), int(x), int(y), int(bw), int(bh)))
    return Detection(binary=binary, labels=labels, objects=objects)


def objects_mask(det: Detection, indices, shape: str = SHAPE_CONTOUR, pad: int = 2,
                 out: np.ndarray | None = None) -> np.ndarray:
    """Rasterise the selected objects into a mask (OR-ed into `out` if given)."""
    h, w = det.labels.shape
    mask = out if out is not None else np.zeros((h, w), np.uint8)
    for i in indices:
        o = det.objects[i]
        x0, y0 = max(0, o.x - pad), max(0, o.y - pad)
        x1, y1 = min(w, o.x + o.w + pad), min(h, o.y + o.h + pad)
        if shape == SHAPE_BBOX:
            mask[y0:y1, x0:x1] = 255
            continue
        roi_lab = det.labels[y0:y1, x0:x1]
        roi_bin = det.binary[y0:y1, x0:x1]
        m = ((roi_lab == o.label) & (roi_bin > 0)).astype(np.uint8) * 255
        if pad > 0:
            k = 2 * pad + 1
            m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
        mask[y0:y1, x0:x1] |= m
    return mask


# --------------------------------------------------------------------------
# Erasing
# --------------------------------------------------------------------------
def mask_bbox(mask: np.ndarray, margin: int = 0):
    """(y0, y1, x0, x1) of the non-zero area, expanded by margin; None if empty."""
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return None
    h, w = mask.shape
    return (max(0, int(ys.min()) - margin), min(h, int(ys.max()) + 1 + margin),
            max(0, int(xs.min()) - margin), min(w, int(xs.max()) + 1 + margin))


def region_rects(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Bounding rects (x0, y0, x1, y1) of each connected region of the mask."""
    n, _, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), connectivity=8)
    return [(int(x), int(y), int(x + w), int(y + h)) for x, y, w, h, _ in stats[1:n]]


def _ring_stats(img, region, ring, selected):
    """Median colour and noise level of the unselected pixels around `region`."""
    k = 2 * ring + 1
    dil = cv2.dilate(region, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    ring_px = img[(dil > 0) & (selected == 0)]
    if len(ring_px) == 0:
        return np.array([255, 255, 255], np.float32), 0.0
    med = np.median(ring_px, axis=0).astype(np.float32)
    # robust noise estimate (MAD) so stray dark pixels in the ring do not count
    mad = np.median(np.abs(ring_px.astype(np.float32) - med), axis=0).mean() * 1.4826
    return med, float(mad)


_rng = np.random.default_rng(1234)
GRAIN_MAX = 12.0   # only imitate paper grain on fairly flat backgrounds


def _grain(shape, std):
    """Spatially correlated noise (like scanned paper), zero mean, given std."""
    field = _rng.normal(0.0, 1.0, shape).astype(np.float32)
    field = cv2.GaussianBlur(field, (0, 0), 0.9)
    field *= std / max(1e-6, float(field.std()))
    return field


def _fill_with_grain(sub, region, color, noise):
    n = int(np.count_nonzero(region))
    vals = np.broadcast_to(color, (n, 3)).astype(np.float32)
    if 0.5 < noise <= GRAIN_MAX:
        vals = vals + _grain(region.shape, noise * 0.7)[region > 0][:, None]
    sub[region > 0] = np.clip(np.rint(vals), 0, 255).astype(np.uint8)


ERASE_MARGIN = 20   # context (px) around the mask used by fill / inpaint


def erase_box(mask: np.ndarray):
    """Box (y0, y1, x0, x1) that erase() may modify for this mask."""
    return mask_bbox(mask, margin=ERASE_MARGIN)


def erase(img: np.ndarray, mask: np.ndarray, method: str = FILL_BACKGROUND,
          color=(255, 255, 255), inpaint_radius: int = 5):
    """Erase masked pixels in-place. Returns the changed box (y0, y1, x0, x1) or None."""
    ring = 6
    box = erase_box(mask)
    if box is None:
        return None
    y0, y1, x0, x1 = box
    roi = img[y0:y1, x0:x1]
    m = (mask[y0:y1, x0:x1] > 0).astype(np.uint8) * 255

    if method == FILL_COLOR:
        roi[m > 0] = np.asarray(color, np.uint8)
        return box

    n, labels, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    rh, rw = m.shape
    if method == FILL_INPAINT:
        painted = cv2.inpaint(roi, m, inpaint_radius, cv2.INPAINT_TELEA)
    for lab in range(1, n):
        x, y, w, h, _ = stats[lab]
        bx0, by0 = max(0, x - ring - 1), max(0, y - ring - 1)
        bx1, by1 = min(rw, x + w + ring + 1), min(rh, y + h + ring + 1)
        region = (labels[by0:by1, bx0:bx1] == lab).astype(np.uint8)
        sub = roi[by0:by1, bx0:bx1]
        med, noise = _ring_stats(sub, region, ring, m[by0:by1, bx0:bx1])
        if method == FILL_INPAINT:
            # Telea output is smooth and slightly biased: re-centre it on the
            # surrounding colour and add matching grain so it blends with the scan
            p = painted[by0:by1, bx0:bx1]
            vals = p[region > 0].astype(np.float32)
            vals += med - vals.mean(axis=0) if len(vals) else 0
            if 0.5 < noise <= GRAIN_MAX:
                vals += _grain(region.shape, noise * 0.7)[region > 0][:, None]
            sub[region > 0] = np.clip(np.rint(vals), 0, 255).astype(np.uint8)
        else:
            _fill_with_grain(sub, region, med, noise)
    return box


# --------------------------------------------------------------------------
# Mask -> rectangles (for PDF redaction of vector pages)
# --------------------------------------------------------------------------
def mask_to_rects(mask: np.ndarray, tile: int = 4) -> list[tuple[int, int, int, int]]:
    """Cover the mask with axis-aligned rects (x0, y0, x1, y1) on a `tile` grid.

    Rows of tiles are run-length encoded, identical runs on consecutive rows
    are merged, so a free-form brush stroke becomes a few dozen rectangles.
    """
    h, w = mask.shape
    gh, gw = -(-h // tile), -(-w // tile)
    pad = np.zeros((gh * tile, gw * tile), bool)
    pad[:h, :w] = mask > 0
    grid = pad.reshape(gh, tile, gw, tile).any(axis=(1, 3))
    rects, open_runs = [], {}
    for r in range(gh + 1):
        runs = set()
        if r < gh:
            row = np.concatenate(([False], grid[r], [False]))
            d = np.diff(row.astype(np.int8))
            runs = set(zip(np.nonzero(d == 1)[0].tolist(), np.nonzero(d == -1)[0].tolist()))
        for run in list(open_runs):
            if run not in runs:
                r0 = open_runs.pop(run)
                rects.append((run[0] * tile, r0 * tile, min(w, run[1] * tile), min(h, r * tile)))
        for run in runs:
            open_runs.setdefault(run, r)
    return rects


def component_masks(mask: np.ndarray):
    """Yield (bbox(x0,y0,x1,y1), sub-mask) for each connected region."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), connectivity=8)
    for lab in range(1, n):
        x, y, w, h, _ = stats[lab]
        yield (int(x), int(y), int(x + w), int(y + h)), (labels[y:y + h, x:x + w] == lab)


def ring_color(img: np.ndarray, mask: np.ndarray, ring: int = 6):
    """Median colour (RGB uint8) of the pixels just outside the mask."""
    m = (mask > 0).astype(np.uint8)
    med, _ = _ring_stats(img, m, ring, m)
    return tuple(int(v) for v in med)


# --------------------------------------------------------------------------
# Scan clean-up
# --------------------------------------------------------------------------
def estimate_skew(img: np.ndarray, max_angle: float = 10.0) -> float:
    """Skew angle (deg) to pass to rotate_image() to straighten text lines."""
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY) if img.ndim == 3 else img
    h, w = gray.shape
    s = min(1.0, 1200.0 / max(h, w))
    small = cv2.resize(gray, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    _, bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if bw.mean() < 0.5:   # blank page
        return 0.0
    sh, sw = bw.shape
    c = (sw / 2, sh / 2)

    def score(a):
        m = cv2.getRotationMatrix2D(c, a, 1.0)
        r = cv2.warpAffine(bw, m, (sw, sh), flags=cv2.INTER_NEAREST)
        prof = r.sum(axis=1, dtype=np.float64)
        return float(np.var(prof))

    best = max(np.arange(-max_angle, max_angle + 1e-6, 0.5), key=score)
    best = max(np.arange(best - 0.5, best + 0.5 + 1e-6, 0.05), key=score)
    return float(round(best, 2))


def border_color(img: np.ndarray):
    b = np.concatenate([img[:8].reshape(-1, 3), img[-8:].reshape(-1, 3),
                        img[:, :8].reshape(-1, 3), img[:, -8:].reshape(-1, 3)])
    return tuple(int(v) for v in np.median(b, axis=0))


def rotate_image(img: np.ndarray, angle: float, fill=None) -> np.ndarray:
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    fill = border_color(img) if fill is None else fill
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=fill)


ENHANCE_WHITEN = "whiten"   # flatten paper to white, keep colour
ENHANCE_GRAY = "gray"       # grayscale + contrast
ENHANCE_BW = "bw"           # black & white (adaptive threshold)


def _flatten(gray: np.ndarray) -> np.ndarray:
    bg = _estimate_background(gray)
    return cv2.divide(gray, np.maximum(bg, 1), scale=255)


def enhance(img: np.ndarray, mode: str) -> tuple[np.ndarray, str]:
    """Return (rgb image, kind) with kind in {'color', 'gray', 'bw'}."""
    if mode == ENHANCE_WHITEN:
        chans = [_flatten(img[:, :, c]) for c in range(3)]
        out = np.dstack(chans)
        # push near-white paper to pure white, slight contrast boost
        out = cv2.convertScaleAbs(out, alpha=1.08, beta=-12)
        return out, "color"
    gray = _flatten(cv2.cvtColor(img, cv2.COLOR_RGB2GRAY))
    if mode == ENHANCE_GRAY:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        g = clahe.apply(gray)
        g = cv2.convertScaleAbs(g, alpha=1.1, beta=-15)
        return np.dstack([g, g, g]), "gray"
    # black & white
    block = max(15, (min(gray.shape) // 40) | 1)
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 12)
    bw = cv2.medianBlur(bw, 3)
    return np.dstack([bw, bw, bw]), "bw"


def white_to_alpha(rgb: np.ndarray, lo: int = 170, hi: int = 235) -> np.ndarray:
    """RGBA where near-white paper becomes transparent (for signatures/stamps)."""
    lum = rgb.min(axis=2).astype(np.float32)
    a = np.clip((hi - lum) / max(1, hi - lo), 0, 1)
    return np.dstack([rgb, (a * 255).astype(np.uint8)])


def remove_background(rgb: np.ndarray, strength: int = 50) -> np.ndarray:
    """Make the paper/background of a photo or scan transparent -> RGBA.

    Works on grey, uneven or textured backgrounds: the background is first
    flattened to white (per channel), then light pixels fade to transparent.
    strength 0..100: higher removes more (also faint strokes).
    Colours are un-premultiplied against white so edges keep no grey halo.
    """
    flat = np.dstack([cv2.divide(rgb[:, :, c], np.maximum(_estimate_background(rgb[:, :, c], 8), 1),
                                 scale=255) for c in range(3)]).astype(np.float32)
    lum = flat.min(axis=2)
    hi = 252.0 - 0.6 * strength          # 50 -> 222
    lo = max(0.0, hi - 80.0)
    a = np.clip((hi - lum) / (hi - lo), 0.0, 1.0)
    a = cv2.GaussianBlur(a, (0, 0), 0.6)
    out = 255.0 - (255.0 - flat) / np.maximum(a[:, :, None], 1e-3)
    out = np.clip(out, 0, 255)
    return np.dstack([out, a * 255.0]).astype(np.uint8)
