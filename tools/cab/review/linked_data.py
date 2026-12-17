"""CAB COCO slices: one stable annotation ID for the NG box and its classification."""

import json
import math
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QLockFile

from .data import (
    CATEGORIES,
    MANUAL_CONFIRMATION_CATEGORY,
    UNCERTAIN_CATEGORY,
    _save_json,
)

COCO_NAME = "_annotations.coco.json"
REVIEW_FOLDERS = ("未划分", "仅局部_未划分", "train", "valid", "val", "test", "待复核", "仅局部_待复核")
ORIGINAL_ALARMS_NAME = "_original_alarms.json"
NEGATIVES = "classification_negatives"
PENDING_CATEGORIES = (UNCERTAIN_CATEGORY, MANUAL_CONFIRMATION_CATEGORY)
CLASSIFICATION_KEYS = ("defect_type", "reviewed", "iscrowd")
EXCLUDED_ROWS = "cab_excluded_records"


def review_data(raw):
    data = json.loads(raw.decode("utf-8-sig"))
    for group, records in data.pop(EXCLUDED_ROWS, {}).items():
        for index, entry in records:
            data[group].insert(index, entry)
    for box in data["annotations"]:
        if box.get("classification_excluded") and "cab_saved_defect_type" in box:
            box["defect_type"] = box.pop("cab_saved_defect_type")
    return data


def training_data(data):
    """Keep excluded records recoverable outside the COCO training arrays."""
    output = data.copy()
    archive = {}
    excluded_images = {im["id"] for im in data["images"] if im.get("detection_excluded")}
    for group in ("images", "annotations", NEGATIVES):
        if group not in data:
            continue
        active = []
        for index, entry in enumerate(data[group]):
            image_id = entry["id"] if group == "images" else entry["image_id"]
            hidden_box = group == "annotations" and entry.get("detection_excluded")
            hidden_negative = group == NEGATIVES and entry.get("classification_excluded")
            if image_id in excluded_images or hidden_box or hidden_negative:
                archive.setdefault(group, []).append([index, entry])
                continue
            if group == "annotations" and entry.get("classification_excluded") and "defect_type" in entry:
                entry = entry.copy()
                entry["cab_saved_defect_type"] = entry["defect_type"]
                entry["defect_type"] = None
            active.append(entry)
        output[group] = active
    if archive:
        output[EXCLUDED_ROWS] = archive
    return output


def find_splits(root):
    if (root / COCO_NAME).is_file():
        return [root / COCO_NAME]
    return [root / name / COCO_NAME for name in REVIEW_FOLDERS if (root / name / COCO_NAME).is_file()]


class DetectionSplit:
    def __init__(self, path):
        self.path = path
        self.reload()

    def reload(self):
        raw = self.path.read_bytes()
        self._load(review_data(raw))
        path = self.path.with_name(ORIGINAL_ALARMS_NAME)
        try:
            alarms = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            alarms = {}
        self.original_alarms = alarms if isinstance(alarms, dict) else {}

    def original_alarm_for(self, box):
        entry = self.original_alarms.get(str(box["id"]))
        if not isinstance(entry, dict) or entry.get("file_name") != self.images[box["image_id"]]["file_name"]:
            return None
        alarms = entry.get("alarms")
        if isinstance(alarms, list) and all(isinstance(alarm, str) and alarm for alarm in alarms):
            return "、".join(alarms) or None
        return None

    def _load(self, data):
        ng = [c["id"] for c in data["categories"] if c["name"].lower() == "ng"]
        if len(ng) != 1 or len(data["categories"]) != 1:
            raise ValueError("请选择 CAB 单类 ng 的检测标注文件")
        self.ng_id = ng[0]
        self.images = {im["id"]: im for im in data["images"]}
        if len(self.images) != len(data["images"]):
            raise ValueError("检测图片 ID 重复")
        if len({im["file_name"].casefold() for im in self.images.values()}) != len(self.images):
            raise ValueError("检测图片文件名重复")
        for im in self.images.values():
            filename = im["file_name"]
            if (
                Path(filename).name != filename
                or ":" in filename
                or Path(filename).suffix.lower() not in (".jpg", ".jpeg", ".bmp", ".png", ".tif", ".tiff")
            ):
                raise ValueError("检测切片必须位于当前划分内")
        self.by_image = {key: [] for key in self.images}
        self.boxes = {}
        self.classification_reference_ids = {str(box["id"]) for box in data.get(NEGATIVES, [])}
        for group in ("annotations", NEGATIVES):
            for box in data.get(group, []):
                key = str(box["id"])
                if key in self.boxes or box["image_id"] not in self.images:
                    raise ValueError("标注 ID 重复或无法匹配图片")
                self.boxes[key] = box
                self.by_image[box["image_id"]].append(box)
        self.data = data

    def restore_classification(self, image_id, before, after):
        return self.save_box(image_id, str(after["id"]), _restore=(before, after))

    @contextmanager
    def _locked_image(self, image_id):
        image = self.images[image_id]
        lock = QLockFile(str(self.path) + ".lock")
        if not lock.tryLock(0):
            raise OSError("其他窗口正在保存这个划分，请稍后重试")
        try:
            raw = self.path.read_bytes()
            self._load(review_data(raw))
            if self.images.get(image_id) != image:
                raise ValueError("图片记录已变化，请重新打开")
            yield raw
        finally:
            lock.unlock()

    def _write(self, raw, data):
        backup = self.path.with_suffix(".original.json")
        if not backup.exists():
            tmp = backup.with_name(f".{backup.name}.{uuid4().hex}.tmp")
            try:
                tmp.write_bytes(raw)
                tmp.replace(backup)
            finally:
                tmp.unlink(missing_ok=True)
        # 以逐框增量保留历史，避免每次复判额外存一份完整 COCO。
        previous = {
            str(box["id"]): box for group in ("annotations", NEGATIVES) for box in self.data.get(group, [])
        }
        changed = [
            box.copy()
            for group in ("annotations", NEGATIVES)
            for box in data.get(group, [])
            if previous.get(str(box["id"])) != box
        ]
        if changed:
            from datetime import datetime, timezone

            data["cab_revisions"] = [
                *data.get("cab_revisions", []),
                dict(saved=datetime.now(timezone.utc).isoformat(), boxes=changed),
            ]
        _save_json(self.path, training_data(data))
        self._load(data)

    def set_image_excluded(self, image_id, excluded):
        with self._locked_image(image_id) as raw:
            images = list(self.data["images"])
            image = self.images[image_id].copy()
            if excluded:
                image["detection_excluded"] = True
            else:
                image.pop("detection_excluded", None)
            images[images.index(self.images[image_id])] = image
            self._write(raw, dict(self.data, images=images))

    def save_box(
        self,
        image_id,
        key=None,
        *,
        rect=None,
        category=None,
        remove=False,
        excluded=None,
        detection_excluded=None,
        _restore=None,
    ):
        """Re-read under a short split lock; concurrent edits to another box are retained."""
        previous = self.boxes.get(key)
        with self._locked_image(image_id) as raw:
            image = self.images[image_id]
            if image.get("detection_excluded") and (rect is not None or detection_excluded is not None):
                raise ValueError("请先恢复整图检测")
            old = self.boxes.get(key)
            if key is not None and (old is None or old != previous or old["image_id"] != image_id):
                raise ValueError("此框已被其他窗口修改，请核对后重试")
            if old is None:
                if rect is None or remove:
                    raise ValueError("请先画出 NG 框")
                new_id = uuid4().int >> 80
                while str(new_id) in self.boxes:
                    new_id = uuid4().int >> 80
                box = {
                    "id": new_id,
                    "image_id": image_id,
                    "category_id": self.ng_id,
                    "iscrowd": 0,
                    "defect_type": None,
                    "reviewed": False,
                    "bbox_source": "manual",
                }
            else:
                box = dict(old)
            if excluded is True:
                box["classification_excluded"] = True
            elif excluded is False:
                box.pop("classification_excluded", None)
            if detection_excluded is True:
                box["detection_excluded"] = True
            elif detection_excluded is False:
                box.pop("detection_excluded", None)
            if rect is not None:
                x, y, right, bottom = rect
                if not (
                    all(map(math.isfinite, rect))
                    and 0 <= x < right <= image["width"]
                    and 0 <= y < bottom <= image["height"]
                ):
                    raise ValueError("框超出图片范围")
                box.update(
                    bbox=[x, y, right - x, bottom - y], area=(right - x) * (bottom - y), bbox_source="manual"
                )
            if _restore is not None:
                before, after = _restore
                if any(
                    (field in box, box.get(field)) != (field in after, after.get(field))
                    for field in CLASSIFICATION_KEYS
                ):
                    raise ValueError("该框的分类已变更")
                for field in CLASSIFICATION_KEYS:
                    box.pop(field, None)
                    if field in before:
                        box[field] = before[field]
            elif category is not None:
                if category not in (*CATEGORIES, *PENDING_CATEGORIES):
                    raise ValueError("未知复判类别")
                pending = category in PENDING_CATEGORIES
                box.update(defect_type=category, reviewed=not pending, iscrowd=int(pending))
            target = NEGATIVES if box.get("defect_type") == "误报" else "annotations"
            data = self.data.copy()
            for group in ("annotations", NEGATIVES):
                if group not in data and (group != target or remove):
                    continue
                entries = list(data.get(group, []))
                if old in entries:
                    idx = entries.index(old)
                    if remove or group != target:
                        entries.pop(idx)
                    else:
                        entries[idx] = box
                elif not remove and group == target:
                    entries.append(box)
                data[group] = entries
            self._write(raw, data)
            return None if remove else str(box["id"])
