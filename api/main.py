"""API local: recebe um link, baixa com yt-dlp e devolve MP4 ou MP3."""

import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import deno
import imageio_ffmpeg
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from yt_dlp import YoutubeDL
from yt_dlp.cookies import CookieLoadError
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError, RequestError
from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
from yt_dlp.utils import DownloadError, YoutubeDLError, download_range_func
from yt_dlp.version import __version__ as YTDLP_VERSION

# Só para escolher formatos já baixados na consulta; não deve ser alcançado por troca de YoutubeDL nos testes.
_SelectorYoutubeDL = YoutubeDL

SITE_DIR = Path(__file__).resolve().parent.parent / "ui"
MAX_DURATION_S = 2 * 60 * 60
MAX_ACTIVE_JOBS = 10
FILE_TTL_S = 30 * 60
WORK_DIR_PREFIX = "easy_downloader_"
STALE_DIR_S = 10 * 60
MAX_PREVIEWS = 4
PREVIEW_REUSE_S = 30 * 60  # os links de mídia vencem; depois disso, consulta de novo
PREVIEW_CHUNK = 1024 * 1024
CLIP_PROGRESS_FILE = "progresso.txt"

YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
TIKTOK_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}
TIKTOK_SHORT_HOSTS = {"vm.tiktok.com", "vt.tiktok.com"}
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}
# Só estes extratores: um redirecionamento nunca leva o yt-dlp a outro site ou a um perfil inteiro.
EXTRACTORS = ["youtube", "tiktok", r"vm\.tiktok", "instagram"]
# Clientes do YouTube que ainda entregam formatos sem login, em ordens diferentes.
# O site recusa um cliente de cada vez (403, "not a bot", "no video formats found"), então
# cada tentativa usa um cliente independente; a mesma lista três vezes só repetia o bloqueio.
YOUTUBE_CLIENTS = [
    ["default", "-visionos"],  # tv_samsung: o mais rápido quando está liberado
    ["visionos"],              # app da Apple Vision
    ["ios_producer"],          # app de produção do iOS
    ["web_embedded"],          # player incorporado em outros sites
    ["android_vr"],            # só o formato junto, em resolução menor
    ["tv_downgraded"],         # outra versão do app de TV
    ["tv_simply"],             # TV simples, devolve o formato junto
    ["web_music"],             # player de música, também devolve o formato junto
    ["mweb"],                  # site móvel
]
# Com a sessão do navegador, clientes que aceitam cookies e devolvem a melhor qualidade.
YOUTUBE_COOKIE_CLIENTS = ["default", "-visionos", "web_embedded"]
COOKIES_FILE_NAME = "cookies.txt"
BLOCK_SIZE = 10 * 1024 * 1024  # o mesmo do yt-dlp para o YouTube
PLAYERS_KEPT = 4  # cada um ocupa uns 5 MB, e o YouTube alterna entre poucos
PERMISSION_FILE_NAME = "permissoes.json"
RETRY_PAUSE_S = 0.4

# Mensagens que mudam de uma tentativa para outra: bloqueio temporário, link vencido,
# cliente que não serve para aquele vídeo. Vale tentar de novo com outra configuração.
RETRYABLE_ERRORS = (
    "not a bot",
    "sign in to confirm",
    "sign in",
    "http error 403",
    "http error 410",
    "http error 429",
    "http error 5",
    "too many requests",
    "rate-limit",
    "rate limit",
    "ip address is blocked",
    "format is not available",
    "no video formats found",
    "no formats found",
    "drm protected",
    "ffmpeg exited",
    "timed out",
    "connection reset",
    "temporarily unavailable",
    "unable to download video data",
    "failed to resolve",
    "player response",
    "preview track unavailable",
    "only images are available",
)
# Erros de verdade sobre o vídeo: não adianta trocar de cliente ou de sessão.
PERMANENT_ERRORS = (
    "confirm your age",
    "age-restricted",
    "age restricted",
    "this video is private",
    "private video",
    "video unavailable",
    "has been removed",
    "not available in your country",
    "members-only",
    "join this channel",
    "this live event will begin",
)
# Recusas do site, e não queda de conexão: só elas justificam pedir a sessão do navegador.
REFUSAL_ERRORS = (
    "not a bot",
    "sign in",
    "http error 403",
    "http error 429",
    "too many requests",
    "rate-limit",
    "rate limit",
    "ip address is blocked",
    "format is not available",
    "only images are available",
    "no video formats found",
    "no formats found",
)
NO_MEDIA_ERRORS = (
    "only images are available",
    "no video formats found",
    "no formats found",
)
COOKIE_ERRORS = (
    "failed to decrypt",
    "cookies database",
    "failed to load cookies",
    "cookies file",
    "netscape",
    "could not find",
    "unsupported browser",
    "cookiesfrombrowser",
)
FIREFOX_COOKIE_DB = "cookies.sqlite"
CHROMIUM_BROWSERS = (
    ("chrome", ("Google", "Chrome", "User Data")),
    ("edge", ("Microsoft", "Edge", "User Data")),
    ("brave", ("BraveSoftware", "Brave-Browser", "User Data")),
    ("vivaldi", ("Vivaldi", "User Data")),
    ("chromium", ("Chromium", "User Data")),
)
H264 = "[vcodec~='^(avc|h264)']"
# Vídeos com dublagem automática têm várias faixas, e a padrão pode ser a dublada.
ORIGINAL_AUDIO = "ba[format_note*=original]"

log = logging.getLogger("uvicorn.error")


def deno_path() -> str:
    """O YouTube exige um runtime de JavaScript para liberar os formatos."""
    return os.environ.get("EASYDL_DENO") or deno.find_deno_bin()


class UserError(Exception):
    """Erro cuja mensagem pode ser mostrada a quem usa o site."""


class PreviewUnsupported(Exception):
    """Não dá para escolher o que tocar, mas o download não depende disso."""


@dataclass(frozen=True)
class AccessProfile:
    """Uma forma de pedir o vídeo ao site: quais clientes e, talvez, qual sessão."""

    name: str
    clients: list[str] | None = None
    cookiesfrombrowser: tuple | None = None
    cookiefile: Path | None = None


# Último perfil do YouTube que funcionou de fato (prévia ou download).
last_youtube_method: AccessProfile | None = None


def remember_youtube_method(url: str, profile: AccessProfile) -> None:
    """Guarda o método que acabou de funcionar para o YouTube."""
    global last_youtube_method
    if site_name(url) == "YouTube":
        last_youtube_method = profile


def data_dir() -> Path:
    """Mesma pasta de dados do programa (desktop/app.py)."""
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / ".config") / "EasyDownloader"


# Preparar o código do player do YouTube leva cerca de 1 s, e ele muda poucas vezes por semana. O yt-dlp
# sabe guardar o resultado, mas deixa desligado porque nunca apaga os antigos; aqui prune_players() apaga.
# É uma parte interna, e o programa atualiza o yt-dlp sozinho: se ela mudar, a consulta só fica mais lenta.
try:
    from yt_dlp.extractor.youtube.jsc._builtin.ejs import EJSBaseJCP
    EJSBaseJCP._ENABLE_PREPROCESSED_PLAYER_CACHE = True
except (ImportError, AttributeError):
    log.warning("Este yt-dlp não guarda o player do YouTube; a prévia fica mais lenta")


def cache_dir() -> Path:
    """Separada por versão: o que um yt-dlp preparou pode não servir para outro."""
    return data_dir() / "cache" / YTDLP_VERSION


def prune_players() -> None:
    try:
        for folder in cache_dir().parent.iterdir():
            if folder.name != YTDLP_VERSION:
                shutil.rmtree(folder, ignore_errors=True)
        players = sorted(cache_dir().glob("challenge-solver/player*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in players[PLAYERS_KEPT:]:
            path.unlink(missing_ok=True)
    except OSError:
        pass  # sem cache ainda, ou em uso por outra janela


def warm_up() -> None:
    """Adianta o que a primeira consulta carregaria do disco. Não acessa a internet."""
    try:
        YoutubeDL({"quiet": True, "allowed_extractors": EXTRACTORS}).close()
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        subprocess.run([deno_path(), "eval", "1"], capture_output=True, timeout=30, creationflags=flags)
    except Exception:
        log.debug("Não foi possível adiantar a primeira consulta", exc_info=True)


def cookie_file() -> Path | None:
    """cookies.txt fornecido por quem usa, em EASYDL_COOKIES ou na pasta de dados."""
    chosen = os.environ.get("EASYDL_COOKIES", "").strip()
    path = Path(chosen).expanduser() if chosen else data_dir() / COOKIES_FILE_NAME
    return path if path.is_file() else None


def read_cookie_file(path: Path) -> io.StringIO:
    """Cópia em memória: o yt-dlp regrava o arquivo que recebe, e este é da pessoa."""
    try:
        return io.StringIO(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        raise CookieLoadError("failed to load cookies") from exc


def firefox_cookie_source() -> tuple | None:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    profiles = Path(appdata) / "Mozilla" / "Firefox" / "Profiles"
    try:
        if any((p / FIREFOX_COOKIE_DB).is_file() for p in profiles.iterdir() if p.is_dir()):
            return ("firefox",)
    except OSError:
        pass
    return None


def chromium_cookie_sources() -> list[tuple]:
    """Perfis dos navegadores Chromium, do cookie mais recente para o mais antigo."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return []
    sources: list[tuple] = []
    for browser, parts in CHROMIUM_BROWSERS:
        root = Path(local).joinpath(*parts)
        databases: list[tuple[float, str]] = []
        try:
            for profile in root.iterdir():
                if not profile.is_dir():
                    continue
                for relative in (("Network", "Cookies"), ("Cookies",)):
                    database = profile.joinpath(*relative)
                    if database.is_file():
                        databases.append((database.stat().st_mtime, profile.name))
                        break
        except OSError:
            continue
        for _, profile_name in sorted(databases, reverse=True)[:2]:
            sources.append((browser, profile_name))
    return sources


def browser_cookie_sources() -> list[tuple]:
    """Sessões que podem ser tentadas quando o YouTube bloqueia o acesso anônimo.

    EASYDL_COOKIES_FROM_BROWSER="firefox" ou "chrome:Default" escolhe uma sessão;
    EASYDL_NO_BROWSER_COOKIES=1 desliga essa reserva.
    """
    if os.environ.get("EASYDL_NO_BROWSER_COOKIES", "").strip().lower() in {"1", "true", "yes", "on"}:
        return []
    spec = os.environ.get("EASYDL_COOKIES_FROM_BROWSER", "").strip()
    if spec:
        browser, _, profile = spec.partition(":")
        return [(browser.strip().lower(), profile.strip() or None)]
    sources: list[tuple] = []
    firefox = firefox_cookie_source()
    if firefox:
        sources.append(firefox)
    sources.extend(chromium_cookie_sources())
    return sources


def browser_session_allowed() -> bool:
    """A pessoa respondeu na tela que o programa pode ler os cookies do navegador."""
    try:
        saved = json.loads((data_dir() / PERMISSION_FILE_NAME).read_text(encoding="utf-8"))
        return saved["sessao_do_navegador"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def allow_browser_session(allowed: bool) -> None:
    path = data_dir() / PERMISSION_FILE_NAME
    if not allowed:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sessao_do_navegador": True}), encoding="utf-8")


def browsers_to_ask(message: str, url: str) -> list[str]:
    """Navegadores cuja sessão ainda poderia ser tentada, se a pessoa permitir."""
    if site_name(url) != "YouTube" or not is_refusal(message) or browser_session_allowed():
        return []
    return list(dict.fromkeys(source[0].capitalize() for source in browser_cookie_sources()))


def access_profiles(url: str, only_session: bool = False) -> list[AccessProfile]:
    """Ordem das tentativas: cookies.txt (se houver), clientes anônimos, sessão do navegador.

    A sessão só entra com permissão. "only_session" retoma a lista do ponto em que ela parou para perguntar.
    Se o último método que funcionou usava cookies, a primeira tentativa continua sendo a normal (o
    primeiro cliente anônimo) e, se ela falhar, a próxima já é aquele método com cookies.
    """
    if site_name(url) != "YouTube":
        # TikTok e Instagram não usam os cookies do navegador aqui: só a repetição normal.
        return [AccessProfile("padrao")] * 3
    file = cookie_file()
    # O arquivo fornecido vem primeiro; se estiver quebrado, a escada continua sem ele.
    file_profile = AccessProfile("arquivo-cookies", YOUTUBE_COOKIE_CLIENTS, cookiefile=file) if file is not None else None
    anonymous = [
        AccessProfile(f"youtube-{index + 1}", clients)
        for index, clients in enumerate(YOUTUBE_CLIENTS)
    ]
    sessions = [
        AccessProfile(f"sessao-{source[0]}", YOUTUBE_COOKIE_CLIENTS, source)
        for source in (browser_cookie_sources() if browser_session_allowed() else [])
    ]
    if only_session and sessions:
        return sessions
    profiles = ([file_profile] if file_profile else []) + anonymous + sessions
    remembered = last_youtube_method
    if remembered is None or not profiles:
        return profiles
    target: AccessProfile | None = None
    if remembered.cookiesfrombrowser is not None:
        if sessions:
            target = next((p for p in sessions if p.cookiesfrombrowser == remembered.cookiesfrombrowser), sessions[0])
    elif remembered.cookiefile is not None:
        target = file_profile
    if target is None or target == profiles[0]:
        return profiles
    # Primeira tentativa normal; se falhar, vai direto para o método com cookies que já venceu.
    return [profiles[0], target] + [p for p in profiles[1:] if p != target]


def is_retryable(message: str) -> bool:
    text = message.lower()
    if any(term in text for term in PERMANENT_ERRORS):
        return False
    return any(term in text for term in RETRYABLE_ERRORS) or is_cookie_error(message)


def is_cookie_error(message: str) -> bool:
    text = message.lower()
    return any(term in text for term in COOKIE_ERRORS)


def is_refusal(message: str) -> bool:
    """O site recusou quem pede, e não o vídeo."""
    text = message.lower()
    return any(t in text for t in REFUSAL_ERRORS) and not any(t in text for t in PERMANENT_ERRORS)


def is_only_unavailable(message: str) -> bool:
    """"Vídeo indisponível" sem dizer o motivo: durante um bloqueio, alguns clientes respondem isso para qualquer vídeo."""
    text = message.lower()
    return "video unavailable" in text and not any(t in text for t in PERMANENT_ERRORS if t != "video unavailable")


def is_no_media_error(message: str) -> bool:
    """O YouTube respondeu só com imagens (ou nenhum formato), sem áudio nem vídeo."""
    text = message.lower()
    return any(term in text for term in NO_MEDIA_ERRORS)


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


def time_label(seconds: float) -> str:
    """Tempo que pode ir no nome do arquivo: 65 -> '1m05s', 65.5 -> '1m05,5s', 3723 -> '1h02m03s'."""
    whole, tenth = divmod(round(seconds * 10), 10)
    minutes, secs = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    text = f"{minutes:02}m{secs:02}" if hours else f"{minutes}m{secs:02}"
    return (f"{hours}h" if hours else "") + text + (f",{tenth}s" if tenth else "s")


@dataclass
class Job:
    id: str
    url: str
    format: str
    folder: Path
    start: float = 0  # trecho escolhido, em segundos
    end: float | None = None  # None: até o final do vídeo
    only_session: bool = False  # retoma depois que a pessoa permitiu usar o navegador
    ask_browsers: list[str] = field(default_factory=list)
    clip_length: float | None = None  # só é conhecido depois da consulta ao site
    status: str = "queued"  # queued, downloading, converting, done, error
    progress: float = 0
    title: str = ""
    error: str = ""
    file: Path | None = None
    finished_at: float | None = None

    @property
    def is_clip(self) -> bool:
        return self.start > 0 or self.end is not None

    def clip_seconds(self) -> float:
        """Quanto do trecho já foi gravado, segundo o ffmpeg."""
        try:
            text = (self.folder / CLIP_PROGRESS_FILE).read_text(encoding="utf-8")
        except OSError:
            return 0
        times = re.findall(r"^out_time_us=(\d+)$", text, re.MULTILINE)
        return int(times[-1]) / 1_000_000 if times else 0

    def public(self) -> dict:
        if self.is_clip and self.clip_length and self.status == "downloading":
            fraction = min(self.clip_seconds() / self.clip_length, 1)
            self.progress = max(self.progress, fraction * 90)
        return {
            "id": self.id,
            "status": self.status,
            "progress": round(self.progress),
            "title": self.title,
            "error": self.error,
            "ask_browsers": self.ask_browsers,
        }


@dataclass
class Preview:
    """Vídeo já consultado, cujos bytes a página pede aos poucos enquanto toca."""

    ydl: YoutubeDL
    tracks: dict[str, dict]  # "video" e, quando vem separado, "audio"
    url: str = ""
    info: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.monotonic)
    uses_session: bool = False  # consultada com os cookies do navegador
    closed: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    only_session: bool = False


jobs: dict[str, Job] = {}
jobs_lock = threading.Lock()
previews: dict[str, Preview] = {}
previews_lock = threading.Lock()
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
    if has("format is not available", "only images are available", "no video formats found", "no formats found"):
        return f"O {site} não liberou as versões deste vídeo agora. Pode ser um bloqueio temporário: espere alguns minutos e tente de novo."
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


def video_filter(job: Job, limit_duration: bool = True):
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
        duration = info.get("duration") or 0
        if job.is_clip:
            if duration and job.start >= duration:
                raise UserError(f"O trecho começa depois do fim do vídeo, que tem {time_label(int(duration))}.")
            end = min(job.end or duration, duration or job.end or 0)
            job.clip_length = end - job.start if end else None
            if (job.clip_length or 0) > MAX_DURATION_S:
                raise UserError("Esse trecho passa do limite de 2 horas.")
        elif limit_duration and duration > MAX_DURATION_S:
            raise UserError("Esse vídeo passa do limite de 2 horas. Escolha um trecho menor.")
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


def preview_selector() -> str:
    """O menor arquivo que o navegador toca direto; som e imagem separados só se não houver junto."""
    web = "[protocol=https]"
    video = f"wv*{web}[height>=240]{H264}"
    audio = f"{web}[ext=m4a]"
    return (
        f"w{web}[height>=240]{H264}[format_id!=download]/w{web}[ext=mp4][format_id!=download]"
        f"/{video}+wa[format_note*=original]{audio}/{video}+wa{audio}/{video}/wa{audio}"
    )


def preview_tracks_from_formats(formats: list[dict]) -> list[dict]:
    """Aplica o seletor da prévia aos formatos já consultados, sem acessar o site de novo."""
    videos = [f for f in formats if f.get("vcodec") != "none"]
    audios = [f for f in formats if f.get("acodec") != "none"]
    try:
        with _SelectorYoutubeDL({"quiet": True, "no_warnings": True}) as chooser:
            chosen = list(chooser.build_format_selector(preview_selector())({
                "formats": formats,
                "has_merged_format": any(f in audios for f in videos),
                "incomplete_formats": not videos or not audios,
            }))
    except Exception as exc:
        # O programa atualiza o yt-dlp sozinho, e uma versão nova pode mudar como se escolhe o formato.
        raise PreviewUnsupported("o yt-dlp mudou a escolha de formatos") from exc
    tracks: list[dict] = []
    for fmt in chosen:
        tracks.extend(fmt.get("requested_formats") or [fmt])
    return tracks


def clip_options(job: Job) -> dict:
    """O ffmpeg lê direto do site só o trecho escolhido, sem baixar o vídeo inteiro."""
    output = ["-progress", str(job.folder / CLIP_PROGRESS_FILE)]
    # Sem recodificar, o corte só pode cair num quadro-chave, segundos antes ou depois do pedido.
    # A faixa de áudio do YouTube não tem quadros, e já é recodificada ao virar MP3.
    precise = job.format == "mp4" or site_name(job.url) != "YouTube"
    if precise:
        output += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
        output += ["-c:a", "aac", "-b:a", "192k"]
    source = ["-rw_timeout", "20000000", "-reconnect", "1"]
    if site_name(job.url) == "YouTube":
        # Num pedido único o YouTube entrega devagar; em blocos, como o yt-dlp já faz, não.
        source += ["-request_size", str(BLOCK_SIZE)]
    return {
        "download_ranges": download_range_func(None, [(job.start, job.end or float("inf"))]),
        "force_keyframes_at_cuts": precise,
        "external_downloader_args": {
            "ffmpeg_i": source,
            "ffmpeg_o": output,
        },
    }


def ydl_options(job: Job, profile: AccessProfile | None = None) -> dict:
    if profile is None:
        clients = YOUTUBE_CLIENTS[0] if site_name(job.url) == "YouTube" else None
        profile = AccessProfile("padrao", clients)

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

    clip_name = f" ({time_label(job.start)}-{time_label(job.end) if job.end else 'fim'})" if job.is_clip else ""
    options = {
        "outtmpl": str(job.folder / f"%(title).150B{clip_name}.%(ext)s"),
        "windowsfilenames": True,
        "noplaylist": True,
        "format": format_selector(job.url, job.format),
        "allowed_extractors": EXTRACTORS,
        "match_filter": video_filter(job),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 20,
        "cachedir": str(cache_dir()),
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "js_runtimes": {"deno": {"path": deno_path()}},
        "progress_hooks": [on_progress],
        "postprocessor_hooks": [on_postprocess],
    }
    if profile.clients:
        options["extractor_args"] = {"youtube": {"player_client": profile.clients}}
    if profile.cookiesfrombrowser:
        options["cookiesfrombrowser"] = profile.cookiesfrombrowser
    elif profile.cookiefile is not None:
        options["cookiefile"] = read_cookie_file(profile.cookiefile)
    if job.format == "mp3":
        options["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
        ]
    else:
        options["merge_output_format"] = "mp4"
        options["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}]
    if job.is_clip:
        options |= clip_options(job)
    return options


def known_info(url: str) -> dict | None:
    """O que a prévia já consultou desse vídeo, para não perguntar de novo ao site."""
    with previews_lock:
        for preview in reversed(previews.values()):
            if preview.url == url and time.monotonic() - preview.created_at < PREVIEW_REUSE_S:
                # Uma cópia sem as escolhas da prévia: o formato do download é escolhido de novo.
                return YoutubeDL.sanitize_info(preview.info, remove_private_keys=True)
    return None


def download(job: Job) -> None:
    """Baixa o vídeo; se o site recusar, tenta de novo com outro cliente ou sessão."""
    # Ao baixar só um trecho, o yt-dlp ignora a opção "ffmpeg_location" e só olha esta variável.
    FFmpegPostProcessor._ffmpeg_location.set(imageio_ffmpeg.get_ffmpeg_exe())
    known = None if job.only_session else known_info(job.url)
    profiles = access_profiles(job.url, job.only_session)
    attempts: list[tuple[AccessProfile, dict | None]] = [(profiles[0], known)] if known else []
    attempts += [(profile, None) for profile in profiles]
    meaningful_error: YoutubeDLError | None = None
    blocked = False
    for index, (profile, info) in enumerate(attempts):
        shutil.rmtree(job.folder, ignore_errors=True)
        job.folder.mkdir()
        job.status = "downloading"
        try:
            with YoutubeDL(ydl_options(job, profile)) as ydl:
                if info:
                    ydl.process_ie_result(info, download=True)
                else:
                    ydl.extract_info(job.url, download=True)
            remember_youtube_method(job.url, profile)
            return
        except YoutubeDLError as exc:
            message = str(exc)
            doubtful = blocked and is_only_unavailable(message)
            if not is_retryable(message) and not doubtful:
                raise
            if not is_cookie_error(message) and not doubtful:
                meaningful_error = exc
            blocked = blocked or is_refusal(message)
            if index == len(attempts) - 1:
                raise meaningful_error or exc
            log.warning(
                "Job %s: tentativa %d (%s) recusada; tentando de novo: %s",
                job.id, index + 1, profile.name, message.splitlines()[0][:200],
            )
            if RETRY_PAUSE_S:
                time.sleep(RETRY_PAUSE_S)


def open_preview(url: str, only_session: bool = False) -> tuple[Preview, dict]:
    """Consulta o vídeo e escolhe o que tocar, sem baixar nada."""
    job = Job("", url, "mp4", Path())
    profiles = access_profiles(url, only_session)
    meaningful_error: YoutubeDLError | None = None
    blocked = False
    unplayable = False
    for index, profile in enumerate(profiles):
        options = ydl_options(job, profile)
        # Vídeos longos podem: o limite vale para o trecho, que ainda vai ser escolhido.
        # Pede todos os formatos: um seletor que não casa vira "sem versão" em vez de "só imagens".
        options |= {"format": "all", "match_filter": video_filter(job, limit_duration=False)}
        ydl = None
        try:
            ydl = YoutubeDL(options)
            info = ydl.extract_info(url, download=False) or {}
            if "entries" in info:
                info = next((entry for entry in info["entries"] if entry), {})
            formats = info.get("formats") or []
            if not formats and info.get("url"):
                # Resposta já no formato escolhido (posts de mídia única, ou um teste).
                chosen = [info]
            else:
                if not formats:
                    raise UserError("Esse post não tem vídeo.")
                has_media = any(f.get("vcodec") != "none" or f.get("acodec") != "none" for f in formats)
                if not has_media:
                    raise DownloadError("Only images are available for download")
                chosen = preview_tracks_from_formats(formats)
                if not chosen:
                    unplayable = True
                    raise DownloadError("Requested format is not available")
            tracks = {"audio" if f.get("vcodec") == "none" else "video": f for f in chosen}
            # O formato pode ser listado e ainda assim o link devolver 403 (acontece no
            # formato 18 do tv_samsung em vídeos normais). Um pedido de 2 bytes confirma
            # que dá para tocar antes de fechar a prévia; se falhar, tenta o próximo cliente.
            for track in tracks.values():
                probe_track(ydl, track)
            uses_session = profile.cookiesfrombrowser is not None
            if uses_session and not browser_session_allowed():
                raise UserError("A permissão para usar os cookies do navegador foi desfeita.")
            remember_youtube_method(url, profile)
            return Preview(ydl, tracks, url, info, only_session=only_session, uses_session=uses_session), info
        except YoutubeDLError as exc:
            if ydl is not None:
                ydl.close()
            message = str(exc)
            doubtful = blocked and is_only_unavailable(message)
            if not is_retryable(message) and not doubtful:
                raise
            if not is_cookie_error(message) and not doubtful:
                meaningful_error = exc
            blocked = blocked or is_refusal(message)
            if index == len(profiles) - 1:
                error = meaningful_error or exc
                if unplayable and is_no_media_error(str(error)):
                    # Algum cliente listou formatos de verdade, só nenhum que o navegador toque.
                    raise DownloadError("Requested format is not available")
                raise error
            log.warning(
                "Prévia: tentativa %d (%s) recusada; tentando de novo: %s",
                index + 1, profile.name, message.splitlines()[0][:200],
            )
            if RETRY_PAUSE_S:
                time.sleep(RETRY_PAUSE_S)
        except Exception:
            if ydl is not None:
                ydl.close()
            raise
    raise AssertionError("inalcançável")


def probe_track(ydl: YoutubeDL, track: dict) -> None:
    """Confere começo, meio e fim do link: o googlevideo às vezes só libera parte dele."""
    exact = track.get("filesize")
    size = exact or track.get("filesize_approx")
    ranges = [(0, min(PREVIEW_CHUNK, size) - 1 if size else PREVIEW_CHUNK - 1)]
    if size and size > 1:
        middle = size // 2
        ranges.append((middle, min(middle + 4095, size - 1)))
        tail = max(0, size - 65536)
        ranges.append((tail, size - 1))

    def check(start: int, end: int) -> None:
        headers = {**(track.get("http_headers") or {}), "Range": f"bytes={start}-{end}"}
        try:
            with ydl.urlopen(Request(track["url"], headers=headers)) as remote:
                if remote.status != 206:
                    raise DownloadError(f"HTTP Error {remote.status}: preview track unavailable")
                remote.read(16)
        except HTTPError as exc:
            if exc.status == 416 and start > 0 and not exact:
                return  # o tamanho era estimado e passou do fim do arquivo: o link está bom
            raise DownloadError(f"HTTP Error {exc.status}: preview track unavailable") from exc
        except RequestError as exc:
            raise DownloadError(f"preview track unavailable: {exc}") from exc

    # Ao mesmo tempo: cada pedido abre uma conexão, e um depois do outro somaria as esperas.
    with ThreadPoolExecutor(len(ranges)) as pool:
        for result in [pool.submit(check, *span) for span in dict.fromkeys(ranges)]:
            result.result()


def read_media(preview: Preview, track: dict, start: int, end: int | None) -> Response:
    """Busca um pedaço da mídia no site, com os mesmos cookies e cabeçalhos da consulta."""
    last = start + PREVIEW_CHUNK - 1
    last = last if end is None else min(end, last)
    headers = {**(track.get("http_headers") or {}), "Range": f"bytes={start}-{last}"}
    content = content_range = None
    for attempt in range(2):
        try:
            with preview.lock:
                if preview.closed:
                    raise HTTPException(404, "Essa prévia foi encerrada.")
                with preview.ydl.urlopen(Request(track["url"], headers=headers)) as remote:
                    if remote.status == 416:
                        raise HTTPException(416, "O site não deixou carregar a prévia.")
                    if remote.status != 206:
                        raise RequestError(f"status inesperado do site: {remote.status}")
                    content = remote.read()
                    content_range = remote.headers["Content-Range"]
            break
        except HTTPError as exc:
            if exc.status == 416:
                raise HTTPException(416, "O site não deixou carregar a prévia.")
            error: Exception = exc
        except RequestError as exc:
            error = exc
        if attempt == 0:
            # Um 403 passageiro do googlevideo some quando o mesmo bloco é pedido de novo.
            if RETRY_PAUSE_S:
                time.sleep(RETRY_PAUSE_S / 2)
            continue
        log.warning("Prévia: %s", error)
        raise HTTPException(502, "O site não deixou carregar a prévia.")
    kind = "audio" if track.get("vcodec") == "none" else "video"
    return Response(content, 206, media_type=f"{kind}/mp4", headers={
        "Content-Range": content_range, "Accept-Ranges": "bytes", "Cache-Control": "no-store",
    })


def refresh_preview(preview: Preview) -> None:
    """Reconsulta o vídeo para trocar links que o googlevideo passou a recusar."""
    fresh, _ = open_preview(preview.url, preview.only_session)
    with preview.lock:
        if preview.closed:
            fresh.ydl.close()
            raise UserError("Essa prévia foi encerrada.")
        old = preview.ydl
        preview.ydl = fresh.ydl
        preview.uses_session = fresh.uses_session
        preview.tracks = fresh.tracks
        preview.info = fresh.info
        preview.created_at = time.monotonic()
    try:
        old.close()
    except Exception:
        log.debug("Prévia: falha ao fechar a consulta antiga", exc_info=True)


def close_previews(keep: int = 0) -> None:
    with previews_lock:
        old = [previews.pop(key) for key in list(previews)[: len(previews) - keep]]
    for preview in old:
        close_preview(preview)


def close_preview(preview: Preview) -> None:
    with preview.lock:
        preview.closed = True
        preview.ydl.close()


def close_session_previews() -> list[str]:
    """Encerra as prévias que carregam os cookies do navegador e devolve quais eram."""
    with previews_lock:
        ids = [key for key, preview in previews.items() if preview.uses_session]
        old = [previews.pop(key) for key in ids]
    for preview in old:
        close_preview(preview)
    return ids


def run_job(job: Job) -> None:
    try:
        download(job)
        if not job.title:
            raise UserError("Esse post não tem vídeo.")
        if job.is_clip and not job.clip_seconds():
            raise UserError("Não há nada nesse trecho. Confira se ele não passa do fim do vídeo.")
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
            job.ask_browsers = browsers_to_ask(str(exc), job.url)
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
        prune_players()
        executor = ThreadPoolExecutor(max_workers=2)
        threading.Thread(target=sweep, daemon=True).start()
        yield
        stop.set()
        executor.shutdown(cancel_futures=True)
        jobs.clear()
        close_previews()


app = FastAPI(title="Easy Downloader", lifespan=lifespan)
# Impede que outro site alcance a API local apontando um domínio para 127.0.0.1.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


class JobRequest(BaseModel):
    url: str = Field(max_length=2000)
    format: Literal["mp4", "mp3"]
    start: float = Field(0, ge=0, allow_inf_nan=False)
    end: float | None = Field(None, ge=0, allow_inf_nan=False)
    only_session: bool = False


class PreviewRequest(BaseModel):
    url: str = Field(max_length=2000)
    only_session: bool = False


class SessionPermission(BaseModel):
    allowed: bool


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
    if request.end is not None and request.end <= request.start:
        raise HTTPException(400, "O fim do trecho precisa vir depois do início.")
    with jobs_lock:
        if sum(j.finished_at is None for j in jobs.values()) >= MAX_ACTIVE_JOBS:
            raise HTTPException(429, "Há muitos downloads em andamento. Tente em alguns minutos.")
        job_id = uuid.uuid4().hex
        job = jobs[job_id] = Job(
            job_id, url, request.format, work_dir / job_id, request.start, request.end, request.only_session
        )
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


@app.get("/api/browser-session")
def read_permission() -> dict:
    return {"allowed": browser_session_allowed()}


@app.put("/api/browser-session")
def change_permission(permission: SessionPermission) -> dict:
    try:
        allow_browser_session(permission.allowed)
    except OSError:
        log.exception("Falha ao guardar a permissão")
        raise HTTPException(500, "Não foi possível guardar a sua resposta.")
    closed = [] if permission.allowed else close_session_previews()
    return read_permission() | {"closed_previews": closed}


@app.post("/api/previews", status_code=201)
def create_preview(request: PreviewRequest):
    try:
        url = normalize_url(request.url)
        preview, info = open_preview(url, request.only_session)
    except UserError as exc:
        raise HTTPException(400, str(exc))
    except PreviewUnsupported:
        log.exception("Prévia indisponível")
        return {"id": "", "duration": None, "tracks": []}
    except YoutubeDLError as exc:
        log.warning("Prévia: %s", exc)
        message = str(exc)
        if "format is not available" in message.lower() and not is_no_media_error(message):
            # O vídeo tem formatos, mas nenhum que o navegador toque; o download ainda funciona.
            return {"id": "", "duration": None, "tracks": []}
        return JSONResponse(status_code=502, content={
            "detail": friendly_error(message, url), "ask_browsers": browsers_to_ask(message, url),
        })
    preview_id = uuid.uuid4().hex
    with previews_lock:
        previews[preview_id] = preview
    close_previews(keep=MAX_PREVIEWS)
    return {"id": preview_id, "duration": info.get("duration"), "tracks": sorted(preview.tracks)}


@app.get("/api/previews/{preview_id}/{kind}")
def read_preview(preview_id: str, kind: str, range_header: str = Header("bytes=0-", alias="range")) -> Response:
    preview = previews.get(preview_id)
    if preview is None or kind not in preview.tracks:
        raise HTTPException(404, "Essa prévia expirou.")
    wanted = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header)
    if wanted is None:
        raise HTTPException(416, "Intervalo inválido.")
    start, end = int(wanted[1]), int(wanted[2]) if wanted[2] else None
    try:
        return read_media(preview, preview.tracks[kind], start, end)
    except HTTPException as exc:
        if exc.status_code != 502:
            raise
        first_error = exc
    # O link do googlevideo pode recusar um trecho mesmo com a consulta ainda válida.
    # Renova os links uma vez (outro cliente, se for preciso) e tenta o mesmo bloco de novo.
    try:
        refresh_preview(preview)
    except Exception as exc:
        log.warning("Prévia: não foi possível renovar os links: %s", exc)
        raise first_error
    track = preview.tracks.get(kind)
    if track is None:
        raise HTTPException(404, "Essa prévia expirou.")
    return read_media(preview, track, start, end)


app.mount("/", StaticFiles(directory=SITE_DIR, html=True), name="site")
