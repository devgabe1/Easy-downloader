import hashlib
import io
import json
import os
import sys
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest

from desktop import bundle, selfupdate, updater


def wheel(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return data.getvalue()


@pytest.fixture
def pypi(monkeypatch, tmp_path):
    """PyPI falso com o yt-dlp 2030.1.2 e uma cópia embutida 2026.1.1."""
    saved = {k: v for k, v in sys.modules.items() if k.split(".")[0] in updater.MODULES}
    for name in saved:
        del sys.modules[name]
    path = list(sys.path)
    pages = {}

    def publish(package, version, files, latest=False, digest=None):
        data = wheel(files)
        url = f"https://files.pythonhosted.org/{package}.whl"
        pages[url] = data
        page = {"info": {"version": version}, "urls": [{"packagetype": "bdist_wheel", "yanked": False, "url": url,
                "digests": {"sha256": digest or hashlib.sha256(data).hexdigest()}}]}
        pages[f"https://pypi.org/pypi/{package}/{'' if latest else version + '/'}json"] = json.dumps(page).encode()

    def yt_dlp(code="__version__ = '2030.1.2'", **kwargs):
        publish("yt-dlp", "2030.1.2", {
            "yt_dlp/__init__.py": code,
            "yt_dlp-2030.1.2.dist-info/METADATA": "Requires-Dist: yt-dlp-ejs==9.9.9; extra == 'default'\n",
        }, latest=True, **kwargs)

    publish("yt-dlp-ejs", "9.9.9", {"yt_dlp_ejs/__init__.py": ""})
    monkeypatch.setattr(updater, "fetch", lambda url: pages[url])
    bundled = tmp_path / "bundled" / "yt_dlp"
    bundled.mkdir(parents=True)
    (bundled / "__init__.py").write_text("")
    (bundled / "version.py").write_text("__version__ = '2026.1.1'")
    yield yt_dlp, tmp_path / "bundled", tmp_path / "store"
    sys.path[:] = path
    for name in [m for m in sys.modules if m.split(".")[0] in updater.MODULES]:
        del sys.modules[name]
    sys.modules.update(saved)


def test_installs_newer_version(pypi):
    publish, bundled, store = pypi
    publish()
    assert updater.activate(bundled, store) == "2030.1.2"
    assert (store / "2030.1.2" / "yt_dlp_ejs").is_dir()


def test_rejects_tampered_file(pypi):
    publish, bundled, store = pypi
    publish(digest="0" * 64)
    assert updater.activate(bundled, store) == "2026.1.1"
    assert not (store / "2030.1.2").exists()


def test_falls_back_when_new_version_is_broken(pypi):
    publish, bundled, store = pypi
    publish(code="import modulo_que_nao_existe")
    assert updater.activate(bundled, store) == "2026.1.1"
    import yt_dlp
    assert str(bundled) in yt_dlp.__file__


def test_works_offline(pypi, monkeypatch):
    _, bundled, store = pypi

    def offline(url):
        raise OSError("sem internet")

    monkeypatch.setattr(updater, "fetch", offline)
    assert updater.activate(bundled, store) == "2026.1.1"


def test_never_overwrites_downloads(tmp_path):
    from desktop.app import free_path

    assert free_path(tmp_path, "a.mp4").name == "a.mp4"
    (tmp_path / "a.mp4").touch()
    (tmp_path / "a (2).mp4").touch()
    assert free_path(tmp_path, "a.mp4").name == "a (3).mp4"


class FakeWindow:
    def __init__(self, picked):
        self.picked = picked

    def create_file_dialog(self, *_, **__):
        return self.picked


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    """Programa com Downloads falso e um download pronto, de id "x"."""
    from api import main
    from desktop import app

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    monkeypatch.setattr(app, "downloads_dir", lambda: downloads)
    ready = tmp_path / "temp" / "video.mp4"
    ready.parent.mkdir()
    ready.write_bytes(b"video")
    monkeypatch.setitem(main.jobs, "x", main.Job("x", "", "mp4", ready.parent, status="done", file=ready))
    return app.Bridge(app.Settings(tmp_path / "dados" / "config.json"))


def test_saves_to_downloads_by_default(bridge, tmp_path):
    assert bridge.folder()["default"]
    assert bridge.save("x")["place"] == "downloads"
    assert (tmp_path / "Downloads" / "video.mp4").read_bytes() == b"video"


def test_remembers_chosen_folder(bridge, tmp_path):
    from desktop import app

    chosen = tmp_path / "Meus vídeos"
    chosen.mkdir()
    bridge._window = FakeWindow((str(chosen),))
    assert bridge.choose_folder() == {"path": str(chosen), "default": False}
    reopened = app.Bridge(app.Settings(bridge._settings.path))
    assert reopened.save("x")["place"] == "chosen"
    assert (chosen / "video.mp4").exists()
    assert reopened.reset_folder()["default"]


def test_cancelling_keeps_folder(bridge):
    bridge._window = FakeWindow(None)
    assert bridge.choose_folder()["default"]


def test_refuses_folder_without_permission(bridge, monkeypatch, tmp_path):
    from desktop import app

    monkeypatch.setattr(app, "is_writable", lambda folder: False)
    bridge._window = FakeWindow((str(tmp_path),))
    result = bridge.choose_folder()
    assert result["default"] and result["error"]


def test_missing_folder_falls_back_to_downloads(bridge, tmp_path):
    gone = tmp_path / "pen drive"
    bridge._settings.set_folder(gone)
    assert bridge.save("x")["place"] == "fallback"
    assert (tmp_path / "Downloads" / "video.mp4").exists()
    assert not gone.exists()


def test_damaged_settings_use_downloads(bridge):
    bridge._settings.path.parent.mkdir()
    for text in ("{quebrado", "[]", "null", '{"pasta": 5}'):
        bridge._settings.path.write_text(text, encoding="utf-8")
        assert bridge.folder()["default"]


def test_recent_check_does_not_delay_opening(pypi):
    """No dia a dia a abertura não espera a internet; a versão nova fica para a próxima."""
    publish, bundled, store = pypi
    publish()
    store.mkdir()
    stamp = store / "ultima-verificacao"
    stamp.touch()
    os.utime(stamp, (time.time() - updater.CHECK_EVERY_S - 60,) * 2)
    assert updater.activate(bundled, store) == "2026.1.1"
    assert not (store / "2030.1.2").exists()
    updater.update(bundled, store)
    assert (store / "2030.1.2").is_dir()


def test_waits_for_the_update_after_a_long_time(pypi):
    publish, bundled, store = pypi
    publish()
    store.mkdir()
    stamp = store / "ultima-verificacao"
    stamp.touch()
    os.utime(stamp, (time.time() - updater.TOO_OLD_S - 60,) * 2)
    assert updater.activate(bundled, store) == "2030.1.2"


def test_failed_check_is_tried_again(pypi, monkeypatch):
    _, bundled, store = pypi
    monkeypatch.setattr(updater, "fetch", lambda url: 1 / 0)
    updater.update(bundled, store)
    assert not (store / "ultima-verificacao").exists()


TOOLS = wheel({"ffmpeg.exe": "ffmpeg", "deno.exe": "deno!", "ytdlp/yt_dlp/version.py": "x"})


def test_tools_are_extracted_only_once(tmp_path):
    reads = []

    def read():
        reads.append(1)
        return TOOLS

    for _ in range(2):
        folder = bundle.Tools(tmp_path, "a1").prepare(read)
    assert (folder / "deno.exe").read_text() == "deno!"
    assert (folder / "ytdlp" / "yt_dlp" / "version.py").exists()
    assert len(reads) == 1


@pytest.mark.parametrize("damage", [
    lambda folder: (folder / "ffmpeg.exe").unlink(),
    lambda folder: (folder / "deno.exe").write_text("de"),
    lambda folder: (folder / bundle.DONE).unlink(),
    lambda folder: (folder / bundle.DONE).write_text(""),
])
def test_damaged_tools_are_repaired(tmp_path, damage):
    folder = bundle.Tools(tmp_path, "a1").prepare(lambda: TOOLS)
    damage(folder)
    bundle.Tools(tmp_path, "a1").prepare(lambda: TOOLS)
    assert (folder / "ffmpeg.exe").read_text() == "ffmpeg"
    assert (folder / "deno.exe").read_text() == "deno!"
    assert bundle.is_ready(folder)


@pytest.mark.skipif(os.name != "nt", reason="o bloqueio de pasta em uso é do Windows")
def test_removes_old_tools_unless_open(tmp_path):
    closed, still_open, current = (bundle.Tools(tmp_path, name) for name in ("velha", "aberta", "atual"))
    for tools in (closed, still_open, current):
        tools.prepare(lambda: TOOLS)
    closed._mark.close()
    current.remove_others()
    assert {p.name for p in tmp_path.iterdir()} == {"aberta", "atual"}
    assert bundle.is_ready(still_open.folder)


NEW_EXE = b"programa novo" * 1000


class Remote(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url


@pytest.fixture
def github(monkeypatch, tmp_path):
    """GitHub falso com a versão 1.10.0 e um programa 1.9.0 instalado."""
    asset = {"name": "EasyDownloader.exe", "size": len(NEW_EXE), "digest": f"sha256:{hashlib.sha256(NEW_EXE).hexdigest()}",
             "browser_download_url": selfupdate.DOWNLOAD_PREFIX + "v1.10.0/EasyDownloader.exe"}
    release = {"tag_name": "v1.10.0", "assets": [asset]}
    files = {"exe": NEW_EXE, "final": "https://release-assets.githubusercontent.com/x"}

    def urlopen(request, timeout):
        if request.full_url == selfupdate.LATEST_URL:
            return Remote(json.dumps(release).encode(), request.full_url)
        assert request.full_url == asset["browser_download_url"]
        return Remote(files["exe"], files["final"])

    monkeypatch.setattr(selfupdate.urllib.request, "urlopen", urlopen)
    exe = tmp_path / "programa" / "Meu Downloader.exe"  # a pessoa pode ter mudado o nome
    exe.parent.mkdir()
    exe.write_bytes(b"programa atual")
    return release, asset, files, exe


def names(exe):
    return sorted(p.name for p in exe.parent.iterdir())


@pytest.mark.parametrize("current, offered", [
    ("1.9.0", "1.10.0"), ("1.10.0", None), ("1.11", None), ("2.0.0", None), ("", None),
])
def test_offers_only_newer_versions(github, current, offered):
    assert selfupdate.SelfUpdate(github[3], current, lambda: False).check() == offered


def test_replaces_the_program(github):
    *_, exe = github
    update = selfupdate.SelfUpdate(exe, "1.9.0", lambda: False)
    update.check()
    update.install()
    assert exe.read_bytes() == NEW_EXE and update.installed
    assert len(names(exe)) == 2  # o antigo fica até a versão nova abrir
    (exe.parent / "Meu Downloader.exe.antigo").write_text("arquivo da pessoa")
    selfupdate.SelfUpdate(exe, "1.10.0", lambda: False).clean_up(tries=1)
    assert names(exe) == ["Meu Downloader.exe", "Meu Downloader.exe.antigo"]


@pytest.mark.parametrize("change", [
    lambda asset, files: files.update(exe=NEW_EXE[:-1]),
    lambda asset, files: files.update(exe=NEW_EXE + b"!"),
    lambda asset, files: files.update(exe=b"X" + NEW_EXE[1:]),
    lambda asset, files: files.update(final="https://exemplo.test/x"),
    lambda asset, files: files.update(final="http://release-assets.githubusercontent.com/x"),
])
def test_keeps_the_program_when_the_file_is_wrong(github, change):
    _, asset, files, exe = github
    change(asset, files)
    update = selfupdate.SelfUpdate(exe, "1.9.0", lambda: False)
    update.check()
    with pytest.raises(selfupdate.UpdateError):
        update.install()
    assert exe.read_bytes() == b"programa atual" and names(exe) == [exe.name]
    assert not update.installed


@pytest.mark.parametrize("change", [
    {"digest": None}, {"digest": "md5:1"}, {"size": 0}, {"size": 10**12}, {"name": "outro.exe"},
    {"browser_download_url": "https://github.com/outra-pessoa/x/releases/download/v9/EasyDownloader.exe"},
])
def test_ignores_releases_it_cannot_verify(github, change):
    _, asset, _, exe = github
    asset.update(change)
    assert selfupdate.SelfUpdate(exe, "1.9.0", lambda: False).check() is None


def test_puts_the_program_back_if_the_swap_fails(github, monkeypatch):
    *_, exe = github
    update = selfupdate.SelfUpdate(exe, "1.9.0", lambda: False)
    update.check()
    real = os.replace

    def replace(source, target):
        if selfupdate.PARTIAL in str(source):
            raise PermissionError("antivírus")
        real(source, target)

    monkeypatch.setattr(selfupdate.os, "replace", replace)
    with pytest.raises(selfupdate.UpdateError):
        update.install()
    assert exe.read_bytes() == b"programa atual" and names(exe) == [exe.name]


def test_update_waits_for_downloads(github, monkeypatch):
    *_, exe = github
    monkeypatch.setattr(selfupdate.time, "sleep", lambda s: None)
    answers = [True, True, False]
    seen = []

    def busy():
        seen.append((update.state["step"], exe.read_bytes()))
        return answers.pop(0)

    update = selfupdate.SelfUpdate(exe, "1.9.0", busy)
    update.check()
    update.install()
    assert seen == [("waiting", b"programa atual")] * 3
    assert exe.read_bytes() == NEW_EXE


def test_a_finished_download_is_saved_before_updating(bridge):
    from api import main
    from desktop import app

    main.jobs["x"].finished_at = time.monotonic()
    assert app.has_work()
    assert bridge.save("x")["ok"]
    assert not app.has_work()


def test_bridge_restarts_only_after_a_good_update(github, monkeypatch):
    from desktop import app

    _, _, files, exe = github
    monkeypatch.setattr(app, "has_work", lambda: False)
    bridge = app.Bridge(None, selfupdate.SelfUpdate(exe, "1.9.0", lambda: False))
    closed = threading.Event()
    bridge._window = SimpleNamespace(destroy=closed.set)
    assert bridge.new_version() == "1.10.0"
    files["exe"] = b"quebrado"
    assert "descartado" in bridge.install_update()["error"] and not bridge._restart
    files["exe"] = NEW_EXE
    assert bridge.install_update() == {"ok": True}
    assert closed.wait(3) and bridge._restart


def test_opens_the_page_when_the_folder_is_read_only(github, monkeypatch):
    from desktop import app

    *_, exe = github
    opened = []
    monkeypatch.setattr(app, "is_writable", lambda folder: False)
    monkeypatch.setattr(app.os, "startfile", opened.append, raising=False)
    bridge = app.Bridge(None, selfupdate.SelfUpdate(exe, "1.9.0", lambda: False))
    bridge.new_version()
    assert not bridge.install_update()["ok"]
    assert opened == [selfupdate.DOWNLOAD_PAGE] and exe.read_bytes() == b"programa atual"
