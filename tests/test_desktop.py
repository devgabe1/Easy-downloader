import hashlib
import io
import json
import sys
import zipfile

import pytest

from desktop import updater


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
