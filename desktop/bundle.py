"""Ferramentas pesadas do .exe (FFmpeg, deno e yt-dlp), extraídas uma vez só.

O PyInstaller extrai tudo de novo a cada abertura, e estas são quase todo o tamanho
do programa. Aqui elas vão num zip dentro do .exe, que só é lido no primeiro uso.
"""

import ctypes
import io
import logging
import os
import shutil
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

RESOURCE_TYPE, RESOURCE_NAME = "FERRAMENTAS", "ZIP"
DONE = "completo"
IN_USE = "em-uso"

log = logging.getLogger("easy_downloader")


def read_resource() -> bytes:
    """O zip que o build.py guardou no próprio .exe."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.FindResourceW.argtypes = [wintypes.HMODULE, wintypes.LPCWSTR, wintypes.LPCWSTR]
    kernel.FindResourceW.restype = wintypes.HRSRC
    kernel.LoadResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    kernel.LoadResource.restype = wintypes.HGLOBAL
    kernel.LockResource.argtypes = [wintypes.HGLOBAL]
    kernel.LockResource.restype = ctypes.c_void_p
    kernel.SizeofResource.argtypes = [wintypes.HMODULE, wintypes.HRSRC]
    kernel.SizeofResource.restype = wintypes.DWORD
    found = kernel.FindResourceW(None, RESOURCE_NAME, RESOURCE_TYPE)
    if not found:
        raise ctypes.WinError(ctypes.get_last_error())
    return ctypes.string_at(kernel.LockResource(kernel.LoadResource(None, found)), kernel.SizeofResource(None, found))


def is_ready(folder: Path) -> bool:
    """Um antivírus pode apagar um dos programas depois: confere os tamanhos também."""
    try:
        sizes = dict(line.split("|") for line in (folder / DONE).read_text(encoding="utf-8").splitlines())
        return bool(sizes) and all((folder / name).stat().st_size == int(size) for name, size in sizes.items())
    except (OSError, ValueError):
        return False


def extract(data: bytes, folder: Path) -> None:
    """Pode ser interrompida e refeita: a marca de completo só aparece no fim."""
    (folder / DONE).unlink(missing_ok=True)

    def extract_one(item: zipfile.ZipInfo) -> None:
        target = folder / item.filename
        if target.exists() and target.stat().st_size == item.file_size:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{target.name}.{uuid.uuid4().hex}")
        with source.open(item) as origin, open(partial, "wb") as copy:
            shutil.copyfileobj(origin, copy, 2**20)
        os.replace(partial, target)

    with zipfile.ZipFile(io.BytesIO(data)) as source:
        # Os maiores primeiro: enquanto eles saem, as outras linhas cuidam dos mil pequenos.
        items = sorted(source.infolist(), key=lambda item: -item.file_size)
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(extract_one, items))
    tools = [f"{item.filename}|{item.file_size}" for item in items if item.filename.endswith(".exe")]
    (folder / DONE).write_text("\n".join(tools), encoding="utf-8")


class Tools:
    def __init__(self, store: Path, build_id: str) -> None:
        self.folder = store / build_id
        self._mark = None

    def prepare(self, read=read_resource) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        # Aberto enquanto o programa roda: o Windows não deixa outra versão mover a pasta.
        self._mark = open(self.folder / IN_USE, "a")
        if not is_ready(self.folder):
            log.info("Preparando as ferramentas do programa")
            extract(read(), self.folder)
        return self.folder

    def remove_others(self) -> None:
        """Apaga as ferramentas de versões antigas do programa que não estejam abertas."""
        for old in self.folder.parent.iterdir():
            if old == self.folder:
                continue
            try:
                trash = old if old.name.startswith("apagar-") else old.rename(old.with_name(f"apagar-{uuid.uuid4().hex}"))
                shutil.rmtree(trash, ignore_errors=True)
            except OSError:
                pass  # em uso por outra janela
