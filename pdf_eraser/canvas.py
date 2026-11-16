"""Page view: shows a rendered page and implements the interactive tools.

All geometry is in *render pixels* (scene coords == pixels of the rendered
page). The canvas never touches the PDF; it emits signals and the document
view applies them through the model.
"""
from __future__ import annotations

from enum import Enum

import cv2
import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QCursor, QImage, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QGraphicsEllipseItem, QGraphicsLineItem, QGraphicsPathItem,
                               QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene,
                               QGraphicsView)

from . import imageops

SEL_RGBA = (255, 40, 40, 110)
OBJ_PEN = QColor(0, 140, 255, 200)
OBJ_SEL_FILL = QColor(255, 40, 40, 90)
OBJ_SEL_PEN = QColor(230, 0, 0, 230)


class Tool(Enum):
    HAND = "hand"
    # erase / selection tools
    RECT = "rect"
    BRUSH = "brush"
    LASSO = "lasso"
    DETECT = "detect"
    # annotate / content tools
    SELECT = "select"
    TEXT = "text"
    IMAGE = "image"
    PEN = "pen"
    HIGHLIGHT = "highlight"
    BOX = "box"
    ELLIPSE = "ellipse"
    ARROW = "arrow"
    NOTE = "note"
    CROP = "crop"


ERASE_TOOLS = {Tool.RECT, Tool.BRUSH, Tool.LASSO, Tool.DETECT}


def np_to_qimage(arr: np.ndarray, fmt: QImage.Format) -> QImage:
    """Copy an (H, W, C) uint8 array into a Qt-owned QImage.

    Avoids QImage(buffer, ...) — the Python-buffer constructor ties a Qt
    object to Python memory and has been a source of native heap crashes.
    """
    h, w, c = arr.shape
    qi = QImage(w, h, fmt)
    bpl = qi.bytesPerLine()
    dst = np.frombuffer(qi.bits(), np.uint8, count=bpl * h).reshape(h, bpl)
    dst[:, : w * c] = arr.reshape(h, w * c)
    del dst
    return qi


def rgb_to_qimage(img: np.ndarray) -> QImage:
    return np_to_qimage(img, QImage.Format.Format_RGB888)


class PageCanvas(QGraphicsView):
    selectionChanged = Signal()
    zoomChanged = Signal(float)
    cursorMoved = Signal(int, int)
    brushSizeChanged = Signal(int)
    # (tool, payload) — rect tools: (x0,y0,x1,y1); ARROW: ((x0,y0),(x1,y1));
    # PEN: [(x,y),...]; NOTE: (x,y)
    shapeDrawn = Signal(object, object)
    annotSelected = Signal(object)            # xref or None
    annotMoved = Signal(int, float, float)    # xref, dx, dy (px)
    annotResized = Signal(int, object)         # xref, (x0, y0, x1, y1) px
    annotActivated = Signal(int)              # double click

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setBackgroundBrush(QColor(70, 70, 74))
        self.setMouseTracking(True)

        self._pix = QGraphicsPixmapItem()
        self._pix.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._overlay = QGraphicsPixmapItem()
        self._overlay.setZValue(1)
        self._obj_item = QGraphicsPathItem()
        self._obj_item.setZValue(2)
        self._obj_sel_item = QGraphicsPathItem()
        self._obj_sel_item.setZValue(3)
        self._annot_item = QGraphicsPathItem()
        self._annot_item.setZValue(4)
        self._annot_sel_item = QGraphicsRectItem()
        self._annot_sel_item.setZValue(6)
        self._annot_sel_item.setVisible(False)
        for it in (self._pix, self._overlay, self._obj_item, self._obj_sel_item,
                   self._annot_item, self._annot_sel_item):
            self.scene().addItem(it)
        self._preview = None
        self._brush_cursor = QGraphicsEllipseItem()
        self._brush_cursor.setZValue(10)
        self._brush_cursor.setVisible(False)
        self.scene().addItem(self._brush_cursor)

        self.img: np.ndarray | None = None
        self.zoom_factor = 1.0          # render zoom (px per PDF point)
        self.mask: np.ndarray | None = None
        self.detection: imageops.Detection | None = None
        self.selected: set[int] = set()
        self.annots: list[tuple[int, str, tuple]] = []
        self.annot_sel: int | None = None
        self.tool = Tool.RECT
        self.brush_size = 30
        self.ink_color = QColor(220, 0, 0)
        self.ink_width_pt = 2.0

        self._drag_start: QPointF | None = None
        self._drag_button = None
        self._points: list[QPointF] = []
        self._pan_last = None
        self._space = False
        self._moving_annot = None
        self._resizing = None      # (xref, anchor QPointF, keep_aspect ratio or None)
        self._hover = None         # annotation under the mouse (Select tool)
        self._handle_items: list[QGraphicsRectItem] = []

    # ------------------------------------------------------------------ image
    def set_image(self, img: np.ndarray, zoom: float, keep_view=False):
        first = self.img is None or self.img.shape != img.shape
        self.img = img
        self.zoom_factor = zoom
        self._pix.setPixmap(QPixmap.fromImage(rgb_to_qimage(img)))
        self.scene().setSceneRect(QRectF(0, 0, img.shape[1], img.shape[0]))
        self.mask = np.zeros(img.shape[:2], np.uint8)
        self.detection = None
        self.selected.clear()
        self._refresh_overlay()
        self._refresh_objects()
        if first and not keep_view:
            self.fit()
        self.selectionChanged.emit()

    def clear(self):
        self.img = None
        self.mask = None
        self.detection = None
        self.selected.clear()
        self.set_annots([])
        self._pix.setPixmap(QPixmap())
        self._overlay.setPixmap(QPixmap())
        self._refresh_objects()

    # ------------------------------------------------------------------ zoom
    def zoom(self) -> float:
        return self.transform().m11()

    def set_zoom(self, z: float):
        z = max(0.02, min(z, 16.0))
        self.resetTransform()
        self.scale(z, z)
        self._update_brush_cursor()
        self._refresh_handles()
        self.zoomChanged.emit(z)

    def zoom_by(self, f: float):
        self.set_zoom(self.zoom() * f)

    def fit(self):
        if self.img is None:
            return
        self.fitInView(self.scene().sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._update_brush_cursor()
        self._refresh_handles()
        self.zoomChanged.emit(self.zoom())

    def fit_width(self):
        if self.img is None:
            return
        self.set_zoom((self.viewport().width() - 20) / self.img.shape[1])

    # ------------------------------------------------------------------ tools
    def set_tool(self, tool: Tool):
        self.tool = tool
        self._cancel_preview()
        self._brush_cursor.setVisible(False)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag if tool == Tool.HAND
                         else QGraphicsView.DragMode.NoDrag)
        cur = {Tool.HAND: Qt.CursorShape.OpenHandCursor,
               Tool.DETECT: Qt.CursorShape.PointingHandCursor,
               Tool.SELECT: Qt.CursorShape.ArrowCursor,
               Tool.TEXT: Qt.CursorShape.IBeamCursor}.get(tool, Qt.CursorShape.CrossCursor)
        self.viewport().setCursor(QCursor(cur))
        if tool != Tool.SELECT and self.annot_sel is not None:
            self.select_annot(None)
        self._refresh_objects()
        self._refresh_annots()

    def set_brush_size(self, s: int):
        self.brush_size = max(1, int(s))
        self._update_brush_cursor()

    # ------------------------------------------------------------- selection
    def set_detection(self, det: imageops.Detection | None):
        self.detection = det
        self.selected.clear()
        self._refresh_objects()
        self.selectionChanged.emit()

    def has_selection(self) -> bool:
        return (self.mask is not None and bool(self.mask.any())) or bool(self.selected)

    def clear_selection(self):
        if self.mask is not None:
            self.mask[:] = 0
        self.selected.clear()
        self._refresh_overlay()
        self._refresh_objects()
        self.selectionChanged.emit()

    def select_all_objects(self):
        if self.detection:
            self.selected = set(range(len(self.detection.objects)))
            self._refresh_objects()
            self.selectionChanged.emit()

    def invert_object_selection(self):
        if self.detection:
            self.selected = set(range(len(self.detection.objects))) - self.selected
            self._refresh_objects()
            self.selectionChanged.emit()

    def erase_mask(self, shape: str, pad: int) -> np.ndarray | None:
        if self.mask is None:
            return None
        m = self.mask.copy()
        if self.detection and self.selected:
            imageops.objects_mask(self.detection, sorted(self.selected), shape, pad, out=m)
        return m

    def selection_summary(self) -> str:
        parts = []
        if self.mask is not None and self.mask.any():
            parts.append(f"vùng vẽ {int(np.count_nonzero(self.mask)):,} px")
        if self.detection is not None:
            parts.append(f"{len(self.selected)}/{len(self.detection.objects)} đối tượng")
        if self.annot_sel is not None:
            parts.append("1 chú thích")
        return " · ".join(parts) if parts else "chưa chọn"

    # ------------------------------------------------------------- annotations
    def set_annots(self, annots):
        self.annots = list(annots)
        if self.annot_sel not in {a[0] for a in self.annots}:
            self.annot_sel = None
        self._refresh_annots()

    def select_annot(self, xref):
        self.annot_sel = xref
        self._refresh_annots()
        self.annotSelected.emit(xref)
        self.selectionChanged.emit()

    def _annot_at(self, p: QPointF):
        best, area = None, None
        for xref, _, (x0, y0, x1, y1) in self.annots:
            r = QRectF(x0, y0, x1 - x0, y1 - y0).adjusted(-4, -4, 4, 4)
            if r.contains(p) and (area is None or r.width() * r.height() < area):
                best, area = xref, r.width() * r.height()
        return best

    def _annot_rect(self, xref) -> QRectF | None:
        for x, _, (x0, y0, x1, y1) in self.annots:
            if x == xref:
                return QRectF(x0, y0, x1 - x0, y1 - y0)
        return None

    def _refresh_annots(self):
        # only the annotation under the mouse gets a thin outline (nothing is drawn
        # into the PDF — these are on-screen guides of the Select tool)
        path = QPainterPath()
        if self.tool == Tool.SELECT and self._hover is not None and self._hover != self.annot_sel:
            r = self._annot_rect(self._hover)
            if r is not None:
                path.addRect(r)
        self._annot_item.setPath(path)
        pen = QPen(QColor(0, 120, 255, 160), 0, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self._annot_item.setPen(pen)
        r = self._annot_rect(self.annot_sel) if self.annot_sel is not None else None
        if r is not None and self.tool == Tool.SELECT:
            self._annot_sel_item.setRect(r.adjusted(-3, -3, 3, 3))
            spen = QPen(QColor(0, 120, 255), 2)
            spen.setCosmetic(True)
            self._annot_sel_item.setPen(spen)
            self._annot_sel_item.setBrush(Qt.BrushStyle.NoBrush)
            self._annot_sel_item.setVisible(True)
        else:
            self._annot_sel_item.setVisible(False)
        self._refresh_handles()

    # ---- resize handles (4 corners of the selected annotation)
    HANDLE_PX = 9

    def _annot_type(self, xref):
        for x, t, _ in self.annots:
            if x == xref:
                return t
        return None

    def _corners(self, r: QRectF):
        return [r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft()]

    def _refresh_handles(self):
        for it in self._handle_items:
            self.scene().removeItem(it)
        self._handle_items = []
        if self.tool != Tool.SELECT or self.annot_sel is None:
            return
        if self._annot_type(self.annot_sel) == "Text":     # sticky note icon: fixed size
            return
        r = self._annot_rect(self.annot_sel)
        if r is None:
            return
        h = self.HANDLE_PX / max(1e-6, self.zoom())
        for c in self._corners(r):
            it = QGraphicsRectItem(QRectF(c.x() - h / 2, c.y() - h / 2, h, h))
            pen = QPen(QColor(0, 120, 255), 1)
            pen.setCosmetic(True)
            it.setPen(pen)
            it.setBrush(QBrush(QColor(255, 255, 255)))
            it.setZValue(8)
            self.scene().addItem(it)
            self._handle_items.append(it)

    def _handle_at(self, view_pos) -> int | None:
        """Index of the corner handle under the mouse (view coords), or None."""
        if self.tool != Tool.SELECT or self.annot_sel is None or not self._handle_items:
            return None
        r = self._annot_rect(self.annot_sel)
        for k, c in enumerate(self._corners(r)):
            d = self.mapFromScene(c) - view_pos
            if abs(d.x()) <= self.HANDLE_PX and abs(d.y()) <= self.HANDLE_PX:
                return k
        return None


    # -------------------------------------------------------------- drawing
    def _refresh_overlay(self):
        if self.mask is None or not self.mask.any():
            self._overlay.setPixmap(QPixmap())
            return
        y0, y1, x0, x1 = imageops.mask_bbox(self.mask)
        m = self.mask[y0:y1, x0:x1]
        rgba = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
        rgba[m > 0] = SEL_RGBA
        self._overlay.setPixmap(QPixmap.fromImage(np_to_qimage(rgba, QImage.Format.Format_RGBA8888)))
        self._overlay.setPos(x0, y0)

    def _refresh_objects(self):
        all_path, sel_path = QPainterPath(), QPainterPath()
        if self.detection is not None and self.tool in ERASE_TOOLS:
            for i, o in enumerate(self.detection.objects):
                (sel_path if i in self.selected else all_path).addRect(QRectF(o.x, o.y, o.w, o.h))
        self._obj_item.setPath(all_path)
        self._obj_sel_item.setPath(sel_path)
        pen = QPen(OBJ_PEN if self.tool == Tool.DETECT else QColor(0, 140, 255, 90), 0)
        pen.setCosmetic(True)
        self._obj_item.setPen(pen)
        spen = QPen(OBJ_SEL_PEN, 0)
        spen.setCosmetic(True)
        self._obj_sel_item.setPen(spen)
        self._obj_sel_item.setBrush(QBrush(OBJ_SEL_FILL))

    def _update_brush_cursor(self):
        r = self.brush_size / 2
        self._brush_cursor.setRect(-r, -r, 2 * r, 2 * r)
        pen = QPen(QColor(255, 255, 255), 0, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self._brush_cursor.setPen(pen)

    def _cancel_preview(self):
        if self._preview is not None:
            self.scene().removeItem(self._preview)
            self._preview = None
        self._drag_start = None
        self._points = []
        self._moving_annot = None
        self._resizing = None

    def _ink_pen(self, width_px=None):
        pen = QPen(QColor(self.ink_color), width_px or 0, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        if not width_px:
            pen.setCosmetic(True)
        return pen

    def _start_preview(self, p: QPointF):
        t = self.tool
        ink_w = max(1.0, self.ink_width_pt * self.zoom_factor)
        if t in (Tool.RECT, Tool.DETECT, Tool.CROP, Tool.TEXT, Tool.IMAGE, Tool.HIGHLIGHT, Tool.BOX):
            item = QGraphicsRectItem(QRectF(p, p))
            pen = QPen(QColor(255, 255, 255), 0, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            brush = {Tool.RECT: QColor(255, 40, 40, 50), Tool.DETECT: QColor(0, 140, 255, 40),
                     Tool.CROP: QColor(0, 200, 120, 40), Tool.HIGHLIGHT: QColor(255, 230, 0, 110),
                     Tool.TEXT: QColor(0, 120, 255, 25), Tool.IMAGE: QColor(0, 120, 255, 25)}.get(t)
            if t == Tool.BOX:
                pen = self._ink_pen(ink_w)
            item.setPen(pen)
            if brush is not None:
                item.setBrush(QBrush(brush))
        elif t == Tool.ELLIPSE:
            item = QGraphicsEllipseItem(QRectF(p, p))
            item.setPen(self._ink_pen(ink_w))
        elif t == Tool.ARROW:
            item = QGraphicsLineItem(QLineF(p, p))
            item.setPen(self._ink_pen(ink_w))
        elif t in (Tool.BRUSH, Tool.PEN):
            item = QGraphicsPathItem()
            if t == Tool.BRUSH:
                item.setPen(QPen(QColor(*SEL_RGBA[:3], 150), self.brush_size, Qt.PenStyle.SolidLine,
                                 Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            else:
                item.setPen(self._ink_pen(ink_w))
            path = QPainterPath(p)
            path.lineTo(p + QPointF(0.01, 0.01))
            item.setPath(path)
        elif t == Tool.LASSO:
            item = QGraphicsPathItem(QPainterPath(p))
            pen = QPen(QColor(255, 255, 255), 0, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            item.setPen(pen)
            item.setBrush(QBrush(QColor(*SEL_RGBA)))
        else:
            return
        item.setZValue(5)
        self.scene().addItem(item)
        self._preview = item

    def _resize_rect(self, p: QPointF, mods) -> QRectF:
        """Rect from the fixed anchor corner to p; keeps aspect for images unless Shift."""
        _, anchor, ratio = self._resizing
        dx, dy = p.x() - anchor.x(), p.y() - anchor.y()
        if ratio and not (mods & Qt.KeyboardModifier.ShiftModifier):
            w, h = abs(dx), abs(dy)
            if w / ratio > h:
                h = w / ratio
            else:
                w = h * ratio
            dx = w if dx >= 0 else -w
            dy = h if dy >= 0 else -h
        return QRectF(anchor, QPointF(anchor.x() + dx, anchor.y() + dy)).normalized()

    # --------------------------------------------------------- mouse events
    def _scene_pt(self, event) -> QPointF:
        return self.mapToScene(event.position().toPoint())

    def mousePressEvent(self, event):
        if self.img is None:
            return super().mousePressEvent(event)
        btn = event.button()
        if btn == Qt.MouseButton.MiddleButton or (self._space and btn == Qt.MouseButton.LeftButton):
            self._pan_last = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if self.tool == Tool.HAND or btn not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return super().mousePressEvent(event)
        if btn == Qt.MouseButton.RightButton and self.tool not in ERASE_TOOLS:
            return super().mousePressEvent(event)
        p = self._scene_pt(event)
        self._drag_start = p
        self._drag_button = btn
        self._points = [p]
        if self.tool == Tool.SELECT:
            k = self._handle_at(event.position().toPoint())
            if k is not None:
                r = self._annot_rect(self.annot_sel)
                anchor = self._corners(r)[(k + 2) % 4]
                ratio = r.width() / r.height() if self._annot_type(self.annot_sel) == "Stamp" and r.height() else None
                self._resizing = (self.annot_sel, anchor, ratio)
                item = QGraphicsRectItem(r)
                pen = QPen(QColor(0, 120, 255), 0, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                item.setPen(pen)
                item.setZValue(7)
                self.scene().addItem(item)
                self._preview = item
                return
            xref = self._annot_at(p)
            self.select_annot(xref)
            if xref is not None:
                item = QGraphicsRectItem(self._annot_rect(xref))
                pen = QPen(QColor(0, 120, 255), 0, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                item.setPen(pen)
                item.setZValue(7)
                self.scene().addItem(item)
                self._preview = item
                self._moving_annot = xref
            return
        if self.tool == Tool.NOTE:
            return
        self._start_preview(p)

    def mouseDoubleClickEvent(self, event):
        if self.tool == Tool.SELECT and self.img is not None:
            xref = self._annot_at(self._scene_pt(event))
            if xref is not None:
                self.annotActivated.emit(xref)
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        p = self._scene_pt(event)
        self.cursorMoved.emit(int(p.x()), int(p.y()))
        if self._pan_last is not None:
            d = event.position() - self._pan_last
            self._pan_last = event.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(d.y()))
            return
        if self.tool == Tool.BRUSH and self.img is not None:
            self._brush_cursor.setVisible(True)
            self._brush_cursor.setPos(p)
        if self.tool == Tool.SELECT and self._drag_start is None:
            k = self._handle_at(event.position().toPoint())
            if k is not None:
                self.viewport().setCursor(Qt.CursorShape.SizeFDiagCursor if k in (0, 2)
                                          else Qt.CursorShape.SizeBDiagCursor)
            hov = self._annot_at(p)
            if k is None:
                self.viewport().setCursor(Qt.CursorShape.SizeAllCursor if hov is not None
                                          else Qt.CursorShape.ArrowCursor)
            if hov != self._hover:
                self._hover = hov
                self._refresh_annots()
        if self._drag_start is None or self._preview is None:
            return super().mouseMoveEvent(event)
        s = self._drag_start
        if self._resizing is not None:
            self._preview.setRect(self._resize_rect(p, event.modifiers()))
        elif self._moving_annot is not None:
            self._preview.setPos(p - s)
        elif isinstance(self._preview, (QGraphicsRectItem, QGraphicsEllipseItem)):
            self._preview.setRect(QRectF(s, p).normalized())
        elif isinstance(self._preview, QGraphicsLineItem):
            self._preview.setLine(QLineF(s, p))
        elif isinstance(self._preview, QGraphicsPathItem):
            self._points.append(p)
            path = self._preview.path()
            path.lineTo(p)
            self._preview.setPath(path)

    def mouseReleaseEvent(self, event):
        if self._pan_last is not None and event.button() in (Qt.MouseButton.MiddleButton,
                                                             Qt.MouseButton.LeftButton):
            self._pan_last = None
            self.set_tool(self.tool)
            return
        if self._drag_start is None or event.button() != self._drag_button:
            return super().mouseReleaseEvent(event)
        p = self._scene_pt(event)
        start = self._drag_start
        pts = self._points + [p]
        moving = self._moving_annot
        resizing = self._resizing
        new_rect = self._resize_rect(p, event.modifiers()) if resizing else None
        self._cancel_preview()
        dragged = (self.mapFromScene(start) - self.mapFromScene(p)).manhattanLength() > 4
        t = self.tool

        if t == Tool.SELECT:
            if resizing is not None:
                if dragged and new_rect.width() > 3 and new_rect.height() > 3:
                    self.annotResized.emit(resizing[0], (new_rect.left(), new_rect.top(),
                                                         new_rect.right(), new_rect.bottom()))
                return
            if moving is not None and dragged:
                self.annotMoved.emit(moving, p.x() - start.x(), p.y() - start.y())
            return
        if t in ERASE_TOOLS:
            self._finish_erase_tool(event, start, p, pts, dragged)
            return
        x0, x1 = sorted((start.x(), p.x()))
        y0, y1 = sorted((start.y(), p.y()))
        if t == Tool.NOTE:
            self.shapeDrawn.emit(t, (p.x(), p.y()))
        elif t in (Tool.TEXT, Tool.IMAGE):
            self.shapeDrawn.emit(t, (x0, y0, x1, y1) if dragged else (p.x(), p.y(), p.x(), p.y()))
        elif t in (Tool.HIGHLIGHT, Tool.BOX, Tool.ELLIPSE, Tool.CROP):
            if dragged:
                self.shapeDrawn.emit(t, (x0, y0, x1, y1))
        elif t == Tool.ARROW:
            if dragged:
                self.shapeDrawn.emit(t, ((start.x(), start.y()), (p.x(), p.y())))
        elif t == Tool.PEN:
            if len(pts) >= 2:
                self.shapeDrawn.emit(t, [(q.x(), q.y()) for q in pts])

    def _finish_erase_tool(self, event, start, p, pts, dragged):
        subtract = (event.button() == Qt.MouseButton.RightButton
                    or bool(event.modifiers() & Qt.KeyboardModifier.AltModifier))
        value = 0 if subtract else 255
        if self.tool == Tool.RECT:
            x0, y0, x1, y1 = self._clip_rect(start, p)
            if x1 > x0 and y1 > y0:
                self.mask[y0:y1, x0:x1] = value
        elif self.tool == Tool.BRUSH:
            arr = np.array([[q.x(), q.y()] for q in pts], np.int32)
            t = max(1, int(self.brush_size))
            cv2.polylines(self.mask, [arr], False, value, thickness=t, lineType=cv2.LINE_8)
            for q in arr[:: max(1, len(arr) // 50)].tolist() + [arr[0].tolist(), arr[-1].tolist()]:
                cv2.circle(self.mask, tuple(q), t // 2, value, -1)
        elif self.tool == Tool.LASSO:
            arr = np.array([[q.x(), q.y()] for q in pts], np.int32)
            if len(arr) >= 3:
                cv2.fillPoly(self.mask, [arr], value)
        elif self.tool == Tool.DETECT:
            self._detect_click(start, p, subtract, event.modifiers(), dragged)
            return
        self._refresh_overlay()
        self.selectionChanged.emit()

    def _clip_rect(self, a: QPointF, b: QPointF):
        h, w = self.mask.shape
        x0, x1 = sorted((int(round(a.x())), int(round(b.x()))))
        y0, y1 = sorted((int(round(a.y())), int(round(b.y()))))
        return max(0, x0), max(0, y0), min(w, x1), min(h, y1)

    def _detect_click(self, a: QPointF, b: QPointF, subtract: bool, mods, dragged):
        if self.detection is None:
            return
        if dragged:
            hits = self.detection.objects_in_rect(a.x(), a.y(), b.x(), b.y(),
                                                  fully_inside=not (mods & Qt.KeyboardModifier.ControlModifier))
            if subtract:
                self.selected -= set(hits)
            else:
                self.selected |= set(hits)
        else:
            i = self.detection.object_at(b.x(), b.y())
            if i is not None:
                if subtract:
                    self.selected.discard(i)
                elif i in self.selected:
                    self.selected.remove(i)
                else:
                    self.selected.add(i)
        self._refresh_objects()
        self.selectionChanged.emit()

    def leaveEvent(self, event):
        self._brush_cursor.setVisible(False)
        super().leaveEvent(event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom_by(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
            return
        if self.tool == Tool.BRUSH and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            up = event.angleDelta().y() > 0
            self.set_brush_size(max(self.brush_size + 1, self.brush_size * 1.1) if up
                                else self.brush_size / 1.1)
            self.brushSizeChanged.emit(int(self.brush_size))
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = True
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = False
            self.set_tool(self.tool)
            return
        super().keyReleaseEvent(event)
