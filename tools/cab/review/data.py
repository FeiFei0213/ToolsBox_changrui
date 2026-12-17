from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

GLUE_DEFECT_LABELS = (
    "残胶污迹",
    "断胶",
    "记号笔印",
    "胶分层",
    "胶路异常",
    "接头缺胶",
    "气泡",
    "收胶不良",
    "透光",
    "异物混入",
)

WIDTH_FOLDER = "01_胶宽重新标注"
CLASS_FOLDER = "02_分类复判"
REVIEW_NAME = "复判.json"
UNCERTAIN_CATEGORY = "不确定"
MANUAL_CONFIRMATION_CATEGORY = "人工确认"
IMAGE_NAMES = {
    ("low", "near"): "01_近景_原图低曝光.png",
    ("high", "near"): "02_近景_过曝图高曝光.png",
    ("low", "context"): "03_扩大定位_原图低曝光.jpg",
    ("high", "context"): "04_扩大定位_过曝图高曝光.jpg",
}
ANNOTATION_NAME = Path(IMAGE_NAMES["high", "near"]).with_suffix(".json").name
# The training folders and model use 09 for false positives, outside the NG alarm list.
CATEGORIES = (*GLUE_DEFECT_LABELS[:9], "误报", *GLUE_DEFECT_LABELS[9:])
CATEGORY_INDEX = {name: index for index, name in enumerate(CATEGORIES)}
NUMBERED_CATEGORIES = {name: f"{index:02d}{name}" for name, index in CATEGORY_INDEX.items()}
LABEL_BY_FOLDER = {folder: label for label, folder in NUMBERED_CATEGORIES.items()}
LEGACY_CATEGORY_LABELS = {"拍摄遮挡": MANUAL_CONFIRMATION_CATEGORY}


def _category_label(label):
    return LEGACY_CATEGORY_LABELS.get(label, LABEL_BY_FOLDER.get(label, label))


def _save_json(path, value):
    pending = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
