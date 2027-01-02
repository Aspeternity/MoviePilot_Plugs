"""PT 保种巡检 V1。只读下载器与媒体，写入仅限插件自有数据目录。"""

from collections import Counter
from copy import deepcopy
from threading import Event, Lock, Thread
from uuid import uuid4
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from fastapi import Depends, HTTPException

from app import schemas
from app.schemas.types import MessageType
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.security import verify_token

from . import adapters, core
from .storage import clear, database, group_counts, page, page_groups, read, write


def _admin(token: schemas.TokenPayload = Depends(verify_token)):
    """文件路径、任务与下载器配置仅向管理员展示。"""
    if token.super_user is not True:
        raise HTTPException(status_code=403, detail="仅管理员可访问保种巡检")


class SeedAudit(_PluginBase):
    """按实例发现下载器，定时或手动触发巡检。"""

    plugin_name = "PT 保种巡检"
    plugin_desc = "跨 qBittorrent 和 Transmission 实例核对下载任务与本地文件，查看缺失、辅种关系、硬链接和无引用文件。只读巡检。"
    plugin_icon = ""
    plugin_version = "1.0.0"
    plugin_label = "下载管理"
    plugin_author = "Aspeternity"
    author_url = "https://github.com/Aspeternity"
    plugin_config_prefix = "seedaudit_"
    plugin_order = 101
    auth_level = 2

    defaults = dict(enabled=False, notify=False, cron="0 4 * * *", roots="", libraries="",
                    marker="", hours=24, weak=False, scopes={}, excluded=[])

    def __init__(self):
        """运行状态独立于其他插件和分身。"""
        super().__init__()
        self._lock = Lock()
        self._cancel = Event()
        self._config = deepcopy(self.defaults)
        self._stage = ""
        self._error = ""
        self._active = False

    def init_plugin(self, config=None):
        """配置改变时撤销正在处理的旧快照；宿主重置时清空自有索引库。"""
        self.stop_service()
        self._config = {**deepcopy(self.defaults), **deepcopy(config or {})}
        self._active = True
        self._error = ""
        self._reconcile_reset(bool(config))

    def _reconcile_reset(self, has_config):
        """联动宿主 plugindata 代际标记：MP 重置会清空 plugindata，据此同步清理 SQLite。"""
        if not (hasattr(self, "get_data") and hasattr(self, "save_data")):
            return
        try:
            host_gen = self.get_data("generation")
        except Exception:
            return
        with self._lock:
            with database(self._path()) as db:
                local_gen = read(db, "generation")
                has_data = bool(read(db, "report") or read(db, "registry"))
                if (local_gen and host_gen != local_gen) or (not local_gen and not host_gen and not has_config and has_data):
                    clear(db)
                    local_gen = None
                gen = host_gen or local_gen or uuid4().hex
                if local_gen != gen:
                    write(db, "generation", gen)
                if host_gen != gen:
                    try:
                        self.save_data("generation", gen)
                    except Exception:
                        pass

    def get_state(self):
        """定时开关不影响手动只读巡检。"""
        return self._active and self._config.get("enabled") is True

    @staticmethod
    def get_render_mode():
        """使用仓库内预构建的远程组件。"""
        return "vue", "dist/assets/v1"

    @staticmethod
    def get_command():
        """不提供消息命令。"""
        return []

    def get_form(self):
        """供宿主发现配置及默认值。"""
        return [{"component": "VForm", "content": []}], deepcopy(self.defaults)

    def get_page(self):
        """保留数据页入口，真实数据通过管理员 API 加载。"""
        return [{"component": "span", "text": self.plugin_name}]

    def get_api(self):
        """无下载器控制、文件处理或任意路径读取端点。"""
        return [{"path": "/" + path, "endpoint": action, "methods": [method],
                 "auth": "bear", "dependencies": [Depends(_admin)], "summary": title}
                for path, method, action, title in (
                    ("status", "GET", self.status, "巡检状态与实例发现"),
                    ("files", "GET", self.files, "只读巡检结果"),
                    ("scan", "POST", self.start, "启动巡检"),
                    ("cancel", "POST", self.cancel, "取消本轮巡检"),
                    ("retire", "POST", self.retire, "确认已离开 MP 的实例退役"),
                )]

    def get_service(self):
        """北京时间五段 Cron，计划无效时仍允许手动扫描。"""
        if not self.get_state():
            return []
        try:
            trigger = CronTrigger.from_crontab(self._config["cron"], timezone=ZoneInfo("Asia/Shanghai"))
        except (TypeError, ValueError, AttributeError):
            self._error = "定时表达式无效，请修改后重新保存"
            return []
        return [dict(id="SeedAuditScan", name=self.plugin_name, trigger=trigger, func=self.start, kwargs={})]

    def _path(self):
        """宿主按插件身份分配的持久化目录。"""
        return self.get_data_path() / "audit.sqlite3"

    def status(self):
        """对照实时配置，过期结果不可用于判断无引用。"""
        with database(self._path()) as db:
            registry, report = read(db, "registry", {}), read(db, "report", {})
        problem = self._error
        try:
            sources = adapters.discover()
            excluded = core.excluded_keys(self._config)
            changed = report.get("signature") != core.signature(sources, self._config)
            items = []
            for key, s in sources.items():
                if key in excluded:
                    items.append({**s.public(), "pending": False, "excluded": True, "status": "已排除"})
                    continue
                old = registry.get(key, {})
                if old.get("retired"):
                    old = {}
                items.append({**old, **s.public(), "pending": False, "excluded": False,
                              "status": "已禁用" if not s.enabled else "未连接" if s.instance is None
                              else "待扫描" if changed else old.get("status", "待扫描")})
            for key, item in registry.items():
                if key not in sources and key not in excluded and not item.get("retired"):
                    items.append(dict(item, key=key, pending=True, excluded=False, status="待退役"))
            if not changed and report.get("roots"):
                missing_groups = [r for r, st in report["roots"].items() if not st.get("error") and "groups" not in st]
                if missing_groups:
                    with database(self._path()) as db:
                        gmap = group_counts(db, missing_groups, report.get("signature", ""))
                    for r, gcounts in gmap.items():
                        report["roots"][r]["groups"] = gcounts
        except Exception:
            items, changed, problem = [], True, "暂时无法读取 MP 下载器配置"
        return dict(instances=items, report=report, stale=changed, running=self._lock.locked(),
                    stage=self._stage, error=problem, config=deepcopy(self._config))

    def files(self, category: str = "", search: str = "", number: int = 1, root: str = "", view: str = "files",
              sort: str = ""):
        """仅返回当前范围内、本次成功扫描的目录。支持按文件或按资源(种子)分页与排序查看。"""
        with database(self._path()) as db:
            report = read(db, "report", {})
            if report.get("signature") != core.signature(adapters.discover(), self._config):
                return dict(rows=[], total=0, stale=True)
            valid = [r for r, state in report.get("roots", {}).items()
                     if not state.get("error") and (not root or r == root)]
            if view == "torrents":
                return page_groups(db, valid, category, search, number, report.get("signature", ""), sort=sort)
            return page(db, valid, category, search, number, sort=sort)

    def retire(self, key: str):
        """仅解除已移除实例的覆盖保护。保留其历史状态，要求下一轮重新计算。"""
        if not self._lock.acquire(blocking=False):
            raise HTTPException(409, "请等待巡检结束")
        try:
            with database(self._path()) as db:
                registry = read(db, "registry", {})
                if (key not in registry or key in adapters.discover()
                        or key in core.excluded_keys(self._config) or registry[key].get("retired")):
                    raise HTTPException(409, "实例状态已变化，请刷新")
                registry[key]["retired"] = True
                write(db, "registry", registry)
                report = read(db, "report", {})
                report.pop("signature", None)
                write(db, "report", report)
            return {"retired": True}
        finally:
            self._lock.release()

    def start(self):
        """防止重复运行。把目录扫描移出 HTTP 和调度线程。"""
        if not self._active or not self._lock.acquire(blocking=False):
            return {"started": False}
        try:
            config = deepcopy(self._config)
            core.settings(config)
            self._cancel = Event()
            self._stage, self._error = "准备巡检", ""
            thread = Thread(target=self._run, args=(config, self._path(), self._cancel),
                            name="SeedAudit", daemon=True)
            thread.start()
        except adapters.Incomplete as exc:
            self._error = str(exc)
            self._lock.release()
            return {"started": False, "error": self._error}
        except Exception:
            self._lock.release()
            raise
        return {"started": True}

    def _progress(self, stage):
        """只向管理员页面展示当前阶段。"""
        self._stage = stage

    def _run(self, config, path, cancel):
        """失败、重载或取消时回滚。日志不输出任务、URL、路径或异常原文。"""
        def tick():
            if cancel.is_set():
                raise core.Cancelled()

        try:
            with database(path) as db:
                report = core.scan(db, config, adapters.discover, tick, self._progress)
                totals = Counter()
                blocked = 0
                for state in report["roots"].values():
                    totals.update(state["counts"])
                    blocked += int(bool(state.get("error")))
                message = (f"缺失 {totals['missing']}，大小异常 {totals['mismatch']}，"
                           f"无引用观察中 {totals['watch']}，待复核 {totals['review']}，"
                           f"共享路径 {totals['shared']}，覆盖不完整目录 {blocked}。")
                last = read(db, "notice")
                if config["notify"]:
                    write(db, "notice", message)
                tick()
            if config["notify"] and last != message and not cancel.is_set():
                try:
                    self.post_message(mtype=MessageType.SiteMessage, title=self.plugin_name, text=message)
                except Exception:
                    self._error = "巡检已完成，汇总通知发送失败"
        except core.Cancelled:
            self._error = "巡检已取消，保留上次结果"
        except adapters.Incomplete as exc:
            self._error = str(exc)
        except Exception as exc:
            self._error = "本轮未完成，保留上次结果，请检查目录权限与下载器状态"
            logger.error(f"PT 保种巡检未完成 ({type(exc).__name__})")
        finally:
            self._stage = ""
            self._lock.release()

    def cancel(self):
        """只取消本插件后台任务。"""
        self._cancel.set()
        return {"requested": True}

    def stop_service(self):
        """宿主停止或重载时，禁止旧任务发布结果。"""
        self._active = False
        self._cancel.set()
