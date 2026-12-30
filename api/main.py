"""API local: recebe um link, baixa com yt-dlp e devolve MP4 ou MP3."""

import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import deno
import imageio_ffmpeg
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

SITE_DIR = Path(__file__).resolve().parent.parent / "ui"
MAX_DURATION_S = 2 * 60 * 60
MAX_ACTIVE_JOBS = 10
FILE_TTL_S = 30 * 60
WORK_DIR_PREFIX = "easy_downloader_"
STALE_DIR_S = 10 * 60

YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
TIKTOK_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}
TIKTOK_SHORT_HOSTS = {"vm.tiktok.com", "vt.tiktok.com"}
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
# Só estes extratores: um redirecionamento nunca leva o yt-dlp a outro site ou a um perfil inteiro.
EXTRACTORS = ["youtube", "tiktok", r"vm\.tiktok", "instagram"]
# O YouTube recusa de forma intermitente (403) os links obtidos pelo cliente "visionos".
# Ele fica só para a segunda tentativa, caso os outros clientes não sirvam.
YOUTUBE_CLIENTS = [["default", "-visionos"], ["default"], ["default", "-visionos"]]
H264 = "[vcodec~='^(avc|h264)']"
# Vídeos com dublagem automática têm várias faixas, e a padrão pode ser a dublada.
ORIGINAL_AUDIO = "ba[format_note*=original]"

log = logging.getLogger("uvicorn.error")


def deno_path() -> str:
    """O YouTube exige um runtime de JavaScript para liberar os formatos."""
    if getattr(sys, "frozen", False):
        return str(Path(sys._MEIPASS) / "bin" / "deno.exe")
    return deno.find_deno_bin()


class UserError(Exception):
    """Erro cuja mensagem pode ser mostrada a quem usa o site."""


def youtube_url(host: str, path: list[str], query: str) -> str | None:
    video_id = ""
    if host == "youtu.be":
        video_id = path[0] if path else ""
    elif path == ["watch"]:
        video_id = parse_qs(query).get("v", [""])[0]
    elif len(path) >= 2 and path[0] in {"shorts", "live", "embed"}:
        video_id = path[1]
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return f"https://www.youtube.com/watch?v={video_id}"
    return None


def tiktok_url(host: str, path: list[str]) -> str | None:
    if host in TIKTOK_SHORT_HOSTS and path and re.fullmatch(r"[A-Za-z0-9]+", path[0]):
        return f"https://{host}/{path[0]}/"
    if host in TIKTOK_HOSTS:
        if len(path) >= 2 and path[0] == "t" and re.fullmatch(r"[A-Za-z0-9]+", path[1]):
            return f"https://www.tiktok.com/t/{path[1]}/"
        if len(path) >= 3 and path[1] == "photo":
            raise UserError("Esse link é de fotos. Só é possível baixar vídeos.")
        if (
            len(path) >= 3
            and re.fullmatch(r"@[A-Za-z0-9_.-]*", path[0])
            and path[1] == "video"
            and re.fullmatch(r"[0-9]+", path[2])
        ):
            return f"https://www.tiktok.com/{path[0]}/video/{path[2]}"
    return None


def instagram_url(path: list[str]) -> str | None:
    if path and path[0] == "share":
        raise UserError("Abra esse link do Instagram no navegador e copie o endereço que aparecer.")
    if path and path[0] == "stories":
        raise UserError("Stories exigem login no Instagram e não podem ser baixados aqui.")
    # O endereço pode vir com o nome do perfil antes: /perfil/reel/CODIGO
    for kind, code in (path[0:2], path[1:3]) if len(path) >= 3 else (path[0:2],) if len(path) == 2 else ():
        if kind in {"p", "tv", "reel", "reels"} and re.fullmatch(r"[A-Za-z0-9_-]{6,}", code):
            return f"https://www.instagram.com/{'p' if kind == 'p' else 'reel'}/{code}/"
    return None


def normalize_url(raw: str) -> str:
    """Remonta o link só com o ID do vídeo, para nunca repassar uma URL arbitrária ao yt-dlp."""
    raw = raw.strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
    except ValueError:
        raise UserError("Esse link não é válido. Copie o endereço do vídeo e cole de novo.")

    path = [p for p in parts.path.split("/") if p]
    if host == "youtu.be" or host in YOUTUBE_HOSTS:
        url = youtube_url(host, path, parts.query)
    elif host in TIKTOK_HOSTS | TIKTOK_SHORT_HOSTS:
        url = tiktok_url(host, path)
    elif host in INSTAGRAM_HOSTS:
        url = instagram_url(path)
    else:
        raise UserError("Só funcionam links do YouTube, TikTok e Instagram.")

    if url is None:
        raise UserError("Esse link não aponta para um vídeo. Abra o vídeo e copie o endereço dele.")
    return url


@dataclass
class Job:
    id: str
    url: str
    format: str
    folder: Path
    status: str = "queued"  # queued, downloading, converting, done, error
    progress: float = 0
    title: str = ""
    error: str = ""
    file: Path | None = None
    finished_at: float | None = None

    def public(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "progress": round(self.progress),
            "title": self.title,
            "error": self.error,
        }


jobs: dict[str, Job] = {}
jobs_lock = threading.Lock()
work_dir: Path
executor: ThreadPoolExecutor


def site_name(url: str) -> str:
    host = urlsplit(url).hostname or ""
    return "TikTok" if "tiktok" in host else "Instagram" if "instagram" in host else "YouTube"


def friendly_error(message: str, url: str) -> str:
    site = site_name(url)
    text = message.lower()

    def has(*terms: str) -> bool:
        return any(term in text for term in terms)

    if has("not a bot", "429", "rate-limit", "ip address is blocked"):
        return f"O {site} bloqueou o acesso por um tempo. Espere alguns minutos e tente de novo."
    if has("http error 403"):
        return f"O {site} recusou o download. Tente de novo em alguns instantes."
    if has("confirm your age", "age-restricted"):
        return "Esse vídeo tem restrição de idade e não pode ser baixado aqui."
    if has("no video in this post"):
        return "Esse post não tem vídeo."
    if has("no suitable extractor"):
        return "Esse link curto expirou ou não leva a um vídeo. Abra o vídeo e copie o endereço dele."
    if has("audio codec"):
        return "Esse vídeo não tem som, então não dá para gerar o MP3."
    if has("registered users", "private", "permission to view"):
        return "Esse vídeo é privado."
    if has("login", "log in", "logged-in", "logged in", "empty media response"):
        return f"O {site} só mostra esse vídeo para quem está logado, ou ele foi removido."
    if has("unavailable", "not available", "removed"):
        return "Esse vídeo não está disponível. Confira o link."
    return "Não foi possível baixar. Tente de novo; se continuar, feche e abra o programa para ele se atualizar."


def video_filter(job: Job):
    """Confere cada vídeo durante a consulta do yt-dlp, antes de o download começar."""
    chosen = None

    def check(info: dict, *, incomplete: bool = False) -> str | None:
        nonlocal chosen
        if incomplete is True:
            # Num post com várias mídias, o yt-dlp mostra primeiro o post e depois cada item.
            if "playlist_autonumber" not in info:
                return None
            if not info.get("formats"):
                return "não é vídeo"
        # Um post do Instagram pode ter várias mídias: fica com o primeiro vídeo.
        if chosen is not None and info.get("id") != chosen:
            return "só o primeiro vídeo do post é baixado"
        if info.get("live_status") in {"is_live", "is_upcoming"}:
            raise UserError("Transmissões ao vivo só podem ser baixadas depois que terminam.")
        if (info.get("duration") or 0) > MAX_DURATION_S:
            raise UserError("Esse vídeo passa do limite de 2 horas.")
        chosen = info.get("id")
        job.title = info.get("title") or "video"
        return None

    return check


def format_selector(url: str, file_format: str) -> str:
    if site_name(url) == "TikTok":
        # A faixa "só áudio" do TikTok é a música do catálogo, não o som do vídeo.
        # O formato "download" tem marca d'água, então fica por último.
        clean = "[format_id!=download]"
        return f"b{H264}{clean}/b{clean}/b"
    if file_format == "mp3":
        return f"{ORIGINAL_AUDIO}/ba/b"
    # H.264 + AAC primeiro: toca em qualquer aparelho.
    return (
        f"bv*{H264}+{ORIGINAL_AUDIO}[ext=m4a]/bv*{H264}+ba[ext=m4a]"
        f"/b{H264}/b[ext=mp4]/bv*+{ORIGINAL_AUDIO}/bv*+ba/b"
    )


def ydl_options(job: Job, attempt: int = 0) -> dict:
    def on_progress(d: dict) -> None:
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] != "downloading" or not total:
            return
        fraction = min(d.get("downloaded_bytes", 0) / total, 1)
        # No MP4, o áudio vem num segundo arquivo, depois do vídeo.
        audio_of_mp4 = job.format == "mp4" and d["info_dict"].get("vcodec") == "none"
        value = 85 + fraction * 10 if audio_of_mp4 else fraction * 85
        job.progress = max(job.progress, value)

    def on_postprocess(d: dict) -> None:
        if d["status"] == "started":
            job.status = "converting"
            job.progress = max(job.progress, 95)

    options = {
        "outtmpl": str(job.folder / "%(title).150B.%(ext)s"),
        "windowsfilenames": True,
        "noplaylist": True,
        "format": format_selector(job.url, job.format),
        "allowed_extractors": EXTRACTORS,
        "match_filter": video_filter(job),
        "extractor_args": {"youtube": {"player_client": YOUTUBE_CLIENTS[attempt]}},
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 20,
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "js_runtimes": {"deno": {"path": deno_path()}},
        "progress_hooks": [on_progress],
        "postprocessor_hooks": [on_postprocess],
    }
    if job.format == "mp3":
        options["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
        ]
    else:
        options["merge_output_format"] = "mp4"
        options["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]
    return options


def download(job: Job) -> None:
    """Baixa o vídeo; se o site recusar a transferência, tenta de novo com links novos."""
    for attempt in range(len(YOUTUBE_CLIENTS)):
        shutil.rmtree(job.folder, ignore_errors=True)
        job.folder.mkdir()
        job.status = "downloading"
        try:
            with YoutubeDL(ydl_options(job, attempt)) as ydl:
                ydl.extract_info(job.url, download=True)
            return
        except DownloadError as exc:
            text = str(exc).lower()
            retry = "http error 403" in text or "format is not available" in text
            if not retry or attempt == len(YOUTUBE_CLIENTS) - 1:
                raise
            log.warning("Job %s: tentativa %d recusada, tentando de novo", job.id, attempt + 1)


def run_job(job: Job) -> None:
    try:
        download(job)
        if not job.title:
            raise UserError("Esse post não tem vídeo.")
        job.file = next(job.folder.glob(f"*.{job.format}"), None)
        if job.file is None:
            raise RuntimeError("yt-dlp terminou sem gerar o arquivo")
        job.progress = 100
        job.finished_at = time.monotonic()
        job.status = "done"
    except Exception as exc:
        if isinstance(exc, UserError):
            job.error = str(exc)
        else:
            if not isinstance(exc, DownloadError):
                log.exception("Falha inesperada no job %s", job.id)
            else:
                log.warning("Job %s: %s", job.id, exc)
            job.error = friendly_error(str(exc), job.url)
        shutil.rmtree(job.folder, ignore_errors=True)
        job.finished_at = time.monotonic()
        job.status = "error"


def remove_expired() -> None:
    now = time.monotonic()
    with jobs_lock:
        expired = [j for j in jobs.values() if j.finished_at and now - j.finished_at > FILE_TTL_S]
        for job in expired:
            del jobs[job.id]
    for job in expired:
        shutil.rmtree(job.folder, ignore_errors=True)


def remove_leftovers(root: Path) -> None:
    """Apaga pastas de execuções encerradas à força (ex.: janela fechada no X).

    Um servidor ativo renova a data da própria pasta a cada minuto.
    """
    for folder in root.glob(WORK_DIR_PREFIX + "*"):
        try:
            stale = time.time() - folder.stat().st_mtime > STALE_DIR_S
        except OSError:
            continue
        if stale:
            shutil.rmtree(folder, ignore_errors=True)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global work_dir, executor
    stop = threading.Event()

    def sweep() -> None:
        while not stop.wait(60):
            os.utime(work_dir)
            remove_expired()
            remove_leftovers(work_dir.parent)

    with tempfile.TemporaryDirectory(prefix=WORK_DIR_PREFIX, ignore_cleanup_errors=True) as tmp:
        work_dir = Path(tmp)
        remove_leftovers(work_dir.parent)
        executor = ThreadPoolExecutor(max_workers=2)
        threading.Thread(target=sweep, daemon=True).start()
        yield
        stop.set()
        executor.shutdown(cancel_futures=True)
        jobs.clear()


app = FastAPI(title="Easy Downloader", lifespan=lifespan)
# Impede que outro site alcance a API local apontando um domínio para 127.0.0.1.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


class JobRequest(BaseModel):
    url: str = Field(max_length=2000)
    format: Literal["mp4", "mp3"]


def get_job(job_id: str) -> Job:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Esse download expirou. Cole o link de novo.")
    return job


@app.post("/api/jobs", status_code=202)
def create_job(request: JobRequest) -> dict:
    try:
        url = normalize_url(request.url)
    except UserError as exc:
        raise HTTPException(400, str(exc))
    with jobs_lock:
        if sum(j.finished_at is None for j in jobs.values()) >= MAX_ACTIVE_JOBS:
            raise HTTPException(429, "Há muitos downloads em andamento. Tente em alguns minutos.")
        job_id = uuid.uuid4().hex
        job = jobs[job_id] = Job(job_id, url, request.format, work_dir / job_id)
    executor.submit(run_job, job)
    return job.public()


@app.get("/api/jobs/{job_id}")
def read_job(job_id: str) -> dict:
    return get_job(job_id).public()


@app.get("/api/jobs/{job_id}/file")
def read_file(job_id: str) -> FileResponse:
    job = get_job(job_id)
    if job.status != "done" or job.file is None:
        raise HTTPException(409, "O arquivo ainda não está pronto.")
    media_type = "audio/mpeg" if job.format == "mp3" else "video/mp4"
    return FileResponse(job.file, filename=job.file.name, media_type=media_type)


app.mount("/", StaticFiles(directory=SITE_DIR, html=True), name="site")
