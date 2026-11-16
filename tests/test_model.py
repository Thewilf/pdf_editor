import os
import sys

import cv2
import numpy as np
import pymupdf
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from pdf_eraser import convert, imageops  # noqa: E402
from pdf_eraser.model import KIND_NATIVE, KIND_VECTOR, PdfModel  # noqa: E402
import make_sample  # noqa: E402


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    p = tmp_path_factory.mktemp("s") / "sample.pdf"
    make_sample.main(str(p))
    return str(p)


@pytest.fixture()
def camscan(tmp_path):
    """Scan image + small logo + visible watermark text (like CamScanner output)."""
    img = make_sample.fake_scan(3)
    ok, jpg = cv2.imencode(".jpg", cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
    logo = np.zeros((60, 60, 3), np.uint8)
    logo[:] = (0, 160, 80)
    ok, png = cv2.imencode(".png", logo)
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    p.insert_image(pymupdf.Rect(15, 0, 580, 797), stream=jpg.tobytes())
    p.insert_image(pymupdf.Rect(485, 811, 507, 833), stream=png.tobytes())
    p.insert_text((400, 828), "Scanned with App", fontsize=9)
    path = str(tmp_path / "cam.pdf")
    doc.save(path)
    return path


def px(arr, x, y):
    return arr[int(y), int(x)].astype(int)


def test_native_detection(sample, camscan):
    m = PdfModel.open(sample)
    assert m.info(0).kind == KIND_NATIVE and m.info(1).kind == KIND_NATIVE
    assert m.info(2).kind == KIND_VECTOR
    assert abs(m.info(0).native_dpi - 200) < 1
    c = PdfModel.open(camscan)
    assert c.info(0).kind == KIND_NATIVE


def test_erase_native_removes_overlays(camscan):
    m = PdfModel.open(camscan)
    img, zoom = m.render(0)
    mask = np.zeros(img.shape[:2], np.uint8)
    # footer area: logo + visible text
    y0, y1 = int(805 * zoom), int(838 * zoom)
    mask[y0:y1, int(390 * zoom):int(515 * zoom)] = 255
    m.erase(0, mask, zoom, imageops.FILL_BACKGROUND)
    assert "Scanned" not in m.doc[0].get_text()
    real = [im for im in m.doc[0].get_images() if im[2] > 1]
    assert len(real) == 1                             # logo gone (1x1 stub), scan kept
    assert m.info(0).img_size == (1654, 2339)       # still native, full res
    assert m.modified and m.can_undo
    m.undo()
    assert "Scanned" in m.doc[0].get_text() and len([im for im in m.doc[0].get_images() if im[2] > 1]) == 2
    m.redo()
    assert "Scanned" not in m.doc[0].get_text()


def test_erase_native_stamp_inpaint(sample):
    m = PdfModel.open(sample)
    img, zoom = m.render(0)
    det = imageops.detect_objects(img, imageops.DetectParams(merge=8))
    idx = det.objects_in_rect(1080, 1680, 1420, 2020)
    mask = imageops.objects_mask(det, idx, pad=3)
    m.erase(0, mask, zoom, imageops.FILL_INPAINT)
    out, _ = m.render(0)
    region = out[1690:2010, 1090:1410]
    assert (region[:, :, 0].astype(int) - region[:, :, 2] > 80).sum() < 50


def test_erase_vector_redaction(sample):
    m = PdfModel.open(sample)
    m.doc[2].set_rotation(90)
    m._invalidate()
    img, zoom = m.render(2)
    assert m.info(2).kind == KIND_VECTOR
    # the blue box: unrotated (72,150)-(300,300) -> find it in the rotated render
    blue = (img[:, :, 2].astype(int) - img[:, :, 0] > 20)
    ys, xs = np.nonzero(blue)
    mask = np.zeros(img.shape[:2], np.uint8)
    mask[ys.min() - 3:ys.max() + 3, xs.min() - 3:xs.max() + 3] = 255
    m.erase(2, mask, zoom, imageops.FILL_BACKGROUND, render=img)
    out, _ = m.render(2)
    assert (out[:, :, 2].astype(int) - out[:, :, 0] > 20).sum() < 30
    assert out[ys.mean().astype(int), xs.mean().astype(int)].min() > 240


def test_annotations_on_rotated_page(sample):
    m = PdfModel.open(sample)
    m.rotate_pages([2], 90)
    img, zoom = m.render(2)
    m.add_shape(2, "rect", (100, 100), (200, 160), zoom, (255, 0, 0), 3)
    m.add_highlight(2, (300, 300, 500, 340), zoom)
    m.add_ink(2, [[(50, 400), (150, 450), (250, 400)]], zoom, (0, 0, 255), 2)
    m.add_shape(2, "arrow", (400, 500), (600, 600), zoom, (0, 128, 0), 2)
    m.add_note(2, (700, 100), zoom, "ghi chú")
    out, _ = m.render(2)
    red = (out[:, :, 0].astype(int) - out[:, :, 1] > 150)
    ys, xs = np.nonzero(red)
    assert abs(xs.min() - 100) < 6 and abs(ys.min() - 100) < 6 and abs(xs.max() - 200) < 6
    ann = m.annots(2, zoom)
    assert len(ann) == 5
    rect_ann = [a for a in ann if a[1] == "Square"][0]
    assert abs(rect_ann[2][0] - 100) < 6 and abs(rect_ann[2][1] - 100) < 6
    m.move_annot(2, rect_ann[0], 50, 20, zoom)
    moved = [a for a in m.annots(2, zoom) if a[1] == "Square"][0]
    assert abs(moved[2][0] - 150) < 6 and abs(moved[2][1] - 120) < 6
    ink = [a for a in m.annots(2, zoom) if a[1] == "Ink"][0]
    assert m.move_annot(2, ink[0], 10, 10, zoom)
    m.delete_annot(2, moved[0])
    assert len(m.annots(2, zoom)) == 4


def test_text_image_watermark_pagenumbers(sample, tmp_path):
    m = PdfModel.open(sample)
    m.rotate_pages([1], 90)
    for i in (0, 1):
        img, zoom = m.render(i)
        m.add_text(i, (100, 100, 900, 200), zoom, "Xin chào Tiếng Việt ữ Đ", fontsize=24, color=(0, 0, 200))
        words = m.doc[i].get_text()
        assert "Tiếng Việt" in words
        out, _ = m.render(i)
        blue = (out[:, :, 2].astype(int) - out[:, :, 0] > 100)
        ys, xs = np.nonzero(blue[:400, :1000])
        assert len(xs) and abs(xs.min() - 100) < 15 and abs(ys.min() - 100) < 30, (i, xs.min(), ys.min())
    sig = np.full((80, 200, 3), 255, np.uint8)
    cv2.putText(sig, "Ky", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 150), 4)
    ok, png = cv2.imencode(".png", sig)
    img, zoom = m.render(0)
    m.add_image(0, (1000, 1500, 1400, 1660), zoom, png.tobytes(), bg="remove")
    m.watermark(list(range(m.page_count)), text="BẢN NHÁP", opacity=0.3)
    m.page_numbers(list(range(m.page_count)), fmt="Trang {n}/{N}")
    for i in range(m.page_count):
        t = m.doc[i].get_text()
        assert "BẢN NHÁP" in t and f"Trang {i + 1}/3" in t
    out = str(tmp_path / "o.pdf")
    m.save(out)
    r = pymupdf.open(out)
    assert "Trang 3/3" in r[2].get_text()


def test_page_ops_and_undo(sample, tmp_path):
    m = PdfModel.open(sample)
    t2 = m.doc[2].get_text()
    m.insert_blank(1)
    assert m.page_count == 4 and m.doc[1].get_text() == ""
    m.duplicate_page(3)
    assert m.page_count == 5 and m.doc[4].get_text() == t2
    m.delete_pages([1, 4])
    assert m.page_count == 3
    m.reorder([2, 0, 1])
    assert m.doc[0].get_text() == t2
    m.rotate_pages([0], 90)
    assert m.doc[0].rotation == 90
    img, zoom = m.render(1)
    m.crop([1], (100, 100, 900, 1200), zoom, 1)
    w, h = m.page_size(1)
    assert abs(w - 800 / zoom) < 2 and abs(h - 1100 / zoom) < 2
    n = m.insert_pdf(m.page_count, sample, 0, 0)
    assert n == 1 and m.page_count == 4
    for _ in range(7):
        assert m.undo()
    assert m.page_count == 3 and not m.modified
    assert m.redo() and m.page_count == 4
    ex = m.extract([0, 1])
    assert ex.page_count == 2


def test_deskew_enhance_compress(sample, tmp_path):
    m = PdfModel.open(sample)
    arr = m._working_raster(0)
    m._write_raster(0, imageops.rotate_image(arr.copy(), -2.5))
    m._invalidate()
    res = m.deskew([0, 1, 2])
    assert 0 in res and abs(res[0] - 2.5) < 0.3
    assert m.enhance([0, 2], imageops.ENHANCE_BW) == [0]
    assert m.info(0).bpc == 1
    size0 = m.estimated_size()
    m.compress(dpi=100, quality=60)
    assert m.estimated_size() < size0 * 0.8


def test_security(sample, tmp_path):
    m = PdfModel.open(sample)
    m.security = {"user_pw": "123", "owner_pw": "admin", "permissions": -1}
    out = str(tmp_path / "enc.pdf")
    m.save(out)
    r = pymupdf.open(out)
    assert r.needs_pass and r.authenticate("123")
    with pytest.raises(PermissionError):
        PdfModel.open(out, "wrong")
    m2 = PdfModel.open(out, "123")
    assert m2.page_count == 3 and m2.security["user_pw"] == "123"


def test_convert(sample, tmp_path):
    imgs = []
    for k, (w, h) in enumerate([(800, 600), (600, 900)]):
        a = np.full((h, w, 3), 200, np.uint8)
        p = str(tmp_path / f"im{k}.{'jpg' if k else 'png'}")
        cv2.imwrite(p, a)
        imgs.append(p)
    d = convert.images_to_pdf(imgs, page_size="A4", margin_mm=10)
    assert d.page_count == 2 and d[0].rect.width > d[0].rect.height   # landscape auto
    d2 = convert.images_to_pdf(imgs, page_size="fit")
    assert abs(d2[0].rect.width - 800 * 72 / 150) < 1
    files = convert.export_images(d, [0, 1], str(tmp_path / "ex"), "x", "jpg", 72)
    assert len(files) == 2 and all(os.path.exists(f) for f in files)
    merged = convert.merge([sample, imgs[0]])
    assert merged.page_count == 4
    assert convert.parse_ranges("1-2, 4, 6-", 8) == [[0, 1], [3], [5, 6, 7]]
    with pytest.raises(ValueError):
        convert.parse_ranges("3-9", 5)
    parts = convert.split(merged, [[0], [1, 2, 3]], str(tmp_path / "sp"), "m")
    assert [pymupdf.open(p).page_count for p in parts] == [1, 3]


@pytest.mark.skipif(not convert.tesseract_path(), reason="tesseract not installed")
@pytest.mark.parametrize("rot", [0, 90])
def test_ocr(tmp_path, rot):
    img = np.full((1100, 850, 3), 255, np.uint8)
    cv2.putText(img, "INVOICE NUMBER 12345", (60, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 4)
    ok, png = cv2.imencode(".png", img)
    doc = pymupdf.open()
    p = doc.new_page(width=612, height=792)
    p.insert_image(p.rect, stream=png.tobytes())
    p.set_rotation(rot)
    m = PdfModel(doc, None, "t.pdf")
    res = m.ocr([0], lang="eng")
    assert res[0] >= 3
    words = m.doc[0].get_text("words")
    assert any("INVOICE" in w[4] for w in words)
    # searchable at the right place (visible coords via search_for)
    hits = m.doc[0].search_for("INVOICE")
    assert hits
    vis = hits[0] * m.doc[0].rotation_matrix
    vis.normalize()
    exp_x = 60 * 612 / 850
    if rot == 0:
        assert abs(vis.x0 - exp_x) < 15


@pytest.mark.parametrize("rot", [0, 90])
def test_image_stamp_upright_and_resizable(sample, rot):
    m = PdfModel.open(sample)
    if rot:
        m.rotate_pages([2], rot)
    img = np.full((100, 200, 3), 255, np.uint8)
    img[:50] = (0, 0, 220)        # BGR: red top half
    img[50:] = (220, 0, 0)        # blue bottom half
    ok, png = cv2.imencode(".png", img)
    _, zoom = m.render(2)
    xref = m.add_image(2, (100, 100, 500, 300), zoom, png.tobytes())
    out, _ = m.render(2)
    red = (out[:, :, 0].astype(int) - out[:, :, 2] > 100)
    blue = (out[:, :, 2].astype(int) - out[:, :, 0] > 100)
    ry, by = np.nonzero(red)[0].mean(), np.nonzero(blue)[0].mean()
    assert ry < by                       # red above blue => upright on screen
    m.resize_annot(2, xref, (100, 100, 900, 500), zoom)
    (x, t, r), = [a for a in m.annots(2, zoom) if a[0] == xref]
    assert abs(r[2] - 900) < 6 and abs(r[3] - 500) < 6


def test_image_background_remove_blend_restyle(sample):
    from pdf_eraser.model import BG_BLEND, BG_KEEP, BG_REMOVE
    m = PdfModel.open(sample)
    # grey textured background with a black line, like a photographed diagram
    rng = np.random.default_rng(0)
    img = (190 + rng.integers(0, 25, (200, 400, 1))).repeat(3, axis=2).astype(np.uint8)
    img[95:105, 20:380] = 0
    ok, png = cv2.imencode(".png", img)
    out0, zoom = m.render(2)                       # vector page: white background
    rect = (100, 100, 500, 300)
    xref = m.add_image(2, rect, zoom, png.tobytes(), bg=BG_KEEP)
    out, _ = m.render(2)
    assert out[130, 300].mean() < 225              # grey box visible
    xref = m.restyle_image(2, xref, BG_REMOVE, 1.0, 50)
    out, _ = m.render(2)
    assert out[130, 300].min() > 245               # background gone
    assert out[200, 300].max() < 80                # line kept
    xref = m.restyle_image(2, xref, BG_BLEND, 1.0, 50)
    assert m.doc[2].load_annot(xref).blendmode == "Multiply"
    assert m.image_style(xref)["bg"] == BG_BLEND
    # restyle also works without the session cache (image read back from the PDF)
    m._stamp_src.clear()
    xref = m.restyle_image(2, xref, BG_REMOVE, 0.5, 50)
    r = [a for a in m.annots(2, zoom) if a[0] == xref][0][2]
    assert abs(r[0] - 100) < 4 and abs(r[2] - 500) < 4
