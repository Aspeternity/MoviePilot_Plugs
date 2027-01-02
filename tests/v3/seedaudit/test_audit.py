"""使用临时目录、只读假客户端和模拟 SDK 验证巡检行为。"""

import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
from types import ModuleType, SimpleNamespace as NS

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins.v3/seedaudit"


@pytest.fixture
def mp(monkeypatch, tmp_path):
    """封装 MP 插件和服务目录，只暴露需要的只读方法。"""
    configs, services, notices = {}, {}, []

    class Helper:
        def get_configs(self, include_disabled):
            assert include_disabled
            return configs

        def get_services(self):
            return services

    class Base:
        def get_data_path(self):
            return tmp_path

        def post_message(self, **kwargs):
            notices.append(kwargs)

    def module(name, **exports):
        obj = ModuleType(name)
        vars(obj).update(exports)
        monkeypatch.setitem(sys.modules, name, obj)
        return obj

    module("app", __path__=[], schemas=module("app.schemas", TokenPayload=NS))
    module("app.sdk", __path__=[])
    module("app.sdk.services", DownloaderHelper=Helper)
    module("app.sdk.logging", logger=NS(error=print))
    module("app.sdk.plugin", _PluginBase=Base)
    module("app.sdk.security", verify_token=lambda: None)
    module("app.schemas.types", MessageType=NS(SiteMessage="site"))
    spec = importlib.util.spec_from_file_location("audit_plugin", PLUGIN / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "audit_plugin", mod)
    spec.loader.exec_module(mod)

    def add(name="a", files=None, tr=False, key="abcd", remote="/download", root=None):
        kind = "transmission" if tr else "qbittorrent"
        target = root or folder
        configs[name] = NS(type=kind, enabled=True, config=dict(host=name, password="secret"),
                           path_mapping=[(target.as_posix(), remote)])
        obj = Client(files or [("video.mkv", 3, True)], remote, key)
        services[name] = NS(type=kind, instance=NS(qbc=obj, trc=obj))
        return obj

    def remove(name):
        configs.pop(name)
        services.pop(name)

    def run(now=10000, tick=lambda: None):
        with mod.database(plugin._path()) as db:
            return mod.core.scan(db, plugin._config, mod.adapters.discover, tick, clock=lambda: now)["roots"]

    folder = tmp_path / "pt"
    folder.mkdir()
    (folder / "video.mkv").write_bytes(b"abc")
    plugin = mod.SeedAudit()
    plugin.init_plugin({"roots": folder.as_posix()})
    return NS(plugin=plugin, mod=mod, folder=folder, path=folder.as_posix(), configs=configs, services=services,
              notices=notices, add=add, remove=remove, run=run, files=lambda **kw: plugin.files(**kw)["rows"])


class Client:
    """白名单假客户端。出现修改任务、控制文件或重连调用时测试失败。"""

    def __init__(self, files, remote, key):
        self.files, self.remote, self.key = files, remote, key
        self.state, self.progress = "stalledUP", 1
        self.empty = False
        self.calls = []

    def torrents_info(self):
        self.calls.append("list")
        return [] if self.empty else [dict(hash=self.key, name="test", save_path=self.remote,
                                           state=self.state, progress=self.progress,
                                           tracker="https://test.example/secret?token=secret")]

    def torrents_files(self, torrent_hash):
        self.calls.append("files")
        assert torrent_hash == self.key
        return [dict(name=n, size=s, priority=int(w)) for n, s, w in self.files]

    def get_torrents(self, ids=None, arguments=None):
        self.calls.append("rpc")
        if self.empty:
            return []
        fields = dict(hashString=self.key, downloadDir=self.remote, name="series", status=6, percentDone=1,
                      error=0, trackers=[{"announce": "https://test.example/secret"}])
        if ids:
            assert ids == [self.key]
            fields.update(files=[dict(name=n, length=s) for n, s, _ in self.files],
                          wanted=[int(w) for _, _, w in self.files])
        return [NS(fields=fields)]


def test_dynamic_instances_and_retirement(mp):
    assert "未覆盖" in mp.run()[mp.path]["error"]
    mp.add()
    assert mp.run()[mp.path]["counts"]["normal"] == 1
    for i in range(5):
        mp.add(str(i), tr=i % 2 == 0)
    assert mp.plugin.status()["stale"] and not mp.files()
    assert mp.run()[mp.path]["counts"]["shared"] == 1
    data = mp.files()[0]
    assert len({r["uid"] for r in data["refs"]}) == 6
    assert "secret" not in json.dumps([data, mp.plugin.status()])
    assert data["refs"][0]["site"] == "test.example"
    mp.remove("a")
    assert "待退役" in mp.run()[mp.path]["error"]
    pending = next(i for i in mp.plugin.status()["instances"] if i["pending"])
    assert pending["count"] == 1
    mp.plugin.retire(pending["key"])
    assert not mp.files()
    mp.run()
    assert len(mp.files()[0]["refs"]) == 5
    for key in list(mp.configs):
        mp.remove(key)
    for item in mp.plugin.status()["instances"]:
        mp.plugin.retire(item["key"])
    assert "未覆盖" in mp.run()[mp.path]["error"]


@pytest.mark.parametrize("tr", [False, True])
def test_selected_missing_size_and_skipped(mp, tr):
    mp.add(files=[("video.mkv", 42, True), ("season/1.mkv", 7, True), ("2.mkv", 2, False)], tr=tr)
    counts = mp.run()[mp.path]["counts"]
    assert counts == {"mismatch": 1, "missing": 1, "affected": 1}
    assert mp.files(category="missing")[0]["path"].endswith("/season/1.mkv")
    assert len(mp.files(search="video")) == 1


def test_watch_and_iyuu(mp):
    mp.add()
    (mp.folder / "left.mkv").write_bytes(b"left")
    assert mp.run()[mp.path]["counts"]["watch"] == 1
    assert mp.run(10001)[mp.path]["counts"]["watch"] == 1
    assert mp.run(100000)[mp.path]["counts"]["review"] == 1
    mp.add("cross", [("left.mkv", 4, True)], tr=True)
    assert mp.run(100002)[mp.path]["counts"]["normal"] == 2
    assert not mp.files(category="review")


def test_protected_and_missing_original(mp, tmp_path):
    mp.add()
    library = tmp_path / "library"
    library.mkdir()
    mp.plugin._config["libraries"] = library.as_posix()
    alias = mp.folder / "alias.mkv"
    video = mp.folder / "video.mkv"
    os.link(video, alias)
    os.link(video, library / "library.mkv")
    mp.run()
    row = mp.files(category="protected")[0]
    assert len(row["aliases"]) == 2 and row["nlink"] == 3
    video.unlink()
    counts = mp.run()[mp.path]["counts"]
    assert counts["missing"] == counts["protected"] == 1


def test_root_scoping_and_unavailable_instance(mp, tmp_path):
    second = tmp_path / "other"
    second.mkdir()
    (second / "video.mkv").write_bytes(b"abc")
    mp.add()
    mp.add("b", tr=True, root=second)
    mp.plugin._config["roots"] += "\n" + second.as_posix()
    mp.plugin._config["scopes"] = {item["key"]: [mp.path if item["name"] == "a" else second.as_posix()]
                                  for item in mp.plugin.status()["instances"]}
    mp.run()
    mp.services.pop("b")
    result = mp.run()
    assert "未连接" in result[second.as_posix()]["error"]
    assert result[mp.path]["counts"]["normal"] == 1
    assert len(mp.files()) == 1
    mp.configs["a"].enabled = False
    assert "已禁用" in mp.run()[mp.path]["error"]


def test_empty_and_incomplete_inventory(mp):
    c = mp.add()
    mp.run()
    c.empty = True
    assert "骤降" in mp.run()[mp.path]["error"]
    assert mp.run()[mp.path]["counts"]["watch"] == 1
    c.empty = False
    c.files = []
    assert "清单" in mp.run()[mp.path]["error"]
    assert not mp.files()


def test_mapping_boundary_and_traversal(mp):
    translate = mp.mod.adapters.translate
    rules = [("/pt", "/a"), ("/other", "/a/sub")]
    assert translate("/a/sub", "movie.mkv", rules) == "/other/movie.mkv"
    assert translate("/abc", "movie.mkv", rules) == "/abc/movie.mkv"
    assert translate("F:\\Downloads", "dir\\1.mkv", [("local:/pt", "F:/Downloads")]) == "/pt/dir/1.mkv"
    for bad in ("../file", "/file", "C:/file"):
        with pytest.raises(mp.mod.adapters.Incomplete):
            translate("/a", bad, rules)


def test_mount_failure_and_cancellation(mp):
    mp.add()
    mp.run()
    with pytest.raises(mp.mod.core.Cancelled):
        mp.run(40000, tick=lambda: (_ for _ in ()).throw(mp.mod.core.Cancelled()))
    assert mp.plugin.status()["report"]["at"] == 10000
    mp.plugin._config["marker"] = ".not-mounted"
    assert "挂载" in mp.run()[mp.path]["error"]
    assert not mp.files()


def test_paused_and_changed_tasks(mp):
    c = mp.add(files=[("absent", 42, True)])
    c.state = "checkingUP"
    assert not mp.run()[mp.path]["counts"].get("missing")
    c.state = "pausedUP"
    assert mp.run()[mp.path]["counts"]["missing"] == 1
    original = c.torrents_files

    def changed(torrent_hash):
        c.empty = True
        return original(torrent_hash)
    c.torrents_files = changed
    assert "变化" in mp.run()[mp.path]["error"]


def test_same_name_new_address_and_no_automatic_retire(mp):
    mp.add()
    mp.run()
    old = mp.plugin.status()["instances"][0]
    with pytest.raises(HTTPException):
        mp.plugin.retire(old["key"])
    mp.configs["a"].config.update(host="new.example")
    assert "待退役" in mp.run()[mp.path]["error"]
    assert len(mp.plugin.status()["instances"]) == 2


def test_lifecycle_and_notifications(mp):
    c = mp.add()
    p = mp.plugin
    p.init_plugin(dict(roots=mp.path, enabled=True, notify=True))
    assert len(p.get_service()) == 1
    for _ in range(2):
        assert p.start()["started"]
        assert p._lock.acquire(timeout=5)
        p._lock.release()
        assert not p.status()["error"]
    assert len(mp.notices) == 1
    assert mp.path not in mp.notices[0]["text"]
    assert c.calls == ["list", "files", "list"] * 2
    p.stop_service()
    assert not p.start()["started"] and not p.get_service()


def test_contract(mp):
    p = mp.plugin
    with pytest.raises(HTTPException):
        mp.mod._admin(NS(super_user=False))
    assert all(route["auth"] == "bear" and route["dependencies"] for route in p.get_api())
    assert {r["path"] for r in p.get_api()} == {"/status", "/files", "/scan", "/cancel", "/retire"}
    entry = json.loads((ROOT / "package.v3.json").read_text(encoding="utf8"))["SeedAudit"]
    assert p.plugin_version == entry["version"] == next(iter(entry["history"]))[1:]
    assert (PLUGIN / p.get_render_mode()[1] / "remoteEntry.js").is_file()


def test_protect_if_wrong_mapping(mp):
    mp.add()
    mp.configs["a"].path_mapping = [(mp.path + "/wrong", "/download")]
    state = mp.run()[mp.path]
    assert state["warning"] and state["counts"]["protected"] == 1
    assert not mp.files(category="watch")


def test_temp_files_replaced_and_unreferenced(mp):
    client = mp.add()
    client.progress = .5
    client.state = "downloading"
    sub = mp.folder / "partial"
    sub.mkdir()
    (sub / "video.mkv").write_bytes(b"x")
    info = client.torrents_info
    client.torrents_info = lambda: [dict(info()[0], download_path="/download/partial")]
    orphan = mp.folder / "left.mkv"
    orphan.write_bytes(b"old")
    counts = mp.run()[mp.path]["counts"]
    assert counts["normal"] == 2 and counts["watch"] == 1
    orphan.write_bytes(b"replaced")
    assert mp.run(100000)[mp.path]["counts"]["watch"] == 1
    mp.plugin._config["weak"] = True
    assert mp.run(200000)[mp.path]["counts"]["protected"] == 1


def test_new_client_during_scan_discards_obsolete_results(mp):
    client = mp.add()
    mp.run()
    fetch = client.torrents_files

    def add_during_fetch(torrent_hash):
        mp.add("new", tr=True)
        return fetch(torrent_hash)

    client.torrents_files = add_during_fetch
    with pytest.raises(mp.mod.adapters.Incomplete, match="配置变化"):
        mp.run(12345)
    assert mp.plugin.status()["report"]["at"] == 10000
    assert mp.plugin.status()["stale"] and not mp.files()


def test_reentry_stop_and_read_only(mp):
    client = mp.add()
    mp.run()
    started, resume = threading.Event(), threading.Event()
    fetch = client.torrents_files

    def slow(torrent_hash):
        started.set()
        assert resume.wait(5)
        return fetch(torrent_hash)

    client.torrents_files = slow
    assert mp.plugin.start()["started"] and started.wait(5)
    try:
        assert mp.plugin.status()["running"] and not mp.plugin.start()["started"]
        mp.plugin.stop_service()
    finally:
        resume.set()
    assert mp.plugin._lock.acquire(timeout=5)
    mp.plugin._lock.release()
    assert mp.plugin.status()["report"]["at"] == 10000
    assert [(p.name, p.read_bytes()) for p in mp.folder.iterdir()] == [("video.mkv", b"abc")]


def test_two_downloaders_different_hash_and_selective_reference(mp):
    mp.add("a", key="hash-a")
    mp.add("b", key="hash-b", tr=True)
    assert mp.run()[mp.path]["counts"]["shared"] == 1
    assert {r["hash"] for r in mp.files()[0]["refs"]} == {"hash-a", "hash-b"}
    mp.services["b"].instance.trc.files = [("unselected.mkv", 3, False)]
    assert mp.run()[mp.path]["counts"]["normal"] == 1
    assert mp.files()[0]["refs"][0]["client"] == "a"


@pytest.mark.skipif(os.name == "nt", reason="Windows 创建软链接可能需要额外权限")
def test_symlink_protection(mp, tmp_path):
    mp.add()
    library = tmp_path / "library"
    library.mkdir()
    mp.plugin._config["libraries"] = library.as_posix()
    file = mp.folder / "media.mkv"
    file.write_bytes(b"x")
    (library / "link.mkv").symlink_to(file)
    (mp.folder / "cycle").symlink_to(mp.folder, target_is_directory=True)
    assert mp.run()[mp.path]["counts"]["protected"] == 2
    assert not mp.files(category="watch")


@pytest.mark.parametrize(("when", "stage"), [(1, "读取任务清单"), (2, "读取文件清单"), (3, "复核任务清单")])
def test_rpc_timeout_blocks_shared_roots_and_recovers(mp, monkeypatch, tmp_path, when, stage):
    class TransmissionTimeoutError(Exception):
        pass

    second = tmp_path / "other"
    second.mkdir()
    (second / "video.mkv").write_bytes(b"abc")
    library = tmp_path / "library"
    library.mkdir()
    mp.plugin._config.update(roots=mp.path + "\n" + str(second), libraries=str(library))
    mp.add("quick")
    mp.add("main", tr=True, root=second)
    slow = mp.add("slow", tr=True)
    baseline = mp.run()
    assert all(r.get("last") for r in baseline.values())
    requests = []

    def get_torrents(**kw):
        requests.append(kw)
        if len(requests) == when:
            raise TransmissionTimeoutError("https://secret.example/secret")
        return Client.get_torrents(slow, **kw)

    with monkeypatch.context() as m:
        m.setattr(slow, "get_torrents", get_torrents)
        if when < 3:
            m.setattr(mp.mod.core, "_inventory", lambda *a, **kw: pytest.fail("目录已阻断，不应遍历磁盘"))
        result = mp.run(10100)
        assert len(requests) == when
        for root, item in result.items():
            assert "slow · " + stage + "超时" in item["error"]
            assert item["last"] == baseline[root]["last"] and item["counts"] == {}
        assert not mp.files()
        assert "secret" not in json.dumps(mp.plugin.status())
    assert mp.run(10200)[mp.path]["counts"]["shared"] == 1
    assert len(mp.files()) == 2


@pytest.mark.parametrize(("failure", "reason"), [
    ("TransmissionConnectError", "下载器连接失败"),
    ("TransmissionAuthError", "下载器认证失败"),
    ("HTTP403Error", "下载器认证失败"),
    ("APIConnectionError", "下载器连接失败"),
    ("other", "读取任务清单失败"),
])
def test_download_errors_expose_only_safe_reasons(mp, failure, reason):
    client = mp.add(tr=True)

    def fail(**kw):
        raise type(failure, (Exception,), {})("secret")

    client.get_torrents = fail
    assert reason in mp.run()[mp.path]["error"]
    assert "secret" not in json.dumps(mp.plugin.status())


def test_wrapped_timeout_and_malformed_fields(mp):
    client = mp.add()

    def fail():
        raise ConnectionError("private") from TimeoutError("secret")

    client.torrents_info = fail
    assert "读取任务清单超时" in mp.run()[mp.path]["error"]
    client.torrents_info = lambda: [{}]
    assert "返回字段异常" in mp.run()[mp.path]["error"]
    mp.services["a"].instance.qbc = None
    assert "MP 客户端未连接" in mp.run()[mp.path]["error"]
    assert not mp.files()


def test_excluded_downloader_is_skipped_and_isolated(mp, tmp_path):
    other = tmp_path / "downloads"
    other.mkdir()
    qb = mp.add("qb", root=other)
    mp.add("tr", tr=True)
    # 未排除时，任务在保种目录外的下载器会阻断目录判断。
    assert "扫描范围外" in mp.run()[mp.path]["error"]
    qb.calls.clear()
    keys = {i["name"]: i["key"] for i in mp.plugin.status()["instances"]}
    mp.plugin._config["excluded"] = [keys["qb"]]
    assert mp.plugin.status()["stale"]
    # 排除后不再访问该客户端，也不再阻断保种目录。
    assert mp.run(20000)[mp.path]["counts"]["normal"] == 1
    assert qb.calls == []
    states = {i["name"]: i for i in mp.plugin.status()["instances"]}
    assert states["qb"]["excluded"] and states["qb"]["status"] == "已排除"
    assert not states["tr"]["excluded"] and states["tr"]["status"] == "已核对"
    # 已排除的下载器离线或被禁用不影响既有报告的有效性。
    mp.services.pop("qb")
    mp.configs["qb"].enabled = False
    assert not mp.plugin.status()["stale"]
    assert len(mp.files()) == 1
    # 已排除的下载器改地址生成新身份时，视为新实例，必须重新核对。
    mp.configs["qb"].config["host"] = "qb-new"
    assert mp.plugin.status()["stale"]
    mp.configs["qb"].config["host"] = "qb"
    # 从 MP 移除已被排除的下载器时，不触发待退役阻断。
    mp.configs.pop("qb")
    assert mp.run(20010)[mp.path]["counts"]["normal"] == 1
    assert not any(i["pending"] for i in mp.plugin.status()["instances"])
    # 排除全部下载器时，目录保持未覆盖保护，不把文件判为无引用。
    mp.plugin._config["excluded"] = [keys["tr"]]
    assert "未覆盖" in mp.run(20020)[mp.path]["error"]
    assert not mp.files()


def test_excluding_previously_active_downloader_resets_watch_epoch(mp):
    mp.add("a", key="hash-a")
    mp.add("b", [("extra.mkv", 5, True)], tr=True, key="hash-b")
    (mp.folder / "extra.mkv").write_bytes(b"12345")
    assert mp.run(10000)[mp.path]["counts"]["normal"] == 2
    keys = {i["name"]: i["key"] for i in mp.plugin.status()["instances"]}
    mp.plugin._config["excluded"] = [keys["b"]]
    # 排除原参与实例后，即使时间跨越观察期，原由其引用的文件首次也只能进观察中，不可直接进待复核。
    assert mp.run(200000)[mp.path]["counts"] == {"normal": 1, "watch": 1, "affected": 0}
    assert mp.run(300000)[mp.path]["counts"] == {"normal": 1, "review": 1, "affected": 0}
    # 重新开启参与巡检，报告立即失效并恢复核对。
    mp.plugin._config["excluded"] = []
    assert mp.plugin.status()["stale"]
    assert mp.run(300010)[mp.path]["counts"]["normal"] == 2


def test_plugin_reset_clears_sqlite_while_config_edit_preserves_it(mp):
    kv = {}
    mp.plugin.get_data = lambda key: kv.get(key)
    mp.plugin.save_data = lambda key, val: kv.__setitem__(key, val)
    mp.add("a")
    mp.plugin.init_plugin({"roots": mp.path})
    assert mp.run(10000)[mp.path]["counts"]["normal"] == 1
    assert mp.plugin.status()["report"]["at"] == 10000

    # 普通改配置不清除 plugindata，历史索引数据应保留。
    mp.plugin.init_plugin({"roots": mp.path, "hours": 48})
    assert mp.plugin.status()["report"]["at"] == 10000

    # 模拟 MP 重置插件：清空 plugindata 并以空配置重载。
    kv.clear()
    mp.plugin.init_plugin(None)
    status = mp.plugin.status()
    assert status["report"] == {}
    assert all(not i.get("last") for i in status["instances"])

    # 重新填入相同目录后，旧巡检结果不会复活。
    mp.plugin.init_plugin({"roots": mp.path})
    assert mp.plugin.status()["report"] == {}
    assert mp.plugin.status()["stale"]
    assert not mp.files()


def test_upgrade_without_generation_and_empty_reset_clears_legacy_db(mp):
    kv = {}
    mp.add("a")
    assert mp.run(10000)[mp.path]["counts"]["normal"] == 1
    mp.plugin.get_data = lambda key: kv.get(key)
    mp.plugin.save_data = lambda key, val: kv.__setitem__(key, val)

    # 老版本带有效配置升级时，无缝保留原索引数据并补写 generation。
    mp.plugin.init_plugin({"roots": mp.path})
    assert mp.plugin.status()["report"]["at"] == 10000
    assert kv.get("generation")

    # 若老版本在未写 generation 时直接收到空配置重置，同样清理旧库。
    with mp.mod.database(mp.plugin._path()) as db:
        db.execute("DELETE FROM meta WHERE k='generation'")
    kv.clear()
    mp.plugin.init_plugin(None)
    assert mp.plugin.status()["report"] == {}


def test_torrent_group_view_merges_cross_seeds_and_surfaces_issues(mp):
    (mp.folder / "pack").mkdir()
    (mp.folder / "pack" / "ep1.mkv").write_bytes(b"12345")
    (mp.folder / "solo.mkv").write_bytes(b"abcdef")
    # 两站辅种共享同一资源，且缺一个 ep2.mkv。
    mp.add("qb-a", [("pack/ep1.mkv", 5, True), ("pack/ep2.mkv", 9, True)], key="hash-1")
    mp.add("tr-b", [("pack/ep1.mkv", 5, True), ("pack/ep2.mkv", 9, True)], tr=True, key="hash-2")
    mp.add("tr-c", [("solo.mkv", 6, True)], tr=True, key="hash-3")
    mp.run(10000)

    all_groups = mp.plugin.files(view="torrents")
    assert all_groups["total"] == 2
    # 存在缺失的资源组自动排在最前面。
    first = all_groups["rows"][0]
    assert first["missing"] == 1 and first["task_count"] == 2 and first["file_count"] == 2
    assert set(first["clients"]) == {"qb-a", "tr-b"}
    assert len(first["issues"]) == 1 and first["issues"][0]["path"].endswith("/pack/ep2.mkv")
    assert len(first["tasks"]) == 2

    assert mp.plugin.files(category="missing", view="torrents")["total"] == 1
    assert mp.plugin.files(category="shared", view="torrents")["total"] == 1
    assert mp.plugin.files(category="normal", view="torrents")["total"] == 1
    assert mp.plugin.files(category="watch", view="torrents")["total"] == 0
    assert mp.plugin.files(search="hash-3", view="torrents")["total"] == 1
    gcounts = mp.plugin.status()["report"]["roots"][mp.path]["groups"]
    assert gcounts == {"total": 2, "shared": 1, "normal": 1, "missing": 1, "mismatch": 0}

    # 模拟旧快照尚无 groups 表数据时，按种子视图可惰性重建。
    with mp.mod.database(mp.plugin._path()) as db:
        db.execute("DELETE FROM groups")
        db.execute("DELETE FROM meta WHERE k='groups_signature'")
    assert mp.plugin.files(view="torrents")["total"] == 2


def test_system_cache_files_protected_when_unreferenced_but_checked_if_seeded(mp):
    mp.add("a", [("video.mkv", 3, True), ("seeded/Thumbs.db", 4, True)])
    (mp.folder / "Thumbs.db").write_bytes(b"win-thumb")
    (mp.folder / "desktop.ini").write_bytes(b"[.ShellClassInfo]")
    (mp.folder / ".DS_Store").write_bytes(b"mac")
    counts = mp.run(10000)[mp.path]["counts"]
    # 无引用的系统缓存文件归入保护项，不污染观察中；被种子显式包含但缺失的 Thumbs.db 仍正常报缺失。
    assert counts.get("watch", 0) == 0
    assert counts["protected"] == 3
    assert counts["missing"] == 1
    assert mp.files(category="missing")[0]["path"].endswith("/seeded/Thumbs.db")


def test_files_and_groups_sorting_and_whitelist_fallback(mp):
    (mp.folder / "alpha-small.mkv").write_bytes(b"a" * 10)
    (mp.folder / "beta-huge.mkv").write_bytes(b"b" * 100)
    (mp.folder / "gamma-mid.mkv").write_bytes(b"c" * 50)

    class MultiClient:
        def __init__(self, items, remote="/download"):
            self.items = items
            self.remote = remote

        def torrents_info(self):
            return [
                dict(hash=h, name=title, save_path=self.remote, state="stalledUP", progress=1,
                     tracker=f"https://tracker.{site}/announce?passkey=secret")
                for h, title, site, _ in self.items
            ]

        def torrents_files(self, torrent_hash):
            for h, _, _, flist in self.items:
                if h == torrent_hash:
                    return [dict(name=n, size=s, priority=1) for n, s in flist]
            return []

    # alpha-small: 2 站 10B; beta-huge: 2 站 100B; gamma-mid: 4 站 50B
    client = MultiClient([
        ("h1", "Alpha Small", "s1.example", [("alpha-small.mkv", 10)]),
        ("h2", "Alpha Small", "s2.example", [("alpha-small.mkv", 10)]),
        ("h3", "Beta Huge", "s1.example", [("beta-huge.mkv", 100)]),
        ("h4", "Beta Huge", "s2.example", [("beta-huge.mkv", 100)]),
        ("h5", "Gamma Mid", "s1.example", [("gamma-mid.mkv", 50)]),
        ("h6", "Gamma Mid", "s2.example", [("gamma-mid.mkv", 50)]),
        ("h7", "Gamma Mid", "s3.example", [("gamma-mid.mkv", 50)]),
        ("h8", "Gamma Mid", "s4.example", [("gamma-mid.mkv", 50)]),
    ])
    mp.configs["qb"] = NS(type="qbittorrent", enabled=True, config=dict(host="qb", password="secret"),
                          path_mapping=[(mp.path, "/download")])
    mp.services["qb"] = NS(type="qbittorrent", instance=NS(qbc=client, trc=client))
    mp.run(10000)

    titles = lambda sort: [r["title"] for r in mp.files(category="shared", view="torrents", sort=sort)]
    assert titles("") == ["Alpha Small", "Beta Huge", "Gamma Mid"]
    assert titles("name") == ["Alpha Small", "Beta Huge", "Gamma Mid"]
    # 站数最少优先：同为 2 站时按体积大优先，方便排查 2 站大体积资源。
    assert titles("sites_asc") == ["Beta Huge", "Alpha Small", "Gamma Mid"]
    assert titles("sites_desc") == ["Gamma Mid", "Beta Huge", "Alpha Small"]
    assert titles("size_desc") == ["Beta Huge", "Gamma Mid", "Alpha Small"]
    assert titles("size_asc") == ["Alpha Small", "Gamma Mid", "Beta Huge"]
    # 非法排序名安全回退默认名称排序，不报错。
    assert titles("bad; DROP TABLE groups") == ["Alpha Small", "Beta Huge", "Gamma Mid"]

    file_names = lambda sort: [r["path"].rsplit("/", 1)[-1] for r in mp.files(category="shared", view="files", sort=sort)]
    assert file_names("name") == ["alpha-small.mkv", "beta-huge.mkv", "gamma-mid.mkv"]
    assert file_names("size_desc") == ["beta-huge.mkv", "gamma-mid.mkv", "alpha-small.mkv"]
    assert file_names("size_asc") == ["alpha-small.mkv", "gamma-mid.mkv", "beta-huge.mkv"]
    assert file_names("unknown") == ["alpha-small.mkv", "beta-huge.mkv", "gamma-mid.mkv"]
