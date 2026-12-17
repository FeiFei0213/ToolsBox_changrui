import json
import sqlite3
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..catalog import CLASS, DETECT, LABEL, SEG, WIDTH
from ..export import polygons
from ..library import latest, save
from .canvas import ImageCanvas, PolygonCanvas, bind_shortcut
from .data import CATEGORIES
from .linked_data import DetectionSplit
from .linked_page import LinkedPage

STYLE = """
QWidget { color: #e7edf5; background: #202733; }
QWidget#topbar, QWidget#sidebar, QWidget#inspector { background: #273140; }
QLabel { background: transparent; }
QLabel[muted="true"] { color: #adbbcc; }
QPushButton, QLineEdit, QComboBox { background: #303d50; border: 1px solid #465672; border-radius: 5px; padding: 5px 10px; }
QPushButton:hover { background: #3c4d66; }
QPushButton:disabled { color: #8491a2; background: #263041; }
QPushButton[primary="true"] { background: #166b57; border-color: #3b9e83; }
QPushButton[danger="true"]:enabled { background: #673637; border-color: #a26363; }
QPushButton[danger="true"]:enabled:hover { background: #824748; }
QTabBar::tab { background: #2b3647; min-width: 124px; padding: 9px 18px; }
QTabBar::tab:selected { background: #395071; color: white; }
QTabWidget::pane { border: 1px solid #354358; }
QListWidget { background: #222b38; border: 1px solid #3b485d; border-radius: 4px; outline: none; }
QListWidget::item { padding: 8px 5px; }
QListWidget::item:selected { background: #395d86; }
QLineEdit:focus { border-color: #69b9ee; }
QStatusBar { background: #222c3b; color: #c7d5e5; }
QSplitter::handle { background: #3c495c; width: 4px; height: 4px; }
"""


def button(layout, title, callback):
    btn = QPushButton(title)
    btn.clicked.connect(callback)
    layout.addWidget(btn)
    return btn


def mark(row, state):
    if state.get("confirmed"):
        return "✓  " + row["key"]
    if state:
        return "◌  " + row["key"]
    return row["key"]


class ReviewWindow(QMainWindow):
    def __init__(self, task):
        super().__init__()
        self.task = task
        self.setStyleSheet(STYLE)
        self.resize(1370, 875)
        self.setWindowTitle(f"CAB  /  {task.kind}     ·     {task.name}     /     {task.folder}")
        if task.kind == DETECT:
            self.page = LinkedPage(self.notify)
            self.setCentralWidget(self.page)
            self.page.open([task.split], DetectionSplit(task.split))
            self.notify("R 补框 · 选择类别或按 Enter 确认 · D 下一张 · 仅完整确认的切片可导出")
        else:
            self.page = Samples(task, self.notify)
            self.setCentralWidget(self.page)

    def notify(self, text):
        self.statusBar().showMessage(text)

    def closeEvent(self, event):
        if isinstance(self.page, Samples) and self.page.high.vertices:
            self.notify("请闭合多边形，或按 Esc 取消")
            event.ignore()
            return
        super().closeEvent(event)


class Samples(QWidget):
    def __init__(self, task, notify):
        super().__init__()
        self.task = task
        self.notify = notify
        self.states = latest(task)
        self.row = -1
        self.is_polygon = task.kind in (SEG, WIDTH)
        root = QHBoxLayout(self)
        sidebar = QVBoxLayout()
        root.addLayout(sidebar)
        self.count = QLabel()
        sidebar.addWidget(self.count)
        search = QLineEdit()
        search.setPlaceholderText("查找样本或检测 ID")
        search.textChanged.connect(self.filter)
        sidebar.addWidget(search)
        self.list = QListWidget()
        self.list.setMaximumWidth(270)
        self.list.setMinimumWidth(180)
        sidebar.addWidget(self.list)
        for i, r in enumerate(task.items):
            self.list.addItem(mark(r, self.states.get(i, (0, {}))[1]))
            self.list.item(i).setToolTip(r["key"])
        right = QVBoxLayout()
        root.addLayout(right, 1)
        self.heading = QLabel()
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setWordWrap(True)
        right.addWidget(self.heading)
        self.high = PolygonCanvas()
        self.low = ImageCanvas()
        self.context = ImageCanvas()
        self.other = ImageCanvas()
        grid = QGridLayout()
        right.addLayout(grid, 1)
        self.panels = {}
        for j, (key, title, view) in enumerate(
            (
                ("low", "普通曝光", self.low),
                ("high", "高曝光 / 标注", self.high),
                ("context", "普通曝光 · 定位", self.context),
                ("other", "高曝光 · 参考 / 分类输入", self.other),
            )
        ):
            panel = QWidget()
            self.panels[key] = panel
            box = QVBoxLayout(panel)
            box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(QLabel(title))
            box.addWidget(view, 1)
            grid.addWidget(panel, j // 2, j % 2)
        self.syncing = False
        for a, b in ((self.low, self.high), (self.high, self.low)):
            a.view_changed.connect(partial(self.sync_view, a, b))
        self.high.changed.connect(self.edit)
        self.high.message.connect(notify)
        self.commands = QWidget()
        right.addWidget(self.commands)
        layout = QGridLayout(self.commands)
        if self.is_polygon:
            commands = QHBoxLayout()
            layout.addLayout(commands, 0, 0)
            self.label = QLineEdit("glue")
            self.label.setMaximumWidth(128)
            self.label.textChanged.connect(lambda v: setattr(self.high, "label", v))
            commands.addWidget(self.label)
            button(commands, "P  画多边形", self.high.begin)
            button(commands, "闭合", self.high.finish)
            button(commands, "删除选中", self.high.delete_selected)
            button(commands, "撤销", self.undo)
            commands.addStretch()
            button(commands, "确认并下一张", self.confirm).setProperty("primary", True)
            for key, action in (
                ("P", self.high.begin),
                ("Esc", self.high.cancel_polygon),
                ("Ctrl+Z", self.undo),
                ("Delete", self.high.delete_selected),
                ("Return", self.enter),
            ):
                bind_shortcut(self, [key], action)
        elif task.kind == CLASS:
            for j, name in enumerate((*CATEGORIES, "不确定")):
                title = f"{j:02d}  {name}" if j < len(CATEGORIES) else "X  不确定"
                b = QPushButton(title)
                action = partial(self.classify, name)
                b.clicked.connect(action)
                layout.addWidget(b, j // 4, j % 4)
                bind_shortcut(self, [str(j) if j < 10 else ("I" if j == 10 else "X")], action)
            bind_shortcut(self, ["Return"], self.accept_label)
            bind_shortcut(self, ["F"], partial(self.classify, "误报"))
        else:
            self.commands.hide()
        nav = QHBoxLayout()
        right.addLayout(nav)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        nav.addWidget(self.hint, 1)
        for key, title, d in (("A", "上一张", -1), ("D", "下一张", 1)):
            action = partial(self.step, d)
            button(nav, key + "  " + title, action)
            bind_shortcut(self, [key], action)
        self.list.currentRowChanged.connect(self.load)
        self.list.setCurrentRow(
            next((i for i in range(task.total) if not self.states.get(i, (0, {}))[1].get("confirmed")), 0)
        )

    def sync_view(self, origin, target):
        if (
            self.syncing
            or not origin.interactive
            or not target.interactive
            or origin.original_size != target.original_size
        ):
            return
        self.syncing = True
        try:
            target.setTransform(origin.transform())
            target.centerOn(origin.mapToScene(origin.viewport().rect().center()))
            target._fit = origin._fit
        finally:
            self.syncing = False

    def filter(self, query):
        for i, r in enumerate(self.task.items):
            self.list.item(i).setHidden(query.casefold() not in r["key"].casefold())

    def step(self, delta):
        for i in range(self.row + delta, self.task.total if delta > 0 else -1, delta):
            if not self.list.item(i).isHidden():
                self.list.setCurrentRow(i)
                return
        self.notify("当前筛选已到边界")

    def load(self, i):
        if i < 0:
            return
        if self.high.vertices:
            with QSignalBlocker(self.list):
                self.list.setCurrentRow(self.row)
            self.notify("请先闭合多边形或按 Esc")
            return
        self.row = i
        self.history = []
        r = self.task.items[i]
        self.version, self.state = self.states.get(i, (0, {}))
        self.commands.setEnabled(False)
        for canvas in (self.low, self.high, self.context, self.other):
            canvas.clear_image()
        self.high.cancel_polygon()
        self.high.set_polygons([])
        self.label_name = self.state.get("label") or r.get("label", "")
        self.heading.setText(f"{i + 1} / {self.task.total}    {r['key']}     {r.get('note', '')}")
        self.update_count()
        self.hint.setText("仅供查阅，未确认为训练样本")
        try:
            for key, canvas in (
                ("low", self.low),
                ("high", self.high),
                ("context", self.context),
                ("other", self.other),
            ):
                self.panels[key].setVisible(bool(r.get(key)) or key == "high")
                if r.get(key):
                    path = self.task.file(r[key])
                    im = QImageReader(str(path)).read()
                    if im.isNull():
                        raise ValueError(f"图片读取失败 · {path.name}")
                    canvas.set_image(im, im.size().toTuple())
            if not r.get("high"):
                self.notify("缺失高曝光图")
                return
            if self.is_polygon:
                shapes = self.state.get("shapes")
                if shapes is None and r.get("draft"):
                    draft = json.loads(self.task.file(r["draft"]).read_bytes())
                    if (draft["imageWidth"], draft["imageHeight"]) != self.high.original_size:
                        raise ValueError("预标注尺寸不符")
                    shapes = draft["shapes"]
                self.high.set_polygons(polygons(shapes or [], *self.high.original_size))
                self.hint.setText("预标注需确认 · 单击加点，右键闭合 · Esc 取消")
            if self.task.kind == CLASS:
                self.hint.setText(
                    f"原标签  {r.get('label', '')}    当前  {self.label_name}    Enter 确认 · F 误报"
                )
            if self.task.kind == WIDTH and not r.get("low"):
                raise ValueError("缺少普通曝光，暂不允许胶宽标注")
            self.commands.setEnabled(True)
            self.notify("已确认" if self.state.get("confirmed") else "未确认")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.notify(f"无法载入 · {exc}")

    def update_count(self):
        n = sum(bool(v[1].get("confirmed")) for v in self.states.values())
        self.count.setText(
            f"{self.task.kind}   ·   {n} / {self.task.total}"
            if self.task.kind in LABEL
            else f"{self.task.kind}   ·   {self.task.total} 条"
        )

    def store(self, value):
        if not self.commands.isEnabled():
            return False
        try:
            save(self.task, self.row, self.version, value)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.notify(f"保存失败 · {exc}")
            return False
        self.version += 1
        self.state = value
        self.states[self.row] = (self.version, value)
        self.list.item(self.row).setText(mark(self.task.items[self.row], value))
        self.update_count()
        self.notify(f"已保存第 {self.version} 版")
        return True

    def classify(self, name):
        if self.task.kind == CLASS and self.store(dict(label=name, confirmed=name in CATEGORIES)):
            self.label_name = name
            self.hint.setText("已保存 · " + name)
            self.step(1)

    def accept_label(self):
        if self.label_name in CATEGORIES:
            self.classify(self.label_name)

    def enter(self):
        if self.high.drawing:
            self.high.finish()
        else:
            self.confirm()

    def confirm(self):
        if self.high.drawing:
            self.notify("请先闭合多边形")
            return
        if (
            not self.high.polygons
            and QMessageBox.question(
                self,
                "确认空标注",
                "确认此图没有需要标注的区域？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self.store(dict(shapes=self.high.polygons, confirmed=True)):
            self.step(1)

    def edit(self, shapes):
        try:
            valid = polygons(shapes, *self.high.original_size)
        except ValueError as exc:
            self.notify(str(exc))
            return
        if self.store(dict(shapes=valid, confirmed=False)):
            self.history.append(self.high.polygons)
            self.high.cancel_polygon()
            self.high.set_polygons(valid)

    def undo(self):
        if not self.high.undo_vertex() and self.history:
            previous = self.history[-1]
            if self.store(dict(shapes=previous, confirmed=False)):
                self.high.set_polygons(self.history.pop())
