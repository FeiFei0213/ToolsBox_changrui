from __future__ import annotations

import copy

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPen, QPolygonF, QShortcut
from PySide6.QtWidgets import QGraphicsView

from .base_canvas import ReviewCanvas


def bind_shortcut(parent, keys, action):
    for key in keys:
        shortcut = QShortcut(QKeySequence(key), parent)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.setAutoRepeat(False)
        shortcut.activated.connect(action)


class ImageCanvas(ReviewCanvas):
    view_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setBackgroundBrush(QColor("#171d28"))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.zoom_changed.connect(lambda _: self.view_changed.emit())

    def mouseMoveEvent(self, event):
        panning = self._pan is not None
        super().mouseMoveEvent(event)
        if panning:
            self.view_changed.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self.space_pressed = True
            event.accept()
        else:
            QGraphicsView.keyPressEvent(self, event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self.space_pressed = False
            event.accept()
        else:
            QGraphicsView.keyReleaseEvent(self, event)

    def focusOutEvent(self, event):
        self.space_pressed = False
        super().focusOutEvent(event)


class PredictionCanvas(ImageCanvas):
    prediction_selected = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.prediction_rects = []
        self.highlighted_prediction = None

    def clear_image(self):
        self.set_predictions([])
        super().clear_image()

    def set_predictions(self, results):
        self.prediction_rects = []
        for result in results:
            left, top, right, bottom = result["bbox"]
            self.prediction_rects.append(QRectF(left, top, right - left, bottom - top))
        self.highlighted_prediction = None
        self.viewport().update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.draw_mode and not self.space_pressed:
            point = self.mapToScene(event.position().toPoint())
            hits = [i for i, rect in enumerate(self.prediction_rects) if rect.contains(point)]
            if hits:
                self.setFocus()
                # Prefer the smallest candidate when two predicted regions overlap.
                index = min(
                    hits, key=lambda i: self.prediction_rects[i].width() * self.prediction_rects[i].height()
                )
                self.highlighted_prediction = index
                self.prediction_selected.emit(index)
                self.viewport().update()
                event.accept()
                return
        super().mousePressEvent(event)

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for i, predicted in enumerate(self.prediction_rects):
            pen = QPen(QColor("#e5feff" if i == self.highlighted_prediction else "#36dfff"), 3)
            pen.setCosmetic(True)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRect(predicted)
        painter.restore()


class PolygonCanvas(ImageCanvas):
    changed = Signal(list)
    message = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.polygons = []
        self.vertices = []
        self.selected = None
        self.drawing = False
        self.label = "glue"
        self._drag_vertex = None
        self._hover = None

    def set_polygons(self, polygons):
        self.polygons = copy.deepcopy(polygons)
        self.selected = None
        self.viewport().update()

    def begin(self):
        if self.interactive:
            self.drawing = True
            self.selected = None
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.message.emit("单击添加顶点，Enter 或右键闭合")
            self.viewport().update()

    def cancel_polygon(self):
        self.vertices.clear()
        self._hover = None
        self.drawing = False
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.viewport().update()

    def undo_vertex(self):
        if not self.vertices:
            return False
        self.vertices.pop()
        self.viewport().update()
        return True

    def finish(self):
        if len(self.vertices) < 3:
            if self.drawing:
                self.message.emit("至少需要三个顶点")
            return
        self.changed.emit(
            [*self.polygons, {"label": self.label.strip(), "points": [[p.x(), p.y()] for p in self.vertices]}]
        )

    def delete_selected(self):
        if self.selected is not None and not self.drawing:
            self.changed.emit([shape for i, shape in enumerate(self.polygons) if i != self.selected])

    def _native_point(self, event):
        point = self.mapToScene(event.position().toPoint())
        width, height = self.original_size
        return QPointF(min(max(0, point.x()), width - 1), min(max(0, point.y()), height - 1))

    def mousePressEvent(self, event):
        self.setFocus()
        if not self.interactive:
            return
        button = event.button()
        if button == Qt.MouseButton.MiddleButton or (
            button == Qt.MouseButton.LeftButton and self.space_pressed
        ):
            super().mousePressEvent(event)
            return
        if button == Qt.MouseButton.RightButton and self.drawing:
            self.finish()
        elif button == Qt.MouseButton.LeftButton:
            point = self.mapToScene(event.position().toPoint())
            if self.drawing:
                if self.sceneRect().contains(point):
                    self.vertices.append(self._native_point(event))
            else:
                if self.selected is not None:
                    for i, coords in enumerate(self.polygons[self.selected]["points"]):
                        pos = self.mapFromScene(QPointF(*coords))
                        if (pos - event.position().toPoint()).manhattanLength() <= 10:
                            self._drag_vertex = i
                            return
                self.selected = next(
                    (
                        i
                        for i in range(len(self.polygons) - 1, -1, -1)
                        if QPolygonF([QPointF(*p) for p in self.polygons[i]["points"]]).containsPoint(
                            point, Qt.FillRule.OddEvenFill
                        )
                    ),
                    None,
                )
        self.viewport().update()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._pan is not None:
            super().mouseMoveEvent(event)
            return
        if self.interactive and self.drawing:
            self._hover = self._native_point(event)
            self.viewport().update()
        event.accept()

    def mouseReleaseEvent(self, event):
        if self._pan is not None:
            super().mouseReleaseEvent(event)
            if self.drawing:
                self.setCursor(Qt.CursorShape.CrossCursor)
        elif self._drag_vertex is not None:
            polygons = copy.deepcopy(self.polygons)
            point = self._native_point(event)
            polygons[self.selected]["points"][self._drag_vertex] = [point.x(), point.y()]
            self._drag_vertex = None
            self.changed.emit(polygons)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if self.drawing:
            self.finish()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def drawForeground(self, painter, rect):
        super().drawForeground(painter, rect)
        radius = 4 / max(self.transform().m11(), 0.001)
        for i, shape in enumerate(self.polygons):
            color = QColor("#ffdc80" if i == self.selected else "#66ecbb")
            pen = QPen(color, 2)
            pen.setCosmetic(True)
            painter.setPen(pen)
            fill = QColor(color)
            fill.setAlpha(58)
            painter.setBrush(fill)
            points = [QPointF(*coords) for coords in shape["points"]]
            painter.drawPolygon(QPolygonF(points))
            if i == self.selected:
                painter.setBrush(color)
                for point in points:
                    painter.drawEllipse(
                        QRectF(point.x() - radius, point.y() - radius, 2 * radius, 2 * radius)
                    )
        if self.vertices:
            pen = QPen(QColor("#ffdc80"), 2)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.setBrush(QColor("#ffdc80"))
            points = [*self.vertices, self._hover] if self._hover is not None else self.vertices
            painter.drawPolyline(QPolygonF(points))
            for point in self.vertices:
                painter.drawEllipse(QRectF(point.x() - radius, point.y() - radius, 2 * radius, 2 * radius))
