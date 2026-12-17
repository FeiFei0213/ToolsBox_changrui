"""只读解析现场包。只对候选任务建索引，未识别的文件也保留原目录。"""

import csv
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .review.data import (
    ANNOTATION_NAME,
    CLASS_FOLDER,
    IMAGE_NAMES,
    WIDTH_FOLDER,
    _category_label,
)
from .review.linked_data import COCO_NAME, DetectionSplit

DETECT = "检测与分类"
SEG = "胶路分割"
WIDTH = "胶宽标注"
CLASS = "分类复判"
REPLAY = "离线回放"
SUPPLEMENT = "补录整图"
INLET = "灌气口"
LABEL = (DETECT, SEG, WIDTH, CLASS)
SHEET = "拷贝大小核对.csv"
PICTURES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}


def relative_parts(name: str) -> list[str]:
    parts = name.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") or ":" in part or part.rstrip(". ") != part for part in parts):
        raise ValueError(f"无效相对路径 {name!r}")
    return parts


def child(root: Path, name: str) -> Path:
    p = root.joinpath(*relative_parts(name))
    base = os.path.realpath(root)
    if os.path.commonpath([base, os.path.realpath(p)]) != base:
        raise ValueError(f"路径越界 {name}")
    return p


def rows(p):
    with p.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


@dataclass
class Scan:
    root: Path
    sizes: dict[str, int] = field(default_factory=dict)
    tasks: dict = field(default_factory=dict)
    frames: dict = field(default_factory=dict)
    hashes: dict = field(default_factory=dict)
    sheets: int = 0

    def relative(self, path):
        return path.relative_to(self.root).as_posix()

    def asset(self, folder, name, *, required=True):
        if not name and not required:
            return ""
        key = self.relative(folder.joinpath(*relative_parts(name)))
        if key not in self.sizes or not self.sizes[key]:
            if required:
                raise ValueError(f"文件缺失或为空 · {key}")
            return ""
        return key

    def add(self, kind, folder, record):
        self.tasks.setdefault((kind, self.relative(folder)), []).append(record)

    def frame(self, key, low, high, stamp):
        if not key:
            raise ValueError("检测组为空")
        old = self.frames.setdefault(key, ["", "", stamp])
        if old[2][:10] != stamp[:10]:
            raise ValueError(f"同一检测组出现不同采集日期，请按批次分别导入 · {key}")
        for i, name in enumerate((low, high)):
            if name:
                old[i] = name

    @property
    def missing(self):
        return {
            key: ("普通" if not pair[0] else "") + ("高曝" if not pair[1] else "")
            for key, pair in self.frames.items()
            if not all(pair[:2])
        }


def _check_sheet(scan, p):
    actual = {
        k: v
        for k, v in scan.sizes.items()
        if (scan.root / k).is_relative_to(p.parent) and k != scan.relative(p)
    }
    listed = {}
    for row in rows(p):
        key = scan.relative(p.parent.joinpath(*relative_parts(row["相对路径"])))
        if key in listed:
            raise ValueError(f"核对清单重复 · {key}")
        listed[key] = int(row["字节数"])
    if actual != listed:
        bad = [name for name in set(actual) | set(listed) if actual.get(name) != listed.get(name)]
        raise ValueError(f"拷贝核对失败，共 {len(bad)} 项，首项 {sorted(bad)[0]}")
    scan.sheets += 1


def _pair(scan, p):
    for row in rows(p):
        supplement = p.name == "补录清单.csv"
        if supplement:
            key = row.get("检测组") or f"{row['机台']}_r{row['检测ID']}_id{row['图像ID']}"
            low, high, stamp = row["普通曝光"], row["高曝光"], row["时间"]
        elif "key" in row:
            key = row["key"]
            low, high, stamp = row["normal"], row["high"], row["time"]
        elif "检测组" in row:
            key = row["检测组"]
            low, high, stamp = row["普通曝光整图"], row["高曝光整图"], row["检测时间"]
        else:
            continue
        low = scan.asset(p.parent, low, required=False)
        high = scan.asset(p.parent, high, required=False)
        scan.frame(key, low, high, stamp)
        if supplement:
            scan.add(
                SUPPLEMENT,
                p.parent,
                dict(key=key, low=low, high=high, note=stamp + "  " + row.get("处理提示", "")),
            )


def _legacy(scan, p, linked):
    folder = p.parent
    section = folder.parent.parent
    if section.name not in (WIDTH_FOLDER, CLASS_FOLDER):
        return
    kind = WIDTH if section.name == WIDTH_FOLDER else CLASS
    # 已经在 COCO 中的报警只在联合标注里处理。
    if kind == CLASS and folder.name in linked:
        return

    def image(exposure, view):
        return scan.asset(folder, IMAGE_NAMES[exposure, view], required=False)

    label = _category_label(folder.parent.name)
    state = folder / "复判.json"
    if kind == CLASS and state.is_file():
        label = json.loads(state.read_bytes()).get("category") or label
    scan.add(
        kind,
        section,
        dict(
            key=folder.name,
            high=scan.relative(p),
            low=image("low", "near"),
            context=image("low", "context"),
            other=image("high", "context"),
            label=label,
            draft=scan.asset(folder, ANNOTATION_NAME, required=False),
        ),
    )


def scan_package(root: Path, *, segmentation=False, progress=lambda *_: None) -> Scan:
    root = Path(os.path.realpath(root))
    if not root.is_dir() or root == root.parent or (root / "cab.sqlite3").exists():
        raise ValueError("请选择现场数据包或分割切片文件夹")
    result = Scan(root)

    def walk(folder):
        with os.scandir(folder) as items:
            for entry in items:
                info = entry.stat(follow_symlinks=False)
                if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & 1024:
                    raise ValueError(f"不接受链接目录或重解析点 · {entry.name}")
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    walk(path)
                elif entry.is_file(follow_symlinks=False):
                    if path.name.endswith((".lock", ".tmp")):
                        raise ValueError(f"请等待源包写入结束 · {entry.name}")
                    result.sizes[result.relative(path)] = info.st_size
                    if len(result.sizes) % 500 == 0:
                        progress(f"扫描文件 · {len(result.sizes):,}", 0)
                else:
                    raise ValueError(f"不支持的文件类型 · {path}")

    walk(root)
    paths = [root / k for k in sorted(result.sizes)]
    linked = set()
    for p in paths:
        if p.name == SHEET:
            _check_sheet(result, p)
        if p.name == COCO_NAME and not segmentation:
            split = DetectionSplit(p)
            if not split.images:
                continue
            for im in split.images.values():
                result.asset(p.parent, im["file_name"])
            for box in split.boxes.values():
                if box.get("sample_id"):
                    linked.add(box["sample_id"])
                linked.update(box.get("source_samples") or [])
            result.add(DETECT, p.parent, dict(key=result.relative(p), count=len(split.images)))
    for p in paths:
        folder = p.parent
        if p.name in ("检测ID清单.csv", "补录清单.csv"):
            _pair(result, p)
        elif p.name == "SHA256SUMS.txt":
            for line in p.read_text(encoding="utf-8-sig").splitlines():
                if line.strip():
                    sha, name = line.split(maxsplit=1)
                    if not re.fullmatch("[a-fA-F0-9]{64}", sha):
                        raise ValueError("无效的 SHA256SUMS 清单")
                    result.hashes[result.asset(folder, name.removeprefix("*"))] = sha.lower()
        elif p.name == "整图校验.json":
            for name, value in json.loads(p.read_bytes()).items():
                result.hashes[result.asset(folder, name)] = value
        elif p.name == "回放索引.jsonl":
            with p.open(encoding="utf-8-sig") as f:
                for line in f:
                    r = json.loads(line)
                    if not r.get("file"):
                        continue
                    high = result.asset(folder, r["file"])
                    if r.get("sha256"):
                        result.hashes[high] = r["sha256"]
                    result.add(
                        REPLAY,
                        folder,
                        dict(
                            key=r.get("source_group") or high,
                            high=high,
                            note=r.get("inspection_time", ""),
                            matcher=r.get("matcher"),
                            model=r.get("historical_model"),
                        ),
                    )
        elif p.name == "分类切片清单.csv":
            for r in rows(p):
                result.add(
                    CLASS,
                    folder,
                    dict(
                        key=r["原样本"],
                        label=r["v4标签"],
                        low=result.asset(folder, r["普通近景"]),
                        high=result.asset(folder, r["高曝近景"]),
                        context=result.asset(folder, r["普通定位"]),
                        other=result.asset(folder, r["v4分类输入"]),
                        note=r.get("提示", ""),
                        group=r["检测组"],
                    ),
                )
        elif p.suffix.lower() == ".zip" and "灌气口" in p.name:
            result.add(INLET, folder, dict(key=result.relative(p)))
        elif p.suffix.lower() in PICTURES:
            if (
                segmentation or any("分割" in part for part in p.relative_to(root.parent).parts[:-1])
            ) and not re.search(
                r"预览|(?:^|[\\/_-])(?:mask|preview)(?:[\\/_.-]|$)", str(p.relative_to(root)), re.I
            ):
                result.add(
                    SEG,
                    folder,
                    dict(
                        key=p.name,
                        high=result.relative(p),
                        draft=result.asset(folder, p.with_suffix(".json").name, required=False),
                    ),
                )
            elif p.name == IMAGE_NAMES["high", "near"]:
                _legacy(result, p, linked)
    if not result.tasks and result.frames:
        for key, (low, high, stamp) in result.frames.items():
            result.add(SUPPLEMENT, root, dict(key=key, low=low, high=high, note=stamp))
    if not result.tasks:
        raise ValueError("未识别到 CAB 任务。普通分割切片请使用「导入分割」。")
    return result
