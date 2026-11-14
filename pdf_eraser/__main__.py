import faulthandler
import sys

# Print a Python traceback if a native library crashes (segfault / abort).
faulthandler.enable()


def main():
    # Create the QApplication (loads the Qt platform plugin, fontconfig, freetype…)
    # BEFORE PyMuPDF / OpenCV are imported, to avoid native library clashes.
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setApplicationName("PDF Studio")
    app.setStyle("Fusion")

    from .mainwindow import MainWindow

    w = MainWindow()
    w.show()
    if len(sys.argv) > 1:
        w.open_paths(sys.argv[1:])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
