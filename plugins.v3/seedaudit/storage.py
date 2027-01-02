"""仅在插件数据目录写入索引。临时表与最后成功快照分开。"""

from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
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
        CREATE TABLE IF NOT EXISTS groups(
          root TEXT NOT NULL, gid TEXT NOT NULL, title TEXT NOT NULL, category TEXT NOT NULL,
          missing INTEGER NOT NULL, mismatch INTEGER NOT NULL, file_count INTEGER NOT NULL,
          total_size INTEGER NOT NULL, task_count INTEGER NOT NULL, site_count INTEGER NOT NULL,
          clients TEXT NOT NULL, sites TEXT NOT NULL, search_text TEXT NOT NULL, detail TEXT NOT NULL,
          PRIMARY KEY(root, gid));
        CREATE INDEX IF NOT EXISTS by_group_cat ON groups(root, category, title);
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


def clear(db):
    """插件重置时清空自有巡检索引与状态。"""
    db.execute("DELETE FROM meta")
    db.execute("DELETE FROM results")
    db.execute("DELETE FROM groups")


def rebuild_groups(db, roots=None):
    """按共享文件将辅种任务聚合为资源组，供按种子视图分页查询。"""
    if roots is None:
        roots = [r[0] for r in db.execute("SELECT DISTINCT root FROM results")]
    for root in roots:
        db.execute("DELETE FROM groups WHERE root=?", (root,))
        parent = {}

        def find(node):
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        tasks = {}
        file_entries = []
        for row in db.execute("SELECT path, category, size, evidence FROM results WHERE root=?", (root,)):
            refs = json.loads(row["evidence"]).get("refs") or []
            if not refs:
                continue
            tids = []
            for r in refs:
                tid = (r["uid"], r["hash"])
                if tid not in parent:
                    parent[tid] = tid
                info = tasks.get(tid)
                if info is None:
                    info = dict(
                        uid=r["uid"],
                        client=r.get("client", ""),
                        hash=r["hash"],
                        title=r.get("title", ""),
                        site=r.get("site", ""),
                        files=0,
                        expected=0,
                    )
                    tasks[tid] = info
                info["files"] += 1
                info["expected"] += int(r.get("expected") or 0)
                tids.append(tid)
            for other in tids[1:]:
                union(tids[0], other)
            expected = max((int(r.get("expected") or 0) for r in refs), default=0)
            file_entries.append((tids[0], row["path"], row["category"], row["size"], expected))

        clusters = defaultdict(lambda: {"tids": set(), "files": []})
        for tid in parent:
            clusters[find(tid)]["tids"].add(tid)
        for anchor, path, category, size, expected in file_entries:
            clusters[find(anchor)]["files"].append((path, category, size, expected))

        for cluster in clusters.values():
            task_list = sorted(
                (tasks[tid] for tid in cluster["tids"]),
                key=lambda t: (-t["files"], t["client"], t["site"], t["title"], t["hash"]),
            )
            files = sorted(
                cluster["files"],
                key=lambda f: (0 if f[1] in ("missing", "mismatch") else 1, f[0]),
            )
            missing = sum(1 for f in files if f[1] == "missing")
            mismatch = sum(1 for f in files if f[1] == "mismatch")
            total_size = sum(f[2] if f[2] is not None else f[3] for f in files)
            task_count = len(task_list)
            clients = sorted({t["client"] for t in task_list if t["client"]})
            sites = sorted({t["site"] for t in task_list if t["site"]})
            title = task_list[0]["title"] or (files[0][0].rsplit("/", 1)[-1] if files else "")
            if missing:
                category = "missing"
            elif mismatch:
                category = "mismatch"
            elif task_count > 1:
                category = "shared"
            else:
                category = "normal"
            gid = sha256(dump(sorted(cluster["tids"])).encode()).hexdigest()[:24]
            issues = [dict(path=f[0], category=f[1], size=f[2], expected=f[3])
                      for f in files if f[1] in ("missing", "mismatch")][:50]
            sample_files = [dict(path=f[0], category=f[1], size=f[2], expected=f[3]) for f in files[:25]]
            search_parts = [title, *clients, *sites]
            for t in task_list:
                search_parts.extend((t["title"], t["hash"]))
            for f in files[:40]:
                search_parts.append(f[0])
            search_text = "\n".join(dict.fromkeys(p.lower() for p in search_parts if p))
            detail = dict(
                tasks=[{k: t[k] for k in ("client", "site", "title", "hash", "files", "expected")} for t in task_list],
                issues=issues,
                files=sample_files,
            )
            db.execute(
                "INSERT OR REPLACE INTO groups VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (root, gid, title, category, missing, mismatch, len(files), total_size,
                 task_count, len(sites), dump(clients), dump(sites), search_text, dump(detail)),
            )


FILE_SORTS = {
    "": "path ASC",
    "name": "path ASC",
    "size_desc": "COALESCE(size, -1) DESC, path ASC",
    "size_asc": "(size IS NULL) ASC, size ASC, path ASC",
}

GROUP_SORTS = {
    "": "(missing + mismatch > 0) DESC, missing DESC, mismatch DESC, title ASC",
    "name": "(missing + mismatch > 0) DESC, missing DESC, mismatch DESC, title ASC",
    "sites_asc": "site_count ASC, task_count ASC, total_size DESC, title ASC",
    "sites_desc": "site_count DESC, task_count DESC, total_size DESC, title ASC",
    "size_desc": "total_size DESC, title ASC",
    "size_asc": "total_size ASC, title ASC",
}


def page(db, roots, category="", search="", number=1, sort=""):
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
    order = FILE_SORTS.get(sort, FILE_SORTS[""])
    total = db.execute("SELECT count(*) FROM results WHERE " + where, params).fetchone()[0]
    sql = "SELECT * FROM results WHERE " + where + f" ORDER BY {order} LIMIT 40 OFFSET ?"
    rows = []
    for row in db.execute(sql, [*params, (max(1, min(number, 10**8)) - 1) * 40]):
        item = dict(row)
        item.pop("identity")
        item.update(json.loads(item.pop("evidence")))
        rows.append(item)
    return dict(rows=rows, total=total)


def group_counts(db, roots, signature=""):
    """统计各有效目录下按资源组聚合的数量，供按种子视图与顶部卡片同步显示。"""
    if not roots:
        return {}
    if signature and read(db, "groups_signature") != signature:
        rebuild_groups(db, roots)
        write(db, "groups_signature", signature)
    placeholders = ",".join("?" for _ in roots)
    sql = f"""
        SELECT root,
               COUNT(*) AS total,
               SUM(CASE WHEN task_count > 1 THEN 1 ELSE 0 END) AS shared,
               SUM(CASE WHEN task_count = 1 THEN 1 ELSE 0 END) AS normal,
               SUM(CASE WHEN missing > 0 THEN 1 ELSE 0 END) AS missing,
               SUM(CASE WHEN mismatch > 0 THEN 1 ELSE 0 END) AS mismatch
        FROM groups WHERE root IN ({placeholders}) GROUP BY root
    """
    result = {r: dict(total=0, shared=0, normal=0, missing=0, mismatch=0) for r in roots}
    for row in db.execute(sql, [*roots]):
        result[row["root"]] = {
            "total": int(row["total"] or 0),
            "shared": int(row["shared"] or 0),
            "normal": int(row["normal"] or 0),
            "missing": int(row["missing"] or 0),
            "mismatch": int(row["mismatch"] or 0),
        }
    return result


def page_groups(db, roots, category="", search="", number=1, signature="", sort=""):
    """分页搜索按共享文件聚合的资源组。旧快照缺表数据时惰性补建。"""
    if not roots:
        return dict(rows=[], total=0)
    if signature and read(db, "groups_signature") != signature:
        rebuild_groups(db, roots)
        write(db, "groups_signature", signature)
    params = [*roots]
    where = "root IN (" + ",".join("?" for _ in roots) + ")"
    if category == "missing":
        where += " AND missing > 0"
    elif category == "mismatch":
        where += " AND mismatch > 0"
    elif category == "shared":
        where += " AND task_count > 1"
    elif category == "normal":
        where += " AND task_count = 1"
    elif category:
        return dict(rows=[], total=0)
    if search.strip():
        where += " AND instr(search_text, lower(?)) > 0"
        params.append(search.strip()[:256])
    order = GROUP_SORTS.get(sort, GROUP_SORTS[""])
    total = db.execute("SELECT count(*) FROM groups WHERE " + where, params).fetchone()[0]
    sql = f"SELECT * FROM groups WHERE {where} ORDER BY {order} LIMIT 40 OFFSET ?"
    rows = []
    for row in db.execute(sql, [*params, (max(1, min(number, 10**8)) - 1) * 40]):
        item = dict(row)
        item.pop("search_text")
        item["clients"] = json.loads(item["clients"])
        item["sites"] = json.loads(item["sites"])
        item.update(json.loads(item.pop("detail")))
        rows.append(item)
    return dict(rows=rows, total=total)
