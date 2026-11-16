"""Headless GUI smoke test (QT_QPA_PLATFORM=offscreen)."""
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QInputDialog, QMessageBox  # noqa: E402

import make_sample  # noqa: E402
from pdf_eraser.canvas import Tool  # noqa: E402
from pdf_eraser.mainwindow import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture()
def win(app, tmp_path, monkeypatch):
    src = str(tmp_path / "s.pdf")
    make_sample.main(src)
    monkeypatch.setattr(QInputDialog, "getMultiLineText",
                        staticmethod(lambda *a, **k: ("Xin chào ữ", True)))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    w = MainWindow()
    w.cmb_fill.setCurrentIndex(0)
    w.resize(1400, 900)
    w.show()
    assert w.open_file(src)
    yield w, src, tmp_path
    for k in range(w.tabs.count()):
        w.tabs.widget(k).model.saved_version = w.tabs.widget(k).model.version
    w.close()


def drag(canvas, a, b, button=Qt.MouseButton.LeftButton):
    p, q = canvas.mapFromScene(*a), canvas.mapFromScene(*b)
    QTest.mousePress(canvas.viewport(), button, Qt.KeyboardModifier.NoModifier, p)
    for t in range(1, 6):
        QTest.mouseMove(canvas.viewport(), p + (q - p) * t / 5)
    QTest.mouseRelease(canvas.viewport(), button, Qt.KeyboardModifier.NoModifier, q)


def click(canvas, a):
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     canvas.mapFromScene(*a))


def test_erase_flow(win):
    w, src, tmp = win
    v = w.view()
    c = v.canvas
    w._set_tool(Tool.DETECT)
    assert c.detection and len(c.detection.objects) > 5
    click(c, (1250, 1700))
    assert len(c.selected) == 1
    w._set_tool(Tool.RECT)
    drag(c, (170, 180), (1500, 280))
    drag(c, (170, 180), (600, 280), Qt.MouseButton.RightButton)
    assert not c.mask[200:260, 200:580].any() and c.mask[200:260, 700:1400].all()
    w.erase_selection()
    assert v.model.modified and not c.has_selection()
    assert w.tabs.tabText(0).startswith("●")
    w.undo()
    assert not v.model.modified
    w.redo()
    out = str(tmp / "o.pdf")
    assert w._save_to(out) and not v.model.modified


def test_annotation_tools(win):
    w, src, tmp = win
    v = w.view()
    c = v.canvas
    for tool, a, b in ((Tool.BOX, (200, 300), (500, 450)), (Tool.ELLIPSE, (600, 300), (800, 450)),
                       (Tool.ARROW, (200, 600), (600, 700)), (Tool.HIGHLIGHT, (150, 550), (900, 600)),
                       (Tool.PEN, (200, 800), (700, 900)), (Tool.TEXT, (200, 1000), (900, 1100))):
        w._set_tool(tool)
        drag(c, a, b)
    w._set_tool(Tool.NOTE)
    click(c, (1300, 400))
    assert "Xin chào" in v.model.doc[0].get_text()
    ann = v.model.annots(0, c.zoom_factor)
    assert len(ann) == 6           # box, ellipse, arrow, highlight, ink, note
    w._set_tool(Tool.SELECT)
    sq = [a for a in ann if a[1] == "Square"][0]
    x0, y0, x1, y1 = sq[2]
    drag(c, ((x0 + x1) / 2, y0 + 1), ((x0 + x1) / 2 + 100, y0 + 51))
    moved = [a for a in v.model.annots(0, c.zoom_factor) if a[1] == "Square"][0]
    assert abs(moved[2][0] - (x0 + 100)) < 8
    click(c, ((moved[2][0] + moved[2][2]) / 2, moved[2][1] + 1))
    assert c.annot_sel == moved[0]
    w.delete_key()
    assert len(v.model.annots(0, c.zoom_factor)) == 5


def test_page_ops_tabs_convert(win, monkeypatch):
    w, src, tmp = win
    v = w.view()
    w.insert_blank()
    assert v.model.page_count == 4 and v.cur == 1
    w.rotate(90)
    assert v.model.doc[1].rotation == 90
    w.duplicate_page()
    assert v.model.page_count == 5
    v.thumbs.clearSelection()
    v.show_page(4)
    w.move_pages(-1)
    assert v.cur == 3
    w.delete_pages()
    assert v.model.page_count == 4
    v._reorder([3, 2, 1, 0])
    assert v.model.page_count == 4 and v.thumbs.count() == 4
    w._set_tool(Tool.CROP)
    drag(v.canvas, (100, 100), (600, 700))
    for _ in range(8):
        w.undo()
    assert not v.model.modified and v.model.page_count == 3
    # tabs: second document + images -> pdf
    import cv2
    import numpy as np
    img = str(tmp / "a.png")
    cv2.imwrite(img, np.full((400, 300, 3), 180, np.uint8))
    w.open_paths([img])
    assert w.tabs.count() == 2 and w.model().page_count == 1 and w.model().modified
    w.tabs.setCurrentIndex(0)
    assert w.view().model.path == src


def test_insert_image_into_current_page(win, monkeypatch):
    import cv2
    import numpy as np
    from PySide6.QtWidgets import QFileDialog
    w, src, tmp = win
    png = str(tmp / "logo.png")
    img = np.full((100, 200, 3), 255, np.uint8)
    img[20:80, 20:180] = (0, 0, 200)          # BGR red
    cv2.imwrite(png, img)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (png, "")))
    v = w.view()
    c = v.canvas
    w.insert_image_here()                     # placed immediately, then selected
    assert w.tool == Tool.SELECT and c.annot_sel is not None
    stamp = [a for a in v.model.annots(0, c.zoom_factor) if a[1] == "Stamp"]
    assert len(stamp) == 1
    x0, y0, x1, y1 = stamp[0][2]
    out, _ = v.model.render(0)
    mid = out[int((y0 + y1) / 2), int((x0 + x1) / 2)].astype(int)
    assert mid[0] - mid[2] > 100                # red logo visible on top of the scan

    # resize from the bottom-right handle (keeps aspect ratio)
    drag(c, (x1, y1), (x1 + 200, y1 + 40))
    r2 = [a for a in v.model.annots(0, c.zoom_factor) if a[1] == "Stamp"][0][2]
    assert abs((r2[2] - r2[0]) - (x1 - x0 + 200)) < 12
    assert abs((r2[2] - r2[0]) / (r2[3] - r2[1]) - (x1 - x0) / (y1 - y0)) < 0.1
    # move it
    drag(c, ((r2[0] + r2[2]) / 2, (r2[1] + r2[3]) / 2), ((r2[0] + r2[2]) / 2 + 150, (r2[1] + r2[3]) / 2 + 90))
    r3 = [a for a in v.model.annots(0, c.zoom_factor) if a[1] == "Stamp"][0][2]
    assert abs(r3[0] - (r2[0] + 150)) < 8 and abs(r3[1] - (r2[1] + 90)) < 8
    # drag a box with the Image tool -> second image exactly in that box
    w._set_tool(Tool.IMAGE)
    drag(c, (200, 1200), (600, 1400))
    assert len([a for a in v.model.annots(0, c.zoom_factor) if a[1] == "Stamp"]) == 2


def test_restyle_selected_image(win, monkeypatch):
    import cv2
    import numpy as np
    from PySide6.QtWidgets import QFileDialog
    from pdf_eraser.model import BG_BLEND, BG_REMOVE
    w, src, tmp = win
    png = str(tmp / "grey.png")
    img = np.full((120, 240, 3), 200, np.uint8)
    img[55:65] = 0
    cv2.imwrite(png, img)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (png, "")))
    v = w.view()
    w.insert_image_here()
    x0 = v.canvas.annot_sel
    assert w.lbl_img_sel.text()
    w.cmb_bg.setCurrentIndex(w.cmb_bg.findData(BG_REMOVE))
    w._restyle_selected_image()                   # (normally fired by a 350 ms timer)
    x1 = v.canvas.annot_sel
    assert x1 is not None and x1 != x0 and v.model.image_style(x1)["bg"] == BG_REMOVE
    w.cmb_bg.setCurrentIndex(w.cmb_bg.findData(BG_BLEND))
    w._restyle_selected_image()
    assert v.model.doc[0].load_annot(v.canvas.annot_sel).blendmode == "Multiply"
    w.undo()
    assert v.model.image_style(x1)["bg"] == BG_REMOVE
