"""Easy Downloader como programa: a mesma API e o mesmo site, numa janela própria."""

import ctypes
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import UUID

import uvicorn
import webview

from desktop import updater

DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "EasyDownloader"
FROZEN_DIR = Path(getattr(sys, "_MEIPASS", ""))
SHUTDOWN_WAIT_S = 20

PAGE = """<!DOCTYPE html><html lang="pt-BR"><meta charset="utf-8"><body style="margin:0;height:100vh;
display:grid;place-items:center;background:#e3e8f1;color:#1b2352;font:600 1.1rem 'Segoe UI',sans-serif;
text-align:center"><p style="max-width:32rem;padding:1rem">{}</p></body></html>"""

log = logging.getLogger("easy_downloader")


def downloads_dir() -> Path:
    """Pasta Downloads do Windows, mesmo quando a pessoa a mudou de lugar."""
    guid = (ctypes.c_byte * 16).from_buffer_copy(UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le)
    found = ctypes.c_wchar_p()
    result = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(found))
    path = Path(found.value) if result == 0 and found.value else Path.home() / "Downloads"
    ctypes.windll.ole32.CoTaskMemFree(found)
    return path


def free_path(folder: Path, name: str) -> Path:
    """Nunca sobrescreve: 'video.mp4', 'video (2).mp4', 'video (3).mp4'..."""
    target, n = folder / name, 2
    while target.exists():
        target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return target


class Bridge:
    """Funções que a página pode chamar; só existem dentro da janela do programa."""

    def __init__(self) -> None:
        self._saved: dict[str, Path] = {}

    def save(self, job_id: str) -> dict:
        from api import main

        job = main.jobs.get(job_id)
        if job is None or job.status != "done" or job.file is None:
            return {"ok": False}
        try:
            folder = downloads_dir()
            folder.mkdir(parents=True, exist_ok=True)
            target = free_path(folder, job.file.name)
            shutil.move(job.file, target)
        except OSError:
            log.exception("Falha ao salvar em Downloads")
            return {"ok": False}
        # A data do arquivo passa a ser a do download, para aparecer no topo da pasta.
        os.utime(target)
        self._saved[job_id] = target
        return {"ok": True, "name": target.name}

    def show(self, job_id: str) -> None:
        path = self._saved.get(job_id)
        if path is None:
            return
        if path.exists():
            subprocess.Popen(f'explorer /select,"{path}"')
        else:
            os.startfile(path.parent)


def setup_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / "log.txt"
    if path.exists() and path.stat().st_size > 1_000_000:
        path.unlink()
    stream = open(path, "a", encoding="utf-8", buffering=1)
    # Um programa sem console não tem saída padrão, e o yt-dlp escreve nela.
    sys.stdout = sys.stderr = stream
    logging.basicConfig(stream=stream, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


class Program:
    def __init__(self) -> None:
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None

    def boot(self, window) -> None:
        try:
            if getattr(sys, "frozen", False):
                version = updater.activate(FROZEN_DIR / "ytdlp", DATA_DIR / "ytdlp")
                log.info("yt-dlp %s", version)
            from api import main

            listener = socket.create_server(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            self.server = uvicorn.Server(uvicorn.Config(main.app, log_config=None))
            self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [listener]}, daemon=True)
            self.thread.start()
            while not self.server.started:
                if not self.thread.is_alive():
                    raise RuntimeError("a API não iniciou")
                time.sleep(0.05)
            log.info("Pronto na porta %d", port)
            window.load_url(f"http://127.0.0.1:{port}/")
        except Exception:
            log.exception("Falha ao abrir")
            window.load_html(PAGE.format(f"Não foi possível abrir o programa. Detalhes em {DATA_DIR / 'log.txt'}"))

    def stop(self) -> None:
        if self.server and self.thread:
            self.server.should_exit = True
            # Espera uma conversão em andamento soltar os arquivos temporários.
            self.thread.join(SHUTDOWN_WAIT_S)


def main() -> None:
    setup_logging()
    program = Program()
    window = webview.create_window(
        "Easy Downloader", html=PAGE.format("Abrindo…"), js_api=Bridge(),
        width=1000, height=780, min_size=(380, 560), background_color="#e3e8f1",
    )
    webview.start(program.boot, window, gui="edgechromium")
    program.stop()
    logging.shutdown()
    os._exit(0)


if __name__ == "__main__":
    main()
