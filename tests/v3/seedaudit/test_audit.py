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
