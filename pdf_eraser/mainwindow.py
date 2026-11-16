"""Main window: tabs, menus, toolbars, tool options."""
from __future__ import annotations

import os

from PySide6.QtCore import QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QKeySequence
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDockWidget, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QMainWindow, QMenu, QMessageBox, QProgressDialog,
                               QPushButton, QRadioButton, QScrollArea, QSlider, QSpinBox,
                               QStackedWidget, QTabWidget, QToolBar, QVBoxLayout, QWidget)

from . import convert, dialogs, imageops
from .canvas import ERASE_TOOLS, Tool
from .dialogs import ColorButton
from .docview import DocView
from .model import BG_BLEND, BG_KEEP, BG_REMOVE, KIND_NATIVE, PdfModel

APP_NAME = "PDF Studio"
ALL_FILTER = "PDF và ảnh (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp *.gif);;PDF (*.pdf);;" \
             + dialogs.IMG_FILTER

FILL_METHODS = [("Màu nền xung quanh", imageops.FILL_BACKGROUND),
                ("Inpaint (tái tạo nền)", imageops.FILL_INPAINT),
                ("Màu tùy chọn", imageops.FILL_COLOR)]

TOOLS = [  # tool, label, shortcut, tooltip
    (Tool.HAND, "✋ Tay", "H", "Di chuyển trang"),
    (Tool.RECT, "▭ Xóa vùng", "R", "Kéo khung chọn vùng cần xóa"),
    (Tool.BRUSH, "🖌 Cọ xóa", "B", "Tô vùng cần xóa (Shift+lăn: cỡ cọ)"),
    (Tool.LASSO, "➰ Lasso", "L", "Khoanh vùng tự do để xóa"),
    (Tool.DETECT, "✨ Tự phát hiện", "D", "Tự tìm đối tượng, click để chọn rồi Del"),
    None,
    (Tool.SELECT, "↖ Chọn chú thích", "V", "Chọn / kéo di chuyển / Del xóa / double-click sửa ghi chú"),
    (Tool.TEXT, "T Chữ", "T", "Kéo khung (hoặc click) để thêm chữ"),
    (Tool.IMAGE, "🖼 Ảnh / chữ ký", "I", "Kéo khung để chèn ảnh, chữ ký, con dấu"),
    (Tool.PEN, "✎ Bút", "P", "Vẽ tự do"),
    (Tool.HIGHLIGHT, "▮ Highlight", "G", "Tô sáng vùng"),
    (Tool.BOX, "□ Khung", "K", "Vẽ hình chữ nhật"),
    (Tool.ELLIPSE, "◯ Elip", "E", "Vẽ hình elip"),
    (Tool.ARROW, "➔ Mũi tên", "A", "Vẽ mũi tên"),
    (Tool.NOTE, "🗨 Ghi chú", "N", "Click để thêm ghi chú (sticky note)"),
    None,
    (Tool.CROP, "⛶ Cắt lề", "C", "Kéo khung vùng giữ lại của trang"),
]
ANNOT_TOOLS = {Tool.SELECT, Tool.TEXT, Tool.IMAGE, Tool.PEN, Tool.HIGHLIGHT, Tool.BOX, Tool.ELLIPSE,
               Tool.ARROW, Tool.NOTE}

HELP = """<b>Mẹo</b><br>
Ctrl+lăn: zoom · Space/chuột giữa + kéo: cuộn trang<br>
Công cụ xóa: chuột phải/Alt+kéo để bớt vùng chọn; Del để xóa<br>
Kéo-thả thumbnail để đổi thứ tự trang; chuột phải thumbnail để có thêm lệnh<br>
Kéo-thả file PDF/ảnh vào cửa sổ để mở"""


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("vutt", "pdf_studio")
        self.fill_color = QColor(255, 255, 255)
        self.tool = Tool.RECT
        self.image_data: bytes | None = None
        self._untitled = 0

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(self.tabs)
        self.setAcceptDrops(True)
        self.resize(1500, 950)

        self._detect_timer = QTimer(self, singleShot=True, interval=350)
        self._detect_timer.timeout.connect(self._run_detection)

        self._build_actions()
        self._build_menus()
        self._build_toolbars()
        self._build_options_dock()
        self._build_statusbar()
        self._set_tool(Tool.RECT)
        self._update_ui()

    # ================================================================ helpers
    def view(self) -> DocView | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, DocView) else None

    def model(self) -> PdfModel | None:
        v = self.view()
        return v.model if v else None

    def _act(self, text, slot, shortcut=None, checkable=False, tip=None):
        a = QAction(text, self)
        if shortcut:
            if isinstance(shortcut, (list, tuple)):
                a.setShortcuts([QKeySequence(s) for s in shortcut])
            else:
                a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        if tip:
            a.setToolTip(tip)
            a.setStatusTip(tip)
        a.triggered.connect(slot)
        self.addAction(a)
        return a

    def _busy(self):
        class _Busy:
            def __enter__(s):
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

            def __exit__(s, *a):
                QApplication.restoreOverrideCursor()
        return _Busy()

    def _progress(self, title, total):
        dlg = QProgressDialog(title, "Hủy", 0, max(1, total), self)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(300)
        dlg.setAutoClose(True)

        def cb(done, n, msg):
            dlg.setMaximum(max(1, n))
            dlg.setValue(done)
            if msg:
                dlg.setLabelText(f"{title}\n{msg}")
            QApplication.processEvents()
            return not dlg.wasCanceled()
        return dlg, cb

    def _error(self, e, title="Lỗi"):
        QMessageBox.critical(self, title, str(e))

    def _last_dir(self):
        return self.settings.value("last_dir", os.path.expanduser("~"))

    def _set_last_dir(self, path):
        self.settings.setValue("last_dir", os.path.dirname(path) if os.path.isfile(path) else path)

    # ================================================================ actions
    def _build_actions(self):
        A = self._act
        self.a_open = A("Mở…", self.open_dialog, QKeySequence.StandardKey.Open)
        self.a_new_img = A("Tạo PDF từ ảnh…", self.create_from_images, "Ctrl+Shift+N")
        self.a_merge = A("Gộp nhiều file…", self.merge_files, "Ctrl+Shift+M")
        self.a_save = A("Lưu", self.save, QKeySequence.StandardKey.Save)
        self.a_save_as = A("Lưu thành…", self.save_as, "Ctrl+Shift+S")
        self.a_export = A("Xuất trang thành ảnh…", self.export_images, "Ctrl+Shift+E")
        self.a_split = A("Tách file…", self.split_file)
        self.a_extract = A("Trích các trang đang chọn ra file mới…", self.extract_pages)
        self.a_security = A("Bảo mật / mật khẩu…", self.security)
        self.a_close = A("Đóng tab", lambda: self.close_tab(self.tabs.currentIndex()), QKeySequence.StandardKey.Close)
        self.a_quit = A("Thoát", self.close, "Ctrl+Q")

        self.a_undo = A("Hoàn tác", self.undo, QKeySequence.StandardKey.Undo)
        self.a_redo = A("Làm lại", self.redo, ["Ctrl+Y", "Ctrl+Shift+Z"])
        self.a_delete = A("Xóa vùng chọn / chú thích", self.delete_key, ["Delete", "Backspace"])
        self.a_clear = A("Bỏ chọn", self.clear_selection, "Esc")
        self.a_sel_all = A("Chọn tất cả đối tượng", lambda: self.view() and self.view().canvas.select_all_objects(),
                           "Ctrl+A")

        self.a_ins_blank = A("Chèn trang trắng", self.insert_blank, "Ctrl+Shift+B")
        self.a_ins_pdf = A("Chèn trang từ file PDF…", self.insert_pdf, "Ctrl+Shift+I")
        self.a_ins_img = A("Chèn ảnh thành trang mới…", self.insert_images)
        self.a_img_here = A("Chèn ảnh vào trang hiện tại…", self.insert_image_here, "Ctrl+Shift+P",
                            tip="Chọn ảnh rồi kéo khung trên trang để đặt ảnh")
        self.a_dup = A("Nhân bản trang", self.duplicate_page, "Ctrl+D")
        self.a_rot_l = A("Xoay trái 90°", lambda: self.rotate(-90), "Ctrl+[")
        self.a_rot_r = A("Xoay phải 90°", lambda: self.rotate(90), "Ctrl+]")
        self.a_del_pages = A("Xóa trang", self.delete_pages, "Ctrl+Delete")
        self.a_move_up = A("Đưa trang lên trước", lambda: self.move_pages(-1), "Alt+Up")
        self.a_move_dn = A("Đưa trang ra sau", lambda: self.move_pages(1), "Alt+Down")
        self.a_crop_reset = A("Bỏ cắt lề", self.reset_crop)

        self.a_ocr = A("Nhận dạng chữ (OCR)…", self.ocr)
        self.a_compress = A("Nén giảm dung lượng…", self.compress)
        self.a_deskew = A("Làm thẳng trang scan…", self.deskew)
        self.a_enh = {m: A(t, lambda _=False, m=m: self.enhance(m)) for m, t in (
            (imageops.ENHANCE_WHITEN, "Làm trắng nền (giữ màu)…"),
            (imageops.ENHANCE_GRAY, "Thang xám, tăng tương phản…"),
            (imageops.ENHANCE_BW, "Trắng đen (như máy photo)…"))}
        self.a_watermark = A("Watermark…", self.watermark)
        self.a_pagenum = A("Đánh số trang…", self.page_numbers)

        self.a_prev = A("◀", lambda: self.goto_rel(-1), "PgUp", tip="Trang trước")
        self.a_next = A("▶", lambda: self.goto_rel(1), "PgDown", tip="Trang sau")
        self.a_zin = A("Phóng to", lambda: self.view() and self.view().canvas.zoom_by(1.25), ["Ctrl+=", "Ctrl++"])
        self.a_zout = A("Thu nhỏ", lambda: self.view() and self.view().canvas.zoom_by(0.8), "Ctrl+-")
        self.a_fit = A("Vừa trang", lambda: self.view() and self.view().canvas.fit(), "Ctrl+0")
        self.a_fitw = A("Vừa chiều rộng", lambda: self.view() and self.view().canvas.fit_width(), "Ctrl+2")
        self.a_z100 = A("100%", lambda: self.view() and self.view().canvas.set_zoom(1.0), "Ctrl+1")

        self.tool_group = QActionGroup(self)
        self.tool_actions = {}
        for t in TOOLS:
            if t is None:
                continue
            tool, text, key, tip = t
            a = A(text, lambda _=False, tl=tool: self._set_tool(tl), key, checkable=True, tip=f"{tip} ({key})")
            self.tool_group.addAction(a)
            self.tool_actions[tool] = a

        self.doc_actions = [self.a_save, self.a_save_as, self.a_export, self.a_split, self.a_extract,
                            self.a_security, self.a_close, self.a_delete, self.a_ins_blank, self.a_ins_pdf,
                            self.a_ins_img, self.a_img_here, self.a_dup, self.a_rot_l, self.a_rot_r, self.a_del_pages,
                            self.a_move_up, self.a_move_dn, self.a_crop_reset, self.a_ocr, self.a_compress,
                            self.a_deskew, *self.a_enh.values(), self.a_watermark, self.a_pagenum,
                            self.a_zin, self.a_zout, self.a_fit, self.a_fitw, self.a_z100]

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&Tệp")
        for a in (self.a_open, self.a_new_img, self.a_merge, None, self.a_save, self.a_save_as, None,
                  self.a_export, self.a_split, self.a_extract, None, self.a_security, None, self.a_close,
                  self.a_quit):
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("&Sửa")
        for a in (self.a_undo, self.a_redo, None, self.a_delete, self.a_clear, self.a_sel_all):
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("T&rang")
        self.page_menu_actions = [self.a_img_here, None, self.a_ins_blank, self.a_ins_pdf, self.a_ins_img,
                                  self.a_dup, None,
                                  self.a_rot_l, self.a_rot_r, None, self.a_move_up, self.a_move_dn, None,
                                  self.a_crop_reset, None, self.a_del_pages, None, self.a_extract]
        for a in self.page_menu_actions:
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("&Công cụ")
        m.addAction(self.a_ocr)
        m.addAction(self.a_compress)
        m.addSeparator()
        m.addAction(self.a_deskew)
        sub = m.addMenu("Làm rõ ảnh scan")
        for a in self.a_enh.values():
            sub.addAction(a)
        m.addSeparator()
        m.addAction(self.a_watermark)
        m.addAction(self.a_pagenum)
        m = mb.addMenu("C&hú thích && xóa")
        for t in TOOLS:
            m.addSeparator() if t is None else m.addAction(self.tool_actions[t[0]])
        m = mb.addMenu("&Xem")
        for a in (self.a_zin, self.a_zout, self.a_fit, self.a_fitw, self.a_z100, None, self.a_prev, self.a_next):
            m.addSeparator() if a is None else m.addAction(a)

    def _build_toolbars(self):
        tb = QToolBar("Tệp", self)
        tb.setObjectName("fileToolbar")
        tb.setMovable(False)
        self.addToolBar(tb)
        for a in (self.a_open, self.a_save, None, self.a_undo, self.a_redo, None, self.a_prev):
            tb.addSeparator() if a is None else tb.addAction(a)
        self.page_box = QSpinBox(minimum=1, maximum=1)
        self.page_box.setKeyboardTracking(False)
        self.page_box.valueChanged.connect(lambda v: self.view() and self.view().show_page(v - 1))
        tb.addWidget(self.page_box)
        self.lbl_pages = QLabel(" / 0 ")
        tb.addWidget(self.lbl_pages)
        tb.addAction(self.a_next)
        tb.addSeparator()
        for a in (self.a_zout, self.a_fit, self.a_fitw, self.a_zin):
            tb.addAction(a)
        tb.addSeparator()
        for a in (self.a_rot_l, self.a_rot_r, self.a_ins_blank, self.a_del_pages, self.a_img_here):
            tb.addAction(a)
        tb.addSeparator()
        btn_tools = QPushButton("Công cụ ▾")
        menu = QMenu(btn_tools)
        for a in (self.a_new_img, self.a_merge, self.a_split, self.a_export, None, self.a_ocr,
                  self.a_compress, self.a_deskew, *self.a_enh.values(), None, self.a_watermark,
                  self.a_pagenum, self.a_security):
            menu.addSeparator() if a is None else menu.addAction(a)
        btn_tools.setMenu(menu)
        tb.addWidget(btn_tools)

        self.addToolBarBreak()
        tb2 = QToolBar("Công cụ", self)
        tb2.setObjectName("toolToolbar")
        tb2.setMovable(False)
        tb2.setIconSize(QSize(16, 16))
        self.addToolBar(tb2)
        for t in TOOLS:
            if t is None:
                tb2.addSeparator()
            else:
                tb2.addAction(self.tool_actions[t[0]])
        tb2.addSeparator()
        tb2.addAction(self.a_delete)

    # ================================================================ options dock
    def _build_options_dock(self):
        dock = QDockWidget("Thuộc tính", self)
        dock.setObjectName("optionsDock")
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable)
        self.stack = QStackedWidget()
        self.stack.addWidget(self._erase_panel())       # 0
        self.stack.addWidget(self._annot_panel())       # 1
        self.stack.addWidget(self._crop_panel())        # 2
        self.stack.addWidget(QWidget())                 # 3 (hand)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(self.stack)
        help_lbl = QLabel(HELP)
        help_lbl.setWordWrap(True)
        help_lbl.setStyleSheet("color: palette(mid); font-size: 11px;")
        lay.addWidget(help_lbl)
        lay.addStretch(1)
        sa = QScrollArea()
        sa.setWidget(w)
        sa.setWidgetResizable(True)
        sa.setMinimumWidth(310)
        dock.setWidget(sa)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)

    def _erase_panel(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        g = QGroupBox("Xóa vùng / đối tượng")
        f = QFormLayout(g)
        self.spin_brush = QSpinBox(minimum=1, maximum=800, value=30, suffix=" px")
        self.spin_brush.valueChanged.connect(lambda v: self.view() and self.view().canvas.set_brush_size(v))
        f.addRow("Cỡ cọ", self.spin_brush)
        self.cmb_fill = QComboBox()
        for text, val in FILL_METHODS:
            self.cmb_fill.addItem(text, val)
        self.cmb_fill.setCurrentIndex(int(self.settings.value("fill_idx", 0)))
        self.cmb_fill.currentIndexChanged.connect(self._fill_changed)
        f.addRow("Lấp bằng", self.cmb_fill)
        self.btn_fill_color = ColorButton(QColor(255, 255, 255))
        f.addRow("Màu", self.btn_fill_color)
        self.cmb_shape = QComboBox()
        self.cmb_shape.addItem("Theo hình dạng", imageops.SHAPE_CONTOUR)
        self.cmb_shape.addItem("Cả khung bao", imageops.SHAPE_BBOX)
        f.addRow("Xóa đối tượng", self.cmb_shape)
        self.spin_pad = QSpinBox(minimum=0, maximum=40, value=3, suffix=" px")
        f.addRow("Nới rộng", self.spin_pad)
        btn = QPushButton("Xóa vùng chọn  (Del)")
        btn.setStyleSheet("font-weight:bold; padding:6px;")
        btn.clicked.connect(self.erase_selection)
        f.addRow(btn)
        self.lbl_mode_hint = QLabel()
        self.lbl_mode_hint.setWordWrap(True)
        self.lbl_mode_hint.setStyleSheet("color: palette(mid); font-size: 11px;")
        f.addRow(self.lbl_mode_hint)
        lay.addWidget(g)
        self._fill_changed()

        g = QGroupBox("Tự phát hiện đối tượng")
        f = QFormLayout(g)
        self.spin_thr = QSpinBox(minimum=0, maximum=254, value=0, specialValueText="Tự động")
        self.spin_merge = QSpinBox(minimum=0, maximum=80, value=6, suffix=" px")
        self.spin_min = QSpinBox(minimum=0, maximum=100000, value=40, suffix=" px²")
        self.spin_sat = QSpinBox(minimum=0, maximum=255, value=60, specialValueText="Tắt")
        self.chk_norm = QCheckBox("Cân bằng nền (scan sáng không đều)")
        f.addRow("Ngưỡng", self.spin_thr)
        f.addRow("Gộp", self.spin_merge)
        f.addRow("Nhỏ nhất", self.spin_min)
        f.addRow("Bắt màu", self.spin_sat)
        f.addRow(self.chk_norm)
        for s in (self.spin_thr, self.spin_merge, self.spin_min, self.spin_sat):
            s.valueChanged.connect(self._detect_params_changed)
        self.chk_norm.toggled.connect(self._detect_params_changed)
        row = QHBoxLayout()
        for text, fn in (("Chọn hết", "select_all_objects"), ("Đảo chọn", "invert_object_selection"),
                         ("Bỏ chọn", "clear_selection")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, fn=fn: self.view() and getattr(self.view().canvas, fn)())
            row.addWidget(b)
        f.addRow(row)
        lay.addWidget(g)
        return w

    def _annot_panel(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        g = QGroupBox("Chú thích / nội dung")
        f = QFormLayout(g)
        self.btn_ink = ColorButton(QColor(220, 0, 0))
        self.btn_ink.clicked.connect(self._sync_ink)
        self.spin_width = QSpinBox(minimum=1, maximum=30, value=2, suffix=" pt")
        self.spin_width.valueChanged.connect(self._sync_ink)
        self.sl_opacity = QSlider(Qt.Orientation.Horizontal, minimum=10, maximum=100, value=100)
        self.btn_hl = ColorButton(QColor(255, 230, 0))
        f.addRow("Màu nét / chữ", self.btn_ink)
        f.addRow("Độ dày nét", self.spin_width)
        f.addRow("Độ đậm", self.sl_opacity)
        f.addRow("Màu highlight", self.btn_hl)
        lay.addWidget(g)

        g = QGroupBox("Chữ")
        f = QFormLayout(g)
        self.spin_font = QSpinBox(minimum=4, maximum=200, value=14, suffix=" pt")
        self.chk_bold = QCheckBox("Đậm")
        self.cmb_align = QComboBox()
        self.cmb_align.addItems(["Trái", "Giữa", "Phải", "Đều hai bên"])
        f.addRow("Cỡ chữ", self.spin_font)
        f.addRow("Căn lề", self.cmb_align)
        f.addRow(self.chk_bold)
        lay.addWidget(g)

        g = QGroupBox("Ảnh / chữ ký / con dấu")
        f = QFormLayout(g)
        self.lbl_img = QLabel("(chưa chọn — sẽ hỏi khi kéo khung)")
        self.lbl_img.setWordWrap(True)
        b = QPushButton("Chọn ảnh…")
        b.clicked.connect(self._choose_stamp)
        self.cmb_bg = QComboBox()
        self.cmb_bg.addItem("Giữ nguyên", BG_KEEP)
        self.cmb_bg.addItem("Xóa nền (nền → trong suốt)", BG_REMOVE)
        self.cmb_bg.addItem("Hòa trộn với trang (Multiply)", BG_BLEND)
        self.cmb_bg.setToolTip("Xóa nền: làm trong suốt nền giấy/nền xám của ảnh chụp, chữ ký, sơ đồ.\n"
                               "Hòa trộn: nền sáng của ảnh 'tan' vào trang, nét tối giữ nguyên.")
        self.sl_bg = QSlider(Qt.Orientation.Horizontal, minimum=0, maximum=100, value=50)
        self.sl_bg.setToolTip("Mạnh hơn = xóa cả nền tối hơn (có thể làm mờ nét nhạt)")
        self.sl_img_op = QSlider(Qt.Orientation.Horizontal, minimum=10, maximum=100, value=100)
        self.lbl_img_sel = QLabel("")
        self.lbl_img_sel.setWordWrap(True)
        self.lbl_img_sel.setStyleSheet("color: palette(highlight);")
        f.addRow(self.lbl_img)
        f.addRow(b)
        f.addRow("Nền ảnh", self.cmb_bg)
        f.addRow("Mức xóa nền", self.sl_bg)
        f.addRow("Độ đậm ảnh", self.sl_img_op)
        f.addRow(self.lbl_img_sel)
        self._restyle_timer = QTimer(self, singleShot=True, interval=350)
        self._restyle_timer.timeout.connect(self._restyle_selected_image)
        self.cmb_bg.currentIndexChanged.connect(self._img_style_changed)
        self.sl_bg.valueChanged.connect(self._img_style_changed)
        self.sl_img_op.valueChanged.connect(self._img_style_changed)
        self._img_style_changed(schedule=False)
        self.chk_movable = QCheckBox("Di chuyển / đổi cỡ được sau khi chèn")
        self.chk_movable.setChecked(True)
        self.chk_movable.setToolTip("Bỏ chọn để ghi thẳng ảnh vào nội dung trang (không sửa được nữa)")
        f.addRow(self.chk_movable)
        lay.addWidget(g)
        return w

    def _crop_panel(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        g = QGroupBox("Cắt lề trang")
        v = QVBoxLayout(g)
        v.addWidget(QLabel("Kéo khung vùng muốn GIỮ LẠI trên trang."))
        self.rb_crop_cur = QRadioButton("Chỉ trang hiện tại")
        self.rb_crop_sel = QRadioButton("Các trang đang chọn")
        self.rb_crop_all = QRadioButton("Tất cả trang")
        self.rb_crop_cur.setChecked(True)
        for rb in (self.rb_crop_cur, self.rb_crop_sel, self.rb_crop_all):
            v.addWidget(rb)
        b = QPushButton("Bỏ cắt lề (trang đang chọn)")
        b.clicked.connect(self.reset_crop)
        v.addWidget(b)
        lay.addWidget(g)
        return w

    def _build_statusbar(self):
        sb = self.statusBar()
        self.lbl_mode = QLabel()
        self.lbl_sel = QLabel()
        self.lbl_pos = QLabel()
        self.lbl_zoom = QLabel()
        for lbl, mw in ((self.lbl_mode, 220), (self.lbl_sel, 260), (self.lbl_pos, 110), (self.lbl_zoom, 50)):
            lbl.setContentsMargins(8, 0, 8, 0)
            lbl.setMinimumWidth(mw)
            sb.addPermanentWidget(lbl)

    # ================================================================ options logic
    def _fill_changed(self):
        self.btn_fill_color.setEnabled(self.cmb_fill.currentData() == imageops.FILL_COLOR)
        self.settings.setValue("fill_idx", self.cmb_fill.currentIndex())

    def _sync_ink(self):
        v = self.view()
        if v:
            v.canvas.ink_color = QColor(self.btn_ink.color)
            v.canvas.ink_width_pt = float(self.spin_width.value())

    def _choose_stamp(self):
        p, _ = QFileDialog.getOpenFileName(self, "Chọn ảnh / chữ ký", self._last_dir(), dialogs.IMG_FILTER)
        if p:
            with open(p, "rb") as f:
                self.image_data = f.read()
            self.lbl_img.setText(os.path.basename(p))
            self._set_last_dir(p)
            return True
        return False

    def _detect_params(self):
        return imageops.DetectParams(threshold=self.spin_thr.value(), merge=self.spin_merge.value(),
                                     min_area=self.spin_min.value(), color_sat=self.spin_sat.value(),
                                     normalize_bg=self.chk_norm.isChecked())

    def _detect_params_changed(self):
        if self.tool == Tool.DETECT:
            self._detect_timer.start()

    def _run_detection(self):
        v = self.view()
        if not v or v.canvas.img is None:
            return
        with self._busy():
            det = imageops.detect_objects(v.canvas.img, self._detect_params())
        v.canvas.set_detection(det)
        self.statusBar().showMessage(f"Tìm thấy {len(det.objects)} đối tượng", 3000)

    # ================================================================ tools
    def _set_tool(self, tool: Tool):
        self.tool = tool
        self.tool_actions[tool].setChecked(True)
        v = self.view()
        if v:
            v.canvas.set_tool(tool)
            self._sync_ink()
            v.canvas.set_brush_size(self.spin_brush.value())
            if tool == Tool.DETECT and v.canvas.img is not None and v.canvas.detection is None:
                self._run_detection()
        self.stack.setCurrentIndex(0 if tool in ERASE_TOOLS else 1 if tool in ANNOT_TOOLS
                                   else 2 if tool == Tool.CROP else 3)
        self._update_status()

    # ================================================================ tabs / files
    def add_model(self, model: PdfModel) -> DocView:
        v = DocView(model)
        c = v.canvas
        c.selectionChanged.connect(self._update_status)
        c.zoomChanged.connect(lambda z: self.lbl_zoom.setText(f"{z * 100:.0f}%"))
        c.cursorMoved.connect(lambda x, y: self.lbl_pos.setText(f"x {x}, y {y}"))
        c.brushSizeChanged.connect(self.spin_brush.setValue)
        c.shapeDrawn.connect(lambda t, p, v=v: self.on_shape(v, t, p))
        c.annotMoved.connect(lambda x, dx, dy, v=v: self.on_annot_moved(v, x, dx, dy))
        c.annotResized.connect(lambda x, r, v=v: self.on_annot_resized(v, x, r))
        c.annotSelected.connect(lambda x, v=v: self._on_annot_selected(v, x))
        c.annotActivated.connect(lambda x, v=v: self.on_annot_activated(v, x))
        v.pageChanged.connect(lambda i, v=v: self._page_changed(v, i))
        v.edited.connect(self._update_ui)
        v.thumbs.customContextMenuRequested.connect(lambda pos, v=v: self._thumb_menu(v, pos))
        idx = self.tabs.addTab(v, model.title)
        self.tabs.setCurrentIndex(idx)
        v.show_page(0)
        self._set_tool(self.tool)
        self._update_ui()
        return v

    def _tab_changed(self, _):
        v = self.view()
        if v:
            self._set_tool(self.tool)
        self._update_ui()

    def open_dialog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Mở PDF hoặc ảnh", self._last_dir(), ALL_FILTER)
        self.open_paths(paths)

    def open_paths(self, paths):
        imgs = [p for p in paths if convert.is_image(p)]
        for p in paths:
            if p.lower().endswith(".pdf") or (not convert.is_image(p) and os.path.isfile(p)):
                self.open_file(p)
        if imgs:
            with self._busy():
                doc = convert.images_to_pdf(imgs)
            self._new_doc(doc, os.path.splitext(os.path.basename(imgs[0]))[0] + ".pdf")

    def open_file(self, path: str) -> bool:
        for k in range(self.tabs.count()):
            w = self.tabs.widget(k)
            if isinstance(w, DocView) and w.model.path and os.path.abspath(w.model.path) == os.path.abspath(path):
                self.tabs.setCurrentIndex(k)
                return True
        password = None
        while True:
            try:
                with self._busy():
                    model = PdfModel.open(path, password)
                break
            except PermissionError:
                password, ok = QInputDialog.getText(self, "PDF có mật khẩu", f"Mật khẩu cho {os.path.basename(path)}:",
                                                    QLineEdit.EchoMode.Password)
                if not ok:
                    return False
            except Exception as e:  # noqa: BLE001
                self._error(f"Không mở được file:\n{e}")
                return False
        self._set_last_dir(path)
        self.add_model(model)
        return True

    def _new_doc(self, doc, title):
        self._untitled += 1
        m = PdfModel.from_document(doc, title)
        m.version = 1          # unsaved new document
        self.add_model(m)

    def close_tab(self, idx) -> bool:
        w = self.tabs.widget(idx)
        if not isinstance(w, DocView):
            return True
        self.tabs.setCurrentIndex(idx)
        if not self._maybe_save(w):
            return False
        self.tabs.removeTab(idx)
        w.model.close()
        w.deleteLater()
        self._update_ui()
        return True

    def _maybe_save(self, v: DocView) -> bool:
        if not v.model.modified:
            return True
        r = QMessageBox.question(self, APP_NAME, f"“{v.model.title}” có thay đổi chưa lưu. Lưu lại?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                                 | QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.save()
        return r == QMessageBox.StandardButton.Discard

    def closeEvent(self, e):
        while self.tabs.count():
            if not self.close_tab(self.tabs.count() - 1):
                e.ignore()
                return
        e.accept()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        self.open_paths([p for p in paths if p.lower().endswith(".pdf") or convert.is_image(p)])

    def save(self) -> bool:
        m = self.model()
        if not m:
            return False
        if not m.path:
            return self.save_as()
        return self._save_to(m.path)

    def save_as(self) -> bool:
        m = self.model()
        if not m:
            return False
        base = os.path.splitext(m.path)[0] + "_edited.pdf" if m.path else os.path.join(self._last_dir(), m.title)
        path, _ = QFileDialog.getSaveFileName(self, "Lưu PDF", base, dialogs.PDF_FILTER)
        if not path:
            return False
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        return self._save_to(path)

    def _save_to(self, path) -> bool:
        m = self.model()
        try:
            with self._busy():
                m.save(path)
        except Exception as e:  # noqa: BLE001
            self._error(f"Lưu thất bại:\n{e}")
            return False
        self._set_last_dir(path)
        self.statusBar().showMessage(f"Đã lưu: {path}", 5000)
        self._update_ui()
        return True

    # ================================================================ conversions
    def create_from_images(self):
        d = dialogs.FileListDialog("Tạo PDF từ ảnh", dialogs.IMG_FILTER, self._last_dir(), self,
                                   with_page_size=True)
        if d.exec() != d.DialogCode.Accepted:
            return
        paths = d.paths()
        dlg, cb = self._progress("Đang tạo PDF…", len(paths))
        try:
            doc = convert.images_to_pdf(paths, d.cmb_size.currentData(), d.spin_margin.value(), progress=cb)
        except Exception as e:  # noqa: BLE001
            dlg.close()
            return self._error(e)
        dlg.close()
        self._set_last_dir(paths[0])
        self._new_doc(doc, os.path.splitext(os.path.basename(paths[0]))[0] + ".pdf")

    def merge_files(self):
        initial = []
        m = self.model()
        if m and m.path:
            initial = [m.path]
        d = dialogs.FileListDialog("Gộp nhiều file thành một PDF", ALL_FILTER, self._last_dir(), self,
                                   ok_text="Gộp", initial=initial)
        if d.exec() != d.DialogCode.Accepted:
            return
        paths = d.paths()
        dlg, cb = self._progress("Đang gộp…", len(paths))
        try:
            doc = convert.merge(paths, progress=cb)
        except Exception as e:  # noqa: BLE001
            dlg.close()
            return self._error(e)
        dlg.close()
        self._new_doc(doc, "Gop.pdf")

    def export_images(self):
        v = self.view()
        if not v:
            return
        out = os.path.join(self._last_dir(), os.path.splitext(v.model.title)[0] + "_images")
        d = dialogs.ExportImagesDialog(v.model.page_count, v.cur, v.selected_pages(), out, self)
        if d.exec() != d.DialogCode.Accepted:
            return
        pages = d.range.pages()
        dlg, cb = self._progress("Đang xuất ảnh…", len(pages))
        try:
            files = convert.export_images(v.model.doc, pages, d.dir_edit.text(),
                                          os.path.splitext(v.model.title)[0], d.cmb_fmt.currentText(),
                                          d.spin_dpi.value(), d.spin_q.value(), progress=cb)
        except Exception as e:  # noqa: BLE001
            dlg.close()
            return self._error(e)
        dlg.close()
        QMessageBox.information(self, APP_NAME, f"Đã xuất {len(files)} ảnh vào:\n{d.dir_edit.text()}")

    def split_file(self):
        v = self.view()
        if not v:
            return
        d = dialogs.SplitDialog(v.model.page_count, self._last_dir(), self)
        if d.exec() != d.DialogCode.Accepted:
            return
        groups = d.groups()
        dlg, cb = self._progress("Đang tách…", len(groups))
        try:
            files = convert.split(v.model.doc, groups, d.dir_edit.text(),
                                  os.path.splitext(v.model.title)[0], progress=cb)
        except Exception as e:  # noqa: BLE001
            dlg.close()
            return self._error(e)
        dlg.close()
        QMessageBox.information(self, APP_NAME, f"Đã tạo {len(files)} file trong:\n{d.dir_edit.text()}")

    def extract_pages(self):
        v = self.view()
        if not v:
            return
        pages = v.selected_pages()
        base = os.path.join(self._last_dir(), os.path.splitext(v.model.title)[0] + "_trich.pdf")
        path, _ = QFileDialog.getSaveFileName(self, f"Trích {len(pages)} trang", base, dialogs.PDF_FILTER)
        if not path:
            return
        try:
            v.model.extract(pages).save(path, garbage=3, deflate=True)
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        self.statusBar().showMessage(f"Đã trích {len(pages)} trang → {path}", 5000)

    def security(self):
        m = self.model()
        if not m:
            return
        d = dialogs.SecurityDialog(m.security, self)
        if d.exec() == d.DialogCode.Accepted:
            m.security = d.result_security()
            m.version += 1     # needs saving
            self._update_ui()
            self.statusBar().showMessage("Thiết lập bảo mật sẽ áp dụng khi lưu file", 5000)

    # ================================================================ page ops
    def _apply(self, fn, structure=False, pages=None, goto=None, msg=None):
        v = self.view()
        if not v:
            return None
        try:
            with self._busy():
                res = fn(v)
        except Exception as e:  # noqa: BLE001
            self._error(e)
            return None
        v.after_edit(structure=structure, pages=pages if pages is not None else [v.cur], goto=goto)
        if msg:
            self.statusBar().showMessage(msg(res) if callable(msg) else msg, 5000)
        return res

    def insert_blank(self):
        v = self.view()
        if v:
            self._apply(lambda v: v.model.insert_blank(v.cur + 1), structure=True, goto=v.cur + 1)

    def insert_pdf(self):
        v = self.view()
        if not v:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Chọn file để chèn", self._last_dir(), dialogs.PDF_FILTER)
        if not path:
            return
        import pymupdf
        try:
            src = pymupdf.open(path)
            n_src = src.page_count
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        password = None
        if src.needs_pass:
            password, ok = QInputDialog.getText(self, "PDF có mật khẩu", "Mật khẩu:", QLineEdit.EchoMode.Password)
            if not ok:
                return
        d = dialogs.InsertPagesDialog(path, n_src, v.model.page_count, v.cur, self)
        if d.exec() != d.DialogCode.Accepted:
            return
        at = d.position()
        self._set_last_dir(path)
        self._apply(lambda v: v.model.insert_pdf_pages(at, path, d.pages(), password), structure=True,
                    goto=at, msg=lambda n: f"Đã chèn {n} trang")

    def insert_image_here(self):
        """Pick an image and drop it on the middle of the visible part of the page."""
        v = self.view()
        if not v or v.canvas.img is None or not self._choose_stamp():
            return
        c = v.canvas
        h, w = c.img.shape[:2]
        vis = c.mapToScene(c.viewport().rect()).boundingRect()
        cx = min(max(vis.center().x(), 0), w)
        cy = min(max(vis.center().y(), 0), h)
        self._place_image(v, centre=(cx, cy), width_px=0.4 * min(w, vis.width() if vis.width() > 0 else w))

    def _place_image(self, v, rect=None, centre=None, width_px=None):
        """Insert self.image_data on the current page, then select it for move/resize."""
        from PIL import Image
        import io
        z = v.canvas.zoom_factor
        if rect is None:
            iw, ih = Image.open(io.BytesIO(self.image_data)).size
            ww, hh = width_px, width_px * ih / max(1, iw)
            cx, cy = centre
            rect = (cx - ww / 2, cy - hh / 2, cx + ww / 2, cy + hh / 2)
        try:
            with self._busy():
                xref = v.model.add_image(v.cur, rect, z, self.image_data, self.cmb_bg.currentData(),
                                         self.sl_img_op.value() / 100, movable=self.chk_movable.isChecked(),
                                         strength=self.sl_bg.value())
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        v.after_edit(pages=[v.cur])
        if xref is not None:
            self._set_tool(Tool.SELECT)
            v.canvas.select_annot(xref)
            self.statusBar().showMessage("Đã chèn ảnh — kéo để di chuyển, kéo ô vuông ở góc để đổi kích thước "
                                         "(giữ Shift: đổi tự do), Del để xóa", 12000)

    def insert_images(self):
        v = self.view()
        if not v:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "Chọn ảnh", self._last_dir(), dialogs.IMG_FILTER)
        if not paths:
            return
        d = dialogs.ImagePlacementDialog(v.model.page_count, v.cur, self)
        if d.exec() != d.DialogCode.Accepted:
            return
        at = d.cmb_pos.currentData()
        self._set_last_dir(paths[0])
        self._apply(lambda v: v.model.insert_images(at, paths, d.cmb_size.currentData(), d.spin_margin.value()),
                    structure=True, goto=at, msg=lambda n: f"Đã chèn {n} trang ảnh")

    def duplicate_page(self):
        v = self.view()
        if v:
            self._apply(lambda v: v.model.duplicate_page(v.cur), structure=True, goto=v.cur + 1)

    def rotate(self, delta):
        v = self.view()
        if v:
            pages = v.selected_pages()
            self._apply(lambda v: v.model.rotate_pages(pages, delta), pages=pages)

    def delete_pages(self):
        v = self.view()
        if not v:
            return
        pages = v.selected_pages()
        if QMessageBox.question(self, APP_NAME, f"Xóa {len(pages)} trang: "
                                f"{', '.join(str(p + 1) for p in pages[:15])}{'…' if len(pages) > 15 else ''}?"
                                ) != QMessageBox.StandardButton.Yes:
            return
        self._apply(lambda v: v.model.delete_pages(pages), structure=True, goto=min(pages))

    def move_pages(self, d):
        v = self.view()
        if not v:
            return
        pages = v.selected_pages()
        n = v.model.page_count
        order = list(range(n))
        if d < 0 and pages[0] == 0 or d > 0 and pages[-1] == n - 1:
            return
        for p in (pages if d < 0 else reversed(pages)):
            k = order.index(p)
            order[k], order[k + d] = order[k + d], order[k]
        self._apply(lambda v: v.model.reorder(order), structure=True, goto=order.index(v.cur))
        for p in pages:
            v.thumbs.item(order.index(p)).setSelected(True)

    def reset_crop(self):
        v = self.view()
        if v:
            pages = v.selected_pages()
            self._apply(lambda v: v.model.reset_crop(pages), pages=pages)

    def _thumb_menu(self, v, pos):
        it = v.thumbs.itemAt(pos)
        if it is not None and not it.isSelected():
            v.thumbs.setCurrentItem(it)
        menu = QMenu(self)
        for a in self.page_menu_actions + [None, self.a_export]:
            menu.addSeparator() if a is None else menu.addAction(a)
        menu.exec(v.thumbs.mapToGlobal(pos))

    # ================================================================ tools menu
    def _scope(self, title, extra=None, default="current"):
        v = self.view()
        d = dialogs.ScopeDialog(title, v.model.page_count, v.cur, v.selected_pages(), self, extra, default)
        return d.range.pages() if d.exec() == d.DialogCode.Accepted else None

    def deskew(self):
        v = self.view()
        if not v:
            return
        pages = self._scope("Làm thẳng trang scan", default="all")
        if pages is None:
            return
        res = self._apply(lambda v: v.model.deskew(pages), pages=pages)
        if res is not None:
            QMessageBox.information(self, APP_NAME, "Không có trang nào bị nghiêng (hoặc không phải trang scan)."
                                    if not res else "Đã làm thẳng:\n" + "\n".join(
                                        f"Trang {i + 1}: {a:+.2f}°" for i, a in sorted(res.items())))

    def enhance(self, mode):
        v = self.view()
        if not v:
            return
        pages = self._scope("Làm rõ ảnh scan")
        if pages is None:
            return
        res = self._apply(lambda v: v.model.enhance(pages, mode), pages=pages)
        if res is not None and not res:
            QMessageBox.information(self, APP_NAME, "Các trang đã chọn không phải trang ảnh scan.")

    def ocr(self):
        v = self.view()
        if not v:
            return
        if not convert.tesseract_path():
            QMessageBox.warning(self, "OCR", "Chưa cài Tesseract. Trên Ubuntu chạy:\n\n"
                                "sudo apt install tesseract-ocr tesseract-ocr-vie")
            return
        d = dialogs.OcrDialog(v.model.page_count, v.cur, v.selected_pages(), convert.tesseract_langs(), self)
        if d.exec() != d.DialogCode.Accepted:
            return
        pages = d.range.pages()
        dlg, cb = self._progress("Đang nhận dạng chữ…", len(pages))
        try:
            res = v.model.ocr(pages, d.lang(), d.spin_dpi.value(), d.chk_skip.isChecked(), progress=cb)
        except Exception as e:  # noqa: BLE001
            dlg.close()
            return self._error(e, "OCR")
        dlg.close()
        v.after_edit(pages=pages)
        n = sum(res.values())
        QMessageBox.information(self, "OCR", f"Đã nhận dạng {len(res)} trang, {n} từ.\n"
                                "Giờ có thể tìm kiếm / copy chữ trong PDF.")

    def compress(self):
        v = self.view()
        if not v:
            return
        with self._busy():
            before = v.model.estimated_size()
        d = dialogs.CompressDialog(before, self)
        if d.exec() != d.DialogCode.Accepted:
            return
        ok = self._apply(lambda v: v.model.compress(d.spin_dpi.value(), d.spin_q.value(),
                                                    d.chk_gray.isChecked()) or True, pages=None)
        if not ok:
            return
        with self._busy():
            after = v.model.estimated_size()
        QMessageBox.information(self, APP_NAME, f"Dung lượng ước tính: {before / 1e6:.2f} MB → {after / 1e6:.2f} MB"
                                f" ({(1 - after / max(1, before)) * 100:.0f}% nhỏ hơn).\nNhớ Lưu để ghi ra file.")

    def watermark(self):
        v = self.view()
        if not v:
            return
        d = dialogs.WatermarkDialog(v.model.page_count, v.cur, v.selected_pages(), self._last_dir(), self)
        if d.exec() != d.DialogCode.Accepted:
            return
        pages = d.range.pages()
        img = None
        if d.rb_img.isChecked():
            with open(d.img_path.text(), "rb") as f:
                img = f.read()
        self._apply(lambda v: v.model.watermark(
            pages, text=d.edit_text.text() if d.rb_text.isChecked() else None, image=img,
            fontsize=d.spin_size.value(), color=d.color.rgb(), opacity=d.sl_op.value() / 100,
            angle=d.spin_angle.value(), scale=d.spin_scale.value() / 100, overlay=d.chk_front.isChecked()),
            pages=pages)

    def page_numbers(self):
        v = self.view()
        if not v:
            return
        d = dialogs.PageNumbersDialog(v.model.page_count, v.cur, v.selected_pages(), self)
        if d.exec() != d.DialogCode.Accepted:
            return
        pages = d.range.pages()
        self._apply(lambda v: v.model.page_numbers(
            pages, d.cmb_fmt.currentText(), d.cmb_pos.currentData(), d.spin_size.value(),
            d.spin_margin.value(), d.spin_start.value(), d.color.rgb()), pages=pages)

    # ================================================================ canvas actions
    def on_shape(self, v: DocView, tool: Tool, payload):
        m, i, z = v.model, v.cur, v.canvas.zoom_factor
        ink = self.btn_ink.rgb()
        width = float(self.spin_width.value())
        op = self.sl_opacity.value() / 100
        try:
            if tool == Tool.TEXT:
                text, ok = QInputDialog.getMultiLineText(self, "Thêm chữ", "Nội dung:")
                if not ok or not text.strip():
                    return
                with self._busy():
                    m.add_text(i, payload, z, text, self.spin_font.value(), ink, self.chk_bold.isChecked(),
                               self.cmb_align.currentIndex(), op)
            elif tool == Tool.IMAGE:
                if self.image_data is None and not self._choose_stamp():
                    return
                x0, y0, x1, y1 = payload
                if x1 - x0 < 5:
                    w = 0.35 * v.canvas.img.shape[1]
                    self._place_image(v, centre=(x0, y0), width_px=w)
                else:
                    self._place_image(v, rect=(x0, y0, x1, y1))
                return
            elif tool == Tool.PEN:
                m.add_ink(i, [payload], z, ink, width, op)
            elif tool == Tool.HIGHLIGHT:
                m.add_highlight(i, payload, z, self.btn_hl.rgb(), min(op, 0.6) if op < 1 else 0.5)
            elif tool in (Tool.BOX, Tool.ELLIPSE):
                x0, y0, x1, y1 = payload
                m.add_shape(i, "rect" if tool == Tool.BOX else "ellipse", (x0, y0), (x1, y1), z, ink, width, op)
            elif tool == Tool.ARROW:
                m.add_shape(i, "arrow", payload[0], payload[1], z, ink, width, op)
            elif tool == Tool.NOTE:
                text, ok = QInputDialog.getMultiLineText(self, "Ghi chú", "Nội dung ghi chú:")
                if not ok:
                    return
                m.add_note(i, payload, z, text)
            elif tool == Tool.CROP:
                pages = (list(range(m.page_count)) if self.rb_crop_all.isChecked()
                         else v.selected_pages() if self.rb_crop_sel.isChecked() else [i])
                with self._busy():
                    m.crop(pages, payload, z, i)
                v.after_edit(pages=pages)
                return
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        v.after_edit(pages=[i])

    # ---- style of the selected image (background / blend / opacity)
    def _selected_image(self):
        v = self.view()
        if not v or self.tool != Tool.SELECT or v.canvas.annot_sel is None:
            return None, None
        x = v.canvas.annot_sel
        return (v, x) if v.canvas._annot_type(x) == "Stamp" else (None, None)

    def _on_annot_selected(self, v, xref):
        if v is not self.view():
            return
        _, x = self._selected_image()
        if x is None:
            self.lbl_img_sel.setText("")
            return
        st = v.model.image_style(x)
        if st:
            for wdg in (self.cmb_bg, self.sl_bg, self.sl_img_op):
                wdg.blockSignals(True)
            self.cmb_bg.setCurrentIndex(max(0, self.cmb_bg.findData(st["bg"])))
            self.sl_bg.setValue(int(st["strength"]))
            self.sl_img_op.setValue(int(round(st["opacity"] * 100)))
            for wdg in (self.cmb_bg, self.sl_bg, self.sl_img_op):
                wdg.blockSignals(False)
            self.sl_bg.setEnabled(self.cmb_bg.currentData() == BG_REMOVE)
        self.lbl_img_sel.setText("Đang chọn 1 ảnh — đổi “Nền ảnh / Mức xóa nền / Độ đậm ảnh” sẽ áp dụng ngay.")

    def _img_style_changed(self, *_, schedule=True):
        self.sl_bg.setEnabled(self.cmb_bg.currentData() == BG_REMOVE)
        if schedule and self._selected_image()[1] is not None:
            self._restyle_timer.start()

    def _restyle_selected_image(self):
        v, x = self._selected_image()
        if x is None:
            return
        try:
            with self._busy():
                new = v.model.restyle_image(v.cur, x, self.cmb_bg.currentData(), self.sl_img_op.value() / 100,
                                            self.sl_bg.value())
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        v.after_edit(pages=[v.cur])
        v.canvas.select_annot(new)

    def on_annot_resized(self, v, xref, rect):
        try:
            v.model.resize_annot(v.cur, xref, rect, v.canvas.zoom_factor)
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        v.after_edit(pages=[v.cur])

    def on_annot_moved(self, v, xref, dx, dy):
        try:
            v.model.move_annot(v.cur, xref, dx, dy, v.canvas.zoom_factor)
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        v.after_edit(pages=[v.cur])

    def on_annot_activated(self, v, xref):
        m = v.model
        old = m.annot_content(v.cur, xref)
        text, ok = QInputDialog.getMultiLineText(self, "Sửa nội dung chú thích", "Nội dung:", old)
        if ok and text != old:
            m.set_annot_content(v.cur, xref, text)
            v.after_edit(pages=[v.cur])

    def delete_key(self):
        v = self.view()
        if not v:
            return
        if self.tool == Tool.SELECT and v.canvas.annot_sel is not None:
            try:
                v.model.delete_annot(v.cur, v.canvas.annot_sel)
            except Exception as e:  # noqa: BLE001
                return self._error(e)
            v.canvas.select_annot(None)
            v.after_edit(pages=[v.cur])
        elif self.tool in ERASE_TOOLS:
            self.erase_selection()

    def erase_selection(self):
        v = self.view()
        if not v or v.canvas.img is None:
            return
        mask = v.canvas.erase_mask(self.cmb_shape.currentData(), self.spin_pad.value())
        if mask is None or not mask.any():
            self.statusBar().showMessage("Chưa chọn vùng / đối tượng nào để xóa", 3000)
            return
        try:
            with self._busy():
                v.model.erase(v.cur, mask, v.canvas.zoom_factor, self.cmb_fill.currentData(),
                              self.btn_fill_color.rgb(), render=v.canvas.img)
        except Exception as e:  # noqa: BLE001
            return self._error(e)
        v.after_edit(pages=[v.cur])
        if self.tool == Tool.DETECT:
            self._run_detection()

    def clear_selection(self):
        v = self.view()
        if v:
            v.canvas.clear_selection()
            v.canvas.select_annot(None)

    def undo(self):
        v = self.view()
        if v and v.model.undo():
            v.after_edit(structure=True)

    def redo(self):
        v = self.view()
        if v and v.model.redo():
            v.after_edit(structure=True)

    def goto_rel(self, d):
        v = self.view()
        if v:
            v.show_page(v.cur + d)

    # ================================================================ status
    def _page_changed(self, v, i):
        if v is not self.view():
            return
        if self.tool == Tool.DETECT:
            self._run_detection()
        self._update_ui()

    def _update_ui(self):
        v = self.view()
        has = v is not None
        for a in self.doc_actions:
            a.setEnabled(has)
        self.a_undo.setEnabled(has and v.model.can_undo)
        self.a_redo.setEnabled(has and v.model.can_redo)
        self.a_prev.setEnabled(has and v.cur > 0)
        self.a_next.setEnabled(has and v.cur < v.model.page_count - 1)
        self.page_box.blockSignals(True)
        self.page_box.setMaximum(max(1, v.model.page_count) if has else 1)
        self.page_box.setValue(v.cur + 1 if has else 1)
        self.page_box.blockSignals(False)
        self.lbl_pages.setText(f" / {v.model.page_count} " if has else " / 0 ")
        for k in range(self.tabs.count()):
            w = self.tabs.widget(k)
            if isinstance(w, DocView):
                self.tabs.setTabText(k, ("● " if w.model.modified else "") + w.model.title)
                self.tabs.setTabToolTip(k, w.model.path or "Chưa lưu")
        self.setWindowTitle(f"{('* ' if v.model.modified else '')}{v.model.title} — {APP_NAME}" if has else APP_NAME)
        self._update_status()

    def _update_status(self):
        v = self.view()
        if not v or v.cur < 0:
            self.lbl_mode.setText("")
            self.lbl_sel.setText("")
            self.lbl_mode_hint.setText("")
            return
        self.lbl_sel.setText(f"Chọn: {v.canvas.selection_summary()}")
        inf = v.model.info(v.cur)
        if inf.kind == KIND_NATIVE:
            w, h = inf.img_size
            self.lbl_mode.setText(f"Trang scan {w}×{h} ({inf.ext.upper()})")
            self.lbl_mode_hint.setText("Trang ảnh scan: sửa trực tiếp ảnh gốc, giữ nguyên độ phân giải. "
                                       "Chữ/logo/watermark nằm trong vùng xóa cũng bị xóa.")
        else:
            self.lbl_mode.setText("Trang PDF thường (vector)")
            self.lbl_mode_hint.setText("Trang vector: xóa bằng redaction thật (chữ, hình, ảnh trong vùng bị loại "
                                       "bỏ khỏi file), lấp bằng màu. Inpaint ≈ màu nền.")
