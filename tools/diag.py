"""Chẩn đoán crash: chạy từng bước, gọi gc.collect() sau mỗi bước.

    .venv/bin/python -X faulthandler tools/diag.py [file.pdf]
"""
import faulthandler
import gc
import os
import platform
import sys

faulthandler.enable()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def step(msg):
    gc.collect()
    print(f"[OK] {msg}", flush=True)


print("python", sys.version.split()[0], platform.platform(), flush=True)
print("XDG_SESSION_TYPE =", os.environ.get("XDG_SESSION_TYPE"),
      "| WAYLAND_DISPLAY =", os.environ.get("WAYLAND_DISPLAY"),
      "| QT_QPA_PLATFORM =", os.environ.get("QT_QPA_PLATFORM"), flush=True)

from PySide6 import __version__ as pyside_ver  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication(sys.argv)
print("PySide6", pyside_ver, "| platform plugin:", app.platformName(), flush=True)
step("1 QApplication")

import numpy  # noqa: E402,F401
step("2 import numpy")
import cv2  # noqa: E402
step(f"3 import cv2 {cv2.__version__}")
import pymupdf  # noqa: E402
step(f"4 import pymupdf {pymupdf.VersionBind}")

app.setStyle("Fusion")
step("5 Fusion style")

from pdf_eraser.canvas import PageCanvas  # noqa: E402
c = PageCanvas()
c.show()
app.processEvents()
step("6 PageCanvas")
c.close()
del c
step("6b PageCanvas deleted")

from pdf_eraser.mainwindow import MainWindow  # noqa: E402
w = MainWindow()
step("7 MainWindow() created")
w.show()
for _ in range(20):
    app.processEvents()
step("8 MainWindow shown")

path = sys.argv[1] if len(sys.argv) > 1 else "sample_scan.pdf"
if os.path.exists(path):
    w.open_file(path)
    for _ in range(50):
        app.processEvents()
    step(f"9 opened {path}")
print("DONE — không crash", flush=True)
os._exit(0)
