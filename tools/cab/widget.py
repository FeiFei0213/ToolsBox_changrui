"""CAB 工作台，选择独立库后才会产生文件。"""

import logging
import os
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QDate, QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from tools.changrui.design import glyph

from .catalog import INLET, LABEL, scan_package
from .export import export, reviewed
from .library import create_library, ingest, tasks, verify
from .review.app import ReviewWindow

STYLE = """
QWidget#cab {background:#f2f5f8;color:#203248;font-family:'Microsoft YaHei UI';font-size:13px;}
QLabel {color:#53667c;background:transparent;}
QLabel#title {color:#13293c;font-size:24px;font-weight:bold;}
QLabel#eyebrow {color:#117369;font-weight:bold;font-size:12px;}
QFrame#panel {border-radius:12px;border:1px solid #dce4ec;background:white;}
QPushButton,QComboBox,QLineEdit {border:1px solid #cbd7e2;border-radius:6px;background:white;
color:#213e56;padding:8px 14px;}
QPushButton:hover {background:#eaf3f5;border-color:#a5becd;}
QPushButton:disabled {background:#f5f7fa;color:#94a5b4;}
QPushButton#primary:enabled {color:white;background:#08796c;border-color:#08796c;font-weight:bold;}
QPushButton#primary:hover {background:#09665d;}
QTableWidget {background:white;color:#203448;border:none;selection-background-color:#dcf3ee;selection-color:#114e45;outline:0;}
QHeaderView::section {background:#f0f5f8;color:#52677e;border:0;padding-left:8px;height:38px;}
QProgressBar {border:0;border-radius:3px;background:#d8e3e8;max-height:6px;}
QProgressBar::chunk {background:#129282;border-radius:3px;}
"""


class Job(QThread):
    update = Signal(str, int)

    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn = fn
        self.error = None
        self.result = None
        self.last = 0

    def progress(self, text, value):
        if self.isInterruptionRequested():
            raise InterruptedError("任务已取消")
        if monotonic() - self.last > 0.14:
            self.update.emit(text, value)
            self.last = monotonic()

    def run(self):
        try:
            self.result = self.fn(self.progress)
        except Exception as exc:
            logging.exception("CAB 后台任务失败")
            self.error = str(exc) or type(exc).__name__


def action(layout, text, fn, primary=False):
    b = QPushButton(text)
    if primary:
        b.setObjectName("primary")
    b.clicked.connect(fn)
    layout.addWidget(b)
    return b


def plain(text=""):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setWordWrap(True)
    return w


class CabWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CAB 数据工作台 · 昌瑞")
        self.setWindowIcon(QIcon(glyph("cab", 48, "#0b8a78")))
        self.resize(1130, 730)
        self.settings = QSettings("ChangRui", "CABData")
        path = self.settings.value("library", "")
        self.library = Path(path) if path and (Path(path) / "cab.sqlite3").is_file() else None
        self.job = None
        self.windows = {}
        self.entries = []
        w = QWidget(objectName="cab")
        self.setCentralWidget(w)
        w.setStyleSheet(STYLE)
        root = QVBoxLayout(w)
        root.setContentsMargins(26, 22, 26, 20)
        root.setSpacing(14)
        self.controls = QWidget()
        head = QHBoxLayout(self.controls)
        head.setContentsMargins(0, 0, 0, 0)
        title = QVBoxLayout()
        title.addWidget(QLabel("CAB    /    数据与标注", objectName="eyebrow"))
        title.addWidget(QLabel("现场数据工作台", objectName="title"))
        head.addLayout(title)
        head.addStretch()
        action(head, "现场采集", self.collect)
        action(head, "选择工作库", self.choose)
        action(head, "导入分割", lambda: self.pick(True))
        action(head, "导入现场包", lambda: self.pick(False), True)
        root.addWidget(self.controls)
        self.path = plain()
        root.addWidget(self.path)
        self.panel = QFrame(objectName="panel")
        card = QVBoxLayout(self.panel)
        card.setContentsMargins(16, 18, 16, 18)
        card.setSpacing(13)
        filters = QHBoxLayout()
        self.total = plain()
        filters.addWidget(self.total, 1)
        self.category = QComboBox()
        self.category.currentIndexChanged.connect(self.filter)
        filters.addWidget(self.category)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(212)
        self.search.setPlaceholderText("搜索机台、批次或任务")
        self.search.textChanged.connect(self.filter)
        filters.addWidget(self.search)
        action(filters, "刷新", self.refresh)
        card.addLayout(filters)
        self.stack = QStackedWidget()
        card.addWidget(self.stack, 1)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["任务类型", "来源批次 / 所在目录", "数量", "已确认", "批次缺曝光"]
        )
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(49)
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 145)
        self.table.setColumnWidth(4, 116)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self.selected)
        self.table.doubleClicked.connect(self.open_task)
        self.stack.addWidget(self.table)
        empty = QWidget()
        intro = QVBoxLayout(empty)
        intro.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro.setSpacing(16)
        logo = QLabel()
        logo.setPixmap(glyph("cab", 52, "#108d7c"))
        intro.addWidget(logo, 0, Qt.AlignmentFlag.AlignHCenter)
        intro.addWidget(
            QLabel("将现场数据整理为标注任务", objectName="title"), 0, Qt.AlignmentFlag.AlignHCenter
        )
        self.help = plain(
            "选择独立工作库，再导入 T1、T2 或两者的上级目录。\n导入前先预览，原始数据与旧版标注保持不变。"
        )
        self.help.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro.addWidget(self.help)
        self.start = QPushButton("选择工作库", objectName="primary")
        self.start.clicked.connect(lambda: self.pick(False) if self.library else self.choose())
        intro.addWidget(self.start, 0, Qt.AlignmentFlag.AlignHCenter)
        self.stack.addWidget(empty)
        row = QHBoxLayout()
        self.verify_button = action(row, "核验原件", self.check)
        self.directory = action(row, "批次目录", self.browse)
        row.addStretch()
        self.export_button = action(row, "导出训练快照", self.publish)
        self.open_button = action(row, "打开任务", self.open_task, True)
        card.addLayout(row)
        root.addWidget(self.panel, 1)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.hide()
        root.addWidget(self.bar)
        bottom = QHBoxLayout()
        self.notice = plain("仅在本地处理数据 · 不会自动清理现场文件")
        bottom.addWidget(self.notice, 1)
        self.cancel = action(bottom, "取消任务", self.stop)
        self.cancel.hide()
        root.addLayout(bottom)
        self.refresh()

    def collect(self):
        from .collect import collect

        dialog = QDialog(self)
        dialog.setWindowTitle("现场采集 · 只读")
        form = QFormLayout(dialog)
        machine = QComboBox()
        machine.addItems(["T1", "T2"])
        machine.setCurrentText(os.environ.get("COMPUTERNAME", ""))
        form.addRow("机台", machine)
        start = QDateEdit(QDate.currentDate().addDays(-1))
        end = QDateEdit(start.date())
        for name, field in (("开始日期", start), ("结束日期（含当天）", end)):
            field.setCalendarPopup(True)
            field.setDisplayFormat("yyyy-MM-dd")
            form.addRow(name, field)
        replay = QCheckBox("同时保留其余 OK 件双曝光整图和回放参数")
        form.addRow(replay)
        form.addRow(
            QLabel("提取 NG、有框及报警摘要中的窄胶记录。\n接下来依次选择数据库、原图根目录和待拷位置。")
        )
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if not dialog.exec():
            return
        db, _ = QFileDialog.getOpenFileName(
            self, "选择现场 SQLite 数据库", "", "数据库 (*.db *.sqlite *.sqlite3)"
        )
        if not db:
            return
        source = QFileDialog.getExistingDirectory(self, "选择 results.v2 下的 CAB 原图目录")
        if not source:
            return
        parent = QFileDialog.getExistingDirectory(self, "选择待拷包存放位置（建议现场 D 盘）")
        if parent:
            args = (
                Path(db),
                Path(source),
                Path(parent),
                machine.currentText(),
                start.date().toPython(),
                end.date().toPython(),
                replay.isChecked(),
            )
            self.run(lambda progress: collect(*args, progress), self.published)

    def choose(self):
        path = QFileDialog.getExistingDirectory(self, "选择存放 CAB_Workspace 的目录，或已有工作库")
        if not path:
            return
        parent = Path(path)
        if parent.name == "CAB_Workspace":
            parent = parent.parent
        try:
            self.library = create_library(parent)
            self.settings.setValue("library", str(self.library))
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, "无法打开工作库", str(exc))

    def run(self, fn, done):
        if self.job:
            return
        self.controls.setEnabled(False)
        self.panel.setEnabled(False)
        self.bar.setValue(0)
        self.bar.show()
        self.cancel.show()
        self.job = Job(fn, self)
        self.on_done = done
        self.job.update.connect(self.status)
        self.job.finished.connect(self.finished)
        self.job.start()

    def status(self, text, value):
        self.notice.setText(text)
        self.bar.setValue(value)

    def stop(self):
        if self.job:
            self.job.requestInterruption()

    def finished(self):
        job = self.job
        self.job = None
        self.panel.setEnabled(True)
        self.controls.setEnabled(True)
        self.bar.hide()
        self.cancel.hide()
        job.deleteLater()
        if job.error:
            self.notice.setText(job.error)
        else:
            self.on_done(job.result)

    def closeEvent(self, event):
        if self.job:
            self.notice.setText("后台处理中，请先取消或等待完成")
            event.ignore()
            return
        for window in list(self.windows.values()):
            if not window.close():
                event.ignore()
                return
        super().closeEvent(event)

    def pick(self, segmentation):
        if not self.library:
            self.choose()
        if not self.library:
            return
        folder = QFileDialog.getExistingDirectory(
            self, "选择分割切片目录" if segmentation else "选择现场包或 T1 / T2 目录"
        )
        if folder:
            self.run(
                lambda progress: scan_package(Path(folder), segmentation=segmentation, progress=progress),
                self.preview,
            )

    def preview(self, scan):
        text = [
            f"{scan.root.name}    ·    {len(scan.sizes):,} 个文件    ·    {sum(scan.sizes.values()) / 2**30:.2f} GiB",
            f"大小核对表 {scan.sheets} 份" if scan.sheets else "没有现场大小核对表，仅能验证现有文件",
            f"检测组 {len(scan.frames):,}    ·    缺曝光 {len(scan.missing):,} 组",
            "",
        ]
        counts = {}
        for (kind, _), items in scan.tasks.items():
            counts[kind] = counts.get(kind, 0) + sum(r.get("count", 1) for r in items)
        text.extend(f"{kind}    {count:,}" for kind, count in counts.items())
        text.extend(["", f"归档到 {self.library}", "校验并导入以上数据？"])
        self.notice.setText("预览完成")
        if QMessageBox.question(self, "导入预览", "\n".join(text)) == QMessageBox.StandardButton.Yes:
            self.run(lambda progress: ingest(self.library, scan, progress), self.imported)

    def imported(self, message):
        self.search.clear()
        self.category.setCurrentIndex(0)
        self.notice.setText(message)
        self.refresh()

    def refresh(self):
        self.path.setText(
            f"当前工作库    {self.library}"
            if self.library
            else "尚未选择工作库    ·    现用复判软件与此工作台独立运行"
        )
        self.start.setText("导入现场包" if self.library else "选择工作库")
        try:
            self.entries = tasks(self.library) if self.library else []
        except Exception as exc:
            self.notice.setText(str(exc))
            self.entries = []
        old = self.category.currentText()
        self.category.blockSignals(True)
        self.category.clear()
        self.category.addItems(["全部类型"] + sorted(set(t.kind for t in self.entries)))
        self.category.setCurrentText(old)
        self.category.blockSignals(False)
        self.total.setText(f"{len({t.batch for t in self.entries})} 个批次   /   {len(self.entries)} 个任务")
        self.entries.sort(key=lambda t: (t.kind not in LABEL, LABEL.index(t.kind) if t.kind in LABEL else 99))
        self.table.setRowCount(len(self.entries))
        for i, t in enumerate(self.entries):
            title = f"{t.name}   /   {t.folder}" if t.folder != "." else t.name
            try:
                done = f"{reviewed(t):,}" if t.kind in LABEL else "参考资料"
            except Exception as exc:
                done = "读取失败"
                self.notice.setText(str(exc))
            for j, value in enumerate(
                (t.kind, title, f"{t.total:,}", done, str(t.missing) if t.missing else "—")
            ):
                cell = QTableWidgetItem(value)
                cell.setToolTip(value)
                self.table.setItem(i, j, cell)
        self.stack.setCurrentIndex(0 if self.entries else 1)
        self.filter()

    def filter(self):
        first = None
        for i, t in enumerate(self.entries):
            ok = (not self.category.currentIndex() or t.kind == self.category.currentText()) and (
                self.search.text().strip().lower() in f"{t.kind} {t.name} {t.folder}".lower()
            )
            self.table.setRowHidden(i, not ok)
            if ok and first is None:
                first = i
        self.table.clearSelection()
        if first is not None:
            self.table.selectRow(first)
        self.selected()

    def current(self):
        cells = self.table.selectedItems()
        return self.entries[cells[0].row()] if cells and cells[0].row() < len(self.entries) else None

    def selected(self):
        t = self.current()
        for b in (self.directory, self.verify_button, self.open_button):
            b.setEnabled(bool(t))
        self.export_button.setEnabled(bool(t and t.kind in LABEL))

    def open_task(self):
        task = self.current()
        if not task:
            return
        if task.kind == INLET:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(task.file(task.items[0]["key"]).parent)))
            return
        key = (task.library, task.id)
        try:
            if key not in self.windows:
                w = ReviewWindow(task)
                w.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                w.destroyed.connect(lambda _obj=None, key=key: self.closed(key))
                self.windows[key] = w
            self.windows[key].showNormal()
            self.windows[key].raise_()
        except Exception as exc:
            logging.exception("打开标注任务失败")
            QMessageBox.warning(self, "任务无法打开", str(exc))

    def closed(self, key):
        self.windows.pop(key, None)
        if self.isVisible():
            self.refresh()

    def check(self):
        t = self.current()
        self.run(lambda progress: verify(t.library, t.batch, progress), self.notice.setText)

    def browse(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.current().base.parent)))

    def publish(self):
        t = self.current()
        self.run(lambda progress: export(t, progress), self.published)

    def published(self, path):
        self.notice.setText(f"已导出至 {path}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
