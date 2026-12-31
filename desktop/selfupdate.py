"""Troca o próprio .exe por uma versão mais nova, quando a pessoa aceita.

A versão vem das Releases do GitHub. O arquivo novo só entra no lugar do atual
depois de conferido com o SHA-256 que o GitHub publica.
"""

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from desktop.updater import version_key

REPOSITORY = "devgabe1/Easy-downloader"
LATEST_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPOSITORY}/releases/download/"
DOWNLOAD_PAGE = "https://devgabe1.github.io/Easy-downloader/"
ASSET_NAME = "EasyDownloader.exe"
MAX_SIZE = 500 * 2**20
TIMEOUT_S = 20
OLD, PARTIAL = ".antigo", ".baixando"

log = logging.getLogger("easy_downloader")


class UpdateError(Exception):
    """Erro cuja mensagem pode ser mostrada na tela."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str


def is_trusted(url: str) -> bool:
    """O GitHub entrega os arquivos a partir de outro endereço dele."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host in {"github.com", "api.github.com"} or host.endswith(".githubusercontent.com"))


def open_url(url: str):
    if not is_trusted(url):
        raise ValueError(f"endereço inesperado: {url}")
    response = urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "EasyDownloader"}), timeout=TIMEOUT_S
    )
    if not is_trusted(response.geturl()):
        response.close()
        raise ValueError(f"redirecionamento inesperado: {response.geturl()}")
    return response


def find_newer(current: str) -> Release | None:
    """A última versão publicada, se for mais nova que esta. Sem número (gerado à mão), não procura."""
    if not current:
        return None
    try:
        with open_url(LATEST_URL) as response:
            latest = json.loads(response.read())
        tag = re.fullmatch(r"v?(\d+(?:\.\d+)*)", latest["tag_name"])
        if tag is None or version_key(tag[1]) <= version_key(current):
            return None
        asset = next(a for a in latest["assets"] if a["name"] == ASSET_NAME)
        digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset["digest"])
        if digest is None or not asset["browser_download_url"].startswith(DOWNLOAD_PREFIX):
            raise ValueError("a versão publicada não tem um arquivo que dê para conferir")
        if not 0 < asset["size"] <= MAX_SIZE:
            raise ValueError(f"tamanho inesperado: {asset['size']}")
        return Release(tag[1], asset["browser_download_url"], asset["size"], digest[1])
    except Exception as exc:
        log.warning("Não foi possível procurar uma versão nova do programa: %s", exc)
        return None


class SelfUpdate:
    def __init__(self, exe: Path, current: str, busy: Callable[[], bool]) -> None:
        self.exe = exe
        self.current = current
        self.busy = busy
        self.release: Release | None = None
        self.state = {"step": "idle", "progress": 0}
        self.installed = False
        self._running = threading.Lock()
        self.swapping = threading.Lock()  # quem encerra o programa espera a troca terminar

    def check(self) -> str | None:
        self.release = find_newer(self.current)
        return self.release.version if self.release else None

    def install(self) -> None:
        """Baixa, confere e troca. O programa novo só abre quando este fechar."""
        if self.release is None:
            raise UpdateError("Não há versão nova para instalar.")
        if not self._running.acquire(blocking=False):
            raise UpdateError("A atualização já está em andamento.")
        partial = self.exe.with_name(f"{self.exe.name}{PARTIAL}-{uuid.uuid4().hex[:8]}")
        try:
            self._download(self.release, partial)
            self.state = {"step": "waiting", "progress": 100}
            while self.busy():
                time.sleep(0.5)
            self._swap(partial)
            log.info("Programa atualizado de %s para %s", self.current, self.release.version)
        except UpdateError:
            raise
        except Exception as exc:
            log.exception("Falha ao atualizar o programa")
            raise UpdateError("Não foi possível atualizar. O programa atual continua funcionando.") from exc
        finally:
            self.state = {"step": "idle", "progress": 0}
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass  # um antivírus pode estar lendo; clean_up() apaga depois
            self._running.release()

    def _download(self, release: Release, target: Path) -> None:
        self.state = {"step": "downloading", "progress": 0}
        digest, received = hashlib.sha256(), 0
        try:
            with open_url(release.url) as response, open(target, "wb") as file:
                while chunk := response.read(2**18):
                    received += len(chunk)
                    if received > release.size:
                        break
                    digest.update(chunk)
                    file.write(chunk)
                    self.state = {"step": "downloading", "progress": received * 100 // release.size}
        except OSError as exc:
            log.warning("Download da versão nova interrompido: %s", exc)
            raise UpdateError("O download da atualização falhou. Confira a internet e o espaço no disco.") from exc
        if received != release.size or digest.hexdigest() != release.sha256:
            log.warning("O arquivo da versão %s não confere: %d de %d bytes", release.version, received, release.size)
            raise UpdateError("O arquivo da atualização veio incompleto ou diferente do publicado, e foi descartado.")

    def _swap(self, new: Path) -> None:
        """O Windows não deixa sobrescrever um programa aberto, mas deixa mudar o nome dele."""
        old = self.exe.with_name(f"{self.exe.name}{OLD}-{uuid.uuid4().hex[:8]}")
        with self.swapping:
            os.replace(self.exe, old)
            try:
                os.replace(new, self.exe)
            except OSError:
                os.replace(old, self.exe)
                raise
            self.installed = True

    def clean_up(self, tries: int = 10) -> None:
        """Apaga o programa antigo, que ainda pode estar fechando, e downloads interrompidos."""
        for attempt in range(tries):
            left = [p for p in self.exe.parent.iterdir() if re.fullmatch(
                re.escape(self.exe.name) + rf"({re.escape(OLD)}|{re.escape(PARTIAL)})-[0-9a-f]{{8}}", p.name)]
            for path in left[:]:
                try:
                    path.unlink()
                    left.remove(path)
                except OSError:
                    pass  # em uso
            if not left:
                return
            time.sleep(1)


def relaunch(exe: Path) -> None:
    # Sem isto, o .exe novo acharia que faz parte do atual e usaria os arquivos temporários dele.
    env = {k: v for k, v in os.environ.items() if k not in {"EASYDL_DENO", "IMAGEIO_FFMPEG_EXE"}}
    subprocess.Popen([str(exe)], cwd=exe.parent, env=env | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}, close_fds=True)
