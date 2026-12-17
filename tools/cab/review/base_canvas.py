"""Image canvas whose scene units always equal original-image pixels."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
)

DETECTION_COLOR = "#c2410c"
REFERENCE_COLOR = "#1565c0"


class BoxLabel(QGraphicsSimpleTextItem):
    def __init__(self, text, parent):
        super().__init__(text, parent)
        self.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold))
        self.setBrush(QColor("#172b4d"))
        self.setFlag(self.GraphicsItemFlag.ItemIgnoresTransformations)

    def paint(self, painter, option, widget=None):
        painter.fillRect(self.boundingRect(), QColor("#fff1bc"))
        super().paint(painter, option, widget)


class ReviewCanvas(QGraphicsView):
    box_created = Signal(list)
    box_selected = Signal(str)
    box_edited = Signal(str, list)
    zoom_changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(QColor("#172333"))
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.original_size = (0, 0)
        self.box_items = {}
        self.selected_id = None
        self.pending = False
        self.draw_mode = False
        self.space_pressed = False
        self._pan = None
        self._start = None
        self._rubber = None
        self._edit = None
        self._fit = True
        self.interactive = False

    def clear_image(self):
        self.cancel()
        self.scene().clear()
        self.box_items.clear()
        self.selected_id = None
        self.original_size = (0, 0)
        self.interactive = False

    def set_image(self, image, original_size, preserve_view=False):
        transform, center = self.transform(), self.mapToScene(self.viewport().rect().center())
        previous_size = self.original_size
        self.clear_image()
        self.original_size = tuple(original_size)
        item = self.scene().addPixmap(QPixmap.fromImage(image))
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        item.setTransform(
            QTransform.fromScale(original_size[0] / image.width(), original_size[1] / image.height())
        )
        item.setZValue(-10)
        self.scene().setSceneRect(QRectF(0, 0, *original_size))
        self.interactive = True
        if preserve_view and previous_size == self.original_size:
            self.setTransform(transform)
            self.centerOn(center)
        else:
            self.fit_image()

    def set_boxes(self, boxes, selected_id=None, pending=False):
        self.pending = pending
        for item in self.box_items.values():
            self.scene().removeItem(item)
        self.box_items = {}
        for number, box in enumerate(boxes, 1):
            x1, y1, x2, y2 = box["rect"]
            item = QGraphicsRectItem(QRectF(x1, y1, x2 - x1, y2 - y1))
            item.setData(0, box["id"])
            item.setData(1, box.get("reference_only", False))
            item.setZValue(5)
            self.scene().addItem(item)
            label = BoxLabel(f" {number} · {box['category']} ", item)
            label.setPos(x1, y1)
            self.box_items[box["id"]] = item
        self.select_box(selected_id)

    def select_box(self, box_id):
        self.selected_id = box_id if box_id in self.box_items else None
        for key, item in self.box_items.items():
            pen = QPen(QColor(DETECTION_COLOR), 3 if key == self.selected_id else 2)
            if item.data(1):
                pen.setColor(QColor(REFERENCE_COLOR))
                pen.setStyle(Qt.PenStyle.DashLine)
            elif self.pending:
                pen.setColor(QColor("#ffdc80" if key == self.selected_id else "#63c8f2"))
                pen.setStyle(Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            item.setPen(pen)
            fill = pen.color()
            fill.setAlpha(16)
            item.setBrush(fill)
        self.viewport().update()

    def focus_box(self, box_id):
        self.select_box(box_id)
        if box_id in self.box_items:
            rect = self.box_items[box_id].rect()
            self.fitInView(
                rect.adjusted(-rect.width(), -rect.height(), rect.width(), rect.height()),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
            self._fit = False
            self.zoom_changed.emit(self.transform().m11())

    def set_draw_mode(self, enabled):
        self.cancel()
        self.draw_mode = enabled
        self.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)

    def fit_image(self):
        if self.original_size[0]:
            self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
            self._fit = True
            self.zoom_changed.emit(self.transform().m11())

    def native_zoom(self):
        if self.original_size[0]:
            center = self.mapToScene(self.viewport().rect().center())
            self.resetTransform()
            self.centerOn(center)
            self._fit = False
            self.zoom_changed.emit(1.0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fit:
            self.fit_image()

    def wheelEvent(self, event):
        if not self.interactive:
            return
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        if not 0.005 <= self.transform().m11() * factor <= 20:
            return
        before = self.mapToScene(event.position().toPoint())
        self.scale(factor, factor)
        after = self.mapToScene(event.position().toPoint())
        delta = after - before
        self.translate(delta.x(), delta.y())
        self._fit = False
        self.zoom_changed.emit(self.transform().m11())
        event.accept()

    def _bounded(self, point):
        return QPointF(
            min(max(0, point.x()), self.original_size[0]), min(max(0, point.y()), self.original_size[1])
        )

    def mousePressEvent(self, event):
        self.setFocus()
        if not self.interactive:
            return
        point = self.mapToScene(event.position().toPoint())
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self.space_pressed
        ):
            self._pan = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif event.button() == Qt.MouseButton.LeftButton and self.draw_mode:
            if self.sceneRect().contains(point):
                self._start = point
                self._rubber = self.scene().addRect(QRectF(point, point), QPen(QColor(DETECTION_COLOR), 0))
                self._rubber.setZValue(20)
        elif event.button() == Qt.MouseButton.LeftButton:
            selected = self.box_items.get(self.selected_id)
            if selected:
                rect = selected.rect()
                corners = [rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()]
                for index, corner in enumerate(corners):
                    offset = self.mapFromScene(corner) - event.position().toPoint()
                    if abs(offset.x()) <= 8 and abs(offset.y()) <= 8:
                        self._edit = ("resize", self.selected_id, corners[3 - index], rect)
                        return
            chosen = next(
                (key for key, item in reversed(list(self.box_items.items())) if item.rect().contains(point)),
                None,
            )
            self.select_box(chosen)
            self.box_selected.emit(chosen or "")
            if chosen:
                self._edit = ("move", chosen, point, self.box_items[chosen].rect())
        event.accept()

    def mouseMoveEvent(self, event):
        point = self._bounded(self.mapToScene(event.position().toPoint()))
        if self._pan is not None:
            position = event.position().toPoint()
            delta = position - self._pan
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            self._pan = position
        elif self._start is not None:
            self._rubber.setRect(QRectF(self._start, point).normalized())
        elif self._edit:
            mode, box_id, anchor, rect = self._edit
            if mode == "resize":
                changed = QRectF(anchor, point).normalized()
            else:
                delta = point - anchor
                x = min(max(0, rect.x() + delta.x()), self.original_size[0] - rect.width())
                y = min(max(0, rect.y() + delta.y()), self.original_size[1] - rect.height())
                changed = QRectF(x, y, rect.width(), rect.height())
            self.box_items[box_id].setRect(changed)
            for child in self.box_items[box_id].childItems():
                child.setPos(changed.topLeft())
            self.viewport().update()
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._pan is not None:
            self._pan = None
            self.setCursor(Qt.CursorShape.CrossCursor if self.draw_mode else Qt.CursorShape.ArrowCursor)
        elif self._start is not None and event.button() == Qt.MouseButton.LeftButton:
            rect = QRectF(
                self._start, self._bounded(self.mapToScene(event.position().toPoint()))
            ).normalized()
            self.cancel()
            if rect.width() >= 2 and rect.height() >= 2:
                self.box_created.emit([rect.left(), rect.top(), rect.right(), rect.bottom()])
        elif self._edit and event.button() == Qt.MouseButton.LeftButton:
            _, box_id, _, before = self._edit
            rect = self.box_items[box_id].rect()
            self._edit = None
            if rect.width() >= 2 and rect.height() >= 2 and rect != before:
                self.box_edited.emit(box_id, [rect.left(), rect.top(), rect.right(), rect.bottom()])
            else:
                item = self.box_items[box_id]
                item.setRect(before)
                for child in item.childItems():
                    child.setPos(before.topLeft())
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if not self.draw_mode:
            self.fit_image()
        event.accept()

    def cancel(self):
        if self._rubber is not None:
            self.scene().removeItem(self._rubber)
        if self._edit:
            _, box_id, _, before = self._edit
            item = self.box_items[box_id]
            item.setRect(before)
            for child in item.childItems():
                child.setPos(before.topLeft())
        self._start = self._rubber = self._edit = None
        self._pan = None
        self.space_pressed = False

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        item = self.box_items.get(self.selected_id)
        if item:
            selected = item.rect()
            radius = 4 / max(self.transform().m11(), 0.001)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(item.pen().color())
            for point in (
                selected.topLeft(),
                selected.topRight(),
                selected.bottomLeft(),
                selected.bottomRight(),
            ):
                painter.drawRect(QRectF(point.x() - radius, point.y() - radius, radius * 2, radius * 2))
