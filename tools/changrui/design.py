"""看图器本地矢量图标与空画布。"""

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

STYLE = """
QWidget#Viewer { background:#10161f; color:#dae4ef; font-family:'Microsoft YaHei UI'; }
QWidget#Viewer QLabel { color:#b9c6d7; font-size:12px; }
QWidget#Viewer QToolBar {background:#1c2633; border:1px solid #2c3948; padding:5px; spacing:3px; border-radius:9px;}
QToolBar::separator {background:#344151; width:1px; margin:7px 6px;}
QToolButton { color:#d3dfeb; background:transparent; padding:7px; border-radius:5px; font-size:13px; }
QToolButton:hover, QPushButton:hover {background:#2d4053;}
QToolButton:disabled {color:#748397;}
QToolButton:checked {background:#185555; color:#9af5e5;}
QPushButton {background:#202d3e; color:#e3eaf4; border:1px solid #344356; border-radius:6px; padding:7px 15px;}
QPushButton#open {background:#67dfc5; color:#092721; font-weight:bold; padding:10px 28px; border:none;}
QPushButton#open:hover {background:#8fefd9;}
QWidget#Viewer QLabel#brand { color:#f4f8fc; font-weight:700; font-size:17px; }
QWidget#Viewer QLabel#headline { color:#f3f8ff; font-weight:600; font-size:22px; }
QWidget#Viewer QLabel#hint {color:#96abc1; font-size:13px;}
QWidget#Viewer QLabel#file {color:#82e1d0; font-weight:bold;}
QGraphicsView {border:1px solid #2c3948; border-radius:8px;}
"""

# 24 × 24 画布，折线坐标。
LINES = {
    "open": [(2, 18, 2, 5, 9, 5, 11, 8, 21, 8, 21, 11), (2, 19, 6, 12, 23, 12, 19, 20, 2, 20)],
    "prev": [(15, 5, 8, 12, 15, 19)],
    "next": [(9, 5, 16, 12, 9, 19)],
    "fit": [(3, 9, 3, 4, 9, 4), (15, 4, 21, 4, 21, 9), (21, 15, 21, 20, 15, 20), (9, 20, 3, 20, 3, 15)],
    "pixel": [(4, 9, 7, 6, 7, 18), (16, 9, 19, 6, 19, 18), (12, 9, 12, 10), (12, 15, 12, 16)],
    "cross": [(12, 2, 12, 8), (12, 16, 12, 22), (2, 12, 8, 12), (16, 12, 22, 12)],
    "ruler": [(2, 16, 16, 2, 22, 8, 8, 22, 2, 16), (6, 12, 9, 15), (10, 8, 12, 10), (14, 4, 17, 7)],
    "clear": [(6, 6, 18, 18), (18, 6, 6, 18)],
    "photo": [(3, 3, 21, 3, 21, 21, 3, 21, 3, 3), (3, 17, 9, 11, 14, 16, 17, 13, 21, 17)],
    "box": [
        (2, 8, 22, 8, 22, 20, 2, 20, 2, 8),
        (8, 8, 8, 4, 16, 4, 16, 8),
        (2, 13, 22, 13),
        (11, 12, 13, 12, 13, 15, 11, 15, 11, 12),
    ],
    "cab": [
        (12, 2, 22, 7, 22, 17, 12, 22, 2, 17, 2, 7, 12, 2),
        (2, 7, 12, 12, 22, 7),
        (12, 12, 12, 22),
        (7, 4.5, 17, 9.5),
    ],
    "app": [(3, 4, 21, 4, 21, 17, 3, 17, 3, 4), (12, 17, 12, 21), (8, 21, 16, 21), (8, 10, 11, 13, 16, 8)],
}


def glyph(name, size=18, color="#c8d8ea"):
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 12, size / 12)
    painter.setPen(
        QPen(
            QColor(color),
            1.65 if size < 28 else 1.3,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    for line in LINES[name]:
        for i in range(0, len(line) - 2, 2):
            painter.drawLine(QPointF(*line[i : i + 2]), QPointF(*line[i + 2 : i + 4]))
    if name == "cross":
        painter.drawEllipse(QRectF(5, 5, 14, 14))
    if name == "photo":
        painter.drawEllipse(QRectF(14, 6, 3, 3))
    painter.end()
    pix.setDevicePixelRatio(2)
    return pix


class EmptyCanvas(QWidget):
    def __init__(self, view, browse):
        super().__init__(view.viewport())
        self.setObjectName("empty")
        self.setAcceptDrops(False)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(14)

        def center(w):
            layout.addWidget(w, 0, Qt.AlignmentFlag.AlignHCenter)

        icon = QLabel()
        icon.setPixmap(glyph("photo", 46, "#63dbc4"))
        center(icon)
        center(QLabel("拖入图片开始浏览", objectName="headline"))
        center(QLabel("滚轮缩放    ·    ←  →  翻图    ·    M  测距", objectName="hint"))
        layout.addSpacing(8)
        button = QPushButton("打开图片     Ctrl+O", objectName="open")
        button.clicked.connect(browse)
        center(button)
        view.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
        return False


def decorate(viewer):
    from .association import choose_default

    viewer.setObjectName("Viewer")
    viewer.setStyleSheet(STYLE)
    viewer.file_label.setObjectName("file")
    viewer.setWindowIcon(QIcon(glyph("photo", 48, "#28b99d")))
    viewer.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    viewer.toolbar.setIconSize(QSize(17, 17))
    actions = [a for a in viewer.toolbar.actions() if not a.isSeparator()]
    for a, key in zip(actions, ("open", "prev", "next", "fit", "pixel", "cross", "ruler", "clear")):
        a.setIcon(QIcon(glyph(key)))
    bar = QHBoxLayout()
    bar.setContentsMargins(4, 0, 0, 2)
    logo = QLabel()
    logo.setPixmap(glyph("photo", 24, "#67dfc5"))
    bar.addWidget(logo)
    bar.addWidget(QLabel("昌瑞看图", objectName="brand"))
    bar.addStretch()
    for key, name, action, shortcut in (
        ("app", "设为看图应用", lambda: choose_default(viewer), ""),
        ("box", "工具箱", viewer.open_tools, "Ctrl+K"),
        ("cab", "CAB 工作台", viewer.open_cab, "Ctrl+Shift+B"),
    ):
        button = QPushButton(QIcon(glyph(key)), name)
        if shortcut:
            button.setShortcut(shortcut)
            button.setToolTip(f"{name}   {shortcut}")
        button.clicked.connect(action)
        bar.addWidget(button)
    viewer.layout().insertLayout(0, bar)
    viewer.empty = EmptyCanvas(viewer.view, viewer._browse_image)
