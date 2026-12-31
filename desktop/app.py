"""Easy Downloader como programa: a mesma API e o mesmo site, numa janela própria."""

import ctypes
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from uuid import UUID

import webview

from desktop import bundle, selfupdate, updater

DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "EasyDownloader"
YTDLP_STORE = DATA_DIR / "ytdlp"
FROZEN = getattr(sys, "frozen", False)
FROZEN_DIR = Path(getattr(sys, "_MEIPASS", ""))
SHUTDOWN_WAIT_S = 20
SAVING_S = 10  # tempo para a página guardar na pasta um download que acabou de terminar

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


class Settings:
    """Preferências guardadas entre uma abertura e outra."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def folder(self) -> Path | None:
        """Pasta escolhida, ou None para usar Downloads."""
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))["pasta"]
            return Path(value) if value else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def set_folder(self, folder: Path | None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"pasta": str(folder) if folder else None}, ensure_ascii=False)
        self.path.write_text(text, encoding="utf-8")


def is_writable(folder: Path) -> bool:
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def move_into(folder: Path, file: Path) -> Path:
    target = free_path(folder, file.name)
    try:
        shutil.move(file, target)
    except OSError:
        # Entre discos diferentes o arquivo é copiado: não deixa uma cópia pela metade.
        target.unlink(missing_ok=True)
        raise
    # A data do arquivo passa a ser a do download, para aparecer no topo da pasta.
    os.utime(target)
    return target


class Bridge:
    """Funções que a página pode chamar; só existem dentro da janela do programa."""

    def __init__(self, settings: Settings, update: selfupdate.SelfUpdate | None = None) -> None:
        self._settings = settings
        self._update = update
        self._restart = False
        self._saved: dict[str, Path] = {}
        self._window = None

    def folder(self) -> dict:
        chosen = self._settings.folder()
        return {"path": str(chosen or downloads_dir()), "default": chosen is None}

    def choose_folder(self) -> dict:
        current = Path(self.folder()["path"])
        picked = self._window.create_file_dialog(
            webview.FileDialog.FOLDER, directory=str(current) if current.is_dir() else ""
        )
        if not picked:
            return self.folder()
        folder = Path(picked[0])
        if not is_writable(folder):
            return self.folder() | {"error": "O Windows não deixa salvar nessa pasta. Escolha outra."}
        return self._store(None if folder == downloads_dir() else folder)

    def reset_folder(self) -> dict:
        return self._store(None)

    def _store(self, folder: Path | None) -> dict:
        try:
            self._settings.set_folder(folder)
        except OSError:
            log.exception("Falha ao guardar a pasta")
            return self.folder() | {"error": "Não foi possível guardar a escolha da pasta."}
        return self.folder()

    def save(self, job_id: str) -> dict:
        from api import main

        job = main.jobs.get(job_id)
        if job is None or job.status != "done" or job.file is None:
            return {"ok": False}
        chosen = self._settings.folder()
        if chosen is not None:
            try:
                # Não recria a pasta: ela pode estar num pen drive que foi retirado.
                if not chosen.is_dir():
                    raise FileNotFoundError(chosen)
                self._saved[job_id] = target = move_into(chosen, job.file)
                return {"ok": True, "name": target.name, "folder": str(chosen), "place": "chosen"}
            except OSError:
                log.exception("Falha ao salvar na pasta escolhida, usando Downloads")
        try:
            folder = downloads_dir()
            folder.mkdir(parents=True, exist_ok=True)
            self._saved[job_id] = target = move_into(folder, job.file)
        except OSError:
            log.exception("Falha ao salvar em Downloads")
            return {"ok": False}
        place = "downloads" if chosen is None else "fallback"
        return {"ok": True, "name": target.name, "folder": str(chosen or folder), "place": place}

    def show(self, job_id: str) -> None:
        path = self._saved.get(job_id)
        if path is None:
            return
        if path.exists():
            subprocess.Popen(f'explorer /select,"{path}"')
        else:
            os.startfile(path.parent)


    def new_version(self) -> str | None:
        return self._update.check() if self._update else None

    def update_state(self) -> dict:
        return self._update.state if self._update else {"step": "idle", "progress": 0}

    def install_update(self) -> dict:
        if self._update is None:
            return {"ok": False, "error": "Não há versão nova para instalar."}
        if not is_writable(self._update.exe.parent):
            os.startfile(selfupdate.DOWNLOAD_PAGE)
            return {"ok": False, "error": "O Windows não deixa trocar o programa nesta pasta. Baixe a versão nova pela página que abriu."}
        try:
            self._update.install()
        except selfupdate.UpdateError as exc:
            return {"ok": False, "error": str(exc)}
        self._restart = True
        # Depois de responder à página, que some junto com a janela.
        threading.Timer(0.3, self._window.destroy).start()
        return {"ok": True}


def has_work() -> bool:
    """Um download em andamento, ou pronto e ainda não guardado na pasta."""
    from api import main

    now = time.monotonic()
    return any(
        job.finished_at is None
        or (job.status == "done" and now - job.finished_at < SAVING_S and job.file is not None and job.file.exists())
        for job in list(main.jobs.values())
    )


def app_version() -> str:
    """Vazia quando o .exe não foi gerado para publicar."""
    try:
        return (FROZEN_DIR / "versao.txt").read_text(encoding="utf-8").strip() if FROZEN else ""
    except OSError:
        return ""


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
    def __init__(self, update: selfupdate.SelfUpdate | None = None) -> None:
        self.update = update
        self.server = None
        self.thread: threading.Thread | None = None
        self.tools: bundle.Tools | None = None
        if FROZEN:
            build_id = (FROZEN_DIR / "ferramentas.txt").read_text(encoding="utf-8").strip()
            self.tools = bundle.Tools(DATA_DIR / "ferramentas", build_id)
        self.first_use = self.tools is not None and not bundle.is_ready(self.tools.folder)
        self.port = 0
        self.error: Exception | None = None
        # Começa já, enquanto o Windows monta a janela.
        self.loading = threading.Thread(target=self.load, daemon=True)
        self.loading.start()

    def load(self) -> None:
        try:
            self.start_server()
        except Exception as exc:
            self.error = exc

    def start_server(self) -> None:
        if self.tools:
            folder = self.tools.prepare()
            os.environ["EASYDL_DENO"] = str(folder / "deno.exe")
            os.environ["IMAGEIO_FFMPEG_EXE"] = str(folder / "ffmpeg.exe")
            log.info("yt-dlp %s", updater.activate(folder / "ytdlp", YTDLP_STORE))
        import uvicorn

        from api import main

        listener = socket.create_server(("127.0.0.1", 0))
        self.port = listener.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(main.app, log_config=None, ws="none"))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [listener]}, daemon=True)
        self.thread.start()
        while not self.server.started:
            if not self.thread.is_alive():
                raise RuntimeError("a API não iniciou")
            time.sleep(0.01)

    def after_opening(self) -> None:
        """O que pode esperar a janela aparecer."""
        from api import main

        main.warm_up()
        if self.tools:
            self.tools.remove_others()
            updater.update(self.tools.folder / "ytdlp", YTDLP_STORE)
        if self.update:
            self.update.clean_up()

    def boot(self, window) -> None:
        try:
            self.loading.join()
            if self.error:
                raise self.error
            log.info("Pronto na porta %d", self.port)
            window.load_url(f"http://127.0.0.1:{self.port}/")
            threading.Thread(target=self.after_opening, daemon=True).start()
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
    update = selfupdate.SelfUpdate(Path(sys.executable), app_version(), has_work) if FROZEN else None
    program = Program(update)
    bridge = Bridge(Settings(DATA_DIR / "config.json"), update)
    message = "Preparando o primeiro uso…" if program.first_use else "Abrindo…"
    window = webview.create_window(
        "Easy Downloader", html=PAGE.format(message), js_api=bridge,
        width=1000, height=min(820, webview.screens[0].height - 60), min_size=(380, 560), background_color="#e3e8f1",
    )
    bridge._window = window
    webview.start(program.boot, window, gui="edgechromium")
    program.stop()
    if update:
        with update.swapping:  # fechar a janela no meio da troca não pode deixar a pasta sem o programa
            pass
        if bridge._restart:
            try:
                selfupdate.relaunch(update.exe)
            except OSError:
                log.exception("Falha ao reabrir")
                ctypes.windll.user32.MessageBoxW(None, "O programa foi atualizado. Abra-o de novo.", "Easy Downloader", 0x40)
    logging.shutdown()
    os._exit(0)


if __name__ == "__main__":
    main()
