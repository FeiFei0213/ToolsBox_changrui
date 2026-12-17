"""本机归档和版本记录。源目录只读，批次完整验证后才进入任务列表。"""

import hashlib
import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QLockFile

from .catalog import DETECT, PICTURES, Scan, child

SCHEMA = """
CREATE TABLE IF NOT EXISTS batch (
 id TEXT PRIMARY KEY, name TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, size INTEGER,
 sheets INTEGER, missing TEXT
);
CREATE TABLE IF NOT EXISTS asset (
 batch TEXT, path TEXT, sha TEXT, size INTEGER, PRIMARY KEY(batch,path)
);
CREATE INDEX IF NOT EXISTS by_hash ON asset(sha);
CREATE TABLE IF NOT EXISTS task (
 id INTEGER PRIMARY KEY, batch TEXT, kind TEXT, folder TEXT, items TEXT, total INTEGER
);
CREATE TABLE IF NOT EXISTS revision (
 task INTEGER, item INTEGER, version INTEGER, value TEXT, saved TEXT DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(task,item,version)
);
CREATE TABLE IF NOT EXISTS frame (
 batch TEXT, source_group TEXT, low TEXT, high TEXT, stamp TEXT, PRIMARY KEY(batch,source_group)
);
CREATE INDEX IF NOT EXISTS by_frame ON frame(source_group);
"""


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass
class Task:
    library: Path
    id: int
    batch: str
    name: str
    kind: str
    folder: str
    items: list
    total: int
    missing: int

    @property
    def base(self):
        return child(self.library, "批次/" + self.batch + "/素材")

    def file(self, key):
        return child(self.base, key)

    @property
    def split(self):
        return self.file(self.items[0]["key"])


@contextmanager
def database(library):
    target = child(library, "cab.sqlite3")
    db = sqlite3.connect(target, timeout=8)
    try:
        with db:
            yield db
    finally:
        db.close()


def create_library(parent):
    folder = child(parent, "CAB_Workspace")
    if folder.exists() and not (folder / "cab.sqlite3").is_file() and any(folder.iterdir()):
        raise ValueError("请选择其他位置，此目录已有其他文件")
    folder.mkdir(parents=True, exist_ok=True)
    with database(folder) as db:
        db.executescript(SCHEMA)
    return folder


def tasks(library):
    if not (library / "cab.sqlite3").is_file():
        raise ValueError("找不到工作库，请重新选择")
    with database(library) as db:
        entries = db.execute("""SELECT t.id,b.id,b.name,t.kind,t.folder,t.items,t.total,b.missing
             FROM task t JOIN batch b ON t.batch=b.id ORDER BY t.id DESC""")
        return [
            Task(library, i, b, n, k, f, json.loads(data), count, len(json.loads(missing)))
            for i, b, n, k, f, data, count, missing in entries
        ]


def latest(task):
    with database(task.library) as db:
        return {
            i: (v, json.loads(value))
            for i, v, value in db.execute(
                """SELECT item,version,value FROM revision WHERE task=? ORDER BY version""", (task.id,)
            )
        }


def save(task, index, version, value):
    with database(task.library) as db:
        try:
            db.execute(
                "INSERT INTO revision(task,item,version,value) VALUES(?,?,?,?)",
                (task.id, index, version + 1, encode(value)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("同事已更新此项，请重新打开任务再标注") from exc


def _inventory(scan, progress):
    hashes = {}
    total = sum(scan.sizes.values())
    done = 0
    for key, size in sorted(scan.sizes.items()):
        path = scan.root / key
        if path.stat().st_size != size:
            raise ValueError(f"源文件已变化 · {key}")
        hashes[key] = digest(path)
        if key in scan.hashes and hashes[key] != scan.hashes[key]:
            raise ValueError(f"现场 SHA-256 不一致 · {key}")
        done += size
        progress("计算源文件校验值", int(done * 40 / max(total, 1)))
    return hashes


def ingest(library: Path, scan: Scan, progress=lambda *_: None):
    lib = Path(os.path.realpath(library))
    if not (lib / "cab.sqlite3").is_file():
        raise ValueError("请先创建工作库")
    if lib.is_relative_to(scan.root) or scan.root.is_relative_to(lib):
        raise ValueError("工作库与源目录不能相互包含")
    lock = QLockFile(str(lib / "导入.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise OSError("当前工作库正在导入，请稍后重试")
    try:
        hashes = _inventory(scan, progress)
        fingerprint = hashlib.sha256(encode([hashes, sorted(scan.tasks)]).encode()).hexdigest()[:24]
        with database(lib) as db:
            if db.execute("SELECT 1 FROM batch WHERE id=?", (fingerprint,)).fetchone():
                return "已归档相同批次，保留现有标注"
            return _copy(db, lib, scan, fingerprint, hashes, progress)
    finally:
        lock.unlock()


def _copy(db, lib, scan, batch, hashes, progress):
    target = child(lib, "批次/" + batch)
    tmp = child(lib, "批次/.导入_" + uuid4().hex)
    if target.exists():
        raise FileExistsError("该批次已存在但未登记，请检查工作库")
    total = sum(scan.sizes.values())
    # 仅复用库内图片，绝不与移动盘或旧复判目录共享可写文件。
    sources = {}
    for b, path, h in db.execute("SELECT batch,path,sha FROM asset"):
        if Path(path).suffix.lower() in PICTURES:
            sources[h] = lib / "批次" / b / "素材" / path
    unique = {}
    for key, h in hashes.items():
        if Path(key).suffix.lower() in PICTURES and h not in sources:
            unique[h] = scan.sizes[key]
    metadata = sum(size for key, size in scan.sizes.items() if Path(key).suffix.lower() not in PICTURES)
    if shutil.disk_usage(lib).free < sum(unique.values()) + metadata:
        raise OSError("工作库空间不足")
    done = linked = 0
    tmp.mkdir(parents=True)
    try:
        for key, h in hashes.items():
            src = scan.root / key
            dest = tmp / "素材" / key
            dest.parent.mkdir(parents=True, exist_ok=True)
            picture = dest.suffix.lower() in PICTURES
            if picture and h in sources and sources[h].is_file():
                try:
                    os.link(child(lib, sources[h].relative_to(lib).as_posix()), dest)
                    linked += 1
                except OSError:
                    shutil.copyfile(src, dest)
            else:
                shutil.copyfile(src, dest)
            if digest(dest) != h:
                raise OSError(f"写入校验失败 · {key}")
            if picture:
                sources[h] = dest
            done += scan.sizes[key]
            progress("归档并回读验证", 40 + int(done * 58 / max(total, 1)))
        # 原始 COCO 和已看进度留底。之后复判只改本库工作副本。
        for (kind, _), items in scan.tasks.items():
            if kind == DETECT:
                split = tmp / "素材" / items[0]["key"]
                for filename in (split.name, "_image_review.json"):
                    file = split.with_name(filename)
                    if file.is_file():
                        backup = tmp / "导入快照" / file.relative_to(tmp / "素材")
                        backup.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(file, backup)
        (tmp / "缺失曝光.json").write_text(encode(scan.missing), encoding="utf8")
        db.execute(
            "INSERT INTO batch(id,name,size,sheets,missing) VALUES(?,?,?,?,?)",
            (batch, scan.root.name, total, scan.sheets, encode(scan.missing)),
        )
        db.executemany(
            "INSERT INTO asset VALUES(?,?,?,?)",
            ((batch, key, h, scan.sizes[key]) for key, h in hashes.items()),
        )
        db.executemany(
            "INSERT INTO frame VALUES(?,?,?,?,?)", ((batch, key, *pair) for key, pair in scan.frames.items())
        )
        created = 0
        db.execute("CREATE TABLE IF NOT EXISTS task_keys (fingerprint TEXT PRIMARY KEY, task INTEGER)")
        for (kind, folder), items in scan.tasks.items():
            # 单独导入 T1 后再导入含有 T1 的总目录时，原来的任务和进度仍然有效。
            identities = []
            for row in items:
                if kind == DETECT:
                    rel = row["key"]
                    coco = json.loads((tmp / "素材" / rel).read_bytes())
                    identities.append(
                        [
                            hashes[rel],
                            [
                                hashes[(Path(rel).parent / im["file_name"]).as_posix()]
                                for im in coco["images"]
                            ],
                        ]
                    )
                else:
                    identities.append(
                        {
                            k: hashes.get(v, v) if isinstance(v, str) and k != "key" else v
                            for k, v in row.items()
                        }
                    )
            signature = hashlib.sha256(encode([kind, identities]).encode()).hexdigest()
            if db.execute("SELECT 1 FROM task_keys WHERE fingerprint=?", (signature,)).fetchone():
                continue
            count = sum(r.get("count", 1) for r in items)
            db.execute(
                "INSERT INTO task(batch,kind,folder,items,total) VALUES(?,?,?,?,?)",
                (batch, kind, folder, encode(items), count),
            )
            db.execute("INSERT INTO task_keys VALUES (?,last_insert_rowid())", (signature,))
            created += 1
        if os.path.commonpath([os.path.realpath(tmp), os.path.realpath(target)]) != str(lib / "批次"):
            raise ValueError("批次目录异常")
        progress("保存工作库索引", 99)
        tmp.rename(target)
        try:
            db.commit()
        except sqlite3.Error:
            if os.path.realpath(target) == str(target) and target.parent == lib / "批次":
                target.rename(tmp)
            raise
    finally:
        if tmp.is_dir() and os.path.realpath(tmp) == str(tmp) and tmp.parent == lib / "批次":
            shutil.rmtree(tmp)
    return f"已验证 {len(hashes):,} 个文件 · 复用 {linked:,} 张图 · 新增 {created} 个任务"


def verify(library, batch, progress=lambda *_: None):
    base = child(library, "批次/" + batch)
    with database(library) as db:
        files = db.execute("SELECT path,sha FROM asset WHERE batch=?", (batch,)).fetchall()
    if not files:
        raise ValueError("批次未登记")
    for i, (name, h) in enumerate(files):
        original = child(base, "导入快照/" + name)
        p = original if original.exists() else child(base, "素材/" + name)
        if digest(p) != h:
            raise ValueError("原件校验未通过 · " + name)
        progress("核验原件", int(100 * (i + 1) / len(files)))
    return f"原件 SHA-256 全部通过 · {len(files):,} 个文件"
