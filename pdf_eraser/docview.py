"""One open document: page thumbnails (drag to reorder) + page canvas."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QListWidget, QListWidgetItem,
                               QSplitter, QVBoxLayout, QWidget)

from .canvas import PageCanvas, rgb_to_qimage
from .model import PdfModel

ROLE_INDEX = Qt.ItemDataRole.UserRole


class ThumbList(QListWidget):
    orderChanged = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setIconSize(QSize(150, 200))
        self.setSpacing(4)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setMinimumWidth(180)
        self.setMaximumWidth(260)

    def dropEvent(self, e):
        super().dropEvent(e)
        order = [self.item(r).data(ROLE_INDEX) for r in range(self.count())]
        if order != sorted(order):
            self.orderChanged.emit(order)


class DocView(QWidget):
    pageChanged = Signal(int)
    edited = Signal()

    def __init__(self, model: PdfModel, parent=None):
        super().__init__(parent)
        self.model = model
        self.cur = -1
        self.thumbs = ThumbList()
        self.canvas = PageCanvas()
        split = QSplitter()
        split.addWidget(self.thumbs)
        split.addWidget(self.canvas)
        split.setStretchFactor(1, 1)
        split.setSizes([190, 1000])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)

        self._thumb_queue: list[int] = []
        self._thumb_timer = QTimer(self, interval=0)
        self._thumb_timer.timeout.connect(self._thumb_step)
        self.thumbs.currentRowChanged.connect(self._row_changed)
        self.thumbs.orderChanged.connect(self._reorder)
        self._rebuild_thumbs()

    # ------------------------------------------------------------ pages
    def _row_changed(self, r):
        if r >= 0 and r != self.cur:
            self.show_page(r)

    def show_page(self, i: int, keep_view: bool = False):
        if not (0 <= i < self.model.page_count):
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            img, zoom = self.model.render(i)
            same = i == self.cur
            self.cur = i
            self.canvas.set_image(img, zoom, keep_view=keep_view and same)
            self.canvas.set_annots(self.model.annots(i, zoom))
        finally:
            QApplication.restoreOverrideCursor()
        self.thumbs.blockSignals(True)
        if self.thumbs.currentRow() != i:
            self.thumbs.setCurrentRow(i)
        self.thumbs.blockSignals(False)
        self.pageChanged.emit(i)

    def selected_pages(self) -> list[int]:
        rows = sorted(self.thumbs.row(it) for it in self.thumbs.selectedItems())
        return rows if rows else [self.cur]

    def refresh_annots(self):
        if self.cur >= 0:
            self.canvas.set_annots(self.model.annots(self.cur, self.canvas.zoom_factor))

    def after_edit(self, structure: bool = False, pages: list[int] | None = None, goto: int | None = None):
        """Re-sync the view after the model changed."""
        if structure:
            self._rebuild_thumbs()
        else:
            for i in (pages if pages is not None else range(self.model.page_count)):
                self._queue_thumb(i, front=True)
        target = self.cur if goto is None else goto
        target = max(0, min(target, self.model.page_count - 1))
        keep = target == self.cur and not structure
        self.cur = -1 if not keep else self.cur
        self.show_page(target, keep_view=keep)
        self.edited.emit()

    # ------------------------------------------------------------ thumbnails
    def _rebuild_thumbs(self):
        self.thumbs.blockSignals(True)
        self.thumbs.clear()
        for i in range(self.model.page_count):
            it = QListWidgetItem()
            it.setData(ROLE_INDEX, i)
            it.setSizeHint(QSize(160, 210))
            it.setToolTip(f"Trang {i + 1}")
            self.thumbs.addItem(it)
        self.thumbs.blockSignals(False)
        self._thumb_queue = list(range(self.model.page_count))
        self._thumb_timer.start()

    def _queue_thumb(self, i, front=False):
        if i in self._thumb_queue:
            self._thumb_queue.remove(i)
        if front:
            self._thumb_queue.insert(0, i)
        else:
            self._thumb_queue.append(i)
        self._thumb_timer.start()

    def _thumb_step(self):
        for _ in range(3):
            if not self._thumb_queue:
                self._thumb_timer.stop()
                return
            i = self._thumb_queue.pop(0)
            if i < self.thumbs.count() and i < self.model.page_count:
                self._render_thumb(i)

    def _render_thumb(self, i):
        img = self.model.thumbnail(i, 196)
        pm = QPixmap.fromImage(rgb_to_qimage(img))
        p = QPainter(pm)
        text = f" {i + 1} "
        fm = p.fontMetrics()
        r = fm.boundingRect(text).adjusted(-2, -1, 2, 1)
        r.moveBottomRight(pm.rect().bottomRight() - QPoint(3, 3))
        p.fillRect(r, QColor(40, 40, 40, 200))
        p.setPen(QColor(255, 255, 255))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        p.end()
        it = self.thumbs.item(i)
        it.setIcon(QIcon(pm))
        it.setData(ROLE_INDEX, i)

    def _reorder(self, order):
        cur_old = self.cur
        self.model.reorder(order)
        self.after_edit(structure=True, goto=order.index(cur_old) if cur_old in order else 0)
