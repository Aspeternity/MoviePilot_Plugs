"""仅在插件数据目录写入索引。临时表与最后成功快照分开。"""

from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import sqlite3
import time

GROUPS_SCHEMA_VERSION = "v7"
MAX_AUDIT_LOGS = 500
_READY_DBS = set()
COMPANION_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
COMPANION_EXTS = (
    ".part", ".!qb", ".tmp", ".nfo", ".srt", ".ass", ".ssa", ".sub", ".idx",
    ".jpg", ".png", ".sfv", ".torrent", ".sha1", ".md5", ".url", ".strm",
)


def dump(value):
    """保存中文路径和结构化证据。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def groups_token(signature):
    """给聚合视图签名附加版本前缀，结构扩展时自动触发旧库惰性重建。"""
    return f"{GROUPS_SCHEMA_VERSION}:{signature}" if signature else ""


def is_companion_file(path_str):
    """判断无引用且无硬链接的受保护文件是否为可随整目录一同移入回收站的伴生元数据或缓存。"""
    lower = str(path_str or "").lower()
    parts = PurePosixPath(lower).parts
    base = parts[-1] if parts else ""
    return (
        base in COMPANION_FILES
        or lower.endswith(COMPANION_EXTS)
        or any(p.startswith(".") or p in ("sample", "samples") for p in parts)
    )


@contextmanager
def database(path):
    """每次请求使用独立连接，读取只看到已提交的扫描；按文件标识缓存建表避免读请求重复 DDL。"""
    db = sqlite3.connect(path, timeout=4)
    db.row_factory = sqlite3.Row
    try:
        try:
            st = Path(path).stat()
            cache_key = (str(Path(path).resolve()), st.st_dev, st.st_ino)
        except OSError:
            cache_key = None
        if cache_key not in _READY_DBS:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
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
            CREATE TABLE IF NOT EXISTS orphans(
              root TEXT NOT NULL, oid TEXT NOT NULL, category TEXT NOT NULL, kind TEXT NOT NULL,
              title TEXT NOT NULL, dir_path TEXT NOT NULL, file_count INTEGER NOT NULL,
              total_size INTEGER NOT NULL, oldest_since REAL NOT NULL,
              active_in_dir INTEGER NOT NULL, protected_in_dir INTEGER NOT NULL,
              search_text TEXT NOT NULL, detail TEXT NOT NULL,
              PRIMARY KEY(root, oid, category));
            CREATE INDEX IF NOT EXISTS by_orphan_cat ON orphans(root, category, title);
            CREATE TABLE IF NOT EXISTS anomalies(
              root TEXT NOT NULL, aid TEXT NOT NULL, kind TEXT NOT NULL, severity TEXT NOT NULL,
              title TEXT NOT NULL, site TEXT NOT NULL, total_size INTEGER NOT NULL,
              task_count INTEGER NOT NULL, search_text TEXT NOT NULL, detail TEXT NOT NULL,
              PRIMARY KEY(root, aid));
            CREATE INDEX IF NOT EXISTS by_anomaly_kind ON anomalies(root, kind, severity, title);
            CREATE TABLE IF NOT EXISTS quarantine(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              batch_id TEXT NOT NULL,
              root TEXT NOT NULL,
              original_path TEXT NOT NULL,
              quarantine_path TEXT NOT NULL,
              size INTEGER NOT NULL,
              moved_at REAL NOT NULL,
              status TEXT NOT NULL DEFAULT 'quarantined',
              resolved_at REAL);
            CREATE INDEX IF NOT EXISTS by_quarantine_status ON quarantine(status, moved_at DESC);
            CREATE TABLE IF NOT EXISTS audit_log(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              at REAL NOT NULL,
              action TEXT NOT NULL,
              target TEXT NOT NULL,
              detail TEXT NOT NULL,
              ok INTEGER NOT NULL,
              message TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS by_audit_at ON audit_log(at DESC, id DESC);
            """)
            try:
                st = Path(path).stat()
                _READY_DBS.add((str(Path(path).resolve()), st.st_dev, st.st_ino))
            except OSError:
                pass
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
    """插件重置时清空自有巡检索引与状态（不触碰磁盘文件）。"""
    for table in ("meta", "results", "groups", "orphans", "anomalies", "quarantine", "audit_log"):
        db.execute(f"DELETE FROM {table}")


def log_action(db, action, target, detail, ok, message, at=None):
    """记录一次受控治理操作并裁剪历史上限，避免索引库无限增长。"""
    when = float(time.time() if at is None else at)
    db.execute(
        "INSERT INTO audit_log(at, action, target, detail, ok, message) VALUES(?,?,?,?,?,?)",
        (when, str(action), str(target)[:256], dump(detail or {}), int(bool(ok)), str(message)[:256]),
    )
    db.execute(
        "DELETE FROM audit_log WHERE id NOT IN (SELECT id FROM audit_log ORDER BY id DESC LIMIT ?)",
        (MAX_AUDIT_LOGS,),
    )


def audit_count(db):
    """返回审计日志总条数。"""
    return int(db.execute("SELECT count(*) FROM audit_log").fetchone()[0])


def page_logs(db, number=1, action="", limit=40):
    """分页返回最新操作审计日志。"""
    size = max(1, min(int(limit or 40), 100))
    params = []
    where = "1=1"
    if action:
        where += " AND action=?"
        params.append(action)
    total = int(db.execute("SELECT count(*) FROM audit_log WHERE " + where, params).fetchone()[0])
    offset = (max(1, min(int(number or 1), 10**8)) - 1) * size
    sql = f"SELECT id, at, action, target, detail, ok, message FROM audit_log WHERE {where} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?"
    rows = []
    for row in db.execute(sql, [*params, size, offset]):
        rows.append(dict(
            id=int(row["id"]),
            at=float(row["at"]),
            action=row["action"],
            target=row["target"],
            detail=json.loads(row["detail"] or "{}"),
            ok=bool(row["ok"]),
            message=row["message"],
        ))
    return dict(rows=rows, total=total)


def quarantine_summary(db):
    """返回回收站当前文件数与总字节数。"""
    row = db.execute(
        "SELECT count(*), COALESCE(sum(size), 0) FROM quarantine WHERE status='quarantined'"
    ).fetchone()
    return dict(count=int(row[0] or 0), size=int(row[1] or 0))


def page_quarantine(db, number=1, status="quarantined", limit=40):
    """分页返回回收站记录及当前占用统计。"""
    size = max(1, min(int(limit or 40), 100))
    params = []
    where = "1=1"
    if status:
        where += " AND status=?"
        params.append(status)
    total = int(db.execute("SELECT count(*) FROM quarantine WHERE " + where, params).fetchone()[0])
    offset = (max(1, min(int(number or 1), 10**8)) - 1) * size
    sql = (
        f"SELECT id, batch_id, root, original_path, quarantine_path, size, moved_at, status, resolved_at "
        f"FROM quarantine WHERE {where} ORDER BY moved_at DESC, id DESC LIMIT ? OFFSET ?"
    )
    rows = []
    for row in db.execute(sql, [*params, size, offset]):
        rows.append(dict(
            id=int(row["id"]),
            batch_id=row["batch_id"],
            root=row["root"],
            original_path=row["original_path"],
            quarantine_path=row["quarantine_path"],
            size=int(row["size"] or 0),
            moved_at=float(row["moved_at"]),
            status=row["status"],
            resolved_at=float(row["resolved_at"]) if row["resolved_at"] is not None else None,
        ))
    summary = quarantine_summary(db)
    return dict(rows=rows, total=total, active_count=summary["count"], active_size=summary["size"])


def rebuild_orphans(db, roots=None):
    """按所属资源目录聚合全部无主文件（合并长期无种与新发现），区分整目录无种、混有保种与伴生元数据。"""
    if roots is None:
        roots = [r[0] for r in db.execute("SELECT DISTINCT root FROM results")]
    for root in roots:
        db.execute("DELETE FROM orphans WHERE root=?", (root,))
        root_norm = root.rstrip("/")
        root_prefix = root_norm + "/"
        active_counts = defaultdict(int)
        hardlink_counts = defaultdict(int)
        companion_by_dir = defaultdict(list)
        unreferenced = []

        for row in db.execute(
            "SELECT path, category, size, since, "
            "CASE WHEN category='protected' THEN evidence ELSE NULL END AS evidence "
            "FROM results WHERE root=?",
            (root,),
        ):
            path, category = row["path"], row["category"]
            if category in ("review", "watch"):
                unreferenced.append((path, category, int(row["size"] or 0), float(row["since"] or 0)))
                continue
            if not path.startswith(root_prefix):
                continue
            rel = path[len(root_prefix):]
            parts = PurePosixPath(rel).parts
            if len(parts) < 2:
                continue
            cur = root_norm
            if category == "protected":
                ev = json.loads(row["evidence"] or "{}")
                nlink = int(ev.get("nlink") or 1)
                symbolic = bool(ev.get("symbolic"))
                refs = ev.get("refs") or []
                is_comp = not refs and not symbolic and nlink == 1 and row["size"] is not None and is_companion_file(path)
                for seg in parts[:-1]:
                    cur = f"{cur}/{seg}"
                    if is_comp:
                        companion_by_dir[cur].append((path, int(row["size"] or 0)))
                    else:
                        hardlink_counts[cur] += 1
            else:
                for seg in parts[:-1]:
                    cur = f"{cur}/{seg}"
                    active_counts[cur] += 1

        grouped = defaultdict(list)
        for path, category, size, since in unreferenced:
            if not path.startswith(root_prefix):
                continue
            rel = path[len(root_prefix):]
            parts = PurePosixPath(rel).parts
            if len(parts) <= 1:
                kind = "file"
                anchor = path
                dir_path = root_norm
                title = parts[0] if parts else path
            else:
                kind = "dir"
                cur = root_norm
                chosen = None
                for seg in parts[:-1]:
                    cur = f"{cur}/{seg}"
                    if active_counts[cur] == 0:
                        chosen = cur
                        break
                dir_path = chosen or f"{root_norm}/{'/'.join(parts[:-1])}"
                anchor = dir_path
                title = dir_path[len(root_prefix):] if dir_path.startswith(root_prefix) else dir_path
            grouped[(kind, anchor, dir_path, title)].append((path, category, size, since))

        for (kind, anchor, dir_path, title), entries in grouped.items():
            entries.sort(key=lambda item: item[0])
            total_size = sum(item[2] for item in entries)
            oldest_since = min((item[3] for item in entries), default=0.0)
            review_count = sum(1 for item in entries if item[1] == "review")
            watch_count = len(entries) - review_count
            cat_state = "review" if review_count > 0 and watch_count == 0 else ("watch" if review_count == 0 else "mixed")
            active_in_dir = 0 if kind == "file" else int(active_counts.get(dir_path, 0))
            hardlink_in_dir = 0 if kind == "file" else int(hardlink_counts.get(dir_path, 0))
            whole_dir = (kind == "dir" and active_in_dir == 0)
            companions = sorted(companion_by_dir.get(dir_path, [])) if whole_dir else []
            companion_paths = [p for p, _ in companions]
            companion_size = sum(sz for _, sz in companions)
            oid = sha256(f"{kind}:{anchor}".encode("utf-8", "surrogateescape")).hexdigest()[:24]
            all_paths = [item[0] for item in entries]
            sample_files = [dict(path=item[0], category=item[1], size=item[2], since=item[3]) for item in entries[:60]]
            search_parts = [title, dir_path, *all_paths[:40]]
            search_text = "\n".join(dict.fromkeys(p.lower() for p in search_parts if p))
            detail = dict(
                whole_dir=whole_dir,
                age_state="ready" if cat_state == "review" else ("fresh" if cat_state == "watch" else "mixed"),
                review_count=review_count,
                watch_count=watch_count,
                hardlink_in_dir=hardlink_in_dir,
                companion_count=len(companion_paths),
                companion_size=companion_size,
                companion_paths=companion_paths,
                files=sample_files,
                paths=all_paths,
            )
            db.execute(
                "INSERT OR REPLACE INTO orphans VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (root, oid, cat_state, kind, title, dir_path, len(entries), total_size, oldest_since,
                 active_in_dir, hardlink_in_dir + len(companion_paths), search_text, dump(detail)),
            )


def _task_keep_rank(task):
    """同站重复做种排序：优先保留 Tracker 正常、做种更久、上传量更高的任务。"""
    return (
        0 if task.get("tracker_status", "ok") == "ok" else 1,
        -int(task.get("seeding_time") or 0),
        -int(task.get("uploaded") or 0),
        int(task.get("added_at") or 10**12),
        -int(task.get("files") or 0),
        task.get("client") or "",
        task.get("hash") or "",
    )


def rebuild_groups(db, roots=None):
    """一次遍历同步重建保种资源组（groups）、异常种子（anomalies）与无主文件目录聚合（orphans）。"""
    if roots is None:
        roots = [r[0] for r in db.execute("SELECT DISTINCT root FROM results")]
    for root in roots:
        db.execute("DELETE FROM groups WHERE root=?", (root,))
        db.execute("DELETE FROM anomalies WHERE root=?", (root,))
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
            ev = json.loads(row["evidence"] or "{}")
            refs = ev.get("refs") or []
            if not refs:
                continue
            nlink = int(ev.get("nlink") or 1)
            symbolic = bool(ev.get("symbolic"))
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
                        added_at=int(r.get("added_at") or 0),
                        seeding_time=int(r.get("seeding_time") or 0),
                        uploaded=int(r.get("uploaded") or 0),
                        ratio=float(r.get("ratio") or 0.0),
                        tracker_status=r.get("tracker_status") or "ok",
                        tracker_msg=r.get("tracker_msg") or "",
                    )
                    tasks[tid] = info
                info["files"] += 1
                info["expected"] += int(r.get("expected") or 0)
                tids.append(tid)
            for other in tids[1:]:
                union(tids[0], other)
            expected = max((int(r.get("expected") or 0) for r in refs), default=0)
            file_entries.append((tids[0], row["path"], row["category"], row["size"], expected, nlink, symbolic))

        clusters = defaultdict(lambda: {"tids": set(), "files": []})
        for tid in parent:
            clusters[find(tid)]["tids"].add(tid)
        for anchor, path, category, size, expected, nlink, symbolic in file_entries:
            clusters[find(anchor)]["files"].append((path, category, size, expected, nlink, symbolic))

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
            expected_total = 0
            missing_size = 0
            exclusive_present_count = 0
            exclusive_present_size = 0
            hardlinked_count = 0
            for _, cat, size, expected, nlink, symbolic in files:
                target = expected if expected > 0 else (size or 0)
                expected_total += target
                if cat == "missing":
                    missing_size += target
                elif cat == "mismatch":
                    actual = size or 0
                    diff = target - actual if actual < target else min(target, max(actual - target, 1))
                    missing_size += max(0, min(target, diff))
                if size is not None:
                    if nlink > 1 or symbolic:
                        hardlinked_count += 1
                    else:
                        exclusive_present_count += 1
                        exclusive_present_size += int(size)
            if not missing and not mismatch:
                missing_size = 0
                completeness = 100.0
            elif expected_total <= 0:
                completeness = 0.0
            else:
                pct = max(0.0, (expected_total - missing_size) * 100.0 / expected_total)
                completeness = min(99.9, round(pct, 1))
            total_size = expected_total or sum(f[2] if f[2] is not None else f[3] for f in files)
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
            task_fields = (
                "uid", "client", "site", "title", "hash", "files", "expected",
                "added_at", "seeding_time", "uploaded", "ratio", "tracker_status", "tracker_msg",
            )
            serialized_tasks = [{k: t[k] for k in task_fields} for t in task_list]
            detail = dict(
                tasks=serialized_tasks,
                issues=issues,
                files=sample_files,
                missing_size=missing_size,
                completeness=completeness,
                exclusive_present_count=exclusive_present_count,
                exclusive_present_size=exclusive_present_size,
                hardlinked_count=hardlinked_count,
            )
            db.execute(
                "INSERT OR REPLACE INTO groups VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (root, gid, title, category, missing, mismatch, len(files), total_size,
                 task_count, len(sites), dump(clients), dump(sites), search_text, dump(detail)),
            )

            # 1) 真重复挂种异常：仅当完全相同的 info_hash 出现在多台下载器实例时才算冗余重复。
            # 同站不同 info_hash 的种子（不同块大小/多发）在 PT 各自独立计魔力，绝不标为冗余。
            by_hash = defaultdict(list)
            for t in serialized_tasks:
                h = str(t["hash"] or "").strip().lower()
                if h:
                    by_hash[h].append(t)
            for hash_key, dup_tasks in by_hash.items():
                if len(dup_tasks) < 2:
                    continue
                ranked = sorted(dup_tasks, key=_task_keep_rank)
                enriched = [
                    {**t, "recommended_keep": idx == 0, "recommended_remove": idx > 0}
                    for idx, t in enumerate(ranked)
                ]
                aid = sha256(f"dup:{gid}:{hash_key}".encode()).hexdigest()[:24]
                dup_site = ranked[0]["site"]
                dup_search = "\n".join(dict.fromkeys(
                    p.lower() for p in [title, dup_site, hash_key, *(t["client"] for t in enriched), *(t["title"] for t in enriched)] if p
                ))
                dup_detail = dict(
                    gid=gid,
                    hash=hash_key,
                    tasks=enriched,
                    remove_targets=[
                        {k: t[k] for k in ("uid", "client", "site", "title", "hash")}
                        for t in enriched[1:]
                    ],
                    message=f"同一种子哈希在 {len(enriched)} 台下载器同时挂种，建议保留最优 1 台、移除其余 {len(enriched) - 1} 台",
                )
                db.execute(
                    "INSERT OR REPLACE INTO anomalies VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (root, aid, "duplicate", "warn", ranked[0]["title"] or title, dup_site,
                     int(ranked[0]["expected"] or total_size), len(enriched), dup_search, dump(dup_detail)),
                )

            # 2) 失效死种（临时网络/限流/偶发异常不进入保种体检，避免噪音误报）
            live_healthy = [t for t in serialized_tasks if t["tracker_status"] != "dead"]
            for t in serialized_tasks:
                if t["tracker_status"] != "dead":
                    continue
                kind = "dead"
                sev = "danger"
                aid = sha256(f"{kind}:{t['uid']}:{t['hash']}".encode()).hexdigest()[:24]
                other_active = sum(1 for other in live_healthy if (other["uid"], other["hash"]) != (t["uid"], t["hash"]))
                is_sole_seed = (len(serialized_tasks) == 1)
                a_search = "\n".join(dict.fromkeys(
                    p.lower() for p in [title, t["title"], t["site"], t["client"], t["hash"], t["tracker_msg"]] if p
                ))
                a_detail = dict(
                    gid=gid,
                    task=t,
                    message=t["tracker_msg"] or "Tracker 提示种子已失效",
                    other_active_tasks=other_active,
                    is_sole_seed=is_sole_seed,
                    exclusive_present_count=exclusive_present_count if is_sole_seed else 0,
                    exclusive_present_size=exclusive_present_size if is_sole_seed else 0,
                    hardlinked_count=hardlinked_count if is_sole_seed else 0,
                )
                db.execute(
                    "INSERT OR REPLACE INTO anomalies VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (root, aid, kind, sev, t["title"] or title, t["site"], int(t["expected"] or total_size),
                     1, a_search, dump(a_detail)),
                )

    rebuild_orphans(db, roots)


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
    """分页搜索文件路径和关联任务，支持 broken（缺失+大小异常）与 orphan（全部无主文件）聚合分类。"""
    if not roots:
        return dict(rows=[], total=0)
    params = [*roots]
    where = "root IN (" + ",".join("?" for _ in roots) + ")"
    if category == "broken":
        where += " AND category IN ('missing','mismatch')"
    elif category == "orphan":
        where += " AND category IN ('review','watch')"
    elif category:
        where += " AND category=?"
        params.append(category)
    if search.strip():
        where += " AND (instr(lower(path), lower(?)) OR instr(lower(evidence), lower(?)))"
        params.extend([search.strip()[:256]] * 2)
    if category == "orphan" and not sort:
        order = "(category = 'review') DESC, COALESCE(size, 0) DESC, path ASC"
    else:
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


def _sync_groups(db, roots, signature=""):
    """签名或结构版本变更时惰性重建全部有效目录的聚合表，并同步回写 report.groups 防止计数脱节。"""
    token = groups_token(signature)
    if not token or read(db, "groups_signature") == token:
        return
    report = read(db, "report")
    target_roots = list(roots)
    if isinstance(report, dict) and report.get("signature") == signature and report.get("roots"):
        valid_roots = [r for r, st in report["roots"].items() if not st.get("error")]
        if valid_roots:
            target_roots = valid_roots
    rebuild_groups(db, target_roots)
    write(db, "groups_signature", token)
    if isinstance(report, dict) and report.get("signature") == signature and report.get("roots"):
        gmap = group_counts(db, target_roots)
        for r, gcounts in gmap.items():
            if r in report["roots"]:
                report["roots"][r]["groups"] = gcounts
        report["groups_token"] = token
        write(db, "report", report)


def group_counts(db, roots, signature=""):
    """统计各有效目录下三类体检问题与保种资产的资源数量。"""
    if not roots:
        return {}
    _sync_groups(db, roots, signature)
    placeholders = ",".join("?" for _ in roots)
    sql = f"""
        SELECT root,
               COUNT(*) AS total,
               SUM(CASE WHEN task_count > 1 THEN 1 ELSE 0 END) AS shared,
               SUM(CASE WHEN task_count = 1 THEN 1 ELSE 0 END) AS normal,
               SUM(CASE WHEN missing > 0 THEN 1 ELSE 0 END) AS missing,
               SUM(CASE WHEN mismatch > 0 THEN 1 ELSE 0 END) AS mismatch,
               SUM(CASE WHEN missing > 0 OR mismatch > 0 THEN 1 ELSE 0 END) AS broken
        FROM groups WHERE root IN ({placeholders}) GROUP BY root
    """
    result = {
        r: dict(
            total=0, shared=0, normal=0, missing=0, mismatch=0, broken=0,
            review=0, watch=0, orphan=0,
            abnormal=0, duplicate=0, dead=0,
        )
        for r in roots
    }
    for row in db.execute(sql, [*roots]):
        result[row["root"]].update({
            "total": int(row["total"] or 0),
            "shared": int(row["shared"] or 0),
            "normal": int(row["normal"] or 0),
            "missing": int(row["missing"] or 0),
            "mismatch": int(row["mismatch"] or 0),
            "broken": int(row["broken"] or 0),
        })
    orphan_sql = f"""
        SELECT root,
               COUNT(*) AS orphan,
               SUM(CASE WHEN category IN ('review','mixed') THEN 1 ELSE 0 END) AS review,
               SUM(CASE WHEN category='watch' THEN 1 ELSE 0 END) AS watch
        FROM orphans WHERE root IN ({placeholders}) GROUP BY root
    """
    for row in db.execute(orphan_sql, [*roots]):
        result[row["root"]]["orphan"] = int(row["orphan"] or 0)
        result[row["root"]]["review"] = int(row["review"] or 0)
        result[row["root"]]["watch"] = int(row["watch"] or 0)

    anom_sql = f"""
        SELECT root,
               COUNT(*) AS abnormal,
               SUM(CASE WHEN kind='duplicate' THEN 1 ELSE 0 END) AS duplicate,
               SUM(CASE WHEN kind='dead' THEN 1 ELSE 0 END) AS dead
        FROM anomalies WHERE root IN ({placeholders}) GROUP BY root
    """
    for row in db.execute(anom_sql, [*roots]):
        result[row["root"]]["abnormal"] = int(row["abnormal"] or 0)
        result[row["root"]]["duplicate"] = int(row["duplicate"] or 0)
        result[row["root"]]["dead"] = int(row["dead"] or 0)
    return result


ORPHAN_SORTS = {
    "": "(category IN ('review','mixed')) DESC, total_size DESC, title ASC",
    "name": "title ASC",
    "size_desc": "total_size DESC, title ASC",
    "size_asc": "total_size ASC, title ASC",
}


def page_orphans(db, roots, category="orphan", search="", number=1, signature="", sort=""):
    """分页返回按所属资源目录聚合的无主文件条目（支持 orphan 全部 / review 长期无种 / watch 新发现）。"""
    if not roots or category not in ("orphan", "review", "watch"):
        return dict(rows=[], total=0)
    _sync_groups(db, roots, signature)
    params = [*roots]
    where = "root IN (" + ",".join("?" for _ in roots) + ")"
    if category == "review":
        where += " AND category IN ('review','mixed')"
    elif category == "watch":
        where += " AND category IN ('watch','mixed')"
    if search.strip():
        where += " AND instr(search_text, lower(?)) > 0"
        params.append(search.strip()[:256])
    order = ORPHAN_SORTS.get(sort, ORPHAN_SORTS[""])
    total = int(db.execute("SELECT count(*) FROM orphans WHERE " + where, params).fetchone()[0])
    sql = f"SELECT * FROM orphans WHERE {where} ORDER BY {order} LIMIT 40 OFFSET ?"
    rows = []
    for row in db.execute(sql, [*params, (max(1, min(number, 10**8)) - 1) * 40]):
        item = dict(row)
        item.pop("search_text")
        detail = json.loads(item.pop("detail"))
        item.update(
            whole_dir=bool(detail.get("whole_dir")),
            age_state=detail.get("age_state") or ("ready" if item["category"] == "review" else "fresh"),
            review_count=int(detail.get("review_count") or 0),
            watch_count=int(detail.get("watch_count") or 0),
            hardlink_in_dir=int(detail.get("hardlink_in_dir") or 0),
            companion_count=int(detail.get("companion_count") or 0),
            companion_size=int(detail.get("companion_size") or 0),
            files=detail.get("files") or [],
        )
        rows.append(item)
    return dict(rows=rows, total=total)


def page_anomalies(db, roots, category="abnormal", search="", number=1, signature=""):
    """分页返回异常种子（仅包含确定可处理的失效死种与跨端重复挂种）。"""
    if not roots or category not in ("abnormal", "duplicate", "dead"):
        return dict(rows=[], total=0)
    _sync_groups(db, roots, signature)
    params = [*roots]
    where = "root IN (" + ",".join("?" for _ in roots) + ")"
    if category != "abnormal":
        where += " AND kind=?"
        params.append(category)
    if search.strip():
        where += " AND instr(search_text, lower(?)) > 0"
        params.append(search.strip()[:256])
    order = "CASE kind WHEN 'dead' THEN 0 WHEN 'duplicate' THEN 1 ELSE 2 END, total_size DESC, title ASC"
    total = int(db.execute("SELECT count(*) FROM anomalies WHERE " + where, params).fetchone()[0])
    sql = f"SELECT * FROM anomalies WHERE {where} ORDER BY {order} LIMIT 40 OFFSET ?"
    rows = []
    for row in db.execute(sql, [*params, (max(1, min(number, 10**8)) - 1) * 40]):
        item = dict(row)
        item.pop("search_text")
        item.update(json.loads(item.pop("detail")))
        rows.append(item)
    return dict(rows=rows, total=total)


def orphan_paths(db, pairs, include_companions=True):
    """按 (root, oid) 解析出对应的全部无主文件路径（整目录无种时可选连带伴生元数据/缓存）。"""
    paths = []
    companion_set = set()
    seen = set()
    for pair in pairs or []:
        root = str(pair.get("root") if isinstance(pair, dict) else getattr(pair, "root", "") or "").strip()
        oid = str(pair.get("oid") if isinstance(pair, dict) else getattr(pair, "oid", "") or "").strip()
        if not root or not oid:
            continue
        row = db.execute(
            "SELECT detail FROM orphans WHERE root=? AND oid=?",
            (root, oid),
        ).fetchone()
        if not row:
            continue
        detail = json.loads(row["detail"])
        for p in detail.get("paths") or []:
            if p not in seen:
                seen.add(p)
                paths.append(p)
        if include_companions and detail.get("whole_dir"):
            for p in detail.get("companion_paths") or []:
                if p not in seen:
                    seen.add(p)
                    paths.append(p)
                    companion_set.add(p)
    return paths, companion_set


def page_groups(db, roots, category="", search="", number=1, signature="", sort=""):
    """分页搜索按共享文件聚合的资源组；无主文件切目录聚合，异常种子切 anomalies 表。"""
    if not roots:
        return dict(rows=[], total=0)
    if category in ("orphan", "review", "watch"):
        return page_orphans(db, roots, category=category, search=search, number=number, signature=signature, sort=sort)
    if category in ("abnormal", "duplicate", "dead"):
        return page_anomalies(db, roots, category=category, search=search, number=number, signature=signature)
    _sync_groups(db, roots, signature)
    params = [*roots]
    where = "root IN (" + ",".join("?" for _ in roots) + ")"
    if category == "broken":
        where += " AND (missing > 0 OR mismatch > 0)"
    elif category == "missing":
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
