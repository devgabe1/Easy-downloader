import os
import re
import socket
import subprocess
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

from api import main

CANONICAL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"


@pytest.fixture
def client():
    with TestClient(main.app, base_url="http://localhost") as c:
        yield c


def wait(client, job_id):
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"done", "error"}:
            return job
        time.sleep(0.02)
    raise AssertionError("o job não terminou")


@pytest.mark.parametrize("url", [
    CANONICAL,
    "youtube.com/watch?v=jNQXAC9IVRw",
    "https://www.youtube.com/watch?v=jNQXAC9IVRw&list=PL123&t=3s",
    "https://youtu.be/jNQXAC9IVRw?si=abc",
    "https://m.youtube.com/shorts/jNQXAC9IVRw?feature=share",
    "  https://www.youtube.com/live/jNQXAC9IVRw  ",
])
def test_accepts_video_links(url):
    assert main.normalize_url(url) == CANONICAL


@pytest.mark.parametrize("url, expected", [
    ("https://www.tiktok.com/@a.b_c/video/6742501081818877190?lang=en", "https://www.tiktok.com/@a.b_c/video/6742501081818877190"),
    ("https://vm.tiktok.com/ZTR45GpSF/", "https://vm.tiktok.com/ZTR45GpSF/"),
    ("vt.tiktok.com/ZSe4FqkKd", "https://vt.tiktok.com/ZSe4FqkKd/"),
    ("https://tiktok.com/t/ZTRC5xgJp", "https://www.tiktok.com/t/ZTRC5xgJp/"),
    ("https://www.instagram.com/reel/Chunk8-jurw/?igsh=abc", "https://www.instagram.com/reel/Chunk8-jurw/"),
    ("https://www.instagram.com/reels/Cop84x6u7CP/", "https://www.instagram.com/reel/Cop84x6u7CP/"),
    ("https://instagram.com/marvelskies.fc/reel/CWqAgUZgCku/", "https://www.instagram.com/reel/CWqAgUZgCku/"),
    ("https://www.instagram.com/p/BQ0eAlwhDrw/", "https://www.instagram.com/p/BQ0eAlwhDrw/"),
])
def test_accepts_tiktok_and_instagram(url, expected):
    assert main.normalize_url(url) == expected


def test_tiktok_mp3_comes_from_the_video_itself():
    selector = main.format_selector("https://www.tiktok.com/@a/video/1", "mp3")
    assert "ba" not in selector.split("/")


def test_picks_first_video_of_a_post(tmp_path):
    job = main.Job("x", "https://www.instagram.com/p/BQ0eAlwhDrw/", "mp4", tmp_path)
    check = main.video_filter(job)
    first, second = {"id": "1", "title": "um", "formats": [{}]}, {"id": "2", "title": "dois", "formats": [{}]}
    item = {"playlist_autonumber": 1}
    assert check({"id": "post", "title": "post"}, incomplete=True) is None
    assert check({"id": "foto"} | item, incomplete=True)
    assert check(first | item, incomplete=True) is None
    assert check(first) is None
    assert check(second | item, incomplete=True)
    assert job.title == "um"


@pytest.mark.parametrize("url", [
    "",
    "https://www.tiktok.com/@alguem",
    "https://www.tiktok.com/@alguem/photo/6742501081818877190",
    "https://vm.tiktok.com/",
    "https://www.instagram.com/alguem/",
    "https://www.instagram.com/stories/alguem/123456789/",
    "https://www.instagram.com/share/reel/abcdefgh",
    "https://www.instagram.com/reels/audio/123456789/",
    "https://instagram.com.evil.com/reel/Chunk8-jurw/",
    "oi",
    "http://127.0.0.1/admin",
    "file:///C:/Windows/win.ini",
    "https://youtube.com.evil.com/watch?v=jNQXAC9IVRw",
    "https://youtube.com@evil.com/watch?v=jNQXAC9IVRw",
    "https://www.youtube.com/playlist?list=PL123",
    "https://www.youtube.com/watch?v=curto",
    "https://[quebrado",
])
def test_rejects_other_links(client, url):
    response = client.post("/api/jobs", json={"url": url, "format": "mp4"})
    assert response.status_code == 400
    assert isinstance(response.json()["detail"], str)


def test_rejects_unknown_format(client):
    assert client.post("/api/jobs", json={"url": CANONICAL, "format": "exe"}).status_code == 422


def test_rejects_foreign_host(client):
    assert client.get("/", headers={"host": "evil.com"}).status_code == 400


def test_unknown_job(client):
    assert client.get("/api/jobs/nada").status_code == 404


class FakeYDL:
    info = {"title": "Vídeo de teste", "duration": 19}

    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def extract_info(self, url, download):
        if self.options["match_filter"](self.info, incomplete=False):
            return
        path = self.options["outtmpl"].replace("%(title).150B", "Vídeo de teste")
        with open(path.replace("%(ext)s", "mp3"), "wb") as f:
            f.write(b"audio")


def test_job_lifecycle_and_expiry(client, monkeypatch):
    monkeypatch.setattr(main, "YoutubeDL", FakeYDL)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    job = wait(client, job_id)
    assert (job["status"], job["progress"]) == ("done", 100)

    response = client.get(f"/api/jobs/{job_id}/file")
    assert response.content == b"audio"
    assert "attachment" in response.headers["content-disposition"]

    folder = main.jobs[job_id].folder
    monkeypatch.setattr(main, "FILE_TTL_S", -1)
    main.remove_expired()
    assert not folder.exists()
    assert client.get(f"/api/jobs/{job_id}").status_code == 404


@pytest.mark.parametrize("info, message", [
    ({"title": "x", "duration": 7201}, "2 horas"),
    ({"title": "x", "live_status": "is_live"}, "ao vivo"),
])
def test_refuses_long_and_live(client, monkeypatch, info, message):
    monkeypatch.setattr(main, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(FakeYDL, "info", info)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp4"}).json()["id"]
    job = wait(client, job_id)
    assert job["status"] == "error" and message in job["error"]
    assert client.get(f"/api/jobs/{job_id}/file").status_code == 409


@pytest.mark.parametrize("seconds, label", [(5, "0m05s"), (65, "1m05s"), (3723, "1h02m03s"), (65.5, "1m05,5s"), (59.97, "1m00s")])
def test_time_label(seconds, label):
    assert main.time_label(seconds) == label


def make_job(folder, fmt="mp4", start=0, end=None, url=CANONICAL):
    return main.Job("x", url, fmt, folder, start, end)


@pytest.mark.parametrize("start, end, duration, length", [
    (10, 30, 100, 20),
    (10, None, 100, 90),
    (10, 500, 100, 90),
    (10, 30, None, 20),
    (10, None, None, None),
    (9000, 9060, 20000, 60),
])
def test_clip_length(tmp_path, start, end, duration, length):
    job = make_job(tmp_path, start=start, end=end)
    assert main.video_filter(job)({"id": "1", "title": "x", "duration": duration}) is None
    assert job.clip_length == length


@pytest.mark.parametrize("start, end, message", [(100, None, "1m40s"), (0, 7201, "2 horas")])
def test_refuses_bad_clips(tmp_path, start, end, message):
    job = make_job(tmp_path, start=start, end=end)
    with pytest.raises(main.UserError, match=message):
        main.video_filter(job)({"id": "1", "title": "x", "duration": 100 if start else 9000})


@pytest.mark.parametrize("clip", [
    {"start": 10, "end": 10}, {"start": 10, "end": 5}, {"end": 0}, {"start": -1}, {"start": "abc"},
])
def test_rejects_invalid_ranges(client, clip):
    response = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp4"} | clip)
    assert response.status_code in {400, 422}


def test_whole_video_does_not_use_ranges(tmp_path):
    assert "download_ranges" not in main.ydl_options(make_job(tmp_path))


def test_clip_progress_comes_from_ffmpeg(tmp_path):
    job = make_job(tmp_path, start=10, end=30)
    job.status, job.clip_length = "downloading", 20
    assert job.public()["progress"] == 0
    (tmp_path / main.CLIP_PROGRESS_FILE).write_text("out_time_us=N/A\nout_time_us=5000000\nout_time_us=10000000\n")
    assert job.public()["progress"] == 45


def test_empty_clip_is_an_error(client, monkeypatch):
    monkeypatch.setattr(main, "YoutubeDL", FakeYDL)
    request = {"url": CANONICAL, "format": "mp3", "start": 5, "end": 9}
    job = wait(client, client.post("/api/jobs", json=request).json()["id"])
    assert job["status"] == "error" and "trecho" in job["error"]


@pytest.fixture(scope="module")
def media_server(tmp_path_factory):
    """Serve vídeo e áudio separados, como o YouTube, com um quadro-chave só no começo."""
    folder = tmp_path_factory.mktemp("midia")
    ffmpeg = [main.imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi"]
    subprocess.run([*ffmpeg, "-i", "testsrc=d=20:s=160x120:r=10", "-c:v", "libx264", "-g", "999",
                    "-movflags", "+faststart", folder / "v.mp4"], check=True)
    subprocess.run([*ffmpeg, "-i", "sine=d=20", "-c:a", "aac", "-movflags", "+faststart", folder / "a.m4a"], check=True)
    app = Starlette(routes=[Mount("/", StaticFiles(directory=folder))])
    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    server.should_exit = True
    thread.join(10)


def media_duration(path):
    command = [main.imageio_ffmpeg.get_ffmpeg_exe(), "-i", path]
    text = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace").stderr
    hours, minutes, seconds = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text).groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


@pytest.mark.parametrize("fmt, start, end, expected", [
    ("mp4", 5, 8, 3), ("mp3", 5, 8, 3), ("mp4", 0, 4, 4), ("mp3", 15, None, 5), ("mp4", 18, 60, 2), ("mp4", 5.3, 7.8, 2.5),
])
def test_cuts_the_requested_range(client, monkeypatch, media_server, fmt, start, end, expected):
    class LocalYDL(main.YoutubeDL):
        def extract_info(self, url, download):
            return self.process_ie_result({
                "id": "1", "title": "Vídeo", "duration": 20, "extractor": "teste", "extractor_key": "Teste",
                "formats": [
                    {"format_id": "a", "url": f"{media_server}/a.m4a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2"},
                    {"format_id": "v", "url": f"{media_server}/v.mp4", "ext": "mp4", "vcodec": "avc1.64", "acodec": "none"},
                ],
            }, download=download)

    monkeypatch.setattr(main, "YoutubeDL", LocalYDL)
    request = {"url": CANONICAL, "format": fmt, "start": start, "end": end}
    job_id = client.post("/api/jobs", json=request).json()["id"]
    for _ in range(300):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"done", "error"}:
            break
        time.sleep(0.1)
    assert job["status"] == "done", job["error"]
    file = main.jobs[job_id].file
    assert file.name == f"Vídeo ({main.time_label(start)}-{main.time_label(end) if end else 'fim'}).{fmt}"
    assert media_duration(file) == pytest.approx(expected, abs=0.2)


def use_preview(monkeypatch, info):
    """Troca a consulta ao site por um vídeo de mentira; a escolha do formato continua a do yt-dlp."""
    class PreviewYDL(main.YoutubeDL):
        def extract_info(self, url, download):
            base = {"id": "1", "title": "Vídeo", "extractor": "teste", "extractor_key": "Teste"}
            return self.process_ie_result(base | info, download=download)

    monkeypatch.setattr(main, "YoutubeDL", PreviewYDL)


def test_preview_streams_small_pieces(client, monkeypatch, media_server):
    use_preview(monkeypatch, {"duration": 9000, "formats": [
        {"format_id": "a", "url": f"{media_server}/a.m4a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2"},
        {"format_id": "v", "url": f"{media_server}/v.mp4", "ext": "mp4", "vcodec": "avc1.64", "acodec": "none", "height": 360},
    ]})
    # O arquivo de teste está em http; em uso real só entra https.
    monkeypatch.setattr(main, "preview_selector", lambda: "v+a")
    monkeypatch.setattr(main, "PREVIEW_CHUNK", 100)
    preview = client.post("/api/previews", json={"url": CANONICAL}).json()
    assert preview["duration"] == 9000 and preview["tracks"] == ["audio", "video"]

    base = f"/api/previews/{preview['id']}"
    first = client.get(f"{base}/video", headers={"Range": "bytes=0-"})
    assert first.status_code == 206 and len(first.content) == 100
    assert first.headers["content-range"].startswith("bytes 0-99/")
    assert client.get(f"{base}/audio", headers={"Range": "bytes=10-19"}).headers["content-type"] == "audio/mp4"
    assert client.get(f"{base}/video", headers={"Range": "bytes=999999999-"}).status_code == 416
    assert client.get(f"{base}/video", headers={"Range": "linhas=1"}).status_code == 416
    assert client.get(f"{base}/outra").status_code == 404
    for _ in range(main.MAX_PREVIEWS):
        client.post("/api/previews", json={"url": CANONICAL})
    assert client.get(f"{base}/video").status_code == 404


def fmt(format_id, ext="mp4", **extra):
    return {"format_id": format_id, "url": f"https://exemplo.test/{format_id}", "ext": ext} | extra


SEPARATE = [
    fmt("a", "m4a", vcodec="none", acodec="mp4a.40.2"),
    fmt("144", vcodec="avc1.4d", acodec="none", height=144, width=256),
    fmt("360", vcodec="avc1.4d", acodec="none", height=360, width=640),
    fmt("1080", vcodec="avc1.4d", acodec="none", height=1080, width=1920),
]


@pytest.mark.parametrize("formats, expected", [
    (SEPARATE + [fmt("18", vcodec="avc1.42", acodec="mp4a.40.2", height=360, width=640)], {"video": "18"}),
    (SEPARATE, {"video": "360", "audio": "a"}),
    (SEPARATE[:1], {"audio": "a"}),
    ([fmt("download", vcodec="h264", acodec="aac", height=500), fmt("limpo", vcodec="h264", acodec="aac", height=900)],
     {"video": "limpo"}),
    ([fmt("0")], {"video": "0"}),
])
def test_preview_format(monkeypatch, formats, expected):
    use_preview(monkeypatch, {"formats": formats})
    preview, _ = main.open_preview(CANONICAL)
    assert {kind: track["format_id"] for kind, track in preview.tracks.items()} == expected


class CountingYDL(FakeYDL):
    """Conta quantas vezes o site é consultado."""
    info = {"id": "1", "title": "Vídeo de teste", "duration": 19, "url": "https://exemplo.test/v"}
    asked: list
    expired = False
    sanitize_info = staticmethod(main.YoutubeDL.sanitize_info)

    def extract_info(self, url, download):
        self.asked.append(url)
        return super().extract_info(url, download) if download else dict(self.info)

    def process_ie_result(self, info, download):
        if self.expired:
            raise main.DownloadError("HTTP Error 410: Gone")
        assert info["title"] == "Vídeo de teste"
        super().extract_info(None, download)

    def close(self):
        pass


@pytest.mark.parametrize("expired, too_old, queries", [(False, False, 1), (True, False, 2), (False, True, 2)])
def test_download_reuses_the_preview_query(client, monkeypatch, expired, too_old, queries):
    monkeypatch.setattr(CountingYDL, "asked", [], raising=False)
    monkeypatch.setattr(CountingYDL, "expired", expired)
    monkeypatch.setattr(main, "YoutubeDL", CountingYDL)
    if too_old:
        monkeypatch.setattr(main, "PREVIEW_REUSE_S", -1)
    assert client.post("/api/previews", json={"url": CANONICAL}).status_code == 201
    job_id = client.post("/api/jobs", json={"url": "https://youtu.be/jNQXAC9IVRw", "format": "mp3"}).json()["id"]
    assert wait(client, job_id)["status"] == "done"
    assert len(CountingYDL.asked) == queries


def test_video_without_playable_preview(client, monkeypatch):
    monkeypatch.setattr(main, "open_preview", lambda url: (_ for _ in ()).throw(
        main.DownloadError("Requested format is not available")))
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201 and response.json()["tracks"] == []


def test_preview_errors(client, monkeypatch):
    assert client.post("/api/previews", json={"url": "https://evil.com/x"}).status_code == 400

    class Blocked(FakeYDL):
        def extract_info(self, url, download):
            raise main.DownloadError("Sign in to confirm you're not a bot")

        def close(self):
            pass

    monkeypatch.setattr(main, "YoutubeDL", Blocked)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 502 and "bloqueou" in response.json()["detail"]


def test_queue_limit(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_ACTIVE_JOBS", 0)
    assert client.post("/api/jobs", json={"url": CANONICAL, "format": "mp4"}).status_code == 429


def test_removes_only_abandoned_folders(tmp_path):
    old, active, other = (tmp_path / n for n in ("easy_downloader_a", "easy_downloader_b", "outra"))
    for folder in (old, active, other):
        folder.mkdir()
    (old / "video.mp4").write_bytes(b"x")
    past = time.time() - main.STALE_DIR_S - 1
    os.utime(old, (past, past))
    os.utime(other, (past, past))
    main.remove_leftovers(tmp_path)
    assert not old.exists() and active.exists() and other.exists()


@pytest.mark.parametrize("message, failures, status, attempts", [
    ("HTTP Error 403: Forbidden", 1, "done", 2),
    ("HTTP Error 403: Forbidden", 99, "error", 3),
    ("ERROR: ffmpeg exited with code 1", 1, "done", 2),
    ("Video unavailable", 99, "error", 1),
])
def test_retries_only_refused_downloads(client, monkeypatch, message, failures, status, attempts):
    calls = []

    class Flaky(FakeYDL):
        def extract_info(self, url, download):
            calls.append(self.options["extractor_args"]["youtube"]["player_client"])
            if len(calls) <= failures:
                raise main.DownloadError(message)
            return super().extract_info(url, download)

    monkeypatch.setattr(main, "YoutubeDL", Flaky)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    assert wait(client, job_id)["status"] == status
    assert len(calls) == attempts
    assert "-visionos" in calls[0]
