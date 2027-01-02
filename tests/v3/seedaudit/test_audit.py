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
        self.rechecked = []
        self.removed = []

    def torrents_info(self):
        self.calls.append("list")
        return [] if self.empty else [dict(hash=self.key, name="test", save_path=self.remote,
                                           state=self.state, progress=self.progress,
                                           tracker="https://test.example/secret?token=secret")]

    def torrents_files(self, torrent_hash):
        self.calls.append("files")
        assert torrent_hash == self.key
        return [dict(name=n, size=s, priority=int(w)) for n, s, w in self.files]

    def torrents_recheck(self, torrent_hashes):
        self.calls.append("recheck")
        self.rechecked.append(list(torrent_hashes))

    def torrents_delete(self, delete_files=False, torrent_hashes=None):
        assert delete_files is False
        self.calls.append("remove")
        self.removed.append(list(torrent_hashes or []))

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

    def verify_torrent(self, ids):
        self.calls.append("verify")
        self.rechecked.append(list(ids))

    def remove_torrent(self, ids, delete_data=False):
        assert delete_data is False
        self.calls.append("remove")
        self.removed.append(list(ids))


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
    assert {r["path"] for r in p.get_api()} == {
        "/status", "/files", "/scan", "/cancel", "/retire",
        "/recheck", "/remove_tasks", "/clean",
        "/quarantine", "/quarantine/restore", "/quarantine/purge", "/logs",
    }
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
    assert mp.plugin.files(category="watch", view="torrents")["total"] == 1
    assert mp.plugin.files(search="hash-3", view="torrents")["total"] == 1
    gcounts = mp.plugin.status()["report"]["roots"][mp.path]["groups"]
    assert gcounts == {
        "total": 2, "shared": 1, "normal": 1, "missing": 1, "mismatch": 0, "broken": 1,
        "review": 0, "watch": 1, "orphan": 1,
        "abnormal": 0, "duplicate": 0, "dead": 0,
    }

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


def test_recheck_qb_and_tr_deduplicates_and_records_audit_logs(mp):
    qb = mp.add("qb", [("video.mkv", 3, True), ("miss-a.mkv", 10, True), ("miss-b.mkv", 20, True)], key="hash-qb")
    tr = mp.add("tr", [("video.mkv", 99, True), ("skip.mkv", 5, False)], tr=True, key="hash-tr")
    mp.add("ok-tr", [("video.mkv", 3, True)], tr=True, key="hash-ok")
    counts = mp.run(10000)[mp.path]["counts"]
    assert counts["missing"] == 2 and counts["mismatch"] == 1

    # 资源组任务携带 uid；模拟旧库无 v2 签名时自动惰性补建 uid。
    with mp.mod.database(mp.plugin._path()) as db:
        db.execute("UPDATE meta SET v='\"old\"' WHERE k='groups_signature'")
    groups = mp.files(category="missing", view="torrents")
    assert len(groups) == 1
    uid_by_client = {t["client"]: t["uid"] for t in groups[0]["tasks"]}
    assert uid_by_client["qb"] and uid_by_client["tr"]

    # 显式目标去重校验（包含重复项与大写哈希），每个客户端仅下发一次。
    res = mp.plugin.recheck({
        "targets": [
            {"uid": uid_by_client["qb"], "hash": "HASH-QB"},
            {"uid": uid_by_client["qb"], "hash": "hash-qb"},
            {"uid": uid_by_client["tr"], "hash": "hash-tr"},
        ],
    })
    assert res["requested"] == 2 and res["succeeded"] == 2 and res["failed"] == 0
    assert qb.rechecked == [["hash-qb"]]
    assert tr.rechecked == [["hash-tr"]]

    # 按分类批量校验仅下发受缺失影响的 qb，不触碰健康任务 ok-tr。
    qb.rechecked.clear()
    tr.rechecked.clear()
    batch = mp.plugin.recheck({"category": "missing", "root": mp.path})
    assert batch["requested"] == 1 and batch["succeeded"] == 1
    assert qb.rechecked == [["hash-qb"]]
    assert tr.rechecked == []

    # 审计日志完整落库、按最新倒序分页且不泄露凭据。
    assert mp.plugin.status()["audit_count"] == 3
    logs = mp.plugin.logs(number=1, action="recheck")
    assert logs["total"] == 3
    assert all(row["ok"] and row["action"] == "recheck" for row in logs["rows"])
    assert "secret" not in json.dumps(logs)


def test_recheck_guardrails_and_reset_clears_audit_logs(mp):
    kv = {}
    mp.plugin.get_data = lambda key: kv.get(key)
    mp.plugin.save_data = lambda key, val: kv.__setitem__(key, val)
    qb = mp.add("qb", [("video.mkv", 3, True), ("absent.mkv", 8, True)], key="hash-qb")
    mp.plugin.init_plugin({"roots": mp.path})
    mp.run(10000)
    uid = mp.files(category="missing")[0]["refs"][0]["uid"]

    # 越界任务（不在受管快照内）直接拒绝，不触碰客户端。
    out = mp.plugin.recheck({"targets": [{"uid": uid, "hash": "outside-hash"}]})
    assert out["succeeded"] == 0 and out["failed"] == 1
    assert "受管巡检范围" in out["results"][0]["message"]
    assert qb.rechecked == []

    # 下载器内任务已消失时，实时复核拦截并记录失败审计。
    qb.empty = True
    gone = mp.plugin.recheck({"targets": [{"uid": uid, "hash": "hash-qb"}]})
    assert gone["succeeded"] == 0 and gone["failed"] == 1
    assert "不在下载器" in gone["results"][0]["message"]
    assert qb.rechecked == []
    qb.empty = False

    # 客户端下发校验异常时只暴露脱敏原因，不泄露异常文本。
    def fail_recheck(torrent_hashes):
        raise TimeoutError("https://secret.example/passkey=secret")

    qb.torrents_recheck = fail_recheck
    failed = mp.plugin.recheck({"targets": [{"uid": uid, "hash": "hash-qb"}]})
    assert failed["succeeded"] == 0 and failed["failed"] == 1
    assert "超时" in failed["results"][0]["message"]
    assert "secret" not in json.dumps([failed, mp.plugin.logs()])

    # 锁占用时（扫描进行中）拒绝写操作。
    assert mp.plugin._lock.acquire(blocking=False)
    try:
        with pytest.raises(HTTPException) as exc:
            mp.plugin.recheck({"category": "missing"})
        assert exc.value.status_code == 409
    finally:
        mp.plugin._lock.release()

    # 配置变更导致快照过期时拒绝校验。
    mp.plugin._config["hours"] = 48
    with pytest.raises(HTTPException) as exc:
        mp.plugin.recheck({"category": "missing"})
    assert exc.value.status_code == 409 and "过期" in exc.value.detail

    # MP 重置插件后同步清空审计日志。
    assert mp.plugin.status()["audit_count"] == 3
    kv.clear()
    mp.plugin.init_plugin(None)
    assert mp.plugin.status()["audit_count"] == 0
    assert mp.plugin.logs()["total"] == 0


def test_group_completeness_and_remove_tasks_preserves_local_files(mp):
    (mp.folder / "high").mkdir()
    (mp.folder / "high" / "movie.mkv").write_bytes(b"a" * 10000)
    (mp.folder / "low").mkdir()
    (mp.folder / "low" / "note.nfo").write_bytes(b"x")
    (mp.folder / "part").mkdir()
    (mp.folder / "part" / "cut.mkv").write_bytes(b"b" * 20)

    qb_high = mp.add("qb-high", [("high/movie.mkv", 10000, True), ("high/poster.jpg", 5, True)], key="h-high")
    tr_low = mp.add("tr-low", [("low/note.nfo", 1, True), ("low/big.mkv", 10000, True)], tr=True, key="h-low")
    qb_part = mp.add("qb-part", [("part/cut.mkv", 100, True)], key="h-part")
    mp.run(10000)

    # 模拟旧版 v2 签名自动升级惰性补建 v3 完整度字段。
    with mp.mod.database(mp.plugin._path()) as db:
        db.execute("UPDATE meta SET v='\"v2:old\"' WHERE k='groups_signature'")

    missing_groups = {g["clients"][0]: g for g in mp.files(category="missing", view="torrents")}
    assert missing_groups["qb-high"]["completeness"] == 99.9
    assert missing_groups["qb-high"]["missing_size"] == 5
    assert missing_groups["tr-low"]["completeness"] == 0.0
    assert missing_groups["tr-low"]["missing_size"] == 10000

    mismatch_groups = mp.files(category="mismatch", view="torrents")
    assert len(mismatch_groups) == 1
    assert mismatch_groups[0]["completeness"] == 20.0
    assert mismatch_groups[0]["missing_size"] == 80
    assert mismatch_groups[0]["total_size"] == 100

    # 移除任务仅从下载器移除，强制不删除本地保留文件，并记录 remove_task 审计日志。
    uid_low = missing_groups["tr-low"]["tasks"][0]["uid"]
    uid_part = mismatch_groups[0]["tasks"][0]["uid"]
    res = mp.plugin.remove_tasks({
        "targets": [
            {"uid": uid_low, "hash": "h-low"},
            {"uid": uid_part, "hash": "h-part"},
        ],
    })
    assert res["requested"] == 2 and res["succeeded"] == 2 and res["failed"] == 0
    assert tr_low.removed == [["h-low"]]
    assert qb_part.removed == [["h-part"]]
    assert qb_high.removed == []
    assert (mp.folder / "low" / "note.nfo").is_file()
    assert (mp.folder / "part" / "cut.mkv").is_file()

    # 移除种子后快照立即同步：被删任务从残缺种子消失、缺失路径清除、保留的独占磁盘文件即时转为无主文件(watch)。
    after_groups = mp.files(category="broken", view="torrents")
    assert len(after_groups) == 1 and after_groups[0]["clients"] == ["qb-high"]
    after_st = mp.plugin.status()
    assert after_st["report"]["roots"][mp.path]["groups"]["broken"] == 1
    assert after_st["report"]["roots"][mp.path]["groups"]["orphan"] == 2
    assert {r["path"] for r in mp.files(category="watch")} == {mp.path + "/video.mkv", mp.path + "/part/cut.mkv"}
    assert mp.files(category="mismatch") == []
    assert {i["name"]: i["count"] for i in after_st["instances"]} == {"qb-high": 1, "tr-low": 0, "qb-part": 0}

    logs = mp.plugin.logs(action="remove_task")
    assert logs["total"] == 2
    assert all(row["ok"] and row["detail"]["delete_files"] is False for row in logs["rows"])

    # 空目标、越界目标与过期快照均拦截。
    with pytest.raises(HTTPException) as exc:
        mp.plugin.remove_tasks({"targets": []})
    assert exc.value.status_code == 409

    out = mp.plugin.remove_tasks({"targets": [{"uid": uid_low, "hash": "unknown-hash"}]})
    assert out["succeeded"] == 0 and out["failed"] == 1 and "受管巡检范围" in out["results"][0]["message"]

    mp.plugin._config["hours"] = 72
    with pytest.raises(HTTPException) as exc:
        mp.plugin.remove_tasks({"targets": [{"uid": uid_low, "hash": "h-low"}]})
    assert exc.value.status_code == 409 and "过期" in exc.value.detail


def test_orphan_directory_grouping_distinguishes_whole_and_mixed_dirs(mp):
    # 根目录独立无引用文件 + 整目录无引用（含受保护 .nfo）+ 分类目录下整目录 BDMV + 混在保种目录中的孤儿文件。
    (mp.folder / "solo.mkv").write_bytes(b"solo")
    (mp.folder / "album").mkdir()
    (mp.folder / "album" / "01.flac").write_bytes(b"11111")
    (mp.folder / "album" / "02.flac").write_bytes(b"22222")
    (mp.folder / "album" / "info.nfo").write_bytes(b"nfo")
    (mp.folder / "Movies" / "DeletedBDMV" / "BDMV" / "STREAM").mkdir(parents=True)
    (mp.folder / "Movies" / "DeletedBDMV" / "BDMV" / "STREAM" / "00001.m2ts").write_bytes(b"bdmv-data")
    (mp.folder / "Movies" / "ActiveMovie").mkdir(parents=True)
    (mp.folder / "Movies" / "ActiveMovie" / "main.mkv").write_bytes(b"active")
    (mp.folder / "Movies" / "ActiveMovie" / "extra.mkv").write_bytes(b"orphan")

    mp.add("qb", [("video.mkv", 3, True), ("Movies/ActiveMovie/main.mkv", 6, True)], key="h1")
    assert mp.run(10000)[mp.path]["counts"]["watch"] == 5
    assert mp.run(100000)[mp.path]["counts"]["review"] == 5

    gcounts = mp.plugin.status()["report"]["roots"][mp.path]["groups"]
    assert gcounts["orphan"] == 4 and gcounts["review"] == 4 and gcounts["watch"] == 0

    rows = {r["title"]: r for r in mp.files(category="orphan", view="torrents")}
    assert set(rows) == {"solo.mkv", "album", "Movies/DeletedBDMV", "Movies/ActiveMovie"}
    assert rows["solo.mkv"]["kind"] == "file" and not rows["solo.mkv"]["whole_dir"]
    assert rows["album"]["kind"] == "dir" and rows["album"]["whole_dir"]
    assert rows["album"]["file_count"] == 2 and rows["album"]["companion_count"] == 1
    assert rows["Movies/DeletedBDMV"]["kind"] == "dir" and rows["Movies/DeletedBDMV"]["whole_dir"]
    assert rows["Movies/ActiveMovie"]["kind"] == "dir" and not rows["Movies/ActiveMovie"]["whole_dir"]
    assert rows["Movies/ActiveMovie"]["active_in_dir"] == 1


def test_quarantine_move_prune_restore_and_purge_guardrails(mp):
    (mp.folder / "pack" / "sub").mkdir(parents=True)
    f1 = mp.folder / "pack" / "sub" / "a.mkv"
    f2 = mp.folder / "pack" / "b.mkv"
    comp = mp.folder / "pack" / "movie.nfo"
    f1.write_bytes(b"aaaa")
    f2.write_bytes(b"bbbbbb")
    comp.write_bytes(b"nfo")
    mp.add("qb")
    # 即使仅刚发现（watch / 新发现），用户手动清理也可直接安全移入同卷回收站，不再锁死 24 小时。
    mp.run(10000)

    # 禁止绕过回收站直接永久删除。
    with pytest.raises(HTTPException) as exc:
        mp.plugin.clean({"mode": "purge", "paths": [f1.as_posix()]})
    assert exc.value.status_code == 409 and "回收站" in exc.value.detail

    orphan = mp.files(category="orphan", view="torrents")[0]
    assert orphan["companion_count"] == 1
    res = mp.plugin.clean({"mode": "quarantine", "orphan_ids": [{"root": mp.path, "oid": orphan["oid"]}]})
    # 整目录无种时连带同目录伴生 .nfo 一起移入回收站，并彻底清理空目录 pack。
    assert res["succeeded"] == 3 and res["failed"] == 0 and res["freed_bytes"] == 13
    assert not f1.exists() and not f2.exists() and not comp.exists()
    assert not (mp.folder / "pack").exists() and mp.folder.is_dir()

    # 快照与回收站统计立即更新，且再次巡检自动忽略 .seedaudit_trash。
    st = mp.plugin.status()
    assert st["quarantine_count"] == 3 and st["quarantine_size"] == 13
    assert st["report"]["roots"][mp.path]["groups"]["orphan"] == 0
    assert mp.run(100100)[mp.path]["counts"].get("watch", 0) == 0

    q_page = mp.plugin.quarantine()
    assert q_page["total"] == 3 and q_page["active_count"] == 3
    by_name = {Path(r["original_path"]).name: r for r in q_page["rows"]}

    # 还原第一个文件并拒绝覆盖原路径已存在的同名文件。
    r1 = mp.plugin.restore({"ids": [by_name["a.mkv"]["id"]]})
    assert r1["succeeded"] == 1 and f1.read_bytes() == b"aaaa"

    f2.parent.mkdir(parents=True, exist_ok=True)
    f2.write_bytes(b"new-content")
    r2 = mp.plugin.restore({"ids": [by_name["b.mkv"]["id"]]})
    assert r2["succeeded"] == 0 and "拒绝覆盖" in r2["results"][0]["message"]
    assert f2.read_bytes() == b"new-content"

    # 在回收站内直接支持彻底清空，无需隐藏开关。
    purged = mp.plugin.purge({"all": True})
    assert purged["succeeded"] == 2 and purged["freed_bytes"] == 9
    assert mp.plugin.status()["quarantine_count"] == 0
    assert not Path(by_name["b.mkv"]["quarantine_path"]).exists()

    # 审计日志完整记录 quarantine / restore / purge。
    assert mp.plugin.logs(action="quarantine")["total"] == 3
    assert mp.plugin.logs(action="restore")["total"] == 2
    assert mp.plugin.logs(action="purge")["total"] == 2


def test_clean_live_recheck_blocks_seeded_modified_hardlinked_and_newly_seeded(mp, tmp_path):
    watch_file = mp.folder / "new-watch.mkv"
    mod_file = mp.folder / "modified.mkv"
    link_file = mp.folder / "linked.mkv"
    reseed_file = mp.folder / "reseeded.mkv"
    safe_file = mp.folder / "safe.mkv"
    for f in (mod_file, link_file, reseed_file, safe_file):
        f.write_bytes(b"12345")

    qb = mp.add("qb", [("video.mkv", 3, True)], key="h1")
    mp.run(10000)
    watch_file.write_bytes(b"fresh")
    mp.run(100000)

    # 巡检后发生：1) 文件被修改；2) 新增硬链接到媒体库；3) 下载器新增辅种任务引用 reseed_file。
    mod_file.write_bytes(b"999999")
    lib = tmp_path / "media"
    lib.mkdir()
    os.link(link_file, lib / "linked.mkv")

    orig_info = qb.torrents_info
    orig_files = qb.torrents_files
    qb.torrents_info = lambda: orig_info() + [
        dict(hash="h-new", name="reseeded", save_path="/download", state="stalledUP", progress=1,
             tracker="https://pt.example/announce")
    ]
    qb.torrents_files = lambda torrent_hash: (
        [dict(name="reseeded.mkv", size=5, priority=1)] if torrent_hash == "h-new" else orig_files(torrent_hash)
    )

    res = mp.plugin.clean({
        "mode": "quarantine",
        "paths": [
            (mp.folder / "video.mkv").as_posix(),
            watch_file.as_posix(),
            mod_file.as_posix(),
            link_file.as_posix(),
            reseed_file.as_posix(),
            safe_file.as_posix(),
            (lib / "linked.mkv").as_posix(),
        ],
    })
    by_path = {r["path"]: r for r in res["results"]}
    assert not by_path[(mp.folder / "video.mkv").as_posix()]["ok"] and "引用" in by_path[(mp.folder / "video.mkv").as_posix()]["message"]
    assert by_path[watch_file.as_posix()]["ok"]
    assert not by_path[mod_file.as_posix()]["ok"] and "修改" in by_path[mod_file.as_posix()]["message"]
    assert not by_path[link_file.as_posix()]["ok"] and "硬链接" in by_path[link_file.as_posix()]["message"]
    assert not by_path[reseed_file.as_posix()]["ok"] and "新增" in by_path[reseed_file.as_posix()]["message"]
    assert not by_path[(lib / "linked.mkv").as_posix()]["ok"] and "受管目录" in by_path[(lib / "linked.mkv").as_posix()]["message"]
    assert by_path[safe_file.as_posix()]["ok"]
    assert not safe_file.exists() and not watch_file.exists()
    assert (mp.folder / "video.mkv").is_file() and mod_file.is_file() and link_file.is_file() and reseed_file.is_file()
    assert (lib / "linked.mkv").is_file()


def test_remove_tasks_quarantine_exclusive_protects_shared_and_hardlinks(mp, tmp_path):
    lib = tmp_path / "media"
    lib.mkdir()
    mp.plugin._config["libraries"] = lib.as_posix()

    (mp.folder / "broken").mkdir()
    keep_link = mp.folder / "broken" / "hardlinked.mkv"
    only_file = mp.folder / "broken" / "exclusive.mkv"
    keep_link.write_bytes(b"11111")
    only_file.write_bytes(b"222222")
    os.link(keep_link, lib / "hardlinked.mkv")

    (mp.folder / "shared.mkv").write_bytes(b"shared")
    qb_solo = mp.add("qb-solo", [
        ("broken/hardlinked.mkv", 5, True),
        ("broken/exclusive.mkv", 6, True),
        ("broken/missing.mkv", 99, True),
    ], key="h-solo")
    tr_a = mp.add("tr-a", [("shared.mkv", 6, True)], tr=True, key="h-sa")
    mp.add("tr-b", [("shared.mkv", 6, True)], tr=True, key="h-sb")
    mp.run(10000)

    broken = mp.files(category="broken", view="torrents")[0]
    assert broken["exclusive_present_count"] == 1 and broken["hardlinked_count"] == 1
    uid_solo = broken["tasks"][0]["uid"]
    qb_solo.empty = False

    # 移除独占残缺种子并顺带移入回收站：仅移动 nlink==1 的 exclusive.mkv，硬链接文件与媒体库原封不动！
    orig_solo_info = qb_solo.torrents_info
    def delete_solo(delete_files=False, torrent_hashes=None):
        assert delete_files is False
        qb_solo.removed.append(list(torrent_hashes or []))
        qb_solo.empty = True
    qb_solo.torrents_delete = delete_solo

    res = mp.plugin.remove_tasks({
        "targets": [{"uid": uid_solo, "hash": "h-solo"}],
        "quarantine_exclusive": True,
    })
    assert res["succeeded"] == 1 and res["quarantined_count"] == 1 and res["quarantined_bytes"] == 6
    assert not only_file.exists()
    assert keep_link.is_file() and (lib / "hardlinked.mkv").is_file()
    # 移除独占残缺种子后该种子立即从残缺种子消失，硬链接文件保留为受保护文件而非无主文件。
    assert mp.files(category="broken", view="torrents") == []
    assert mp.plugin.status()["report"]["roots"][mp.path]["groups"]["broken"] == 0
    assert {o["title"] for o in mp.files(category="orphan", view="torrents")} == {"video.mkv"}

    # 多站共享文件仅移除其中一个任务时，即使开启 quarantine_exclusive 也绝对保护共享文件，并即时降级为单站保种。
    shared_row = mp.files(category="shared", view="files")[0]
    ref_a = next(r for r in shared_row["refs"] if r["hash"] == "h-sa")
    res_shared = mp.plugin.remove_tasks({
        "targets": [{"uid": ref_a["uid"], "hash": "h-sa"}],
        "quarantine_exclusive": True,
    })
    assert res_shared["succeeded"] == 1 and res_shared["quarantined_count"] == 0
    assert (mp.folder / "shared.mkv").is_file()
    assert mp.files(category="shared", view="torrents") == []
    normal_groups = mp.files(category="normal", view="torrents")
    assert len(normal_groups) == 1 and [t["hash"] for t in normal_groups[0]["tasks"]] == ["h-sb"]


def test_anomalies_duplicate_same_site_dead_and_transient_trackers(mp):
    (mp.folder / "dup.mkv").write_bytes(b"dupdata")
    (mp.folder / "dead-qb.mkv").write_bytes(b"deadqb")
    (mp.folder / "dead-tr.mkv").write_bytes(b"deadtr")
    (mp.folder / "warn-tr.mkv").write_bytes(b"warntr")

    class CustomQB:
        def __init__(self, rows, file_map, tracker_map=None):
            self.rows = rows
            self.file_map = file_map
            self.tracker_map = tracker_map or {}
            self.removed = []

        def torrents_info(self):
            return self.rows

        def torrents_files(self, torrent_hash):
            return self.file_map[torrent_hash]

        def torrents_trackers(self, torrent_hash):
            return self.tracker_map.get(torrent_hash, [])

        def torrents_delete(self, delete_files=False, torrent_hashes=None):
            assert delete_files is False
            self.removed.append(list(torrent_hashes or []))

    class CustomTR:
        def __init__(self, items):
            self.items = items
            self.removed = []

        def get_torrents(self, ids=None, arguments=None):
            chosen = [it for it in self.items if not ids or it["hashString"] in ids]
            return [NS(fields=it) for it in chosen]

        def remove_torrent(self, ids, delete_data=False):
            assert delete_data is False
            self.removed.append(list(ids))

    qb = CustomQB(
        rows=[
            # 与 tr 完全相同的 info_hash 跨端重复挂种 -> 应识别为重复挂种。
            dict(hash="dup-same-hash", name="Dup Show", save_path="/download", state="stalledUP", progress=1,
                 tracker="https://tracker.site.example/announce?passkey=secret",
                 added_on=1000, seeding_time=86400 * 30, uploaded=500000, ratio=5.0),
            # 同站不同 info_hash 共用同一批文件（例如不同块大小的站内多发）-> 绝不能误判为冗余！
            dict(hash="same-site-diff-hash", name="Dup Show", save_path="/download", state="stalledUP", progress=1,
                 tracker="https://tracker.site.example/announce?passkey=secret",
                 added_on=1500, seeding_time=86400 * 10, uploaded=1000, ratio=1.0),
            dict(hash="dead-qb-h", name="Dead QB", save_path="/download", state="stalledUP", progress=1,
                 tracker="", trackers_count=1, added_on=2000, seeding_time=3600, uploaded=0, ratio=0.0),
        ],
        file_map={
            "dup-same-hash": [dict(name="dup.mkv", size=7, priority=1)],
            "same-site-diff-hash": [dict(name="dup.mkv", size=7, priority=1)],
            "dead-qb-h": [dict(name="dead-qb.mkv", size=6, priority=1)],
        },
        tracker_map={
            "dead-qb-h": [dict(url="https://tracker.deadqb.example/announce?passkey=secret", status=4, msg="Torrent not found")],
        },
    )
    tr = CustomTR([
        dict(hashString="dup-same-hash", name="Dup Show", downloadDir="/download", status=6, percentDone=1,
             error=0, errorString="", trackers=[{"announce": "https://tracker.site.example/announce?k=secret"}],
             trackerStats=[{"announce": "https://tracker.site.example/announce", "hasAnnounced": True,
                            "lastAnnounceSucceeded": True, "lastAnnounceResult": "Success"}],
             addedDate=5000, secondsSeeding=3600, uploadedEver=100, uploadRatio=0.1,
             files=[dict(name="dup.mkv", length=7)], wanted=[1]),
        dict(hashString="dead-tr-h", name="Dead TR", downloadDir="/download", status=6, percentDone=1,
             error=2, errorString="Unregistered torrent https://secret.example",
             trackers=[{"announce": "https://tracker.deadtr.example/announce"}],
             trackerStats=[{"announce": "https://tracker.deadtr.example/announce", "hasAnnounced": True,
                            "lastAnnounceSucceeded": False, "lastAnnounceResult": "Unregistered torrent"}],
             addedDate=5000, secondsSeeding=7200, uploadedEver=0, uploadRatio=0.0,
             files=[dict(name="dead-tr.mkv", length=6)], wanted=[1]),
        dict(hashString="warn-tr-h", name="Warn TR", downloadDir="/download", status=6, percentDone=1,
             error=2, errorString="Connection timed out",
             trackers=[{"announce": "https://tracker.warntr.example/announce"}],
             trackerStats=[{"announce": "https://tracker.warntr.example/announce", "hasAnnounced": True,
                            "lastAnnounceSucceeded": False, "lastAnnounceResult": "Connection timed out"}],
             addedDate=5000, secondsSeeding=7200, uploadedEver=0, uploadRatio=0.0,
             files=[dict(name="warn-tr.mkv", length=6)], wanted=[1]),
    ])
    mp.configs["qb"] = NS(type="qbittorrent", enabled=True, config=dict(host="qb", password="secret"),
                          path_mapping=[(mp.path, "/download")])
    mp.services["qb"] = NS(type="qbittorrent", instance=NS(qbc=qb, trc=qb))
    mp.configs["tr"] = NS(type="transmission", enabled=True, config=dict(host="tr", password="secret"),
                          path_mapping=[(mp.path, "/download")])
    mp.services["tr"] = NS(type="transmission", instance=NS(qbc=tr, trc=tr))

    mp.run(10000)
    gcounts = mp.plugin.status()["report"]["roots"][mp.path]["groups"]
    # 临时连接超时（warn-tr-h）不进入异常种子与体检待处理计数，只保留确定可处理的重复挂种 + 失效死种。
    assert gcounts["abnormal"] == 3
    assert gcounts["duplicate"] == 1
    assert gcounts["dead"] == 2
    assert "tracker_warn" not in gcounts

    # 同哈希跨端重复推荐保留做种更久的 qb，移除冗余 tr；同站不同哈希 same-site-diff-hash 不误入重复！
    dup_rows = mp.files(category="duplicate", view="torrents")
    assert len(dup_rows) == 1
    assert dup_rows[0]["hash"] == "dup-same-hash"
    assert dup_rows[0]["tasks"][0]["client"] == "qb" and dup_rows[0]["tasks"][0]["recommended_keep"]
    assert [t["client"] for t in dup_rows[0]["remove_targets"]] == ["tr"]

    dead_rows = {r["task"]["hash"]: r for r in mp.files(category="dead", view="torrents")}
    assert set(dead_rows) == {"dead-qb-h", "dead-tr-h"}
    assert dead_rows["dead-qb-h"]["site"] == "tracker.deadqb.example"
    assert "不存在" in dead_rows["dead-qb-h"]["message"]
    assert "未注册" in dead_rows["dead-tr-h"]["message"]
    assert dead_rows["dead-tr-h"]["is_sole_seed"] and dead_rows["dead-tr-h"]["exclusive_present_count"] == 1

    # 临时异常不再列入异常列表，且扩展中文死种关键词能正确识别。
    assert mp.files(category="tracker_warn", view="torrents") == []
    assert mp.mod.adapters.classify_tracker(["该种子已撤种或未找到"])[0] == "dead"
    assert mp.mod.adapters.classify_tracker(["种子无效"])[0] == "dead"
    assert mp.mod.adapters.classify_tracker(["Connection timed out"])[0] == "warn"
    assert "secret" not in json.dumps([dup_rows, list(dead_rows.values())])

    # 一键去重仅移除冗余 tr 上的 dup-same-hash，保留共享文件 dup.mkv，且重复异常立即消失。
    dedup = mp.plugin.remove_tasks({"targets": dup_rows[0]["remove_targets"]})
    assert dedup["succeeded"] == 1 and tr.removed == [["dup-same-hash"]]
    assert (mp.folder / "dup.mkv").is_file()
    assert mp.files(category="duplicate", view="torrents") == []
    after_dedup = mp.plugin.status()["report"]["roots"][mp.path]["groups"]
    assert after_dedup["duplicate"] == 0 and after_dedup["abnormal"] == 2

    # 模拟旧库 report 缺失 groups_token（如 files() 先升级了 groups_signature 但 report 未同步）时，
    # status() 自动按新表重算并回写 groups_token 与最新计数，二次调用不再重算。
    with mp.mod.database(mp.plugin._path()) as db:
        rep = mp.mod.read(db, "report")
        rep.pop("groups_token", None)
        rep["roots"][mp.path]["groups"]["abnormal"] = 99
        mp.mod.write(db, "report", rep)
    assert mp.plugin.status()["report"]["roots"][mp.path]["groups"]["abnormal"] == 2
    with mp.mod.database(mp.plugin._path()) as db:
        persisted_rep = mp.mod.read(db, "report")
        persisted = persisted_rep["roots"][mp.path]["groups"]
        assert persisted["broken"] == 0 and persisted["abnormal"] == 2
        assert persisted_rep["groups_token"].startswith(mp.mod.storage.GROUPS_SCHEMA_VERSION + ":") if hasattr(mp.mod, "storage") else persisted_rep["groups_token"].startswith("v7:")
