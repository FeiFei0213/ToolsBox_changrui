import csv
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from tools.cab.catalog import CLASS, DETECT, REPLAY, SEG, SHEET, child, scan_package
from tools.cab.export import export, reviewed
from tools.cab.library import create_library, ingest, latest, save, tasks, verify
from tools.cab.review.app import ReviewWindow
from tools.cab.review.linked_data import COCO_NAME, DetectionSplit
from tools.cab.review.review_navigation import ImageProgress
from tools.changrui.association import registration
from tools.changrui.widget import IMAGE_SUFFIXES, ViewerHome


@pytest.fixture
def qt(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])

    def settings(*a):
        return QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr("tools.cab.widget.QSettings", settings)
    monkeypatch.setattr("tools.cab.review.linked_page.QSettings", settings)
    return app


def picture(p):
    p.parent.mkdir(parents=True, exist_ok=True)
    image = QImage(48, 36, QImage.Format.Format_RGB32)
    image.fill(0x220099)
    assert image.save(str(p))
    return p


def table(path, data):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(data)


def package(root):
    p = root / "T1" / "CAB_NG" / "01_detection" / "未划分"
    picture(p / "T1_r11_f01_s1.png")
    doc = dict(
        images=[dict(id=1, file_name="T1_r11_f01_s1.png", width=48, height=36, source_group="T1_r11_f01")],
        annotations=[
            dict(
                id=2,
                category_id=0,
                bbox=[2, 2, 10, 12],
                image_id=1,
                defect_type="断胶",
                reviewed=False,
                source_samples=["T1_r11_f01_b001"],
            )
        ],
        categories=[dict(id=0, name="ng")],
    )
    (p / COCO_NAME).write_text(json.dumps(doc), encoding="utf8")
    picture(
        p.parents[1]
        / "02_胶宽与分类"
        / "02_分类复判"
        / "01断胶"
        / "T1_r11_f01_b001"
        / "02_近景_过曝图高曝光.png"
    )
    table(
        p.parents[1] / "检测ID清单.csv",
        [
            ["key", "normal", "high", "time"],
            ["T1_r11_f01", "", "01_detection/未划分/T1_r11_f01_s1.png", "2026-01-01"],
        ],
    )
    (root / "T1" / "回放索引.jsonl").write_text(
        json.dumps(dict(file="CAB_NG/01_detection/未划分/T1_r11_f01_s1.png", source_group="T1_r11_f01")),
        encoding="utf8",
    )
    table(
        root / "T1" / SHEET,
        [["相对路径", "字节数"]]
        + [
            [f.relative_to(root / "T1").as_posix(), f.stat().st_size]
            for f in (root / "T1").rglob("*")
            if f.is_file()
        ],
    )
    return p / COCO_NAME


def test_home_and_project_filter(qt, tmp_path):
    w = ViewerHome()
    w.show()
    w.open_tools()
    w.directory.project_buttons["VGS"].click()
    assert all(c.entry["project"] == "VGS" for c in w.directory._filtered_cards)
    w.directory.project_buttons["CAB"].click()
    assert [c.entry["name"] for c in w.directory._filtered_cards] == ["CAB 数据工作台"]
    w.open_cab()
    assert w.cab.library is None
    file = picture(tmp_path / "中 文.png")
    w.load_image(file)
    assert w.current_path == file and w.empty.isHidden()
    for window in (w.cab, w.directory, w):
        window.close()


def test_candidate_only_windows():
    path = Path("C:/My Tools/昌瑞.exe")
    entries = registration(path)
    assert all("UserChoice" not in p for p, _, _ in entries)
    assert {n for p, n, v in entries if p.endswith("FileAssociations")} == set(IMAGE_SUFFIXES)
    assert sum(p.endswith("OpenWithProgids") for p, n, v in entries) == len(IMAGE_SUFFIXES)
    assert {v for p, n, v in entries if p.endswith("command")} == {f'"{path}" "%1"'}
    source = registration(Path("pythonw.exe"), Path("D:/中文 包/main.py"))
    assert not any("Applications\\python" in p for p, n, v in source)


def test_import_review_and_export(qt, tmp_path):
    source = tmp_path / "移动盘"
    original = package(source)
    before = original.read_bytes()
    lib = create_library(tmp_path)
    result = scan_package(source)
    assert result.missing == {"T1_r11_f01": "普通"}
    assert result.sheets == 1
    assert {kind for kind, _ in result.tasks} == {DETECT, REPLAY}
    ingest(lib, result)
    t = next(t for t in tasks(lib) if t.kind == DETECT)
    assert t.split.read_bytes() == before
    win = ReviewWindow(t)
    assert not win.page.image.isNull()
    seen = ImageProgress(t.split)
    store = DetectionSplit(t.split)
    seen.update(store.images[1], True)
    with pytest.raises(ValueError, match="没有完整确认"):
        export(t)
    store.save_box(1, "2", category="误报")
    assert reviewed(t) == 1
    out = export(t)
    assert not json.loads((out / "RF-DETR" / COCO_NAME).read_bytes())["annotations"]
    assert len(list((out / "分类" / "09误报").glob("*.png"))) == 1
    key = store.save_box(1, rect=[0, 0, 10, 10])
    assert reviewed(t) == 0
    store.save_box(1, key, category="断胶")
    doc = json.loads((export(t) / "RF-DETR" / COCO_NAME).read_bytes())
    assert len(doc["annotations"]) == 1
    assert doc["annotations"][0]["bbox"] == [0, 0, 10, 10]
    assert original.read_bytes() == before
    assert "已归档" in ingest(lib, scan_package(source))
    assert len(tasks(lib)) == 2
    assert len(DetectionSplit(t.split).boxes) == 2
    assert "通过" in verify(lib, t.batch)
    win.close()


def test_reject_tamper_and_escape(tmp_path):
    source = tmp_path / "data"
    p = package(source)
    p.write_bytes(p.read_bytes() + b" ")
    with pytest.raises(ValueError, match="核对失败"):
        scan_package(source)
    for name in ("../outside", "/etc/passwd", "..\\file", "D:/file", "file:extra", ""):
        with pytest.raises(ValueError):
            child(source, name)


def test_segmentation_and_revision(qt, tmp_path):
    root = tmp_path / "sample"
    pic = picture(root / "a.png")
    draft = pic.with_suffix(".json")
    data = dict(
        imageWidth=48,
        imageHeight=36,
        shapes=[dict(label="glue", shape_type="polygon", points=[[1, 1], [4, 2], [7, 9]])],
    )
    draft.write_text(json.dumps(data), encoding="utf8")
    lib = create_library(tmp_path)
    scan = scan_package(root, segmentation=True)
    ingest(lib, scan)
    task = tasks(lib)[0]
    assert task.kind == SEG
    assert reviewed(task) == 0
    w = ReviewWindow(task)
    assert len(w.page.high.polygons) == 1
    w.page.confirm()
    assert reviewed(task) == 1
    with pytest.raises(ValueError, match="同事"):
        save(task, 0, 0, dict(confirmed=True))
    target = export(task)
    assert len(list(target.rglob("*.png"))) == 1
    assert json.loads(draft.read_bytes()) == data
    w.close()


def test_cancel_before_publish(tmp_path):
    source = tmp_path / "data"
    package(source)
    lib = create_library(tmp_path)

    def cancel(_, n):
        if n > 40:
            raise InterruptedError("cancel")

    with pytest.raises(InterruptedError):
        ingest(lib, scan_package(source), cancel)
    assert not tasks(lib)
    assert not list((lib / "批次").iterdir())


def test_v4(qt, tmp_path):
    source = tmp_path / "v4"
    picture(source / "定位.png")
    table(
        source / "分类切片清单.csv",
        [
            ["原样本", "v4标签", "普通近景", "高曝近景", "普通定位", "v4分类输入", "检测组"],
            ["a", "断胶", "定位.png", "定位.png", "定位.png", "定位.png", "T1_r1"],
        ],
    )
    lib = create_library(tmp_path)
    ingest(lib, scan_package(source))
    t = tasks(lib)[0]
    assert t.kind == CLASS
    w = ReviewWindow(t)
    w.page.classify("不确定")
    assert reviewed(t) == 0
    w.page.classify("误报")
    assert latest(t)[0][0] == 2
    assert len(list(export(t).rglob("*.png"))) == 1
    w.close()


def test_collection_read_only_cutoff_and_png(qt, tmp_path):
    import sqlite3
    from contextlib import closing
    from datetime import date

    import numpy as np

    from tools.cab.catalog import WIDTH
    from tools.cab.collect import _image, collect

    db = tmp_path / "现场.db"
    folder = tmp_path / "CAB"
    dest = tmp_path / "待拷"
    dest.mkdir()
    a, b = [picture(folder / "MODEL" / "COMBINED" / f"test_{i}_combined_loader.bmp") for i in (1, 2)]
    detail = {
        "glue": [["断胶"], [[0.82, 0, [14, 14, 10, 10]]]],
        "matcher": {"transform": {"angle": 0, "offset": [0, 0], "shape": [36, 48]}},
        "glue_width_measurement": {"below": [[4.5, [[10, 12], [20, 12]]]]},
    }
    with closing(sqlite3.connect(db)) as c:
        c.executescript("""
        CREATE TABLE inspection_result (id INTEGER,create_time TEXT,product TEXT,ok INTEGER,project TEXT);
        CREATE TABLE image_file (result_id INTEGER,id INTEGER,filename TEXT);
        CREATE TABLE inspection_metadata (result_id INTEGER,id INTEGER,result_detail TEXT,model_info TEXT);
        INSERT INTO inspection_result VALUES(7,'2026-12-16 23:59:59','A',0,'CAB'),
             (8,'2026-12-17 00:00:00','A',0,'CAB'),(9,'2026-12-16 20:00:00','A',1,'CAB');
        """)
        c.executemany(
            "INSERT INTO image_file VALUES(?,?,?)", [(7, 1, str(b)), (8, 2, str(b)), (9, 3, str(b))]
        )
        c.execute("INSERT INTO inspection_metadata VALUES(7,1,?,?)", (json.dumps(detail), "{}"))
        c.commit()
    day = date(2026, 12, 16)
    original = db.read_bytes()
    args = (db, folder, dest, "T1", day, day, True)
    path = collect(*args)
    result = scan_package(path)
    assert result.sheets == 1 and set(result.frames) == {"T1_r7_f01", "T1_r9_f01"}
    assert {DETECT, WIDTH, REPLAY} <= {kind for kind, _ in result.tasks}
    assert db.read_bytes() == original
    assert not list(path.rglob("*.bmp"))
    assert np.array_equal(_image(a), _image(path / result.frames["T1_r7_f01"][0]))
    with pytest.raises(ValueError, match="没有新增"):
        collect(*args)


def test_hash_and_bad_filename(qt, tmp_path):
    src = tmp_path / "source"
    split = package(src)
    (src / "T1" / SHEET).unlink()
    data = json.loads(split.read_bytes())
    data["images"][0]["file_name"] = "../a.png"
    split.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="当前划分"):
        scan_package(src)
    root = tmp_path / "分割"
    picture(root / "image.png")
    (root / "SHA256SUMS.txt").write_text("0" * 64 + "  image.png\n", encoding="utf8")
    with pytest.raises(ValueError, match="SHA-256"):
        ingest(create_library(tmp_path), scan_package(root))


def test_nested_package_does_not_reset_review(qt, tmp_path):
    src = tmp_path / "总目录"
    package(src)
    lib = create_library(tmp_path)
    ingest(lib, scan_package(src / "T1"))
    before = [t.id for t in tasks(lib)]
    ingest(lib, scan_package(src))
    assert before == [t.id for t in tasks(lib)]


def test_file_open_association_entrypoint(qt, tmp_path, monkeypatch):
    import sys

    import main

    file = picture(tmp_path / "带 空格.png")
    monkeypatch.setattr(sys, "argv", ["toolbox.exe", str(file)])
    viewer = ViewerHome()
    main.open_request(viewer, sys.argv[1:])
    assert viewer.current_path == file
    viewer.close()
