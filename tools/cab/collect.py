"""现场只读采集。用户选择数据库、图像根和待拷目录，永不修改生产文件。"""

import csv
import json
import os
import re
import shutil
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from .catalog import SHEET, child
from .geometry import affine_for, crop_rect, defect_data, extract_widths, warp_roi
from .library import digest, encode
from .review.data import IMAGE_NAMES, WIDTH_FOLDER
from .review.linked_data import COCO_NAME


def _records(db, start, end):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=5)) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        rows = c.execute(
            """SELECT id,create_time,product,ok FROM inspection_result
              WHERE project=? AND create_time>=? AND create_time<? ORDER BY id""",
            ("CAB", start.isoformat(), (end + timedelta(days=1)).isoformat()),
        ).fetchall()
        if not rows:
            raise ValueError("所选日期没有 CAB 记录")
        bounds = rows[0][0], rows[-1][0]
        images = defaultdict(list)
        meta = defaultdict(list)
        for i, fid, name in c.execute(
            "SELECT result_id,id,filename FROM image_file WHERE result_id BETWEEN ? AND ? ORDER BY id", bounds
        ):
            images[i].append((fid, name))
        for i, raw, model in c.execute(
            "SELECT result_id,result_detail,model_info FROM inspection_metadata WHERE result_id BETWEEN ? AND ? ORDER BY id",
            bounds,
        ):
            cfg = json.loads(model or "{}").get("cab", {})
            history = {
                role: {
                    k: Path(v).name if k == "path" and v else v
                    for k, v in (cfg.get(role) or {}).items()
                    if k in ("path", "conf", "sha256", "version", "tag")
                }
                for role in ("detect_glue", "glue_ng_classify")
            }
            meta[i].append((json.loads(raw or "{}"), history, cfg.get("w1") or 5742, cfg.get("w2") or 4000))
    for i, stamp, product, ok in rows:
        for n in range(max(1, len(images[i]), len(meta[i]))):
            image = images[i][n] if n < len(images[i]) else (None, None)
            details = meta[i][n] if n < len(meta[i]) else ({}, {}, 5742, 4000)
            yield (int(i), n + 1, stamp, product, ok, *image, *details)


def _source(root, name, num):
    if not name:
        return None
    parts = re.split(r"[\\/]", name)
    if len(parts) < 3 or parts[-2].upper() != "COMBINED":
        return None
    indices = [i for i, s in enumerate(parts) if s.upper() == "CAB"]
    if not indices:
        return None
    rel = "/".join(parts[indices[-1] + 1 :])
    if not re.search(r"_[12]_combined_loader\.(bmp|png)$", rel, re.I):
        return None
    stem = re.sub(r"_[12]_combined_loader\.(bmp|png)$", f"_{num}_combined_loader", rel, flags=re.I)
    for ext in (".png", ".bmp"):
        p = child(root, stem + ext)
        if p.is_file():
            return p
    return None


def _image(path):
    data = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if data is None:
        raise ValueError(f"图像无法解码 · {path.name}")
    return data


def _write(p, image):
    p.parent.mkdir(exist_ok=True, parents=True)
    ok, buf = cv2.imencode(p.suffix, image, [cv2.IMWRITE_PNG_COMPRESSION, 1] if p.suffix == ".png" else [])
    if not ok:
        raise ValueError("图片编码失败")
    with p.open("xb") as f:
        f.write(buf.tobytes())


def _copy(p, target):
    target.parent.mkdir(exist_ok=True, parents=True)
    if p.suffix.lower() == ".bmp":
        pixels = _image(p)
        _write(target, pixels)
        if not np.array_equal(pixels, _image(target)):
            raise ValueError("BMP 转换校验失败")
    else:
        shutil.copyfile(p, target)
        if digest(p) != digest(target):
            raise OSError("原图写入校验失败")


def _tiles(folder, tag, files, matcher, defects, widths, w1, w2, doc):
    if not files.get("high"):
        return "缺高曝光"
    high = _image(files["high"])
    matrix, dim = affine_for(high, matcher)
    if matrix is None:
        return "无有效配准参数"
    width, height = dim
    if not 0 < width * height <= 150_000_000:
        raise ValueError("配准尺寸异常")
    low = _image(files["low"]) if files.get("low") else None
    low_matrix = affine_for(low, matcher)[0] if low is not None else None
    areas = {}
    for start in (0, w2, max(0, width - w1)):
        for left, right in ((start, start + w1 // 2), (start + w1 // 2, start + w1)):
            if left < min(width, right):
                areas.setdefault((left, min(width, right)), [])
    for number, label, score, (cx, cy, w, h) in defects:
        sid = f"{tag}_b{number:03d}"
        if low_matrix is not None:
            for size, name, ext in ((256, "近景", ".png"), (850, "定位", ".jpg")):
                box = crop_rect((cx, cy), dim, size)
                _write(folder / "普通曝光" / name / (sid + ext), warp_roi(low, low_matrix, box))
        for (left, right), hits in areas.items():
            x1, x2 = max(left, cx - w / 2), min(right, cx + w / 2)
            y1, y2 = max(0, cy - h / 2), min(height, cy + h / 2)
            if x1 < x2 and y1 < y2:
                hits.append((sid, label, score, [x1 - left, y1, x2 - x1, y2 - y1]))
    for k, ((left, right), hits) in enumerate(areas.items()):
        if not hits:
            continue
        image_id = len(doc["images"]) + 1
        name = f"{tag}_s{k}.png"
        rect = [left, 0, right, height]
        _write(folder / "未划分" / name, warp_roi(high, matrix, rect))
        doc["images"].append(
            dict(
                id=image_id,
                file_name=name,
                width=right - left,
                height=height,
                source_group=tag,
                production_rect=rect,
            )
        )
        for sid, label, score, bbox in hits:
            doc["annotations"].append(
                dict(
                    id=len(doc["annotations"]) + 1,
                    category_id=0,
                    bbox=bbox,
                    area=bbox[2] * bbox[3],
                    iscrowd=0,
                    image_id=image_id,
                    score=score,
                    defect_type=label,
                    reviewed=False,
                    sample_id=sid,
                    source_samples=[sid],
                )
            )
    for index, point in enumerate(widths):
        dest = folder.parent / "02_胶宽与分类" / WIDTH_FOLDER / "偏窄" / f"{tag}_p{index:04d}"
        center = np.mean(point["ends"], axis=0)
        rect = crop_rect(center, dim, 256)
        for ex, img, mat in (("low", low, low_matrix), ("high", high, matrix)):
            if mat is not None:
                _write(dest / IMAGE_NAMES[ex, "near"], warp_roi(img, mat, rect))
        (dest / "测量.json").write_text(encode(dict(point, rect=rect)), encoding="utf8")
    return ""


def collect(database, source, parent, station, start, end, replay, progress=lambda *_: None):
    if station not in ("T1", "T2") or start > end or source.name.upper() != "CAB":
        raise ValueError("请确认机台、日期顺序和 results.v2 下的 CAB 目录")
    source = Path(os.path.realpath(source))
    parent = Path(os.path.realpath(parent))
    if parent.is_relative_to(source):
        raise ValueError("待拷目录不能位于生产图像库中")
    records = list(_records(database, start, end))
    known = set()
    for previous in parent.glob(f"CAB_*/{station}/采集记录.jsonl"):
        with previous.open(encoding="utf8") as stream:
            for line in stream:
                row = json.loads(line)
                if all(row.get(k) and child(previous.parent, row[k]).is_file() for k in ("low", "high")):
                    known.add((row["key"], row["file_id"], row["time"]))
    dest = child(parent, f"CAB_{start:%Y%m%d}_{end:%Y%m%d}_{uuid4().hex[:6]}")
    tmp = child(parent, ".cab_" + uuid4().hex)
    folder = tmp / station
    detection = folder / "01_detection"
    whole = detection / "现场整图"
    whole.mkdir(parents=True)
    frames = {}
    doc = dict(images=[], annotations=[], categories=[dict(id=0, name="ng")])
    rows = []
    replay_rows = []
    try:
        for j, (i, n, stamp, product, ok, fid, filename, detail, history, w1, w2) in enumerate(records):
            progress(f"采集 {station} · {j + 1} / {len(records)}", int(93 * j / len(records)))
            key = f"{station}_r{i}_f{n:02d}"
            defects = defect_data(detail)
            widths, _ = extract_widths({}, detail)
            if (key, fid, stamp) in known or (ok and not replay and not defects and not widths):
                continue
            files = {}
            pair = {}
            row = dict(
                key=key,
                file_id=fid,
                time=stamp,
                product=product,
                ok=bool(ok),
                matcher=detail.get("matcher"),
                model=history,
                glue=detail.get("glue"),
                low="",
                high="",
                w1=w1,
                w2=w2,
                issues="",
            )
            for num, (ex, title) in enumerate((("low", "普通曝光"), ("high", "高曝光")), 1):
                p = _source(source, filename, num)
                if not p:
                    continue
                target = whole / title / f"{key}_{p.stem}.png"
                _copy(p, target)
                files[ex] = target
                pair[ex] = target.name
                row[ex] = target.relative_to(folder).as_posix()
            frames[key] = pair
            if defects or widths:
                row["issues"] = _tiles(detection, key, files, row["matcher"], defects, widths, w1, w2, doc)
            rows.append(row)
            if ok and replay and row["high"]:
                replay_rows.append(
                    dict(
                        source_group=key,
                        inspection_time=stamp,
                        matcher=row["matcher"],
                        historical_model=history,
                        file=row["high"],
                        sha256=digest(files["high"]),
                    )
                )
        if not rows:
            raise ValueError("本次没有新增数据")
        (whole / "整图索引.json").write_text(encode(frames), encoding="utf8")
        if doc["images"]:
            (detection / "未划分" / COCO_NAME).write_text(encode(doc), encoding="utf8")
        with (folder / "补录清单.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                ["机台", "检测ID", "图像ID", "时间", "普通曝光", "高曝光", "缺失曝光", "检测组", "处理提示"]
            )
            for r in rows:
                missing = [title for k, title in (("low", "普通"), ("high", "高曝")) if not r[k]]
                writer.writerow(
                    [
                        station,
                        int(r["key"].split("_")[1][1:]),
                        r["file_id"],
                        r["time"],
                        r["low"],
                        r["high"],
                        "、".join(missing) or "无",
                        r["key"],
                        r["issues"],
                    ]
                )
        for name, entries in (("采集记录.jsonl", rows), ("回放索引.jsonl", replay_rows)):
            if entries:
                (folder / name).write_text("".join(encode(r) + "\n" for r in entries), encoding="utf8")
        files = [p for p in folder.rglob("*") if p.is_file()]
        with (folder / SHEET).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["相对路径", "字节数"])
            for p in files:
                writer.writerow([p.relative_to(folder).as_posix(), p.stat().st_size])
        progress("生成待拷目录", 99)
        if os.path.commonpath([os.path.realpath(tmp), os.path.realpath(dest)]) != str(parent):
            raise ValueError("目标目录异常")
        tmp.rename(dest)
        return dest / station
    finally:
        if tmp.is_dir() and tmp.parent == parent and os.path.realpath(tmp) == str(tmp):
            shutil.rmtree(tmp)
