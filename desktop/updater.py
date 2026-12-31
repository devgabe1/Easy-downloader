"""Mantém o yt-dlp atualizado dentro do .exe, sem precisar gerar um programa novo.

O .exe leva uma cópia do yt-dlp. Depois de abrir, procura uma versão mais nova no
PyPI, confere o hash do arquivo e a guarda na pasta do programa, para a próxima
abertura. Se algo der errado, continua com a cópia que já tem.
"""

import hashlib
import io
import json
import logging
import re
import shutil
import sys
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

CHECK_EVERY_S = 6 * 60 * 60
TOO_OLD_S = 14 * 24 * 60 * 60  # sem abrir há tanto tempo, o yt-dlp guardado pode já não funcionar
TIMEOUT_S = 6
MODULES = ("yt_dlp", "yt_dlp_ejs")

log = logging.getLogger("easy_downloader")


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def bundled_version(folder: Path) -> str:
    text = (folder / "yt_dlp" / "version.py").read_text(encoding="utf-8")
    return re.search(r"__version__ = '([^']+)'", text)[1]


def fetch(url: str) -> bytes:
    if not url.startswith(("https://pypi.org/", "https://files.pythonhosted.org/")):
        raise ValueError(f"endereço inesperado: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        return response.read()


def fetch_wheel(files: list[dict]) -> bytes:
    wheel = next(f for f in files if f["packagetype"] == "bdist_wheel" and not f["yanked"])
    data = fetch(wheel["url"])
    if hashlib.sha256(data).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError("o arquivo baixado não confere com o hash publicado")
    return data


def install_latest(store: Path, current: str) -> None:
    latest = json.loads(fetch("https://pypi.org/pypi/yt-dlp/json"))
    version = latest["info"]["version"]
    if version_key(version) <= version_key(current) or (store / version).exists():
        return
    wheels = [zipfile.ZipFile(io.BytesIO(fetch_wheel(latest["urls"])))]
    # O yt-dlp só aceita a versão exata do pacote que resolve os desafios do YouTube.
    metadata = next(n for n in wheels[0].namelist() if n.endswith(".dist-info/METADATA"))
    ejs = re.search(r"^Requires-Dist: yt-dlp-ejs==([\d.]+)", wheels[0].read(metadata).decode(), re.M)[1]
    info = json.loads(fetch(f"https://pypi.org/pypi/yt-dlp-ejs/{ejs}/json"))
    wheels.append(zipfile.ZipFile(io.BytesIO(fetch_wheel(info["urls"]))))

    # Só vira uma versão válida depois de extraída por inteiro.
    partial = store / f"parcial-{uuid.uuid4().hex}"
    for wheel in wheels:
        wheel.extractall(partial)
    partial.rename(store / version)
    log.info("yt-dlp atualizado de %s para %s", current, version)


def installed(store: Path) -> list[Path]:
    folders = [p for p in store.iterdir() if p.is_dir() and re.fullmatch(r"[\d.]+", p.name)]
    return sorted(folders, key=lambda p: version_key(p.name), reverse=True)


def update(bundled: Path, store: Path, every: float = CHECK_EVERY_S) -> None:
    """Guarda a versão mais nova, se a última procura já passou do prazo."""
    try:
        store.mkdir(parents=True, exist_ok=True)
        stamp = store / "ultima-verificacao"
        if stamp.exists() and time.time() - stamp.stat().st_mtime <= every:
            return
        for partial in store.glob("parcial-*"):  # de uma atualização interrompida
            if time.time() - partial.stat().st_mtime > CHECK_EVERY_S:
                shutil.rmtree(partial, ignore_errors=True)
        newest = max([bundled_version(bundled), *(p.name for p in installed(store))], key=version_key)
        install_latest(store, newest)
        stamp.touch()
    except Exception as exc:
        log.warning("Não foi possível atualizar o yt-dlp: %s", exc)


def activate(bundled: Path, store: Path) -> str:
    """Deixa importável o yt-dlp mais novo que funcionar e devolve a versão."""
    base = bundled_version(bundled)
    candidates = []
    # Só faz a pessoa esperar no primeiro uso ou depois de muito tempo; no dia a dia, a procura vem depois.
    update(bundled, store, every=TOO_OLD_S)
    try:
        candidates = [p for p in installed(store) if version_key(p.name) > version_key(base)]
    except OSError:
        pass

    for folder in candidates:
        sys.path.insert(0, str(folder))
        try:
            import yt_dlp  # noqa: F401
            for old in installed(store):
                if old != folder:
                    shutil.rmtree(old, ignore_errors=True)
            return folder.name
        except Exception as exc:
            log.warning("yt-dlp %s não abriu, voltando ao anterior: %s", folder.name, exc)
            sys.path.remove(str(folder))
            for name in [m for m in sys.modules if m.split(".")[0] in MODULES]:
                del sys.modules[name]
    sys.path.insert(0, str(bundled))
    return base
