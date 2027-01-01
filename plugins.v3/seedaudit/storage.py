"""仅在插件数据目录写入索引。临时表与最后成功快照分开。"""

from contextlib import contextmanager
import json
import sqlite3


def dump(value):
    """保存中文路径和结构化证据。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@contextmanager
def database(path):
    """每次请求使用独立连接，读取只看到已提交的扫描。"""
    db = sqlite3.connect(path, timeout=4)
    db.row_factory = sqlite3.Row
    try:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS results(
          root TEXT, path TEXT, category TEXT, size INTEGER, evidence TEXT,
          identity TEXT, since REAL, PRIMARY KEY(root,path));
        CREATE INDEX IF NOT EXISTS by_status ON results(root,category,path);
        """)
        with db:
            yield db
    finally:
        db.close()


def read(db, key, default=None):
    """提取一个已提交对象。"""
    row = db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def write(db, key, value):
    """替换状态，不访问宿主业务表。"""
    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, dump(value)))


def page(db, roots, category="", search="", number=1):
    """分页搜索文件路径和关联任务，忽略历史失效范围。"""
    if not roots:
        return dict(rows=[], total=0)
    params = [*roots]
    where = "root IN (" + ",".join("?" for _ in roots) + ")"
    if category:
        where += " AND category=?"
        params.append(category)
    if search.strip():
        where += " AND (instr(lower(path), lower(?)) OR instr(lower(evidence), lower(?)))"
        params.extend([search.strip()[:256]] * 2)
    total = db.execute("SELECT count(*) FROM results WHERE " + where, params).fetchone()[0]
    sql = "SELECT * FROM results WHERE " + where + " ORDER BY path LIMIT 40 OFFSET ?"
    rows = []
    for row in db.execute(sql, [*params, (max(1, min(number, 10**8)) - 1) * 40]):
        item = dict(row)
        item.pop("identity")
        item.update(json.loads(item.pop("evidence")))
        rows.append(item)
    return dict(rows=rows, total=total)
