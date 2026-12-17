"""Private, content-addressed ONNX snapshots for the review workbench."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QIODevice, QLockFile, QSaveFile

ROLES = {"detector": "检测", "classifier": "分类"}


def _identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True)
class ModelChoice:
    path: Path
    identity: tuple

    @classmethod
    def from_path(cls, path):
        path = Path(path).resolve(strict=True)
        if path.suffix.lower() != ".onnx" or not path.is_file():
            raise ValueError("请选择 ONNX 模型文件。")
        return cls(path, _identity(path.stat()))


@dataclass(frozen=True)
class PinnedModel:
    source: str
    mtime_ns: int
    sha256: str
    confirmed_at: str


class ModelStore:
    def __init__(self, root):
        self.root = Path(root)
        self.manifest = self.root / "active.json"

    def path(self, pin):
        if not re.fullmatch("[0-9a-f]{64}", pin.sha256):
            raise ValueError("模型版本摘要无效。")
        return self.root / (pin.sha256 + ".onnx")

    def load(self):
        try:
            raw = self.manifest.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != set(ROLES):
            raise ValueError("模型配置缺少完整的检测、分类版本。")
        pins = {role: PinnedModel(**data[role]) for role in ROLES}
        for pin in pins.values():
            self.path(pin)
        return pins

    def _stage(self, choice, destination, confirmed_at):
        digest = hashlib.sha256()
        with choice.path.open("rb") as src, destination.open("xb") as dst:
            stat = os.fstat(src.fileno())
            if _identity(stat) != choice.identity:
                raise ValueError(f"{choice.path.name} 已发生变化，请重新选择。")
            while chunk := src.read(1024 * 1024):
                digest.update(chunk)
                dst.write(chunk)
            if (
                _identity(os.fstat(src.fileno())) != choice.identity
                or _identity(choice.path.stat()) != choice.identity
            ):
                raise ValueError(f"{choice.path.name} 在复制期间发生变化，请重新选择。")
            if not stat.st_size:
                raise ValueError(f"{choice.path.name} 是空文件。")
        return PinnedModel(str(choice.path), stat.st_mtime_ns, digest.hexdigest(), confirmed_at)

    def confirm(self, active, choices, validate=None):
        if not choices:
            return active
        if set(active) | set(choices) != set(ROLES):
            raise ValueError("首次启用时请选择检测模型和分类模型。")
        self.root.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.root / "activation.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise ValueError("另一工作台正在固定模型版本，请稍后重试。")
        try:
            if self.load() != active:
                raise ValueError("其他工作台已更换模型，请重新打开本工作台核对版本。")
            updated = dict(active)
            confirmed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            with TemporaryDirectory(dir=self.root) as staging:
                staged = {}
                for role, choice in choices.items():
                    staged[role] = Path(staging) / f"{role}.onnx"
                    new_pin = self._stage(choice, staged[role], confirmed_at)
                    previous = active.get(role)
                    if previous is None or (previous.source, previous.sha256) != (
                        new_pin.source,
                        new_pin.sha256,
                    ):
                        updated[role] = new_pin
                if validate:
                    validate([staged.get(role, self.path(updated[role])) for role in ROLES])
                for role, path in staged.items():
                    pin = updated[role]
                    blob = self.path(pin)
                    if blob.is_file():
                        with blob.open("rb") as existing:
                            if hashlib.file_digest(existing, "sha256").hexdigest() == pin.sha256:
                                continue
                    path.replace(blob)
            if active != updated:
                payload = json.dumps({role: asdict(pin) for role, pin in updated.items()}, ensure_ascii=False)
                stream = QSaveFile(str(self.manifest))
                content = payload.encode("utf-8")
                if not stream.open(QIODevice.OpenModeFlag.WriteOnly):
                    raise OSError(stream.errorString())
                if stream.write(content) != len(content) or not stream.commit():
                    raise OSError(stream.errorString())
            return updated
        finally:
            lock.unlock()
