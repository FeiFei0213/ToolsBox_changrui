"""仅导出人工确认样本。所有训练输出为独立快照，保留检测组以便划分。"""

import os
import shutil
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from PySide6.QtGui import QImageReader

from .catalog import CLASS, DETECT, SEG, WIDTH, child
from .library import encode, latest
from .review.data import NUMBERED_CATEGORIES
from .review.linked_data import COCO_NAME, DetectionSplit
from .review.review_navigation import ImageProgress


def polygons(shapes, width, height):
    result = []
    for shape in shapes:
        points = shape["points"]
        label = shape["label"].strip()
        if (
            not label
            or len(points) < 3
            or shape.get("shape_type", "polygon") != "polygon"
            or not all(0 <= x < width and 0 <= y < height for x, y in points)
            or abs(sum(x * b - y * a for (x, y), (a, b) in zip(points, points[1:] + points[:1]))) < 1e-6
        ):
            raise ValueError("多边形需要标签和至少三个不共线的图内顶点")
        result.append(
            dict(
                label=label,
                points=points,
                shape_type="polygon",
                flags=shape.get("flags", {}),
                group_id=shape.get("group_id"),
            )
        )
    return result


def reviewed(task):
    if task.kind == DETECT:
        store = DetectionSplit(task.split)
        seen = ImageProgress(task.split).read()
        return sum(ready(store, seen, i) for i in store.images)
    return sum(bool(v.get("confirmed")) for _, v in latest(task).values())


def ready(store, seen, i):
    return seen.get(str(i)) == store.images[i]["file_name"] and all(
        (b.get("reviewed") and b.get("defect_type") in NUMBERED_CATEGORIES)
        or (b.get("classification_excluded") and b.get("detection_excluded"))
        for b in store.by_image[i]
    )


def _detection(task, out, progress):
    split = task.split
    store = DetectionSplit(split)
    seen = ImageProgress(split).read()
    folder = out / "RF-DETR"
    folder.mkdir()
    images = []
    boxes = []
    crops = {}
    labels = {}
    for index, (i, im) in enumerate(store.images.items()):
        if not ready(store, seen, i):
            continue
        p = child(split.parent, im["file_name"])
        img = QImageReader(str(p)).read()
        if img.isNull() or img.size().toTuple() != (im["width"], im["height"]):
            raise ValueError("检测切片尺寸不符 · " + p.name)
        included = not im.get("detection_excluded")
        if included:
            shutil.copyfile(p, folder / p.name)
            images.append(im)
        for b in store.by_image[i]:
            if b.get("detection_excluded") and b.get("classification_excluded"):
                continue
            label = b["defect_type"]
            x, y, w, h = b["bbox"]
            r, bot = x + w, y + h
            if not (0 <= x < r <= img.width() + 1e-6 and 0 <= y < bot <= img.height() + 1e-6):
                raise ValueError("框超出图片范围 · " + p.name)
            if included and not b.get("detection_excluded") and label != "误报":
                boxes.append(
                    {k: b[k] for k in ("id", "image_id", "category_id", "bbox")}
                    | {"area": w * h, "iscrowd": 0}
                )
            if b.get("classification_excluded"):
                continue
            # 重叠切片保留检测框，分类仅保留距边缘最远的完整候选。
            key = b.get("sample_id") or f"{i}_{b['id']}"
            if labels.setdefault(key, label) != label:
                raise ValueError(f"重叠切片复判冲突 · {key}")
            score = min(x, y, img.width() - r, img.height() - bot)
            if key in crops and score <= crops[key][0]:
                continue
            dest = out / "分类" / NUMBERED_CATEGORIES[label]
            dest.mkdir(parents=True, exist_ok=True)
            name = dest / (str(len(crops)) + ".png") if key not in crops else crops[key][1]
            if not img.copy(int(x), int(y), max(1, int(r) - int(x)), max(1, int(bot) - int(y))).save(
                str(name)
            ):
                raise OSError("分类图保存失败")
            crops[key] = (score, name)
        progress("导出已确认切片", int(100 * (index + 1) / len(store.images)))
    if images:
        (folder / COCO_NAME).write_text(
            encode(dict(images=images, annotations=boxes, categories=store.data["categories"])),
            encoding="utf8",
        )
    if crops:
        (out / "分类来源.json").write_text(
            encode({k: path.relative_to(out).as_posix() for k, (_, path) in crops.items()}), encoding="utf8"
        )
    return {"检测图片": len(images), "NG框": len(boxes), "分类切片": len(crops)}


def _single(task, out, progress):
    count = 0
    for i, (_, value) in latest(task).items():
        if not value.get("confirmed"):
            continue
        r = task.items[i]
        p = task.file(r.get("other") if r.get("group") and r.get("other") else r["high"])
        if task.kind == CLASS:
            folder = out / "分类" / NUMBERED_CATEGORIES[value["label"]]
        else:
            folder = out / task.kind
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"{i:06d}_{p.name}"
        shutil.copyfile(p, dest)
        if task.kind in (SEG, WIDTH):
            size = QImageReader(str(p)).size()
            if not size.isValid():
                raise ValueError("无法读取图片尺寸")
            data = dict(
                version="5.5.0",
                imageWidth=size.width(),
                imageHeight=size.height(),
                imagePath=dest.name,
                imageData=None,
                flags={},
                shapes=polygons(value["shapes"], size.width(), size.height()),
            )
            dest.with_suffix(".json").write_text(encode(data), encoding="utf8")
        count += 1
        progress("生成标注快照", int(100 * (i + 1) / task.total))
    return {task.kind: count}


def export(task, progress=lambda *_: None):
    if task.kind not in (DETECT, CLASS, SEG, WIDTH):
        raise ValueError("回放或参考图不能直接作为训练样本")
    root = child(task.library, "训练快照")
    root.mkdir(exist_ok=True)
    final = root / (datetime.now().strftime("%Y%m%d_%H%M%S") + f"_{task.id}_{uuid4().hex[:6]}")
    with TemporaryDirectory(dir=root) as temp:
        out = Path(temp) / "data"
        out.mkdir()
        result = _detection(task, out, progress) if task.kind == DETECT else _single(task, out, progress)
        if not sum(result.values()):
            raise ValueError("还没有完整确认的样本。检测图请确认各框后按 D 标为已看。")
        (out / "来源.json").write_text(
            encode(dict(batch=task.batch, task=task.id, folder=task.folder, counts=result)), encoding="utf8"
        )
        if os.path.commonpath([os.path.realpath(out), os.path.realpath(final)]) != str(root):
            raise ValueError("导出目录异常")
        out.rename(final)
    return final
