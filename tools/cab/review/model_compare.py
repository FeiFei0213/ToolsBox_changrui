from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QProcess,
    QProcessEnvironment,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .model_store import ROLES, ModelChoice, ModelStore


def _label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _description(pin):
    if pin is None:
        return "尚未启用"
    confirmed = datetime.fromisoformat(pin.confirmed_at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    return f"{Path(pin.source).name}\n确认于 {confirmed}  ·  SHA-256 {pin.sha256[:12]}"


class ModelDialog(QDialog):
    def __init__(self, active, weights_root, parent):
        super().__init__(parent)
        self.setWindowTitle("模型对照 · 版本设置")
        self.setMinimumWidth(480)
        self.active = active
        self.weights_root = weights_root
        self.choices = {}
        self.pending = {}
        layout = QVBoxLayout(self)
        layout.addWidget(_label("选择用于对照的单文件 ONNX 模型。确认后，工作台将保存本次选择的版本。"))
        for role, name in ROLES.items():
            form = QFormLayout()
            current = active.get(role)
            details = _label(_description(current))
            details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if current:
                details.setToolTip(f"{current.source}\nSHA-256 {current.sha256}")
            form.addRow(f"当前{name}模型", details)
            row = QHBoxLayout()
            pending = _label("沿用当前版本" if current else "请选择模型文件")
            self.pending[role] = pending
            row.addWidget(pending, 1)
            choose = QPushButton(f"选择{name}模型…")
            choose.clicked.connect(partial(self._browse, role))
            row.addWidget(choose)
            form.addRow("本次选择", row)
            layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.confirm_button = buttons.addButton("确认使用", QDialogButtonBox.ButtonRole.AcceptRole)
        self.confirm_button.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self, role):
        filename, _ = QFileDialog.getOpenFileName(
            self, f"选择{ROLES[role]}模型", str(self.weights_root), "ONNX 模型 (*.onnx)"
        )
        if not filename:
            return
        try:
            choice = ModelChoice.from_path(filename)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "无法选择模型", str(error))
            return
        self.choices[role] = choice
        self.pending[role].setText(choice.path.name)
        self.pending[role].setToolTip(str(choice.path))
        self.confirm_button.setEnabled(set(self.active) | set(self.choices) == set(ROLES))


class _PinSignals(QObject):
    done = Signal(object, str)


class _PinTask(QRunnable):
    def __init__(self, store, active, choices, python, worker, env):
        super().__init__()
        self.signals = _PinSignals()
        self.store, self.active, self.choices = store, active, choices
        self.python, self.worker, self.env = python, worker, env

    def validate(self, paths):
        result = subprocess.run(
            [self.python, "-u", str(self.worker), "--validate-model", *map(str, paths)],
            env=self.env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise ValueError(result.stderr.strip() or "模型校验失败，请确认所选文件。")

    def run(self):
        try:
            updated = self.store.confirm(self.active, self.choices, self.validate)
        except Exception as error:
            self.signals.done.emit(None, str(error))
        else:
            self.signals.done.emit(updated, "")


def _predictions(output):
    lines = output.strip().splitlines()
    if not lines:
        raise ValueError("推理程序没有返回结果。")
    predictions = json.loads(lines[-1])
    if not isinstance(predictions, list):
        raise ValueError("推理结果格式无效。")
    for item in predictions:
        if not isinstance(item, dict):
            raise ValueError("预测框格式无效。")
        box = item.get("bbox")
        if (
            not isinstance(box, list)
            or len(box) != 4
            or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in box)
        ):
            raise ValueError("预测框坐标无效。")
        if box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError("预测框尺寸无效。")
        score = item.get("score")
        if (
            not isinstance(item.get("category"), str)
            or not isinstance(score, (int, float))
            or not 0 <= score <= 1
        ):
            raise ValueError("预测类别或置信度无效。")
    return predictions


class ModelComparePanel(QWidget):
    predictions_changed = Signal(list)

    def __init__(
        self, parent=None, *, cache_root=None, python_executable=None, worker_path=None, weights_root=None
    ):
        super().__init__(parent)
        app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
        self.store = ModelStore(cache_root or app_data / "ChangRuiToolbox/CAB/models")
        self.weights_root = Path(weights_root or Path.home())
        fallback = "python" if getattr(sys, "frozen", False) else sys.executable
        self.python = str(python_executable or os.environ.get("CAB_WORKBENCH_INFERENCE_PYTHON") or fallback)
        self.worker = Path(worker_path or os.environ["CAB_WORKBENCH_WORKER"])
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        self.image = None
        self.results = []
        self.process = None
        self.pin_task = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.versions = QPushButton("模型版本…")
        self.run_button = QPushButton("检测并分类")
        self.show_boxes = QCheckBox("显示预测框")
        self.show_boxes.setChecked(True)
        for control in (self.versions, self.run_button, self.show_boxes):
            row.addWidget(control)
        row.addStretch()
        layout.addLayout(row)
        self.status = _label()
        layout.addWidget(self.status)
        self.versions.clicked.connect(self._choose_models)
        self.run_button.clicked.connect(self._run)
        self.show_boxes.toggled.connect(self._publish)
        QApplication.instance().aboutToQuit.connect(self._cancel_process)
        try:
            self.active = self.store.load()
        except (ValueError, TypeError, OSError) as error:
            self.active = {}
            self.status.setText(f"无法读取模型配置：{error}")
        self._controls()
        if not self.status.text():
            self._idle_status()

    def _controls(self):
        self.versions.setEnabled(self.pin_task is None)
        self.run_button.setEnabled(
            bool(self.active and self.image and self.pin_task is None and self.process is None)
        )
        self.versions.setToolTip(
            "\n".join(f"{name}：{_description(self.active.get(role))}" for role, name in ROLES.items())
        )

    def _idle_status(self):
        if self.pin_task:
            self.status.setText("正在校验并固定所选模型版本…")
        elif not self.active:
            self.status.setText("请先选择并确认检测和分类模型。")
        else:
            self.status.setText("点击“检测并分类”查看本图预测。" if self.image else "请选择一张图像。")

    @Slot()
    def _choose_models(self):
        dialog = ModelDialog(self.active, self.weights_root, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.choices:
            self.pin_task = _PinTask(
                self.store, self.active, dialog.choices, self.python, self.worker, self.env
            )
            self.pin_task.signals.done.connect(self._pin_finished)
            self._cancel_process()
            self._controls()
            self._idle_status()
            QThreadPool.globalInstance().start(self.pin_task)
        dialog.deleteLater()

    @Slot(object, str)
    def _pin_finished(self, updated, error):
        self.pin_task = None
        if error:
            self.status.setText(f"模型未切换：{error}")
        else:
            if self.active != updated:
                self.active = updated
                self._clear()
            self._idle_status()
        self._controls()

    def _cancel_process(self):
        old, self.process = self.process, None
        if old is not None:
            old.kill()

    def _clear(self):
        self.results = []
        self._publish()

    def _publish(self):
        self.predictions_changed.emit(self.results if self.show_boxes.isChecked() else [])

    def set_image(self, path_or_none):
        image = Path(path_or_none) if path_or_none else None
        if self.image == image:
            return
        self.image = image
        self._cancel_process()
        self._clear()
        self._controls()
        self._idle_status()

    def select_prediction(self, index):
        if self.show_boxes.isChecked() and 0 <= index < len(self.results):
            item = self.results[index]
            self.status.setText(
                f"预测 {index + 1}/{len(self.results)}　{item['category']}　检测置信度 {item['score']:.1%}"
            )

    @Slot()
    def _run(self):
        if not self.run_button.isEnabled():
            return
        self._clear()
        process = QProcess(self)
        self.process = process
        env = QProcessEnvironment()
        for key, value in self.env.items():
            env.insert(key, value)
        process.setProcessEnvironment(env)
        process.errorOccurred.connect(self._process_error)
        process.finished.connect(self._finished)
        self._controls()
        self.status.setText("正在运行本图…")
        paths = [str(self.store.path(self.active[role])) for role in ROLES]
        process.start(self.python, ["-u", str(self.worker), *paths, str(self.image)])

    @Slot(QProcess.ProcessError)
    def _process_error(self, error):
        process = self.sender()
        if error == QProcess.ProcessError.FailedToStart:
            if self.process is process:
                self.process = None
                self.status.setText(f"无法启动推理解释器 {self.python}：{process.errorString()}")
                self._controls()
            process.deleteLater()

    @Slot(int, QProcess.ExitStatus)
    def _finished(self, code, reason):
        process = self.sender()
        process.deleteLater()
        if process is not self.process:
            return
        self.process = None
        self._controls()
        if reason != QProcess.ExitStatus.NormalExit or code:
            detail = bytes(process.readAllStandardError()).decode("utf-8", "replace").strip()
            self.status.setText(f"推理失败：{detail or process.errorString()}")
            return
        try:
            self.results = _predictions(bytes(process.readAllStandardOutput()).decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            self.status.setText(f"读取预测失败：{error}")
            return
        self.status.setText(f"本图共 {len(self.results)} 个预测框。" if self.results else "本图未检出 NG。")
        self._publish()
