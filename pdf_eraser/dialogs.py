"""Dialogs for the document-level tools."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QColorDialog, QComboBox,
                               QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QRadioButton, QSlider,
                               QSpinBox, QVBoxLayout, QWidget)

from . import convert

IMG_FILTER = "Ảnh (*.png *.jpg *.jpeg *.tif *.tiff *.bmp *.webp *.gif)"
PDF_FILTER = "PDF (*.pdf)"


# ---------------------------------------------------------------- helpers
class ColorButton(QPushButton):
    def __init__(self, color=QColor(0, 0, 0), parent=None):
        super().__init__(parent)
        self.color = QColor(color)
        self.clicked.connect(self._pick)
        self._paint()

    def _paint(self):
        c = self.color
        self.setText(c.name())
        self.setStyleSheet(f"background:{c.name()}; color:{'black' if c.lightness() > 128 else 'white'};")

    def _pick(self):
        c = QColorDialog.getColor(self.color, self, "Chọn màu")
        if c.isValid():
            self.set_color(c)

    def set_color(self, c):
        self.color = QColor(c)
        self._paint()

    def rgb(self):
        return (self.color.red(), self.color.green(), self.color.blue())


class PageRange(QWidget):
    """All / current / selected / custom ('1-3, 5') page chooser."""

    def __init__(self, page_count: int, current: int, selected: list[int], parent=None,
                 default="all"):
        super().__init__(parent)
        self.n, self.cur, self.sel = page_count, current, selected
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.cmb = QComboBox()
        self.cmb.addItem("Tất cả trang", "all")
        self.cmb.addItem(f"Trang hiện tại ({current + 1})", "current")
        if len(selected) > 1:
            self.cmb.addItem(f"Các trang đang chọn ({len(selected)})", "selected")
        self.cmb.addItem("Tùy chọn…", "custom")
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("vd: 1-3, 5, 8-")
        self.edit.setEnabled(False)
        self.cmb.currentIndexChanged.connect(lambda: self.edit.setEnabled(self.cmb.currentData() == "custom"))
        idx = self.cmb.findData(default)
        if idx >= 0:
            self.cmb.setCurrentIndex(idx)
        lay.addWidget(self.cmb)
        lay.addWidget(self.edit, 1)

    def pages(self) -> list[int]:
        mode = self.cmb.currentData()
        if mode == "all":
            return list(range(self.n))
        if mode == "current":
            return [self.cur]
        if mode == "selected":
            return sorted(self.sel)
        groups = convert.parse_ranges(self.edit.text(), self.n)
        out = []
        for g in groups:
            out.extend(i for i in g if i not in out)
        return out


class _Base(QDialog):
    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.lay = QVBoxLayout(self)
        self.form = QFormLayout()
        self.lay.addLayout(self.form)

    def add_buttons(self, ok_text="OK"):
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText("Hủy")
        bb.accepted.connect(self._try_accept)
        bb.rejected.connect(self.reject)
        self.lay.addWidget(bb)

    def validate(self):
        return None

    def _try_accept(self):
        try:
            err = self.validate()
        except ValueError as e:
            err = str(e)
        if err:
            QMessageBox.warning(self, self.windowTitle(), err)
            return
        self.accept()


def _dir_row(default_dir):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    edit = QLineEdit(default_dir)
    btn = QPushButton("…")
    btn.setFixedWidth(32)

    def pick():
        d = QFileDialog.getExistingDirectory(w, "Chọn thư mục", edit.text())
        if d:
            edit.setText(d)
    btn.clicked.connect(pick)
    h.addWidget(edit, 1)
    h.addWidget(btn)
    return w, edit


# ---------------------------------------------------------------- file list
class FileListDialog(_Base):
    """Ordered list of input files (images and/or PDFs) with add/remove/reorder."""

    def __init__(self, title, filters, start_dir, parent=None, with_page_size=False, ok_text="Tạo PDF",
                 initial=None):
        super().__init__(title, parent)
        self.filters, self.start_dir = filters, start_dir
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setMinimumSize(520, 280)
        self.setAcceptDrops(True)
        row = QHBoxLayout()
        for text, slot in (("Thêm file…", self._add), ("Xóa", self._remove), ("▲", lambda: self._move(-1)),
                           ("▼", lambda: self._move(1)), ("Sắp xếp A→Z", self._sort)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        self.lay.insertWidget(0, QLabel("Kéo-thả file vào đây hoặc bấm “Thêm file…”. Kéo để đổi thứ tự."))
        self.lay.insertWidget(1, self.list)
        self.lay.insertLayout(2, row)
        self.cmb_size = self.spin_margin = None
        if with_page_size:
            self.cmb_size = QComboBox()
            for text, key in (("Vừa khít ảnh", "fit"), ("A4", "A4"), ("A5", "A5"), ("Letter", "Letter")):
                self.cmb_size.addItem(text, key)
            self.spin_margin = QSpinBox(minimum=0, maximum=50, value=0, suffix=" mm")
            self.form.addRow("Khổ trang", self.cmb_size)
            self.form.addRow("Lề", self.spin_margin)
        for p in initial or []:
            self._append(p)
        self.add_buttons(ok_text)

    def _append(self, path):
        it = QListWidgetItem(os.path.basename(path))
        it.setData(Qt.ItemDataRole.UserRole, path)
        it.setToolTip(path)
        self.list.addItem(it)

    def _add(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Chọn file", self.start_dir, self.filters)
        for p in paths:
            self._append(p)
        if paths:
            self.start_dir = os.path.dirname(paths[0])

    def _remove(self):
        for it in self.list.selectedItems():
            self.list.takeItem(self.list.row(it))

    def _move(self, d):
        rows = sorted((self.list.row(it) for it in self.list.selectedItems()), reverse=d > 0)
        for r in rows:
            nr = r + d
            if 0 <= nr < self.list.count():
                it = self.list.takeItem(r)
                self.list.insertItem(nr, it)
                it.setSelected(True)

    def _sort(self):
        self.list.sortItems()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p and (convert.is_image(p) or p.lower().endswith(".pdf")):
                self._append(p)

    def paths(self) -> list[str]:
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]

    def validate(self):
        return None if self.paths() else "Chưa có file nào"


# ---------------------------------------------------------------- export images
class ExportImagesDialog(_Base):
    def __init__(self, n, cur, sel, out_dir, parent=None):
        super().__init__("Xuất trang thành ảnh", parent)
        self.range = PageRange(n, cur, sel)
        self.cmb_fmt = QComboBox()
        self.cmb_fmt.addItems(["png", "jpg"])
        self.spin_dpi = QSpinBox(minimum=50, maximum=600, value=200, singleStep=50, suffix=" DPI")
        self.spin_q = QSpinBox(minimum=30, maximum=100, value=90)
        row, self.dir_edit = _dir_row(out_dir)
        self.form.addRow("Trang", self.range)
        self.form.addRow("Định dạng", self.cmb_fmt)
        self.form.addRow("Độ phân giải", self.spin_dpi)
        self.form.addRow("Chất lượng JPEG", self.spin_q)
        self.form.addRow("Thư mục lưu", row)
        self.add_buttons("Xuất")

    def validate(self):
        self.range.pages()
        return None if self.dir_edit.text().strip() else "Chưa chọn thư mục"


# ---------------------------------------------------------------- split
class SplitDialog(_Base):
    def __init__(self, n, out_dir, parent=None):
        super().__init__("Tách file PDF", parent)
        self.n = n
        self.rb_each = QRadioButton("Mỗi trang một file")
        self.rb_every = QRadioButton("Mỗi")
        self.rb_ranges = QRadioButton("Theo khoảng trang")
        self.rb_every.setChecked(True)
        g = QButtonGroup(self)
        for rb in (self.rb_each, self.rb_every, self.rb_ranges):
            g.addButton(rb)
        self.spin_n = QSpinBox(minimum=1, maximum=max(1, n), value=min(2, max(1, n)), suffix=" trang / file")
        self.edit_ranges = QLineEdit()
        self.edit_ranges.setPlaceholderText("vd: 1-3, 4-6, 7-  (mỗi khoảng thành 1 file)")
        r1 = QHBoxLayout()
        r1.addWidget(self.rb_every)
        r1.addWidget(self.spin_n)
        r1.addStretch()
        self.form.addRow(self.rb_each)
        self.form.addRow(r1)
        self.form.addRow(self.rb_ranges, self.edit_ranges)
        row, self.dir_edit = _dir_row(out_dir)
        self.form.addRow("Thư mục lưu", row)
        self.add_buttons("Tách")

    def groups(self) -> list[list[int]]:
        if self.rb_each.isChecked():
            return [[i] for i in range(self.n)]
        if self.rb_every.isChecked():
            k = self.spin_n.value()
            return [list(range(s, min(self.n, s + k))) for s in range(0, self.n, k)]
        return convert.parse_ranges(self.edit_ranges.text(), self.n)

    def validate(self):
        self.groups()
        return None if self.dir_edit.text().strip() else "Chưa chọn thư mục"


# ---------------------------------------------------------------- compress
class CompressDialog(_Base):
    PRESETS = [("Nhẹ nhất (in thường) — 100 DPI, JPEG 60", 100, 60),
               ("Cân bằng — 150 DPI, JPEG 75", 150, 75),
               ("Chất lượng cao — 200 DPI, JPEG 85", 200, 85),
               ("Tùy chỉnh", 0, 0)]

    def __init__(self, current_size, parent=None):
        super().__init__("Nén giảm dung lượng", parent)
        self.cmb = QComboBox()
        for text, *_ in self.PRESETS:
            self.cmb.addItem(text)
        self.cmb.setCurrentIndex(1)
        self.spin_dpi = QSpinBox(minimum=50, maximum=600, value=150, singleStep=25, suffix=" DPI")
        self.spin_q = QSpinBox(minimum=20, maximum=95, value=75)
        self.chk_gray = QCheckBox("Chuyển ảnh sang thang xám")
        self.cmb.currentIndexChanged.connect(self._preset)
        self.form.addRow(QLabel(f"Dung lượng hiện tại ≈ {current_size / 1e6:.2f} MB"))
        self.form.addRow("Mức nén", self.cmb)
        self.form.addRow("Độ phân giải ảnh tối đa", self.spin_dpi)
        self.form.addRow("Chất lượng JPEG", self.spin_q)
        self.form.addRow(self.chk_gray)
        self.add_buttons("Nén")

    def _preset(self, i):
        _, dpi, q = self.PRESETS[i]
        if dpi:
            self.spin_dpi.setValue(dpi)
            self.spin_q.setValue(q)


# ---------------------------------------------------------------- OCR
class OcrDialog(_Base):
    def __init__(self, n, cur, sel, langs, parent=None):
        super().__init__("Nhận dạng chữ (OCR)", parent)
        self.range = PageRange(n, cur, sel)
        self.lang_box = QWidget()
        lb = QHBoxLayout(self.lang_box)
        lb.setContentsMargins(0, 0, 0, 0)
        self.lang_checks = {}
        for code, name in (("vie", "Tiếng Việt"), ("eng", "English")):
            cb = QCheckBox(name)
            cb.setChecked(code in langs)
            cb.setEnabled(code in langs)
            self.lang_checks[code] = cb
            lb.addWidget(cb)
        self.edit_other = QLineEdit()
        self.edit_other.setPlaceholderText("mã khác, vd: fra+jpn")
        lb.addWidget(self.edit_other)
        self.spin_dpi = QSpinBox(minimum=150, maximum=600, value=300, singleStep=50, suffix=" DPI")
        self.chk_skip = QCheckBox("Bỏ qua trang đã có chữ")
        self.chk_skip.setChecked(True)
        self.form.addRow("Trang", self.range)
        self.form.addRow("Ngôn ngữ", self.lang_box)
        self.form.addRow("Độ phân giải nhận dạng", self.spin_dpi)
        self.form.addRow(self.chk_skip)
        if "vie" not in langs:
            warn = QLabel("Chưa có gói tiếng Việt: <code>sudo apt install tesseract-ocr-vie</code>")
            warn.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.form.addRow(warn)
        self.add_buttons("Nhận dạng")

    def lang(self) -> str:
        codes = [c for c, cb in self.lang_checks.items() if cb.isChecked()]
        codes += [c for c in self.edit_other.text().replace(",", "+").split("+") if c.strip()]
        return "+".join(dict.fromkeys(c.strip() for c in codes))

    def validate(self):
        self.range.pages()
        return None if self.lang() else "Chọn ít nhất một ngôn ngữ"


# ---------------------------------------------------------------- watermark
class WatermarkDialog(_Base):
    def __init__(self, n, cur, sel, start_dir, parent=None):
        super().__init__("Watermark", parent)
        self.start_dir = start_dir
        self.rb_text = QRadioButton("Chữ")
        self.rb_img = QRadioButton("Ảnh")
        self.rb_text.setChecked(True)
        r = QHBoxLayout()
        r.addWidget(self.rb_text)
        r.addWidget(self.rb_img)
        r.addStretch()
        self.edit_text = QLineEdit("BẢN SAO")
        self.spin_size = QSpinBox(minimum=8, maximum=300, value=72)
        self.color = ColorButton(QColor(200, 0, 0))
        self.img_path = QLineEdit()
        b = QPushButton("Chọn ảnh…")
        b.clicked.connect(self._pick)
        ir = QHBoxLayout()
        ir.addWidget(self.img_path, 1)
        ir.addWidget(b)
        self.spin_scale = QSpinBox(minimum=5, maximum=100, value=50, suffix=" % trang")
        self.sl_op = QSlider(Qt.Orientation.Horizontal, minimum=5, maximum=100, value=25)
        self.lbl_op = QLabel("25%")
        self.sl_op.valueChanged.connect(lambda v: self.lbl_op.setText(f"{v}%"))
        orow = QHBoxLayout()
        orow.addWidget(self.sl_op, 1)
        orow.addWidget(self.lbl_op)
        self.spin_angle = QSpinBox(minimum=-90, maximum=90, value=45, suffix="°")
        self.chk_front = QCheckBox("Đặt trên nội dung (bỏ chọn = nằm dưới)")
        self.chk_front.setChecked(True)
        self.range = PageRange(n, cur, sel)
        self.form.addRow("Loại", r)
        self.form.addRow("Nội dung", self.edit_text)
        self.form.addRow("Cỡ chữ", self.spin_size)
        self.form.addRow("Màu", self.color)
        self.form.addRow("Ảnh", ir)
        self.form.addRow("Kích thước ảnh", self.spin_scale)
        self.form.addRow("Độ đậm", orow)
        self.form.addRow("Góc xoay (chữ)", self.spin_angle)
        self.form.addRow(self.chk_front)
        self.form.addRow("Trang", self.range)
        self.add_buttons("Áp dụng")

    def _pick(self):
        p, _ = QFileDialog.getOpenFileName(self, "Ảnh watermark", self.start_dir, IMG_FILTER)
        if p:
            self.img_path.setText(p)
            self.rb_img.setChecked(True)

    def validate(self):
        self.range.pages()
        if self.rb_text.isChecked() and not self.edit_text.text().strip():
            return "Chưa nhập nội dung"
        if self.rb_img.isChecked() and not os.path.isfile(self.img_path.text()):
            return "Chưa chọn ảnh"
        return None


# ---------------------------------------------------------------- page numbers
class PageNumbersDialog(_Base):
    def __init__(self, n, cur, sel, parent=None):
        super().__init__("Đánh số trang", parent)
        self.cmb_fmt = QComboBox()
        self.cmb_fmt.setEditable(True)
        self.cmb_fmt.addItems(["{n}", "{n}/{N}", "Trang {n}", "Trang {n}/{N}", "- {n} -"])
        self.cmb_fmt.setCurrentIndex(3)
        self.cmb_pos = QComboBox()
        for text, key in (("Dưới – giữa", "bottom-center"), ("Dưới – phải", "bottom-right"),
                          ("Dưới – trái", "bottom-left"), ("Trên – giữa", "top-center"),
                          ("Trên – phải", "top-right"), ("Trên – trái", "top-left")):
            self.cmb_pos.addItem(text, key)
        self.spin_size = QSpinBox(minimum=6, maximum=48, value=10)
        self.spin_margin = QSpinBox(minimum=0, maximum=200, value=24, suffix=" pt")
        self.spin_start = QSpinBox(minimum=0, maximum=99999, value=1)
        self.color = ColorButton(QColor(0, 0, 0))
        self.range = PageRange(n, cur, sel)
        self.form.addRow("Mẫu ({n}=số trang, {N}=tổng)", self.cmb_fmt)
        self.form.addRow("Vị trí", self.cmb_pos)
        self.form.addRow("Cỡ chữ", self.spin_size)
        self.form.addRow("Cách mép", self.spin_margin)
        self.form.addRow("Bắt đầu từ", self.spin_start)
        self.form.addRow("Màu", self.color)
        self.form.addRow("Trang", self.range)
        self.add_buttons("Áp dụng")

    def validate(self):
        self.range.pages()
        try:
            self.cmb_fmt.currentText().format(n=1, N=1)
        except Exception:
            return "Mẫu không hợp lệ"
        return None


# ---------------------------------------------------------------- security
class SecurityDialog(_Base):
    PERMS = [("Cho phép in", "PDF_PERM_PRINT"), ("Cho phép copy nội dung", "PDF_PERM_COPY"),
             ("Cho phép sửa nội dung", "PDF_PERM_MODIFY"), ("Cho phép thêm chú thích", "PDF_PERM_ANNOTATE")]

    def __init__(self, security: dict | None, parent=None):
        super().__init__("Bảo mật / mật khẩu", parent)
        import pymupdf
        self.pm = pymupdf
        s = security or {}
        self.chk = QCheckBox("Đặt mật khẩu khi lưu (mã hóa AES-256)")
        self.chk.setChecked(bool(security))
        self.user = QLineEdit(s.get("user_pw", ""))
        self.user.setEchoMode(QLineEdit.EchoMode.Password)
        self.user.setPlaceholderText("mật khẩu để MỞ file (có thể để trống)")
        self.owner = QLineEdit(s.get("owner_pw", ""))
        self.owner.setEchoMode(QLineEdit.EchoMode.Password)
        self.owner.setPlaceholderText("mật khẩu chủ sở hữu (để đổi quyền)")
        self.show_pw = QCheckBox("Hiện mật khẩu")
        self.show_pw.toggled.connect(lambda on: [e.setEchoMode(QLineEdit.EchoMode.Normal if on else
                                                               QLineEdit.EchoMode.Password)
                                                 for e in (self.user, self.owner)])
        perms = s.get("permissions", -1)
        box = QGroupBox("Quyền khi mở bằng mật khẩu người dùng")
        bl = QVBoxLayout(box)
        self.perm_checks = []
        for text, name in self.PERMS:
            cb = QCheckBox(text)
            flag = getattr(pymupdf, name)
            cb.setChecked(perms == -1 or bool(perms & flag))
            self.perm_checks.append((cb, flag))
            bl.addWidget(cb)
        self.form.addRow(self.chk)
        self.form.addRow("Mật khẩu mở", self.user)
        self.form.addRow("Mật khẩu chủ", self.owner)
        self.form.addRow(self.show_pw)
        self.form.addRow(box)
        self.form.addRow(QLabel("Bỏ chọn ô đầu tiên để lưu file KHÔNG có mật khẩu."))
        self.add_buttons("OK")

    def validate(self):
        if self.chk.isChecked() and not (self.user.text() or self.owner.text()):
            return "Nhập ít nhất một mật khẩu"
        return None

    def result_security(self) -> dict | None:
        if not self.chk.isChecked():
            return None
        perms = 0
        all_on = True
        for cb, flag in self.perm_checks:
            if cb.isChecked():
                perms |= flag
            else:
                all_on = False
        if all_on:
            perms = -1
        else:
            perms |= self.pm.PDF_PERM_ACCESSIBILITY
        return {"user_pw": self.user.text(), "owner_pw": self.owner.text() or self.user.text(),
                "permissions": perms}


# ---------------------------------------------------------------- misc
class ScopeDialog(_Base):
    """Ask which pages an operation should apply to."""

    def __init__(self, title, n, cur, sel, parent=None, extra: QWidget | None = None, default="current"):
        super().__init__(title, parent)
        self.range = PageRange(n, cur, sel, default=default)
        if extra is not None:
            self.form.addRow(extra)
        self.form.addRow("Áp dụng cho", self.range)
        self.add_buttons("Áp dụng")

    def validate(self):
        self.range.pages()
        return None


class InsertPagesDialog(_Base):
    def __init__(self, path, n_src, n_dst, cur, parent=None):
        super().__init__("Chèn trang từ file", parent)
        self.n_src = n_src
        self.form.addRow(QLabel(os.path.basename(path) + f" — {n_src} trang"))
        self.edit = QLineEdit(f"1-{n_src}")
        self.form.addRow("Các trang cần chèn", self.edit)
        self.cmb_pos = QComboBox()
        self.cmb_pos.addItem(f"Sau trang hiện tại ({cur + 1})", cur + 1)
        self.cmb_pos.addItem(f"Trước trang hiện tại ({cur + 1})", cur)
        self.cmb_pos.addItem("Đầu tài liệu", 0)
        self.cmb_pos.addItem("Cuối tài liệu", n_dst)
        self.form.addRow("Vị trí", self.cmb_pos)
        self.add_buttons("Chèn")

    def pages(self):
        out = []
        for g in convert.parse_ranges(self.edit.text(), self.n_src):
            out.extend(g)
        return out

    def position(self):
        return self.cmb_pos.currentData()

    def validate(self):
        self.pages()
        return None


class ImagePlacementDialog(_Base):
    """Page size/margin + position for inserting images as new pages."""

    def __init__(self, n_dst, cur, parent=None):
        super().__init__("Chèn ảnh thành trang", parent)
        self.cmb_size = QComboBox()
        for text, key in (("Vừa khít ảnh", "fit"), ("A4", "A4"), ("A5", "A5"), ("Letter", "Letter")):
            self.cmb_size.addItem(text, key)
        self.spin_margin = QDoubleSpinBox(minimum=0, maximum=50, value=0, suffix=" mm")
        self.cmb_pos = QComboBox()
        self.cmb_pos.addItem(f"Sau trang hiện tại ({cur + 1})", cur + 1)
        self.cmb_pos.addItem(f"Trước trang hiện tại ({cur + 1})", cur)
        self.cmb_pos.addItem("Cuối tài liệu", n_dst)
        self.form.addRow("Khổ trang", self.cmb_size)
        self.form.addRow("Lề", self.spin_margin)
        self.form.addRow("Vị trí", self.cmb_pos)
        self.add_buttons("Chèn")
