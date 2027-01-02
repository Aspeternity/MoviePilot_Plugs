"""SeedAudit V2 受控治理动作。所有写操作必须经实时复核、互斥锁保护与审计落库。"""

from collections import OrderedDict
import json
import os
from pathlib import Path, PurePosixPath
import stat
import time
from uuid import uuid4

from . import core
from .adapters import DRIVERS, Incomplete, translate
from .storage import (
    dump, group_counts, groups_token, is_companion_file, log_action, orphan_paths, read,
    rebuild_groups, rebuild_orphans, write,
)


def _short_hash(value):
    text = str(value or "").strip()
    return f"{text[:8]}…{text[-8:]}" if len(text) > 18 else text


def _collect_issue_targets(db, roots, category=""):
    """从当前有效快照中收集受残缺/大小异常影响的全部任务（按 uid + hash 去重）。"""
    if not roots:
        return []
    categories = ("missing", "mismatch") if category in ("", "all", "broken") else (category,)
    if not set(categories) <= {"missing", "mismatch"}:
        raise Incomplete("不支持的异常分类")
    root_ph = ",".join("?" for _ in roots)
    cat_ph = ",".join("?" for _ in categories)
    sql = f"SELECT size, evidence FROM results WHERE root IN ({root_ph}) AND category IN ({cat_ph})"
    seen = OrderedDict()
    for row in db.execute(sql, [*roots, *categories]):
        size = row["size"]
        refs = json.loads(row["evidence"]).get("refs") or []
        for ref in refs:
            if not ref.get("required"):
                continue
            if size is not None and int(ref.get("expected") or 0) == int(size):
                continue
            uid = str(ref.get("uid") or "").strip()
            torrent_hash = str(ref.get("hash") or "").strip().lower()
            if not uid or not torrent_hash:
                continue
            key = (uid, torrent_hash)
            if key not in seen:
                seen[key] = dict(
                    uid=uid,
                    hash=torrent_hash,
                    client=ref.get("client") or "",
                    title=ref.get("title") or "",
                    site=ref.get("site") or "",
                )
    return list(seen.values())


def _normalize_targets(raw_targets):
    """清洗并按 (uid, hash) 去重前端提交的目标任务列表。"""
    seen = OrderedDict()
    for item in raw_targets or []:
        uid = str(item.get("uid") if isinstance(item, dict) else getattr(item, "uid", "") or "").strip()
        torrent_hash = str(item.get("hash") if isinstance(item, dict) else getattr(item, "hash", "") or "").strip().lower()
        if not uid or not torrent_hash:
            continue
        key = (uid, torrent_hash)
        if key not in seen:
            title = str(item.get("title") if isinstance(item, dict) else getattr(item, "title", "") or "").strip()
            site = str(item.get("site") if isinstance(item, dict) else getattr(item, "site", "") or "").strip()
            client = str(item.get("client") if isinstance(item, dict) else getattr(item, "client", "") or "").strip()
            seen[key] = dict(uid=uid, hash=torrent_hash, client=client, title=title, site=site)
    return list(seen.values())


def _resolve_client(uid, registry, sources, excluded):
    """按登记 uid 映射到当前活跃且可用的下载器实例，拒绝已退役或已排除实例。"""
    key, member = next(((k, m) for k, m in registry.items() if m.get("uid") == uid), (None, None))
    if not key or not member or member.get("retired"):
        raise Incomplete("下载器已退役或不存在，请重新巡检")
    if key in excluded:
        raise Incomplete("该下载器已从巡检范围排除")
    source = sources.get(key)
    if source is None:
        raise Incomplete("下载器已离开 MP")
    if not source.enabled:
        raise Incomplete("下载器已禁用")
    if source.kind not in DRIVERS:
        raise Incomplete("暂不支持该下载器类型")
    if source.instance is None:
        raise Incomplete("下载器未连接")
    driver = DRIVERS[source.kind](source.instance)
    if driver.client is None:
        raise Incomplete("MP 客户端未连接")
    return source, driver


def _in_managed_snapshot(db, roots, uid, torrent_hash):
    """确认目标任务确实属于当前有效受管目录快照，避免越界操作范围外任务。"""
    if not roots:
        return False
    ph = ",".join("?" for _ in roots)
    sql = f"SELECT evidence FROM results WHERE root IN ({ph}) AND instr(evidence, ?) > 0"
    for row in db.execute(sql, [*roots, torrent_hash]):
        refs = json.loads(row["evidence"]).get("refs") or []
        if any(str(r.get("uid") or "") == uid and str(r.get("hash") or "").lower() == torrent_hash for r in refs):
            return True
    return False


def _run_task_action(db, config, discover, items, valid_roots, explicit, action_name, stage_name,
                     success_msg, executor, extra_detail=None, clock=time.time):
    """统一的受控任务执行器：校验受管范围、实时核对下载器、批量执行并逐条写审计日志。"""
    registry = read(db, "registry", {})
    excluded = core.excluded_keys(config)
    now = clock()
    extra = dict(extra_detail or {})

    by_uid = OrderedDict()
    results = []
    for item in items:
        if explicit and not _in_managed_snapshot(db, valid_roots, item["uid"], item["hash"]):
            reason = "任务不在当前受管巡检范围内"
            label = f"{item['client'] or item['uid'][:8]} · {item['title'] or _short_hash(item['hash'])}"
            results.append(dict(uid=item["uid"], client=item["client"], hash=item["hash"], title=item["title"],
                                ok=False, message=reason))
            log_action(db, action_name, label,
                       dict(uid=item["uid"], client=item["client"], hash=item["hash"],
                            title=item["title"], site=item["site"], **extra),
                       False, reason, at=now)
            continue
        by_uid.setdefault(item["uid"], []).append(item)

    try:
        sources = discover()
    except Incomplete:
        raise
    except Exception:
        raise Incomplete("暂时无法读取 MP 下载器配置") from None

    for uid, group in by_uid.items():
        try:
            source, driver = _resolve_client(uid, registry, sources, excluded)
            with core._request("读取任务清单"):
                live_tasks = driver.tasks()
        except Incomplete as exc:
            reason = str(exc)
            for item in group:
                label = f"{item['client'] or uid[:8]} · {item['title'] or _short_hash(item['hash'])}"
                results.append(dict(uid=uid, client=item["client"], hash=item["hash"], title=item["title"],
                                    ok=False, message=reason))
                log_action(db, action_name, label,
                           dict(uid=uid, client=item["client"], hash=item["hash"],
                                title=item["title"], site=item["site"], **extra),
                           False, reason, at=now)
            continue

        present = []
        for item in group:
            live = live_tasks.get(item["hash"])
            if live is None:
                reason = "任务已不在下载器中"
                label = f"{source.name} · {item['title'] or _short_hash(item['hash'])}"
                results.append(dict(uid=uid, client=source.name, hash=item["hash"], title=item["title"],
                                    ok=False, message=reason))
                log_action(db, action_name, label,
                           dict(uid=uid, client=source.name, kind=source.kind, hash=item["hash"],
                                title=item["title"], site=item["site"], **extra),
                           False, reason, at=now)
            else:
                present.append((item, live))

        if not present:
            continue

        try:
            with core._request(stage_name):
                executor(driver, [live.hash for _, live in present])
            ok, message = True, success_msg
        except Incomplete as exc:
            ok, message = False, str(exc)

        for item, live in present:
            title = live.name or item["title"]
            site = live.site or item["site"]
            label = f"{source.name} · {title or _short_hash(live.hash)}"
            results.append(dict(uid=uid, client=source.name, hash=live.hash, title=title,
                                ok=ok, message=message))
            log_action(db, action_name, label,
                       dict(uid=uid, client=source.name, kind=source.kind, hash=live.hash,
                            title=title, site=site, **extra),
                       ok, message, at=now)

    succeeded = sum(1 for r in results if r["ok"])
    failed = len(results) - succeeded
    return dict(requested=len(results), succeeded=succeeded, failed=failed, results=results)


def _fresh_roots(db, config, discover, root=""):
    """校验巡检快照新鲜度并返回当前有效的受管目录列表。"""
    try:
        sources = discover()
    except Incomplete:
        raise
    except Exception:
        raise Incomplete("暂时无法读取 MP 下载器配置") from None
    report = read(db, "report", {})
    if not report or report.get("signature") != core.signature(sources, config):
        raise Incomplete("巡检结果已过期，请先重新巡检后再执行操作")
    valid_roots = [r for r, state in report.get("roots", {}).items()
                   if not state.get("error") and (not root or r == root)]
    if root and root not in valid_roots:
        raise Incomplete("所选目录当前不可用，无法执行操作")
    return valid_roots, sources


def _safe_rel_under(path_str, root_str, forbid_trash=True):
    """验证路径严格落在受管根内且无路径穿越，返回相对路径片段元组。"""
    if not path_str or "\x00" in path_str:
        raise Incomplete("路径格式无效")
    target = PurePosixPath(path_str)
    root = PurePosixPath(root_str)
    if not target.is_absolute() or ".." in target.parts or not target.is_relative_to(root) or target == root:
        raise Incomplete("路径不在受管下载目录内")
    rel = target.relative_to(root)
    if not rel.parts:
        raise Incomplete("不能操作受管下载根目录本身")
    if forbid_trash and core.TRASH_DIR in rel.parts:
        raise Incomplete("回收站目录内的文件请通过回收站管理操作")
    return rel


def _ensure_no_symlinks(path_obj, stop_root):
    """从目标路径向上逐级检查至受管根，禁止经过任何软链接。"""
    cur = path_obj
    while True:
        try:
            st = cur.lstat()
        except OSError:
            raise Incomplete("文件或父目录不存在") from None
        if stat.S_ISLNK(st.st_mode):
            raise Incomplete("路径包含软链接，已拒绝操作")
        if cur == stop_root:
            break
        parent = cur.parent
        if parent == cur:
            raise Incomplete("路径超出受管根目录边界")
        cur = parent


def _prune_empty_dirs(start_dir, stop_root):
    """向上清理已空的子目录，严格止步于 stop_root 之下，不碰软链接或非空目录。"""
    cur = Path(start_dir)
    stop = Path(stop_root)
    while cur != stop and cur.is_relative_to(stop):
        try:
            st = cur.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                break
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _live_referenced_paths(root, target_paths, registry, sources, excluded):
    """清理前实时复核覆盖该目录的所有活跃下载器，拦截巡检后新添或移动任务引用的路径。"""
    covering = [(key, member) for key, member in registry.items()
                if not member.get("retired") and key not in excluded and root in (member.get("scope") or [])]
    if not covering:
        raise Incomplete("目录无活跃下载器覆盖，禁止清理")

    targets = set(target_paths)
    referenced = set()
    for key, member in covering:
        source = sources.get(key)
        if source is None:
            raise Incomplete(f"{member.get('name') or '下载器'}已离开 MP，请先重新巡检")
        if not source.enabled:
            raise Incomplete(f"{source.name}已禁用，暂停清理保护")
        if source.kind not in DRIVERS or source.instance is None:
            raise Incomplete(f"{source.name}未连接，暂停清理保护")
        driver = DRIVERS[source.kind](source.instance)
        if driver.client is None:
            raise Incomplete(f"{source.name}客户端未连接，暂停清理保护")
        known_map = member.get("tasks_map")
        if not isinstance(known_map, dict):
            raise Incomplete("巡检快照缺少实时复核基线，请先点击「立即巡检」更新后再清理")
        with core._request("实时复核任务清单"):
            live_tasks = driver.tasks()
        changed = {
            h: task for h, task in live_tasks.items()
            if known_map.get(h) != [task.directory, task.temporary]
        }
        if not changed:
            continue
        with core._request("实时复核新增任务文件"):
            for task, relative, _size, _selected in driver.files(changed, lambda: None):
                location = translate(task.directory, relative, source.mappings)
                if location in targets:
                    referenced.add(location)
                if task.temporary:
                    temp_loc = translate(task.temporary, relative, source.mappings)
                    if temp_loc in targets:
                        referenced.add(temp_loc)
    return referenced


def _move_file_to_trash(db, owner, path_str, expected_identity, root_dev, batch_id, now, log_prefix=""):
    """执行单个文件的硬安全校验并同卷瞬移至回收站（.seedaudit_trash），返回释放字节数。"""
    rel = _safe_rel_under(path_str, owner, forbid_trash=True)
    root_obj = Path(owner)
    target_obj = Path(path_str)
    _ensure_no_symlinks(target_obj, root_obj)
    info = target_obj.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise Incomplete("目标不是普通文件，已跳过")
    if info.st_dev != root_dev:
        raise Incomplete("文件与下载根目录不在同一卷，已保护跳过")
    if info.st_nlink != 1:
        raise Incomplete(f"检测到硬链接（nlink={info.st_nlink}），已保护跳过")
    inode = f"{info.st_dev}:{info.st_ino}" if info.st_ino else ""
    if not inode:
        raise Incomplete("无法确认文件标识，已保护跳过")
    live_identity = f"{inode}/{info.st_size}/{info.st_mtime_ns}"
    if expected_identity and live_identity != expected_identity:
        raise Incomplete("文件在巡检后已修改或替换，已保护跳过")

    file_size = int(info.st_size)
    dest_obj = root_obj / core.TRASH_DIR / batch_id / Path(*rel.parts)
    dest_obj.parent.mkdir(parents=True, exist_ok=True)
    if dest_obj.exists() or dest_obj.is_symlink():
        raise Incomplete("回收站目标路径已存在冲突文件")
    os.replace(target_obj, dest_obj)
    q_path = dest_obj.as_posix()
    db.execute(
        "INSERT INTO quarantine(batch_id, root, original_path, quarantine_path, size, moved_at, status) "
        "VALUES(?,?,?,?,?,?,?)",
        (batch_id, owner, path_str, q_path, file_size, now, "quarantined"),
    )
    _prune_empty_dirs(target_obj.parent, root_obj)
    msg = (log_prefix + "已移入回收站（可还原）") if log_prefix else "已移入回收站（可还原）"
    log_action(
        db, "quarantine", rel.as_posix(),
        dict(root=owner, path=path_str, quarantine_path=q_path, batch_id=batch_id, size=file_size),
        True, msg, at=now,
    )
    return file_size, msg


def _find_rows_for_tasks(db, valid_roots, tids, only_present=False):
    """用 SQL instr 按目标哈希精准筛出受影响的 results 行，避免全表反序列化。"""
    hashes = sorted({h for _, h in tids if h})
    if not valid_roots or not hashes:
        return []
    ph = ",".join("?" for _ in valid_roots)
    size_clause = " AND size IS NOT NULL" if only_present else ""
    seen = set()
    matched = []
    for i in range(0, len(hashes), 32):
        chunk = hashes[i:i + 32]
        cond = " OR ".join("instr(lower(evidence), ?) > 0" for _ in chunk)
        sql = (
            f"SELECT root, path, category, size, identity, since, evidence "
            f"FROM results WHERE root IN ({ph}){size_clause} AND ({cond})"
        )
        for row in db.execute(sql, [*valid_roots, *chunk]):
            key = (row["root"], row["path"])
            if key not in seen:
                seen.add(key)
                matched.append(row)
    return matched


def _reclassify_after_ref_removal(path_str, size, identity, ev, old_cat, old_since, now, weak):
    """按与 core._classify 相同的规则重算移除任务引用后的文件分类；无引用的缺失路径返回 None 表示删除。"""
    refs = ev.get("refs") or []
    required = [r for r in refs if r.get("required")]
    symbolic = bool(ev.get("symbolic"))
    nlink = ev.get("nlink")
    inode = str(identity or "").split("/")[0]
    if symbolic:
        return "protected", old_since
    if size is None:
        return ("missing", old_since) if required else (None, old_since)
    if any(r.get("expected") != size for r in required):
        return "mismatch", old_since
    if refs:
        return ("shared" if len(refs) > 1 else "normal"), old_since
    if not inode or weak or nlink != 1 or is_companion_file(path_str):
        return "protected", old_since
    since = old_since if old_cat in ("watch", "review") and old_since else now
    return "watch", since


def _sync_snapshot_after_remove(db, config, valid_roots, removed_tids, extra_touched_roots=None, clock=time.time):
    """移除下载器任务后立即同步本地快照（results / registry / groups / orphans / anomalies / report）。"""
    if not removed_tids:
        return
    now = clock()
    report = read(db, "report", {})
    registry = read(db, "registry", {})
    touched_roots = set(extra_touched_roots or ())

    reg_changed = False
    by_uid = {}
    for uid, h in removed_tids:
        by_uid.setdefault(uid, set()).add(h)
    for item in registry.values():
        uid = item.get("uid")
        if uid not in by_uid:
            continue
        hashes = by_uid[uid]
        tmap = item.get("tasks_map")
        if isinstance(tmap, dict):
            removed_in_map = 0
            for h in list(hashes):
                if h in tmap:
                    tmap.pop(h, None)
                    removed_in_map += 1
            delta = removed_in_map or len(hashes)
        else:
            delta = len(hashes)
        item["count"] = max(0, int(item.get("count") or 0) - delta)
        reg_changed = True
    if reg_changed:
        write(db, "registry", registry)

    rows = _find_rows_for_tasks(db, valid_roots, removed_tids, only_present=False)
    for row in rows:
        owner = row["root"]
        path_str = row["path"]
        old_cat = row["category"]
        size = row["size"]
        ev = json.loads(row["evidence"] or "{}")
        old_refs = ev.get("refs") or []
        new_refs = [
            r for r in old_refs
            if (str(r.get("uid") or ""), str(r.get("hash") or "").lower()) not in removed_tids
        ]
        if len(new_refs) == len(old_refs):
            continue
        touched_roots.add(owner)
        root_state = report.get("roots", {}).get(owner, {})
        counts = root_state.setdefault("counts", {})
        weak = bool(config.get("weak") or root_state.get("warning"))
        ev["refs"] = new_refs
        new_cat, new_since = _reclassify_after_ref_removal(
            path_str, size, row["identity"], ev, old_cat, row["since"], now, weak,
        )
        if old_cat in counts:
            counts[old_cat] = max(0, int(counts.get(old_cat) or 0) - 1)
        if new_cat is None:
            db.execute("DELETE FROM results WHERE root=? AND path=?", (owner, path_str))
        else:
            db.execute(
                "UPDATE results SET category=?, evidence=?, since=? WHERE root=? AND path=?",
                (new_cat, dump(ev), new_since, owner, path_str),
            )
            counts[new_cat] = int(counts.get(new_cat) or 0) + 1

    if not touched_roots:
        return

    sorted_roots = sorted(touched_roots)
    for owner in sorted_roots:
        root_state = report.get("roots", {}).get(owner)
        if not isinstance(root_state, dict):
            continue
        problems = set()
        for r in db.execute(
            "SELECT size, evidence FROM results WHERE root=? AND category IN ('missing','mismatch')",
            (owner,),
        ):
            ev = json.loads(r["evidence"] or "{}")
            for ref in ev.get("refs") or []:
                if ref.get("required") and r["size"] != ref.get("expected"):
                    problems.add((ref.get("uid"), ref.get("hash")))
        root_state.setdefault("counts", {})["affected"] = len(problems)

    rebuild_groups(db, sorted_roots)
    gtoken = groups_token(report.get("signature", ""))
    if gtoken:
        write(db, "groups_signature", gtoken)
        report["groups_token"] = gtoken
    gmap = group_counts(db, sorted_roots)
    for r, gcounts in gmap.items():
        if r in report.get("roots", {}):
            report["roots"][r]["groups"] = gcounts
    write(db, "report", report)


def _quarantine_exclusive_files_for_removed(db, config, sources, valid_roots, removed_tids, clock=time.time):
    """移除种子后，将仅被已移除任务独占且无硬链接的本地残留文件安全移入同卷回收站。"""
    if not removed_tids or not valid_roots:
        return dict(count=0, bytes=0, skipped=0, touched_roots=set())

    report = read(db, "report", {})
    registry = read(db, "registry", {})
    excluded = core.excluded_keys(config)
    _, _, marker = core.settings(config)

    # 精准找出只被本次已移除任务引用的现存磁盘文件。
    candidates_by_root = OrderedDict()
    for row in _find_rows_for_tasks(db, valid_roots, removed_tids, only_present=True):
        ev = json.loads(row["evidence"] or "{}")
        refs = ev.get("refs") or []
        if not refs:
            continue
        if all((str(r.get("uid") or ""), str(r.get("hash") or "").lower()) in removed_tids for r in refs):
            candidates_by_root.setdefault(row["root"], []).append(row)

    if not candidates_by_root:
        return dict(count=0, bytes=0, skipped=0, touched_roots=set())

    now = clock()
    batch_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + uuid4().hex[:6]
    moved_count = 0
    moved_bytes = 0
    skipped = 0
    touched_roots = set()

    for owner, rows in candidates_by_root.items():
        root_state = report.get("roots", {}).get(owner, {})
        try:
            live_stamp = core._stamp(owner, marker)
            if root_state.get("stamp") and live_stamp != root_state["stamp"]:
                raise Incomplete("目录挂载身份发生变化，已跳过回收站移动")
            live_refs = _live_referenced_paths(owner, [r["path"] for r in rows], registry, sources, excluded)
        except Incomplete:
            skipped += len(rows)
            continue

        root_dev = live_stamp[0]
        for row in rows:
            path_str = row["path"]
            try:
                if path_str in live_refs:
                    raise Incomplete("下载器仍存在对该文件的引用，已保护跳过")
                fsize, _ = _move_file_to_trash(
                    db, owner, path_str, row["identity"], root_dev, batch_id, now,
                    log_prefix="移除种子顺带：",
                )
                db.execute("DELETE FROM results WHERE root=? AND path=?", (owner, path_str))
                counts = root_state.setdefault("counts", {})
                old_cat = row["category"]
                if old_cat in counts:
                    counts[old_cat] = max(0, int(counts.get(old_cat) or 0) - 1)
                if "files" in root_state:
                    root_state["files"] = max(0, int(root_state.get("files") or 0) - 1)
                moved_count += 1
                moved_bytes += fsize
                touched_roots.add(owner)
            except (Incomplete, OSError):
                skipped += 1

    if moved_count:
        write(db, "report", report)
    return dict(count=moved_count, bytes=moved_bytes, skipped=skipped, touched_roots=touched_roots)


def recheck(db, config, discover, targets=None, category="", root="", clock=time.time):
    """实时核对快照与下载器任务后触发重新校验，逐项写入审计日志。"""
    valid_roots, sources = _fresh_roots(db, config, discover, root=root)
    explicit = bool(targets)
    items = _normalize_targets(targets) if explicit else _collect_issue_targets(db, valid_roots, category)
    if not items:
        raise Incomplete("当前没有可重新校验的残缺任务")
    if len(items) > 200:
        raise Incomplete("单次最多同时发起 200 个任务校验，请分批操作")
    return _run_task_action(
        db, config, lambda: sources, items, valid_roots, explicit,
        action_name="recheck",
        stage_name="发起重新校验",
        success_msg="已发起重新校验",
        executor=lambda driver, hashes: driver.recheck(hashes),
        clock=clock,
    )


def remove_tasks(db, config, discover, targets, quarantine_exclusive=False, root="", clock=time.time):
    """从下载器移除显式选中的任务（强制不让下载器删盘），可选顺带将仅此任务独占的本地文件移入回收站。"""
    valid_roots, sources = _fresh_roots(db, config, discover, root=root)
    items = _normalize_targets(targets)
    if not items:
        raise Incomplete("请先选择要移除的任务")
    if len(items) > 200:
        raise Incomplete("单次最多同时移除 200 个任务，请分批操作")
    res = _run_task_action(
        db, config, lambda: sources, items, valid_roots, True,
        action_name="remove_task",
        stage_name="移除下载器任务",
        success_msg="已移除任务（保留本地文件）",
        executor=lambda driver, hashes: driver.remove(hashes),
        extra_detail={"delete_files": False},
        clock=clock,
    )
    if res["succeeded"] > 0:
        removed_tids = {(r["uid"], r["hash"]) for r in res["results"] if r["ok"]}
        if quarantine_exclusive:
            q = _quarantine_exclusive_files_for_removed(db, config, sources, valid_roots, removed_tids, clock=clock)
            res.update(quarantined_count=q["count"], quarantined_bytes=q["bytes"], quarantined_skipped=q["skipped"])
            extra_roots = q["touched_roots"]
        else:
            res.update(quarantined_count=0, quarantined_bytes=0, quarantined_skipped=0)
            extra_roots = set()
        _sync_snapshot_after_remove(
            db, config, valid_roots, removed_tids, extra_touched_roots=extra_roots, clock=clock,
        )
    else:
        res.update(quarantined_count=0, quarantined_bytes=0, quarantined_skipped=0)
    return res


def clean_unreferenced(db, config, discover, mode="quarantine", paths=None, orphan_ids=None,
                       include_companions=True, root="", clock=time.time):
    """实时复核后将无主文件（含新发现与长期无种，以及整目录无种时的伴生元数据）移入同卷回收站。"""
    if mode != "quarantine":
        raise Incomplete("为防止误删，无主文件请先移入同卷回收站，再在回收站中彻底清空")

    valid_roots, sources = _fresh_roots(db, config, discover, root=root)
    report = read(db, "report", {})
    registry = read(db, "registry", {})
    excluded = core.excluded_keys(config)
    _, _, marker = core.settings(config)

    resolved_orphan_paths, companion_set = orphan_paths(db, orphan_ids, include_companions=include_companions)
    raw_paths = []
    seen = set()
    for p in list(paths or []) + resolved_orphan_paths:
        text = str(p or "").strip()
        if text and text not in seen:
            seen.add(text)
            raw_paths.append(text)
    if not raw_paths:
        raise Incomplete("请先选择要移入回收站的无主文件或目录")
    if len(raw_paths) > 500:
        raise Incomplete("单次最多处理 500 个文件，请分批操作")

    now = clock()
    batch_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + uuid4().hex[:6]

    by_root = OrderedDict()
    results = []
    for path_str in raw_paths:
        owner = next((r for r in valid_roots if path_str.startswith(r.rstrip("/") + "/")), None)
        if not owner:
            reason = "路径不在当前有效受管目录内"
            results.append(dict(path=path_str, ok=False, size=0, message=reason))
            log_action(db, "quarantine", path_str, dict(path=path_str), False, reason, at=now)
            continue
        by_root.setdefault(owner, []).append(path_str)

    freed_bytes = 0
    touched_roots = set()

    for owner, group_paths in by_root.items():
        root_state = report.get("roots", {}).get(owner, {})
        try:
            live_stamp = core._stamp(owner, marker)
            if root_state.get("stamp") and live_stamp != root_state["stamp"]:
                raise Incomplete("目录挂载身份发生变化，已中止清理保护")
            live_refs = _live_referenced_paths(owner, group_paths, registry, sources, excluded)
        except Incomplete as exc:
            reason = str(exc)
            for p in group_paths:
                results.append(dict(path=p, ok=False, size=0, message=reason))
                log_action(db, "quarantine", p, dict(root=owner, path=p), False, reason, at=now)
            continue

        root_dev = live_stamp[0]
        removed_by_cat = OrderedDict()

        for path_str in group_paths:
            try:
                row = db.execute(
                    "SELECT category, size, identity, evidence FROM results WHERE root=? AND path=?",
                    (owner, path_str),
                ).fetchone()
                if not row:
                    raise Incomplete("文件不在当前巡检记录中，已跳过")
                old_cat = row["category"]
                if old_cat not in ("review", "watch"):
                    ev = json.loads(row["evidence"] or "{}")
                    is_safe_comp = (
                        old_cat == "protected"
                        and path_str in companion_set
                        and not (ev.get("refs") or [])
                        and not ev.get("symbolic")
                        and int(ev.get("nlink") or 1) == 1
                        and is_companion_file(path_str)
                    )
                    if not is_safe_comp:
                        raise Incomplete("文件当前仍有任务引用或受硬链接保护，已跳过")
                if path_str in live_refs:
                    raise Incomplete("下载器已新增对该文件的引用，已保护跳过")

                file_size, msg = _move_file_to_trash(db, owner, path_str, row["identity"], root_dev, batch_id, now)
                db.execute("DELETE FROM results WHERE root=? AND path=?", (owner, path_str))
                removed_by_cat[old_cat] = removed_by_cat.get(old_cat, 0) + 1
                freed_bytes += file_size
                touched_roots.add(owner)
                results.append(dict(path=path_str, ok=True, size=file_size, message=msg))
            except Incomplete as exc:
                reason = str(exc)
                results.append(dict(path=path_str, ok=False, size=0, message=reason))
                log_action(db, "quarantine", path_str, dict(root=owner, path=path_str), False, reason, at=now)
            except OSError:
                reason = "文件系统操作失败，请检查目录权限"
                results.append(dict(path=path_str, ok=False, size=0, message=reason))
                log_action(db, "quarantine", path_str, dict(root=owner, path=path_str), False, reason, at=now)

        total_removed = sum(removed_by_cat.values())
        if total_removed:
            counts = root_state.setdefault("counts", {})
            for cat, num in removed_by_cat.items():
                counts[cat] = max(0, int(counts.get(cat) or 0) - num)
            if "files" in root_state:
                root_state["files"] = max(0, int(root_state.get("files") or 0) - total_removed)

    if touched_roots:
        rebuild_orphans(db, sorted(touched_roots))
        gtoken = groups_token(report.get("signature", ""))
        if gtoken:
            write(db, "groups_signature", gtoken)
            report["groups_token"] = gtoken
        gmap = group_counts(db, sorted(touched_roots))
        for r, gcounts in gmap.items():
            report["roots"][r]["groups"] = gcounts
        write(db, "report", report)

    succeeded = sum(1 for r in results if r["ok"])
    failed = len(results) - succeeded
    return dict(
        mode="quarantine",
        batch_id=batch_id if succeeded else "",
        requested=len(results),
        succeeded=succeeded,
        failed=failed,
        freed_bytes=freed_bytes,
        results=results,
    )


def restore_quarantine(db, config, ids, clock=time.time):
    """将回收站文件原子还原回原路径，拒绝覆盖已有同名文件，并清理空回收站目录。"""
    clean_ids = list(dict.fromkeys(int(i) for i in (ids or []) if str(i).isdigit() or isinstance(i, int)))
    if not clean_ids:
        raise Incomplete("请先选择要还原的回收站文件")
    if len(clean_ids) > 500:
        raise Incomplete("单次最多还原 500 个文件，请分批操作")

    roots, _, _ = core.settings(config)
    valid_set = set(roots)
    now = clock()
    results = []

    for qid in clean_ids:
        row = db.execute(
            "SELECT id, batch_id, root, original_path, quarantine_path, size, status FROM quarantine WHERE id=?",
            (qid,),
        ).fetchone()
        if not row or row["status"] != "quarantined":
            reason = "回收站记录不存在或已处理"
            results.append(dict(id=qid, path="", ok=False, message=reason))
            continue
        owner = row["root"]
        orig_path = row["original_path"]
        q_path = row["quarantine_path"]
        try:
            if owner not in valid_set:
                raise Incomplete("原受管目录已不在当前配置中")
            root_obj = Path(owner)
            trash_root = root_obj / core.TRASH_DIR
            _safe_rel_under(q_path, trash_root.as_posix(), forbid_trash=False)
            rel_orig = _safe_rel_under(orig_path, owner, forbid_trash=True)

            q_obj = Path(q_path)
            _ensure_no_symlinks(q_obj, root_obj)
            q_info = q_obj.lstat()
            if not stat.S_ISREG(q_info.st_mode):
                raise Incomplete("回收站文件不是普通文件")

            dest_obj = Path(orig_path)
            if dest_obj.exists() or dest_obj.is_symlink():
                raise Incomplete("原路径已存在同名文件，已拒绝覆盖")
            cur = dest_obj.parent
            while not cur.exists() and cur != root_obj and cur.is_relative_to(root_obj):
                cur = cur.parent
            _ensure_no_symlinks(cur, root_obj)
            dest_obj.parent.mkdir(parents=True, exist_ok=True)
            os.replace(q_obj, dest_obj)
            _prune_empty_dirs(q_obj.parent, trash_root)

            db.execute("UPDATE quarantine SET status='restored', resolved_at=? WHERE id=?", (now, qid))
            msg = "已还原至原路径"
            results.append(dict(id=qid, path=orig_path, ok=True, message=msg))
            log_action(db, "restore", rel_orig.as_posix(),
                       dict(id=qid, root=owner, path=orig_path, size=int(row["size"] or 0)), True, msg, at=now)
        except Incomplete as exc:
            reason = str(exc)
            results.append(dict(id=qid, path=orig_path, ok=False, message=reason))
            log_action(db, "restore", orig_path, dict(id=qid, root=owner, path=orig_path), False, reason, at=now)
        except OSError:
            reason = "还原文件失败，请检查挂载与权限"
            results.append(dict(id=qid, path=orig_path, ok=False, message=reason))
            log_action(db, "restore", orig_path, dict(id=qid, root=owner, path=orig_path), False, reason, at=now)

    succeeded = sum(1 for r in results if r["ok"])
    return dict(requested=len(results), succeeded=succeeded, failed=len(results) - succeeded, results=results)


def purge_quarantine(db, config, ids=None, purge_all=False, clock=time.time):
    """彻底删除回收站内的文件，清理空目录并写审计日志。"""
    roots, _, _ = core.settings(config)
    valid_set = set(roots)

    if purge_all:
        rows = db.execute(
            "SELECT id, batch_id, root, original_path, quarantine_path, size, status "
            "FROM quarantine WHERE status='quarantined' ORDER BY id ASC LIMIT 500"
        ).fetchall()
    else:
        clean_ids = list(dict.fromkeys(int(i) for i in (ids or []) if str(i).isdigit() or isinstance(i, int)))
        if not clean_ids:
            raise Incomplete("请先选择要彻底删除的回收站文件")
        if len(clean_ids) > 500:
            raise Incomplete("单次最多清空 500 个文件，请分批操作")
        ph = ",".join("?" for _ in clean_ids)
        rows = db.execute(
            f"SELECT id, batch_id, root, original_path, quarantine_path, size, status "
            f"FROM quarantine WHERE id IN ({ph}) AND status='quarantined'",
            clean_ids,
        ).fetchall()

    if not rows:
        raise Incomplete("当前回收站为空")

    now = clock()
    results = []
    freed_bytes = 0

    for row in rows:
        qid = int(row["id"])
        owner = row["root"]
        orig_path = row["original_path"]
        q_path = row["quarantine_path"]
        file_size = int(row["size"] or 0)
        try:
            if owner not in valid_set:
                raise Incomplete("所属目录已不在当前配置中")
            root_obj = Path(owner)
            trash_root = root_obj / core.TRASH_DIR
            _safe_rel_under(q_path, trash_root.as_posix(), forbid_trash=False)
            q_obj = Path(q_path)
            if q_obj.exists() or q_obj.is_symlink():
                _ensure_no_symlinks(q_obj, root_obj)
                if not stat.S_ISREG(q_obj.lstat().st_mode):
                    raise Incomplete("回收站目标不是普通文件")
                os.unlink(q_obj)
                _prune_empty_dirs(q_obj.parent, trash_root)
                freed_bytes += file_size
                msg = "已从回收站彻底删除"
            else:
                msg = "回收站文件已不存在，已清理记录"
            db.execute("UPDATE quarantine SET status='purged', resolved_at=? WHERE id=?", (now, qid))
            rel_label = orig_path[len(owner.rstrip("/")) + 1:] if orig_path.startswith(owner.rstrip("/") + "/") else orig_path
            results.append(dict(id=qid, path=orig_path, ok=True, size=file_size, message=msg))
            log_action(db, "purge", rel_label,
                       dict(id=qid, root=owner, path=orig_path, quarantine_path=q_path, size=file_size),
                       True, msg, at=now)
        except Incomplete as exc:
            reason = str(exc)
            results.append(dict(id=qid, path=orig_path, ok=False, size=0, message=reason))
            log_action(db, "purge", orig_path, dict(id=qid, root=owner, path=orig_path), False, reason, at=now)
        except OSError:
            reason = "删除回收站文件失败，请检查权限"
            results.append(dict(id=qid, path=orig_path, ok=False, size=0, message=reason))
            log_action(db, "purge", orig_path, dict(id=qid, root=owner, path=orig_path), False, reason, at=now)

    succeeded = sum(1 for r in results if r["ok"])
    return dict(requested=len(results), succeeded=succeeded, failed=len(results) - succeeded,
                freed_bytes=freed_bytes, results=results)
