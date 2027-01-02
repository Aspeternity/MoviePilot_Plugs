"""增量实例登记、目录健康检查、双向文件核对。无媒体写入操作。"""

from collections import Counter
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import json
import os
import stat
import time
from uuid import uuid4

from .adapters import DRIVERS, Incomplete, digest, translate
from .storage import dump, group_counts, groups_token, read, rebuild_groups, write

TRASH_DIR = ".seedaudit_trash"


class Cancelled(Exception):
    """宿主停止插件、配置变化或用户取消本轮。"""


def lines(value):
    """配置中的绝对路径，每行一个。"""
    return list(dict.fromkeys(p.strip().replace("\\", "/").rstrip("/") or "/"
                              for p in str(value or "").splitlines() if p.strip()))


def settings(config):
    """拒绝重叠的源和保护目录，避免重复计数或扩大范围。"""
    roots, libraries = lines(config.get("roots")), lines(config.get("libraries"))
    if not roots:
        raise Incomplete("请先配置 MP 容器内的下载目录")
    seen = []
    for value in roots + libraries:
        path = Path(value)
        if not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts or path.as_posix() != value:
            raise Incomplete("请使用规范的绝对目录，不能扫描文件系统根目录")
        if any(path.is_relative_to(p) or p.is_relative_to(path) for p in seen):
            raise Incomplete("下载目录与保护目录不可重复或嵌套")
        seen.append(path)
    marker = str(config.get("marker") or "").strip()
    if marker and (marker in (".", "..") or "/" in marker or "\\" in marker):
        raise Incomplete("挂载标记应是文件名")
    return roots, libraries, marker


def excluded_keys(config):
    """已明确排除、不参与巡检的下载器标识集合。"""
    raw = config.get("excluded")
    return {str(k) for k in raw if isinstance(k, str) and k} if isinstance(raw, list) else set()


def signature(sources, config):
    """扫描期间参与巡检的实例、映射、启用状态或可用性变化则放弃本轮。纯清理偏好不影响扫描快照。"""
    excluded = excluded_keys(config)
    active = {key: s.public() for key, s in sources.items() if key not in excluded}
    scan_config = {k: v for k, v in config.items() if k != "allow_purge"}
    return digest([scan_config, active])


def _scope(source, config, roots):
    """新实例默认关联全部目录。明确限定后按根独立阻断。"""
    scope = config.get("scopes", {}).get(source.key) or []
    return sorted(scope) if scope and set(scope) <= set(roots) else sorted(roots)


def register(previous, sources, config, roots):
    """旧配置消失时进入待确认状态，重新出现时恢复原身份；已排除实例不参与目录覆盖。"""
    excluded = excluded_keys(config)
    registry = {key: dict(item, status="待退役", pending=True)
                for key, item in previous.items()
                if key not in sources and key not in excluded and not item.get("retired")}
    for key, s in sources.items():
        if key in excluded:
            continue
        old = previous.get(key, {})
        if old.get("retired"):
            old = {}
        registry[key] = dict(old, uid=old.get("uid") or uuid4().hex, name=s.name,
                             kind=s.kind, pending=False, scope=_scope(s, config, roots),
                             status="待扫描", mapping=digest(s.mappings))
    return registry


def _stamp(path, marker=""):
    """校验真实目录和可选的已有挂载标记，从不创建标记。"""
    base = Path(path)
    for part in (base, *base.parents):
        if not stat.S_ISDIR(part.lstat().st_mode):
            raise Incomplete("目录不存在或经过软链接")
    info = base.lstat()
    if marker and not stat.S_ISREG((base / marker).lstat().st_mode):
        raise Incomplete("挂载标记无效")
    return [info.st_dev, info.st_ino]


def _inventory(db, root, tick, library=False, marker=""):
    """迭代遍历，遇软链接只记链接目标，无权限时中止该范围。"""
    before = _stamp(root, marker)
    stack = [root]
    count = 0
    while stack:
        folder = stack.pop()
        tick()
        if not stat.S_ISDIR(os.lstat(folder).st_mode):
            raise Incomplete("扫描期间目录发生变化")
        with os.scandir(folder) as entries:
            for entry in entries:
                tick()
                path = Path(entry.path).as_posix()
                # Windows DirEntry.stat 的 inode 与链接数可能为零。
                info = os.lstat(path) if os.name == "nt" else entry.stat(follow_symlinks=False)
                name = entry.name
                if stat.S_ISLNK(info.st_mode):
                    db.execute("INSERT OR IGNORE INTO links VALUES(?)", (Path(os.path.realpath(path)).as_posix(),))
                    if not library:
                        db.execute("INSERT OR IGNORE INTO links VALUES(?)", (path,))
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if name not in {"@eaDir", "#recycle", ".Trash", ".snapshot", "$RECYCLE.BIN", ".unwanted", TRASH_DIR}:
                        stack.append(path)
                    continue
                if not stat.S_ISREG(info.st_mode) or (marker and name == marker and folder == root):
                    continue
                count += 1
                inode = f"{info.st_dev}:{info.st_ino}" if info.st_ino else ""
                if library:
                    if inode and info.st_nlink > 1:
                        db.execute("INSERT INTO aliases VALUES(?,?)", (inode, path))
                else:
                    db.execute("INSERT INTO disk VALUES(?,?,?,?,?,?)",
                               (root, path, info.st_size, inode, info.st_nlink, str(info.st_mtime_ns)))
    if _stamp(root, marker) != before:
        raise Incomplete("扫描期间挂载变化")
    return before, count


@contextmanager
def _request(stage):
    """按请求阶段区分错误。只用类型判断，不把异常里的地址、令牌或文件名写入报告。"""
    try:
        yield
    except (Cancelled, Incomplete):
        raise
    except Exception as exc:
        # SDK 由宿主提供，离线测试不需要导入两个客户端库。兼容客户端包装的异常。
        names = {cls.__name__ for err in (exc, exc.__cause__, exc.__context__) if err is not None
                 for cls in type(err).__mro__}
        if names & {"TransmissionTimeoutError", "TimeoutError", "Timeout", "ReadTimeoutError", "ConnectTimeoutError"}:
            reason = stage + "超时"
        elif names & {"TransmissionAuthError", "LoginFailed", "HTTP401Error", "HTTP403Error"}:
            reason = "下载器认证失败"
        elif names & {"TransmissionConnectError", "APIConnectionError", "ConnectionError"}:
            reason = "下载器连接失败"
        elif isinstance(exc, (KeyError, TypeError, ValueError, AttributeError, IndexError)):
            reason = stage + "返回字段异常"
        else:
            reason = stage + "失败"
        raise Incomplete(reason) from None


def _read_files(driver, tasks, tick):
    # 生成器的请求实际发生在迭代时。数据库和路径处理错误不应被当作 RPC 故障。
    with _request("读取文件清单"):
        yield from driver.files(tasks, tick)


def _collect(db, source, member, roots, tick, now):
    """采集一个实例。任何未识别的任务目录都不能当作空目录。"""
    if not source.enabled:
        raise Incomplete("已禁用")
    if source.kind not in DRIVERS:
        raise Incomplete("暂不支持该类型")
    if source.instance is None:
        raise Incomplete("未连接")
    driver = DRIVERS[source.kind](source.instance)
    if driver.client is None:
        raise Incomplete("MP 客户端未连接")
    with _request("读取任务清单"):
        tasks = driver.tasks()
    old = member.get("count", 0)
    if old and (not tasks or len(tasks) < old * .5):
        inventory = digest(sorted(tasks))
        if member.get("confirm_drop") != inventory:
            member["confirm_drop"] = inventory
            raise Incomplete("任务数骤降，待下次完整扫描复核")
    hit_roots = set()
    outside = 0
    sample = ""
    for task, relative, size, selected in _read_files(driver, tasks, tick):
        tick()
        if size < 0:
            raise Incomplete("异常文件大小")
        padding = ".pad" in PurePosixPath(relative).parts or "_____padding_file_" in relative
        path = translate(task.directory, relative, source.mappings)
        paths = [path]
        if task.temporary:
            temporary = translate(task.temporary, relative, source.mappings)
            if temporary != path:
                paths.append(temporary)
        for location in paths:
            root = next((r for r in roots if location.startswith(r + "/")), None)
            if not root:
                outside += 1
                continue
            if root not in member["scope"]:
                raise Incomplete("实际任务超出指定范围，请调整关联目录")
            if not sample:
                sample = location
            hit_roots.add(root)
            db.execute("INSERT INTO refs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (root, location, member["uid"], source.name, task.hash, task.name, task.site,
                        size, int(selected), int(task.check and selected and not padding and size > 0),
                        int(task.added_at or 0), int(task.seeding_time or 0), int(task.uploaded or 0),
                        float(task.ratio or 0.0), task.tracker_status or "ok", task.tracker_msg or ""))
    if tasks and not hit_roots:
        raise Incomplete("所有任务都在扫描范围外，请检查 MP 路径映射")
    member.pop("confirm_drop", None)
    member.update(
        status="已核对",
        count=len(tasks),
        outside=outside,
        sample=sample,
        last=now,
        tasks_map={h: [t.directory, t.temporary] for h, t in tasks.items()},
    )
    return driver, tasks


def _linked(db, path):
    """保护显式链接目标，及链接目录下的文件。"""
    return any(db.execute("SELECT 1 FROM links WHERE path=?", (str(p),)).fetchone()
               for p in (PurePosixPath(path), *PurePosixPath(path).parents))


def _classify(db, root, now, hours, reset, weak, tick):
    """以完整路径关联任务，硬链接仅用于保护，不代替原路径存在性。"""
    stats = Counter()
    has_links = bool(db.execute("SELECT 1 FROM links LIMIT 1").fetchone())
    query = """
        SELECT p.path, d.size, d.inode, d.nlink, d.mtime, r.identity, r.since, r.category
        FROM (SELECT path FROM disk WHERE root=? UNION SELECT path FROM refs WHERE root=?) p
        LEFT JOIN disk d ON d.path=p.path
        LEFT JOIN results r ON r.root=? AND r.path=p.path
    """
    problems = set()
    for row in db.execute(query, (root, root, root)):
        tick()
        path, size, inode, nlink, mtime, previous, since, old = row
        refs = [dict(r) for r in db.execute(
            "SELECT uid,client,hash,title,site,expected,selected,required,"
            "added_at,seeding_time,uploaded,ratio,tracker_status,tracker_msg "
            "FROM refs WHERE path=?", (path,))]
        required = [ref for ref in refs if ref["required"]]
        symbolic = has_links and _linked(db, path)
        aliases = []
        if inode and nlink > 1:
            aliases = [a[0] for a in db.execute(
                "SELECT path FROM aliases WHERE inode=? UNION ALL SELECT path FROM disk WHERE inode=? AND path!=? LIMIT 20",
                (inode, inode, path))]
        identity = f"{inode}/{size}/{mtime}"
        if reset or identity != previous or not since:
            since = now
        if symbolic:
            category = "protected"
        elif size is None:
            if not required:
                continue
            category = "missing"
        elif any(r["expected"] != size for r in required):
            category = "mismatch"
        elif refs:
            category = "shared" if len(refs) > 1 else "normal"
        elif not inode or weak or nlink != 1 or PurePosixPath(path).name.lower() in (
                "thumbs.db", "desktop.ini", ".ds_store") or path.lower().endswith((
                ".part", ".!qb", ".tmp", ".nfo", ".srt", ".ass", ".ssa", ".sub", ".idx", ".jpg",
                ".png", ".sfv", ".torrent", ".sha1", ".md5", ".url", ".strm")) or any(
                part.startswith(".") or part.lower() in ("sample", "samples") for part in PurePosixPath(path).parts):
            category = "protected"
        else:
            if old not in ("watch", "review"):
                since = now
            category = "review" if now > since and now - since >= hours * 3600 else "watch"
        if category in ("missing", "mismatch"):
            problems.update((ref["uid"], ref["hash"]) for ref in required if size != ref["expected"])
        if nlink and nlink > 1:
            stats["hardlinks"] += 1
        evidence = dump(dict(refs=refs, aliases=aliases, nlink=nlink, symbolic=symbolic))
        db.execute("INSERT INTO staged VALUES(?,?,?,?,?,?,?)", (root, path, category, size, evidence, identity, since))
        stats[category] += 1
    stats["affected"] = len(problems)
    return dict(stats)


def _prepare(db):
    """工作集使用 SQLite 临时索引，不把全部文件加载到内存。"""
    db.executescript("""
    CREATE TEMP TABLE refs(root,path,uid,client,hash,title,site,expected,selected,required,
                           added_at,seeding_time,uploaded,ratio,tracker_status,tracker_msg);
    CREATE INDEX temp.by_path ON refs(path);
    CREATE INDEX temp.by_root ON refs(root,path);
    CREATE TEMP TABLE disk(root,path TEXT PRIMARY KEY,size,inode,nlink,mtime);
    CREATE INDEX temp.by_inode ON disk(inode);
    CREATE INDEX temp.by_disk_root ON disk(root,path);
    CREATE TEMP TABLE links(path TEXT PRIMARY KEY);
    CREATE TEMP TABLE aliases(inode,path);
    CREATE INDEX temp.by_alias ON aliases(inode);
    CREATE TEMP TABLE staged AS SELECT * FROM results WHERE 0;
    """)


def scan(db, config, discover, tick=lambda: None, progress=lambda _: None, clock=time.time):
    """暂存、复查、按目录提交。任一异常不能把上一份快照伪装成本轮结果。"""
    roots, libraries, marker = settings(config)
    hours = max(1, min(720, int(config.get("hours", 24))))
    sources = discover()
    token = signature(sources, config)
    now = clock()
    previous = read(db, "report", {})
    registry = register(read(db, "registry", {}), sources, config, roots)
    _prepare(db)
    excluded = excluded_keys(config)
    checks, errors, volumes = {}, {}, {}
    for key, source in sources.items():
        if key in excluded:
            continue
        tick()
        progress("读取任务 · " + source.name)
        member = registry[key]
        before = member.copy()
        try:
            driver, tasks = _collect(db, source, member, roots, tick, now)
            checks[key] = (driver, tasks, before)
        except Cancelled:
            raise
        except Incomplete as exc:
            member["status"] = str(exc)
            if "超出指定范围" in str(exc):
                member["scope"] = roots
        except Exception:
            member["status"] = "处理任务清单失败"

    # 采集失败的目录本轮一定无法出报告，避免此时再给正在搬运数据的磁盘施压。
    coverage = {root: [key for key, m in registry.items() if root in m["scope"]] for root in roots}
    eligible = [root for root, keys in coverage.items()
                if keys and all(key in checks for key in keys)]
    for directory in (libraries if eligible else []):
        progress("核对保护目录 · " + directory)
        try:
            _inventory(db, directory, tick, library=True)
        except (OSError, Incomplete):
            errors.update(dict.fromkeys(roots, "保护目录不可读或挂载异常"))
    for root in eligible:
        tick()
        progress("读取文件 · " + root)
        try:
            stamp, count = _inventory(db, root, tick, marker=marker)
            volumes[root] = (stamp, count)
            past = previous.get("roots", {}).get(root, {})
            if not count and not marker:
                errors[root] = "目录为空，请核对挂载或配置已有标记文件"
            elif past.get("stamp") and past["stamp"] != stamp and not marker:
                errors[root] = "目录身份变化，请核对挂载并配置标记文件"
            elif past.get("files", 0) >= 10 and count < past["files"] * .5 and not marker:
                errors[root] = "文件数量骤降，请检查挂载并配置标记文件"
        except (OSError, Incomplete):
            errors[root] = "目录不可读、经过软链接或挂载标记异常"
    progress("复核下载器清单")
    for key, (driver, tasks, before) in checks.items():
        tick()
        try:
            with _request("复核任务清单"):
                if driver.tasks() == tasks:
                    continue
            reason = "任务清单发生变化"
        except Incomplete as exc:
            reason = str(exc)
        registry[key] = dict(before, status=reason)
    report = {"at": now, "roots": {}, "signature": token}
    for root in roots:
        tick()
        progress("核对引用 · " + root)
        members = [registry[key] for key in coverage[root]]
        reason = errors.get(root)
        if not members:
            reason = "无关联实例，目录未覆盖"
        bad = [m for m in members if m["status"] != "已核对"]
        if bad:
            reason = "，".join(m["name"] + " · " + m["status"] for m in bad)
            if any(m["status"].endswith("超时") for m in bad):
                reason += "。请检查下载器是否响应，待搬运或校验结束后重新巡检"
        past = previous.get("roots", {}).get(root, {})
        epoch = digest([sorted((m["uid"], m["mapping"]) for m in members), libraries, marker, config.get("weak")])
        if reason:
            report["roots"][root] = dict(past, error=reason, counts={})
            continue
        stamp, count = volumes[root]
        reset = bool(past.get("error")) or epoch != past.get("epoch") or past.get("stamp") != stamp
        # 映射虽然落在受管根下，若所有预期路径都未命中，仍然可能是多拼了一层目录。
        # 保留缺失线索，但不把另一侧的全部现有文件判为无引用。
        unmatched = bool(db.execute("""
            SELECT 1 FROM refs WHERE root=? AND required=1
            AND NOT EXISTS (SELECT 1 FROM refs x JOIN disk d ON x.path=d.path WHERE x.root=?)
            LIMIT 1""", (root, root)).fetchone())
        counts = _classify(db, root, now, hours, reset, config.get("weak") or unmatched, tick)
        if _stamp(root, marker) != stamp:
            raise Incomplete("挂载在核对过程中发生变化")
        db.execute("DELETE FROM results WHERE root=?", (root,))
        db.execute("INSERT INTO results SELECT * FROM staged WHERE root=?", (root,))
        report["roots"][root] = dict(files=count, stamp=stamp, counts=counts, epoch=epoch, last=now,
                                    warning="所有任务路径均未命中，已保护本地文件，请核实映射" if unmatched else "")
    tick()
    if signature(discover(), config) != token:
        raise Incomplete("扫描期间下载器配置变化，请重新巡检")
    write(db, "registry", registry)
    valid_roots = [r for r, state in report["roots"].items() if not state.get("error")]
    rebuild_groups(db, valid_roots)
    gtoken = groups_token(token)
    write(db, "groups_signature", gtoken)
    for r, gcounts in group_counts(db, valid_roots).items():
        report["roots"][r]["groups"] = gcounts
    report["groups_token"] = gtoken
    write(db, "report", report)
    tick()
    return report
