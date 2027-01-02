"""MP 服务发现与下载器适配。巡检阶段只读，受控修复仅通过显式动作方法执行。"""

from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import re
from urllib.parse import urlsplit


class Incomplete(Exception):
    """采集证据不足。只传入可展示的固定原因。"""


def digest(value):
    """给配置投影生成本地比较标识，不保存连接参数。"""
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass
class Source:
    """一个绑定对应一个客户端，不以下载器类型区分身份。"""

    key: str
    name: str
    kind: str
    enabled: bool
    mappings: list
    instance: object = field(repr=False)

    def public(self):
        """返回可以由管理员查看的连接状态。"""
        return dict(key=self.key, name=self.name, kind=self.kind, enabled=self.enabled,
                    mappings=self.mappings, available=self.instance is not None)


def discover():
    """按名称连接配置与运行实例。禁用和失联的配置也必须占位。"""
    from app.sdk.services import DownloaderHelper

    helper = DownloaderHelper()
    configs = helper.get_configs(include_disabled=True)
    services = helper.get_services()
    if set(services) - set(configs):
        raise Incomplete("下载器配置正在同步，请稍后重试")
    result = {}
    for name, cfg in configs.items():
        kind = cfg.type.lower()
        conf = cfg.config or {}
        # 名称或连接地址改变时，保留旧身份待确认，绝不按同名自动释放旧引用。
        key = digest([name, kind, str(conf.get("host", "")), str(conf.get("port", ""))])
        service = services.get(name)
        instance = service.instance if service and service.type == cfg.type else None
        pairs = [[str(a), str(b)] for a, b in cfg.path_mapping or [] if a and b]
        result[key] = Source(key, name, kind, bool(cfg.enabled), pairs, instance)
    return result


def _absolute(value):
    """统一容器与 Windows 下载器的路径分隔符。"""
    value = str(value).replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", value):
        value = "/" + value[0].upper() + value[1:]
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or "\x00" in value or value.startswith("//"):
        raise Incomplete("路径不是安全的绝对路径")
    return path


def translate(directory, filename, mappings):
    """MP 存储的每对映射依次为本地和下载器前缀，返回时反向匹配。"""
    part = PurePosixPath(filename.replace("\\", "/"))
    if not part.parts or part.is_absolute() or ".." in part.parts or ":" in part.parts[0] or "\x00" in filename:
        raise Incomplete("任务文件相对路径无效")
    source = _absolute(directory) / part
    matches = {}
    for local, remote in mappings:
        base = _absolute(remote)
        if source.is_relative_to(base):
            target = _absolute(local.removeprefix("local:")) / source.relative_to(base)
            if base in matches and matches[base] != target:
                raise Incomplete("同一前缀对应多个目录")
            matches[base] = target
    result = str(matches[max(matches, key=lambda x: len(x.parts))] if matches else source)
    return result[1:] if os.name == "nt" and re.match(r"^/[A-Z]:/", result) else result


@dataclass(frozen=True)
class Task:
    """两次枚举对比用的任务状态，忽略瞬时速度、流量与 Tracker 轮询波动。"""

    hash: str
    name: str
    directory: str
    check: bool
    # 当前通告的 tracker 可随时轮换，不影响文件覆盖范围。
    site: str = field(compare=False)
    temporary: str = ""
    added_at: int = field(default=0, compare=False)
    seeding_time: int = field(default=0, compare=False)
    uploaded: int = field(default=0, compare=False)
    ratio: float = field(default=0.0, compare=False)
    tracker_status: str = field(default="ok", compare=False)
    tracker_msg: str = field(default="", compare=False)


_DEAD_RULES = (
    (("unregistered", "not registered", "未注册", "未登记"), "Tracker 提示种子未注册"),
    (("deleted", "not found", "does not exist", "no such torrent", "不存在", "已删除", "已被删除", "被删除", "未找到", "已撤种"),
     "Tracker 提示种子已删除或不存在"),
    (("banned", "禁止"), "Tracker 提示种子或客户端被禁止"),
    (("invalid info_hash", "info_hash", "rejected", "种子无效", "无效种子"), "Tracker 永久拒绝该种子"),
)
_TRANSIENT_KEYS = (
    "timeout", "timed out", "connection", "could not connect", "refused", "unreachable",
    "reset", "bad gateway", "service unavailable", "too many requests", "overloaded",
    "busy", "dns", "resolve", "ssl", "tls", "network", "500", "502", "503", "504",
    "429", "520", "521", "522", "523", "524", "维护", "超时", "连接",
)


def classify_tracker(messages, any_working=False):
    """将 Tracker 报错归类为 ok / dead / warn，并映射为固定中文短原因，绝不泄露 URL 或凭据。"""
    if any_working:
        return "ok", ""
    cleaned = [str(m or "").strip() for m in (messages or []) if str(m or "").strip()]
    if not cleaned:
        return "ok", ""
    lowered = [m.lower() for m in cleaned]
    for keywords, label in _DEAD_RULES:
        if any(any(k in text for k in keywords) for text in lowered):
            return "dead", label
    if any(any(k in text for k in _TRANSIENT_KEYS) for text in lowered):
        return "warn", "Tracker 暂时无法连接或超时"
    return "warn", "Tracker 返回异常，建议在下载器中核实"


def _site(address):
    """只显示域名，丢弃可能包含 passkey 的 URL。"""
    try:
        return urlsplit(address or "").hostname or ""
    except ValueError:
        return ""


def _index(tasks):
    """拒绝不完整或重复分页。"""
    result = {}
    for task in tasks:
        if not task.hash or not task.directory or task.hash in result:
            raise Incomplete("任务清单不完整或重复")
        result[task.hash] = task
    return result


class QB:
    """qBittorrent WebUI，只取任务信息和文件列表。"""

    def __init__(self, instance):
        self.client = instance.qbc

    def tasks(self):
        """下载、校验、移动期间只保留引用，不报缺失。对无活跃 tracker 的活跃任务按需核查死种。"""
        rows = self.client.torrents_info()
        idle_states = {"pausedUP", "stoppedUP", "pausedDL", "stoppedDL",
                       "checkingUP", "checkingDL", "queuedUP", "queuedDL", "allocating", "moving"}

        def convert(t):
            h = t["hash"].lower()
            tracker_url = t.get("tracker") or ""
            site = _site(tracker_url)
            state = t["state"]
            t_status, t_msg = "ok", ""
            direct_msg = t.get("tracker_msg")
            if direct_msg:
                t_status, t_msg = classify_tracker([direct_msg], any_working=bool(tracker_url))
            elif (not tracker_url and state not in idle_states
                  and int(t.get("trackers_count") or 0) > 0
                  and hasattr(self.client, "torrents_trackers")):
                try:
                    tlist = self.client.torrents_trackers(torrent_hash=h) or []
                except Exception:
                    tlist = []
                real = [tr for tr in tlist if str(tr.get("url") or "").startswith(("http://", "https://"))]
                if real and not site:
                    site = _site(real[0].get("url"))
                any_ok = any(int(tr.get("status") or 0) == 2 for tr in real)
                msgs = [str(tr.get("msg") or "") for tr in real if int(tr.get("status") or 0) == 4 and tr.get("msg")]
                t_status, t_msg = classify_tracker(msgs, any_working=any_ok)
            return Task(
                h,
                t["name"],
                t["save_path"],
                state == "missingFiles" or (float(t["progress"]) >= 1 and state in {
                    "uploading", "stalledUP", "queuedUP", "pausedUP", "stoppedUP",
                    "forcedUP", "error", "pausedDL", "stoppedDL"}),
                site,
                t.get("download_path", "") if float(t["progress"]) < 1 else "",
                int(t.get("added_on") or 0),
                int(t.get("seeding_time") or 0),
                int(t.get("uploaded") or 0),
                round(float(t.get("ratio") or 0.0), 3),
                t_status,
                t_msg,
            )

        return _index(convert(t) for t in rows)

    def files(self, tasks, tick):
        """单连接顺序读取，避免给 WebUI 制造并发压力。"""
        for key, task in tasks.items():
            tick()
            rows = self.client.torrents_files(torrent_hash=key)
            if not rows:
                raise Incomplete("文件清单为空，可能正在获取元数据")
            for f in rows:
                yield task, f["name"], int(f["size"]), int(f["priority"]) != 0

    def recheck(self, hashes):
        """触发指定种子重新校验，不修改任务或删除文件。"""
        items = list(dict.fromkeys(str(h).lower() for h in hashes if h))
        if not items:
            return
        self.client.torrents_recheck(torrent_hashes=items)

    def remove(self, hashes):
        """仅移除下载器任务，强制保留本地文件（delete_files=False）。"""
        items = list(dict.fromkeys(str(h).lower() for h in hashes if h))
        if not items:
            return
        self.client.torrents_delete(delete_files=False, torrent_hashes=items)


class TR:
    """通过 MP 已安装的 transmission-rpc 取字段，绕开会自动重连的写配置流程。"""

    fields = [
        "id", "hashString", "name", "downloadDir", "status", "percentDone",
        "error", "errorString", "trackers", "trackerStats",
        "addedDate", "secondsSeeding", "uploadedEver", "uploadRatio",
    ]

    def __init__(self, instance):
        self.client = instance.trc

    def tasks(self):
        """只对稳定完成或本地出错的已停止任务核对缺失；同批次提取做种统计与 Tracker 状态。"""
        def convert(t):
            data = t.fields
            trackers = data.get("trackers") or []
            stats = data.get("trackerStats") or []
            state = int(data["status"])
            err_code = int(data.get("error") or 0)
            err_str = str(data.get("errorString") or "")
            check = state in (0, 5, 6) and (float(data["percentDone"]) >= 1 or
                                            (state == 0 and err_code == 3 and
                                             "no data found" in err_str.lower()))
            t_status, t_msg = "ok", ""
            if state != 0:
                http_stats = [ts for ts in stats if str(ts.get("announce") or "").startswith(("http://", "https://"))] or list(stats)
                any_ok = any(ts.get("lastAnnounceSucceeded") is True for ts in http_stats)
                msgs = [
                    str(ts.get("lastAnnounceResult") or "")
                    for ts in http_stats
                    if ts.get("hasAnnounced") and not ts.get("lastAnnounceSucceeded") and ts.get("lastAnnounceResult")
                ]
                if err_code in (1, 2) and err_str:
                    msgs.append(err_str)
                t_status, t_msg = classify_tracker(msgs, any_working=any_ok)
            elif err_code in (1, 2) and err_str:
                t_status, t_msg = classify_tracker([err_str], any_working=False)
            site = _site(trackers[0].get("announce")) if trackers else ""
            if not site and stats:
                site = _site(stats[0].get("announce") or stats[0].get("host"))
            return Task(
                data["hashString"].lower(),
                data["name"],
                data["downloadDir"],
                check,
                site,
                "",
                int(data.get("addedDate") or 0),
                int(data.get("secondsSeeding") or 0),
                int(data.get("uploadedEver") or 0),
                round(float(data.get("uploadRatio") or 0.0), 3),
                t_status,
                t_msg,
            )
        return _index(convert(t) for t in self.client.get_torrents(arguments=self.fields))

    def files(self, tasks, tick):
        """按哈希分批，检查客户端是否漏回了某个任务或某个文件。"""
        keys = list(tasks)
        for start in range(0, len(keys), 48):
            tick()
            batch = keys[start:start + 48]
            pending = set(batch)
            for torrent in self.client.get_torrents(ids=batch, arguments=["hashString", "files", "wanted"]):
                data = torrent.fields
                key = data["hashString"].lower()
                pending.remove(key)
                files, wanted = data["files"], data["wanted"]
                if not files or len(files) != len(wanted):
                    raise Incomplete("文件清单或选择状态不完整")
                for f, selected in zip(files, wanted):
                    yield tasks[key], f["name"], int(f["length"]), bool(selected)
            if pending:
                raise Incomplete("分批查询期间任务发生变化")

    def recheck(self, hashes):
        """按批触发 Transmission 重新校验，不修改任务或删除数据。"""
        items = list(dict.fromkeys(str(h).lower() for h in hashes if h))
        for start in range(0, len(items), 48):
            self.client.verify_torrent(ids=items[start:start + 48])

    def remove(self, hashes):
        """按批移除 Transmission 任务，强制保留本地数据（delete_data=False）。"""
        items = list(dict.fromkeys(str(h).lower() for h in hashes if h))
        for start in range(0, len(items), 48):
            self.client.remove_torrent(ids=items[start:start + 48], delete_data=False)


DRIVERS = {"qbittorrent": QB, "transmission": TR}
