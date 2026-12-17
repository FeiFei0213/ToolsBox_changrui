"""Shared image-level review progress for a CAB detection split."""

import json
import re

from PySide6.QtCore import QLockFile

from .data import _save_json
from .linked_data import PENDING_CATEGORIES


def machine_for(image):
    for value in (image.get("source_group"), image.get("machine"), image["file_name"]):
        match = re.match(r"^(T[12])(?:[:_./\\-]|$)", str(value), re.IGNORECASE)
        if match:
            return match[1].upper()
    return None


def pending_image(boxes):
    return any(
        not box.get("classification_excluded")
        and (
            not box.get("reviewed") or not box.get("defect_type") or box["defect_type"] in PENDING_CATEGORIES
        )
        for box in boxes
    )


class ImageProgress:
    def __init__(self, split):
        self.path = split.with_name("_image_review.json")

    def read(self):
        try:
            value = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        if (
            not isinstance(value, dict)
            or value.get("version") != 1
            or not isinstance(value.get("seen"), dict)
        ):
            raise ValueError(f"无法识别复核进度文件 {self.path.name}")
        return value["seen"]

    def update(self, image, seen):
        lock = QLockFile(str(self.path) + ".lock")
        if not lock.tryLock(500):
            raise OSError("其他窗口正在保存复核进度，请重试")
        try:
            entries = self.read()
            key, name = str(image["id"]), image["file_name"]
            if (entries.get(key) == name) != seen:
                if seen:
                    entries[key] = name
                else:
                    entries.pop(key, None)
                _save_json(self.path, {"version": 1, "seen": entries})
            return entries
        finally:
            lock.unlock()
