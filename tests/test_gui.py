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
