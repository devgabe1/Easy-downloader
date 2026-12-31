import os
import re
import socket
import subprocess
import sys
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
from yt_dlp.cookies import CookieLoadError

from api import main

CANONICAL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
REAL_PROBE_TRACK = main.probe_track


@pytest.fixture
def client():
    with TestClient(main.app, base_url="http://localhost") as c:
        yield c


@pytest.fixture(autouse=True)
def isolated_access(monkeypatch, tmp_path):
    """Sem navegadores nem cookies de verdade: cada teste decide o que simular."""
    monkeypatch.setenv("EASYDL_NO_BROWSER_COOKIES", "1")
    monkeypatch.delenv("EASYDL_COOKIES", raising=False)
    monkeypatch.delenv("EASYDL_COOKIES_FROM_BROWSER", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setattr(main, "RETRY_PAUSE_S", 0)
    monkeypatch.setattr(main, "probe_track", lambda ydl, track: None)
    monkeypatch.setattr(main, "last_youtube_method", None)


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

    def close(self):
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


def test_preview_skips_storyboards_and_tries_the_next_client(client, monkeypatch):
    calls = []

    class StoryThenMedia(FakeYDL):
        def extract_info(self, url, download):
            calls.append(self.options["extractor_args"]["youtube"]["player_client"])
            if len(calls) == 1:
                return {"id": "1", "title": "Vídeo", "duration": 20, "formats": [
                    {"format_id": "sb0", "url": "https://exemplo.test/sb", "ext": "mhtml",
                     "protocol": "mhtml", "vcodec": "none", "acodec": "none", "format_note": "storyboard"},
                ]}
            formats = [
                {"format_id": "v", "url": "https://exemplo.test/v.mp4", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1.64", "acodec": "none", "height": 360},
                {"format_id": "a", "url": "https://exemplo.test/a.m4a", "ext": "m4a", "protocol": "https",
                 "vcodec": "none", "acodec": "mp4a.40.2"},
            ]
            return {"id": "1", "title": "Vídeo", "duration": 20, "formats": formats}

    monkeypatch.setattr(main, "YoutubeDL", StoryThenMedia)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201
    assert response.json()["tracks"] == ["audio", "video"]
    assert len(calls) == 2 and calls[0] != calls[1]
    assert main.last_youtube_method.clients == main.YOUTUBE_CLIENTS[1]


def test_preview_only_storyboards_is_reported_as_a_temporary_block(client, monkeypatch):
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",)])
    calls = []

    class OnlyStoryboards(FakeYDL):
        def extract_info(self, url, download):
            calls.append(url)
            return {"id": "1", "title": "Vídeo", "duration": 20, "formats": [
                {"format_id": "sb0", "url": "https://exemplo.test/sb", "ext": "mhtml",
                 "protocol": "mhtml", "vcodec": "none", "acodec": "none", "format_note": "storyboard"},
            ]}

    monkeypatch.setattr(main, "YoutubeDL", OnlyStoryboards)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 502
    assert "não liberou" in response.json()["detail"]
    assert "não está disponível" not in response.json()["detail"]
    assert response.json()["ask_browsers"] == ["Firefox"]
    assert len(calls) == len(main.YOUTUBE_CLIENTS)
    assert main.last_youtube_method is None


def test_preview_with_real_but_unplayable_formats_still_offers_manual_times(client, monkeypatch):
    calls = []

    class OnlyHls(FakeYDL):
        def extract_info(self, url, download):
            calls.append(url)
            return {"id": "1", "title": "Vídeo", "duration": 20, "formats": [
                {"format_id": "hls", "url": "https://exemplo.test/master.m3u8", "ext": "mp4",
                 "protocol": "m3u8_native", "vcodec": "avc1.64", "acodec": "mp4a.40.2", "height": 360},
            ]}

    monkeypatch.setattr(main, "YoutubeDL", OnlyHls)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201 and response.json()["tracks"] == []
    assert len(calls) == len(main.YOUTUBE_CLIENTS)
    assert main.last_youtube_method is None


def test_preview_unplayable_formats_win_over_later_storyboards(client, monkeypatch):
    calls = []

    class HlsThenStoryboards(FakeYDL):
        def extract_info(self, url, download):
            calls.append(url)
            hls = {"format_id": "hls", "url": "https://exemplo.test/master.m3u8", "ext": "mp4",
                   "protocol": "m3u8_native", "vcodec": "avc1.64", "acodec": "mp4a.40.2", "height": 360}
            storyboard = {"format_id": "sb0", "url": "https://exemplo.test/sb", "ext": "mhtml",
                          "protocol": "mhtml", "vcodec": "none", "acodec": "none"}
            return {"id": "1", "title": "Vídeo", "duration": 20, "formats": [hls if len(calls) == 1 else storyboard]}

    monkeypatch.setattr(main, "YoutubeDL", HlsThenStoryboards)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201 and response.json()["tracks"] == []


def test_preview_survives_a_change_in_ytdlp_format_selection(client, monkeypatch):
    """O yt-dlp é atualizado sozinho: a prévia pode faltar, mas os tempos escritos continuam valendo."""
    calls = []

    class Media(FakeYDL):
        def extract_info(self, url, download):
            calls.append(url)
            return {"id": "1", "title": "Vídeo", "duration": 20, "formats": [
                {"format_id": "v", "url": "https://exemplo.test/v.mp4", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1.64", "acodec": "mp4a.40.2", "height": 360}]}

    monkeypatch.setattr(main, "YoutubeDL", Media)
    monkeypatch.delattr(main._SelectorYoutubeDL, "build_format_selector")
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201 and response.json()["tracks"] == []
    assert len(calls) == 1


@pytest.mark.parametrize("message", [
    "ERROR: [youtube] x: Requested format is not available. Use --list-formats",
    "Only images are available for download",
    "ERROR: [youtube] x: No video formats found",
])
def test_unreleased_formats_are_not_reported_as_a_removed_video(message):
    text = main.friendly_error(message, CANONICAL)
    assert "não liberou" in text
    assert "não está disponível" not in text


def test_download_with_only_unreleased_formats_explains_and_asks_for_session(client, monkeypatch):
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",)])

    class NoFormats(FakeYDL):
        def extract_info(self, url, download):
            raise main.DownloadError("ERROR: [youtube] x: Requested format is not available. Use --list-formats")

    monkeypatch.setattr(main, "YoutubeDL", NoFormats)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    job = wait(client, job_id)
    assert job["status"] == "error"
    assert "não liberou" in job["error"] and "não está disponível" not in job["error"]
    assert job["ask_browsers"] == ["Firefox"]


def test_probe_track_checks_start_middle_and_end_with_track_headers(monkeypatch):
    monkeypatch.setattr(main, "probe_track", REAL_PROBE_TRACK)
    requests = []

    class Response206:
        status = 206

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, size=-1):
            return b"ab"[:size]

    class VDL:
        def urlopen(self, request):
            requests.append(request)
            return Response206()

    main.probe_track(VDL(), {"url": "https://exemplo.test/v", "http_headers": {"User-Agent": "teste"},
                             "filesize": 10_000_000})
    assert {request.headers["Range"] for request in requests} == {
        f"bytes=0-{main.PREVIEW_CHUNK - 1}",
        "bytes=5000000-5004095",
        "bytes=9934464-9999999",
    }
    assert len(requests) == 3
    assert all(request.headers["User-Agent"] == "teste" for request in requests)


@pytest.mark.parametrize("status", [200, 403])
def test_probe_track_rejects_other_status_codes(monkeypatch, status):
    monkeypatch.setattr(main, "probe_track", REAL_PROBE_TRACK)
    class ResponseStatus:
        def __init__(self):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, size=-1):
            return b""

    class VDL:
        def urlopen(self, request):
            return ResponseStatus()

    with pytest.raises(main.DownloadError, match="preview track unavailable"):
        main.probe_track(VDL(), {"url": "https://exemplo.test/v"})


def test_probe_track_turns_http_error_into_download_error(monkeypatch):
    monkeypatch.setattr(main, "probe_track", REAL_PROBE_TRACK)
    from types import SimpleNamespace

    from yt_dlp.networking.exceptions import HTTPError

    class VDL:
        def urlopen(self, request):
            raise HTTPError(SimpleNamespace(status=403, reason="Forbidden"))

    with pytest.raises(main.DownloadError, match="HTTP Error 403"):
        main.probe_track(VDL(), {"url": "https://exemplo.test/v"})


def test_probe_track_rejects_a_link_that_only_serves_the_beginning(monkeypatch):
    monkeypatch.setattr(main, "probe_track", REAL_PROBE_TRACK)
    from types import SimpleNamespace

    from yt_dlp.networking.exceptions import HTTPError

    class PartialYDL:
        calls = 0

        def urlopen(self, request):
            self.calls += 1
            if self.calls > 1:
                raise HTTPError(SimpleNamespace(status=403, reason="Forbidden"))
            return _ChunkResponse()

    with pytest.raises(main.DownloadError, match="HTTP Error 403"):
        main.probe_track(PartialYDL(), {"url": "https://exemplo.test/v", "filesize": 10_000_000})


def test_preview_retries_when_track_link_is_forbidden(client, monkeypatch):
    calls, probes = [], []

    class AnyProfile(FakeYDL):
        def extract_info(self, url, download):
            calls.append(self.options["extractor_args"]["youtube"]["player_client"])
            formats = [
                {"format_id": "v", "url": "https://exemplo.test/v.mp4", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1.64", "acodec": "none", "height": 360},
                {"format_id": "a", "url": "https://exemplo.test/a.m4a", "ext": "m4a", "protocol": "https",
                 "vcodec": "none", "acodec": "mp4a.40.2"},
            ]
            return {"id": "1", "title": "Vídeo", "duration": 20,
                    "formats": formats, "requested_formats": formats}

    def probe_forbidden_once(ydl, track):
        probes.append(track["format_id"])
        if len(probes) == 1:
            raise main.DownloadError("HTTP Error 403: preview track unavailable")

    monkeypatch.setattr(main, "YoutubeDL", AnyProfile)
    monkeypatch.setattr(main, "probe_track", probe_forbidden_once)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201
    assert response.json()["tracks"] == ["audio", "video"]
    assert len(calls) == 2 and calls[0] != calls[1]
    assert probes == ["v", "v", "a"]


class _ChunkResponse:
    status = 206
    headers = {"Content-Range": "bytes 0-1/10"}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, size=-1):
        return b"ab"


def test_read_media_retries_once_after_a_refused_chunk():
    from types import SimpleNamespace

    from yt_dlp.networking.exceptions import HTTPError

    class FlakyYDL:
        calls = 0

        def urlopen(self, request):
            self.calls += 1
            if self.calls == 1:
                raise HTTPError(SimpleNamespace(status=403, reason="Forbidden"))
            return _ChunkResponse()

    ydl = FlakyYDL()
    preview = main.Preview(ydl, {})
    track = {"url": "https://exemplo.test/a.m4a", "vcodec": "none", "http_headers": {"X": "y"}}
    response = main.read_media(preview, track, 0, 1)
    assert response.status_code == 206 and response.body == b"ab"
    assert ydl.calls == 2


def test_read_media_gives_up_after_two_refusals():
    from types import SimpleNamespace

    from yt_dlp.networking.exceptions import HTTPError

    class RefusingYDL:
        calls = 0

        def urlopen(self, request):
            self.calls += 1
            raise HTTPError(SimpleNamespace(status=403, reason="Forbidden"))

    ydl = RefusingYDL()
    preview = main.Preview(ydl, {})
    track = {"url": "https://exemplo.test/a.m4a", "vcodec": "none"}
    with pytest.raises(main.HTTPException) as caught:
        main.read_media(preview, track, 0, 1)
    assert caught.value.status_code == 502
    assert ydl.calls == 2


def test_refresh_preview_swaps_links_and_closes_the_old_query(monkeypatch):
    class YDL:
        def __init__(self, name):
            self.name = name
            self.closed = False

        def close(self):
            self.closed = True

    old_ydl, new_ydl = YDL("old"), YDL("new")
    old = main.Preview(old_ydl, {"video": {"format_id": "old"}}, "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                       {"title": "antigo"}, only_session=True)
    fresh = main.Preview(new_ydl, {"video": {"format_id": "new"}, "audio": {"format_id": "a"}},
                         old.url, {"title": "novo"})
    seen = []

    monkeypatch.setattr(main, "open_preview", lambda url, only_session: (seen.append((url, only_session)) or (fresh, fresh.info)))
    main.refresh_preview(old)
    assert seen == [(old.url, True)]
    assert old.ydl is new_ydl and old.info == {"title": "novo"}
    assert set(old.tracks) == {"video", "audio"}
    assert old_ydl.closed and not new_ydl.closed


def test_read_preview_renews_links_after_a_refused_chunk(client, monkeypatch):
    preview = main.Preview(object(), {"video": {"format_id": "v"}}, CANONICAL)
    main.previews["pid"] = preview
    replies = iter([main.HTTPException(502, "recusado"), main.Response(b"abc", 206,
                    media_type="video/mp4", headers={"Content-Range": "bytes 0-2/10"})])
    calls, refreshed = [], []

    def fake_read_media(p, track, start, end):
        calls.append((track["format_id"], start, end))
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def fake_refresh(p):
        refreshed.append(p)
        p.tracks = {"video": {"format_id": "novo"}}

    monkeypatch.setattr(main, "read_media", fake_read_media)
    monkeypatch.setattr(main, "refresh_preview", fake_refresh)
    try:
        response = client.get("/api/previews/pid/video", headers={"Range": "bytes=0-2"})
    finally:
        main.previews.pop("pid", None)
    assert response.status_code == 206 and response.content == b"abc"
    assert calls == [("v", 0, 2), ("novo", 0, 2)]
    assert refreshed == [preview]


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
    monkeypatch.setattr(main, "open_preview", lambda url, only_session: (_ for _ in ()).throw(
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
    ("HTTP Error 403: Forbidden", 99, "error", len(main.YOUTUBE_CLIENTS)),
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


def test_youtube_profiles_use_different_clients():
    profiles = main.access_profiles(CANONICAL)
    assert len(profiles) == len(main.YOUTUBE_CLIENTS)
    seen = {tuple(profile.clients) for profile in profiles}
    assert len(seen) == len(profiles)
    assert all(profile.cookiesfrombrowser is None for profile in profiles)


def test_other_sites_keep_plain_retries(monkeypatch):
    profiles = main.access_profiles("https://www.tiktok.com/@a/video/1")
    assert len(profiles) == 3
    assert all(profile.clients is None and profile.cookiesfrombrowser is None for profile in profiles)


def allow_browser(monkeypatch, sources=(("firefox",),)):
    monkeypatch.setattr(main, "browser_session_allowed", lambda: True)
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: list(sources))


def test_cookie_memory_tries_first_client_then_goes_straight_to_cookies(monkeypatch):
    allow_browser(monkeypatch)
    session = main.AccessProfile("sessao-firefox", main.YOUTUBE_COOKIE_CLIENTS, ("firefox",))
    monkeypatch.setattr(main, "last_youtube_method", session)
    profiles = main.access_profiles(CANONICAL)
    assert profiles[0].name == "youtube-1" and profiles[0].clients == main.YOUTUBE_CLIENTS[0]
    assert profiles[1] == session
    assert [p.name for p in profiles[2:]] == [f"youtube-{i}" for i in range(2, len(main.YOUTUBE_CLIENTS) + 1)]
    anonymous = [p for p in profiles if p.name.startswith("youtube-")]
    assert [p.clients for p in anonymous] == main.YOUTUBE_CLIENTS


def test_anonymous_memory_keeps_the_normal_ladder(monkeypatch):
    allow_browser(monkeypatch)
    monkeypatch.setattr(main, "last_youtube_method",
                        main.AccessProfile("youtube-2", main.YOUTUBE_CLIENTS[1]))
    names = [p.name for p in main.access_profiles(CANONICAL)]
    assert names == [f"youtube-{i}" for i in range(1, len(main.YOUTUBE_CLIENTS) + 1)] + ["sessao-firefox"]


def test_cookie_memory_is_ignored_without_permission(monkeypatch):
    allow_browser(monkeypatch)
    monkeypatch.setattr(main, "browser_session_allowed", lambda: False)
    monkeypatch.setattr(main, "last_youtube_method",
                        main.AccessProfile("sessao-firefox", main.YOUTUBE_COOKIE_CLIENTS, ("firefox",)))
    profiles = main.access_profiles(CANONICAL)
    assert [p.name for p in profiles] == [f"youtube-{i}" for i in range(1, len(main.YOUTUBE_CLIENTS) + 1)]
    forbidden = [p.name for p in profiles if p.cookiesfrombrowser]
    assert forbidden == []


def test_cookie_memory_with_only_session_still_returns_sessions(monkeypatch):
    allow_browser(monkeypatch)
    monkeypatch.setattr(main, "last_youtube_method",
                        main.AccessProfile("sessao-firefox", main.YOUTUBE_COOKIE_CLIENTS, ("firefox",)))
    profiles = main.access_profiles(CANONICAL, only_session=True)
    assert [p.name for p in profiles] == ["sessao-firefox"]


def test_cookie_memory_uses_the_first_session_when_remembered_browser_is_gone(monkeypatch):
    allow_browser(monkeypatch, sources=(("chrome", "Default"),))
    monkeypatch.setattr(main, "last_youtube_method",
                        main.AccessProfile("sessao-firefox", main.YOUTUBE_COOKIE_CLIENTS, ("firefox",)))
    profiles = main.access_profiles(CANONICAL)
    assert profiles[0].name == "youtube-1"
    assert profiles[1] == main.AccessProfile("sessao-chrome", main.YOUTUBE_COOKIE_CLIENTS, ("chrome", "Default"))


def test_cookie_file_memory_is_not_duplicated(monkeypatch, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("EASYDL_COOKIES", str(cookies))
    monkeypatch.setattr(main, "last_youtube_method",
                        main.AccessProfile("arquivo-cookies", main.YOUTUBE_COOKIE_CLIENTS, cookiefile=cookies))
    names = [p.name for p in main.access_profiles(CANONICAL)]
    assert names == ["arquivo-cookies"] + [f"youtube-{i}" for i in range(1, len(main.YOUTUBE_CLIENTS) + 1)]


def test_preview_records_the_anonymous_method_that_worked(client, monkeypatch):
    class PreviewYDL(FakeYDL):
        def extract_info(self, url, download):
            formats = [
                {"format_id": "v", "url": "https://exemplo.test/v.mp4", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1.64", "acodec": "none", "height": 360},
                {"format_id": "a", "url": "https://exemplo.test/a.m4a", "ext": "m4a", "protocol": "https",
                 "vcodec": "none", "acodec": "mp4a.40.2"},
            ]
            return {"id": "1", "title": "Vídeo", "duration": 20,
                    "formats": formats, "requested_formats": formats}

    monkeypatch.setattr(main, "YoutubeDL", PreviewYDL)
    assert main.last_youtube_method is None
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201
    assert main.last_youtube_method == main.AccessProfile("youtube-1", main.YOUTUBE_CLIENTS[0])
    main.remember_youtube_method("https://www.tiktok.com/@a/video/1", main.AccessProfile("padrao"))
    assert main.last_youtube_method.name == "youtube-1"


def test_download_after_cookie_success_tries_first_client_then_cookies(client, monkeypatch):
    allow_browser(monkeypatch)
    session = main.AccessProfile("sessao-firefox", main.YOUTUBE_COOKIE_CLIENTS, ("firefox",))
    monkeypatch.setattr(main, "last_youtube_method", session)
    calls = []

    class CookieWins(FakeYDL):
        def extract_info(self, url, download):
            cookies = self.options.get("cookiesfrombrowser")
            calls.append((self.options["extractor_args"]["youtube"]["player_client"], cookies))
            if cookies is None:
                raise main.DownloadError("ERROR: [youtube] x: Sign in to confirm you're not a bot")
            return super().extract_info(url, download)

    monkeypatch.setattr(main, "YoutubeDL", CookieWins)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    assert wait(client, job_id)["status"] == "done"
    assert calls == [
        (main.YOUTUBE_CLIENTS[0], None),
        (main.YOUTUBE_COOKIE_CLIENTS, ("firefox",)),
    ]
    assert main.last_youtube_method == session


def test_preview_after_cookie_success_tries_first_client_then_cookies(client, monkeypatch):
    allow_browser(monkeypatch)
    session = main.AccessProfile("sessao-firefox", main.YOUTUBE_COOKIE_CLIENTS, ("firefox",))
    monkeypatch.setattr(main, "last_youtube_method", session)
    calls = []

    class PreviewCookieWins(FakeYDL):
        def extract_info(self, url, download):
            cookies = self.options.get("cookiesfrombrowser")
            calls.append((self.options["extractor_args"]["youtube"]["player_client"], cookies))
            if cookies is None:
                raise main.DownloadError("ERROR: [youtube] x: Sign in to confirm you're not a bot")
            formats = [
                {"format_id": "v", "url": "https://exemplo.test/v.mp4", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1.64", "acodec": "none", "height": 360},
                {"format_id": "a", "url": "https://exemplo.test/a.m4a", "ext": "m4a", "protocol": "https",
                 "vcodec": "none", "acodec": "mp4a.40.2"},
            ]
            return {"id": "1", "title": "Vídeo", "duration": 20,
                    "formats": formats, "requested_formats": formats}

    monkeypatch.setattr(main, "YoutubeDL", PreviewCookieWins)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201
    assert response.json()["tracks"] == ["audio", "video"]
    assert calls == [
        (main.YOUTUBE_CLIENTS[0], None),
        (main.YOUTUBE_COOKIE_CLIENTS, ("firefox",)),
    ]
    assert main.last_youtube_method == session


def test_download_retries_bot_check_with_another_client(client, monkeypatch):
    calls = []

    class BotThenOk(FakeYDL):
        def extract_info(self, url, download):
            calls.append(self.options["extractor_args"]["youtube"]["player_client"])
            if len(calls) == 1:
                raise main.DownloadError(
                    "ERROR: [youtube] x: Sign in to confirm you're not a bot. Use --cookies-from-browser"
                )
            return super().extract_info(url, download)

    monkeypatch.setattr(main, "YoutubeDL", BotThenOk)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    assert wait(client, job_id)["status"] == "done"
    assert len(calls) == 2 and calls[0] != calls[1]


def test_preview_retries_bot_check_with_another_client(client, monkeypatch):
    calls = []

    class BotThenPreview(FakeYDL):
        def extract_info(self, url, download):
            calls.append(self.options["extractor_args"]["youtube"]["player_client"])
            if len(calls) == 1:
                raise main.DownloadError("ERROR: [youtube] x: Sign in to confirm you're not a bot")
            formats = [
                {"format_id": "v", "url": "https://exemplo.test/v.mp4", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1.64", "acodec": "none", "height": 360},
                {"format_id": "a", "url": "https://exemplo.test/a.m4a", "ext": "m4a", "protocol": "https",
                 "vcodec": "none", "acodec": "mp4a.40.2"},
            ]
            return {"id": "1", "title": "Vídeo", "duration": 20,
                    "formats": formats, "requested_formats": formats}

    monkeypatch.setattr(main, "YoutubeDL", BotThenPreview)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 201
    assert response.json()["tracks"] == ["audio", "video"]
    assert len(calls) == 2 and calls[0] != calls[1]


@pytest.mark.parametrize("message", [
    "ERROR: [youtube] x: Video unavailable",
    "ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate for some users.",
])
def test_preview_does_not_retry_permanent_errors(client, monkeypatch, message):
    calls = []

    class Gone(FakeYDL):
        def extract_info(self, url, download):
            calls.append(url)
            raise main.DownloadError(message)

    monkeypatch.setattr(main, "YoutubeDL", Gone)
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 502
    assert len(calls) == 1


def test_cookie_file_from_env_is_used_on_youtube_only(tmp_path, monkeypatch):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("EASYDL_COOKIES", str(cookies))
    profiles = main.access_profiles(CANONICAL)
    assert profiles[0].name == "arquivo-cookies" and profiles[0].cookiefile == cookies
    options = main.ydl_options(make_job(tmp_path), profiles[0])
    assert options["cookiefile"].read() == cookies.read_text(encoding="utf-8")
    assert "cookiesfrombrowser" not in options
    assert len(profiles) == len(main.YOUTUBE_CLIENTS) + 1
    # As tentativas anônimas seguintes não herdam um cookies.txt possivelmente quebrado.
    assert "cookiefile" not in main.ydl_options(make_job(tmp_path), profiles[1])

    tiktok = make_job(tmp_path, url="https://www.tiktok.com/@a/video/1")
    assert "cookiefile" not in main.ydl_options(tiktok)
    assert all(profile.cookiefile is None and profile.cookiesfrombrowser is None
               for profile in main.access_profiles(tiktok.url))


def test_broken_cookie_file_does_not_hide_browser_fallback(monkeypatch, tmp_path):
    main.allow_browser_session(True)
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("formato errado", encoding="utf-8")
    monkeypatch.setenv("EASYDL_COOKIES", str(cookies))
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",)])
    profiles = main.access_profiles(CANONICAL)
    assert profiles[0].cookiefile == cookies
    assert profiles[-1].cookiesfrombrowser == ("firefox",)
    assert len(profiles) == 1 + len(main.YOUTUBE_CLIENTS) + 1


def test_invalid_cookie_file_is_skipped(client, monkeypatch, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("formato errado", encoding="utf-8")
    monkeypatch.setenv("EASYDL_COOKIES", str(cookies))
    calls = []

    class CookieAware(FakeYDL):
        def __init__(self, options):
            if options.get("cookiefile"):
                raise CookieLoadError("failed to load cookies")
            super().__init__(options)

        def extract_info(self, url, download):
            calls.append(url)
            return super().extract_info(url, download)

    monkeypatch.setattr(main, "YoutubeDL", CookieAware)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    assert wait(client, job_id)["status"] == "done"
    assert len(calls) == 1


def test_cookie_file_is_never_rewritten(tmp_path):
    cookies = tmp_path / "cookies.txt"
    original = "# Netscape HTTP Cookie File\n# minha anotação\n.youtube.com\tTRUE\t/\tTRUE\t4102444800\tteste\tvalor\n"
    cookies.write_text(original, encoding="utf-8")
    before = cookies.stat().st_mtime_ns
    profile = main.AccessProfile("arquivo-cookies", main.YOUTUBE_COOKIE_CLIENTS, cookiefile=cookies)
    with main.YoutubeDL(main.ydl_options(make_job(tmp_path), profile)) as ydl:
        assert [(c.name, c.value) for c in ydl.cookiejar] == [("teste", "valor")]
    assert cookies.read_text(encoding="utf-8") == original
    assert cookies.stat().st_mtime_ns == before


def test_missing_cookie_file_is_a_cookie_error(tmp_path):
    with pytest.raises(CookieLoadError) as error:
        main.read_cookie_file(tmp_path / "nao-existe.txt")
    assert main.is_cookie_error(str(error.value))


def test_cookie_file_in_app_data_is_used_by_default(tmp_path, monkeypatch):
    folder = tmp_path / "local" / "EasyDownloader"
    folder.mkdir(parents=True)
    cookies = folder / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    assert main.cookie_file() == cookies


def test_browser_session_is_the_last_resort(monkeypatch):
    main.allow_browser_session(True)
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",), ("chrome", "Default")])
    profiles = main.access_profiles(CANONICAL)
    assert [p.clients for p in profiles[: len(main.YOUTUBE_CLIENTS)]] == main.YOUTUBE_CLIENTS
    sessions = profiles[len(main.YOUTUBE_CLIENTS):]
    assert [p.cookiesfrombrowser for p in sessions] == [("firefox",), ("chrome", "Default")]
    assert all(p.clients == main.YOUTUBE_COOKIE_CLIENTS for p in sessions)
    assert all(p.name.startswith("sessao-") for p in sessions)


def test_download_falls_back_to_browser_session(client, monkeypatch):
    main.allow_browser_session(True)
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",)])
    calls = []

    class BotBlocked(FakeYDL):
        def extract_info(self, url, download):
            cookies = self.options.get("cookiesfrombrowser")
            calls.append((cookies, self.options["extractor_args"]["youtube"]["player_client"]))
            if cookies is None:
                raise main.DownloadError("ERROR: [youtube] x: Sign in to confirm you're not a bot")
            return super().extract_info(url, download)

    monkeypatch.setattr(main, "YoutubeDL", BotBlocked)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    assert wait(client, job_id)["status"] == "done"
    assert len(calls) == len(main.YOUTUBE_CLIENTS) + 1
    assert all(cookies is None for cookies, _ in calls[:-1])
    assert calls[-1] == (("firefox",), main.YOUTUBE_COOKIE_CLIENTS)


def test_broken_browser_session_keeps_the_block_message(client, monkeypatch):
    main.allow_browser_session(True)
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("chrome", "Default")])
    calls = []

    class BotBlocked(FakeYDL):
        def __init__(self, options):
            if options.get("cookiesfrombrowser"):
                raise CookieLoadError("Failed to decrypt with DPAPI")
            super().__init__(options)

        def extract_info(self, url, download):
            calls.append(url)
            raise main.DownloadError("ERROR: [youtube] x: Sign in to confirm you're not a bot")

    monkeypatch.setattr(main, "YoutubeDL", BotBlocked)
    job_id = client.post("/api/jobs", json={"url": CANONICAL, "format": "mp3"}).json()["id"]
    job = wait(client, job_id)
    assert job["status"] == "error"
    assert "bloqueou" in job["error"]
    assert len(calls) == len(main.YOUTUBE_CLIENTS)


def test_finds_firefox_and_chromium_cookie_sources(tmp_path, monkeypatch):
    roaming, local = tmp_path / "roaming", tmp_path / "local"
    firefox = roaming / "Mozilla" / "Firefox" / "Profiles" / "abc.default-release"
    firefox.mkdir(parents=True)
    (firefox / "cookies.sqlite").write_bytes(b"")
    for browser, folder, profile in (
        ("Google/Chrome/User Data", "Default", None),
        ("Microsoft/Edge/User Data", "Profile 1", None),
    ):
        profile = local / browser / folder / "Network"
        profile.mkdir(parents=True)
        (profile / "Cookies").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("EASYDL_NO_BROWSER_COOKIES", raising=False)
    monkeypatch.delenv("EASYDL_COOKIES_FROM_BROWSER", raising=False)

    assert main.firefox_cookie_source() == ("firefox",)
    chromium = main.chromium_cookie_sources()
    assert ("chrome", "Default") in chromium and ("edge", "Profile 1") in chromium
    sources = main.browser_cookie_sources()
    assert sources[0] == ("firefox",)
    assert {"chrome", "edge"} <= {source[0] for source in sources}


def test_browser_choice_can_be_forced_or_disabled(monkeypatch):
    monkeypatch.delenv("EASYDL_NO_BROWSER_COOKIES", raising=False)
    monkeypatch.setenv("EASYDL_COOKIES_FROM_BROWSER", "chrome:Profile 1")
    assert main.browser_cookie_sources() == [("chrome", "Profile 1")]
    monkeypatch.setenv("EASYDL_NO_BROWSER_COOKIES", "1")
    assert main.browser_cookie_sources() == []


class NeedsSession(FakeYDL):
    """Um YouTube que só responde com a sessão do navegador."""
    calls: list
    message = "ERROR: [youtube] x: Sign in to confirm you're not a bot"

    def extract_info(self, url, download):
        self.calls.append(self.options.get("cookiesfrombrowser"))
        if self.calls[-1] is None:
            raise main.DownloadError(self.message)
        return super().extract_info(url, download)


@pytest.fixture
def needs_session(monkeypatch):
    monkeypatch.setattr(NeedsSession, "calls", [], raising=False)
    monkeypatch.setattr(main, "YoutubeDL", NeedsSession)
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",), ("chrome", "A"), ("chrome", "B")])
    return NeedsSession


def test_browser_session_waits_for_permission(client, needs_session):
    def run(**extra):
        request = {"url": CANONICAL, "format": "mp3"} | extra
        return wait(client, client.post("/api/jobs", json=request).json()["id"])

    job = run()
    assert job["status"] == "error" and job["ask_browsers"] == ["Firefox", "Chrome"]
    # Pedir para retomar com a sessão não vale como permissão.
    assert run(only_session=True)["status"] == "error"
    assert set(needs_session.calls) == {None}

    assert client.get("/api/browser-session").json() == {"allowed": False}
    assert client.put("/api/browser-session", json={"allowed": True}).json()["allowed"] is True
    needs_session.calls.clear()
    assert run(only_session=True)["status"] == "done"
    assert needs_session.calls == [("firefox",)]

    assert client.put("/api/browser-session", json={"allowed": False}).json()["allowed"] is False
    needs_session.calls.clear()
    assert run()["ask_browsers"] and set(needs_session.calls) == {None}


def test_preview_asks_for_the_browser_session(client, needs_session):
    response = client.post("/api/previews", json={"url": CANONICAL})
    assert response.status_code == 502 and "bloqueou" in response.json()["detail"]
    assert response.json()["ask_browsers"] == ["Firefox", "Chrome"]
    assert set(needs_session.calls) == {None}


@pytest.mark.parametrize("url, message", [
    (CANONICAL, "Failed to resolve 'www.youtube.com'"),
    (CANONICAL, "Private video. Sign in if you've been granted access"),
    ("https://www.tiktok.com/@a/video/1", "HTTP Error 403: Forbidden"),
])
def test_does_not_ask_when_the_session_is_not_the_point(monkeypatch, url, message):
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",)])
    assert main.browsers_to_ask(message, url) == []


def test_damaged_permission_file_is_not_a_permission(tmp_path):
    main.allow_browser_session(True)
    assert main.browser_session_allowed()
    (main.data_dir() / main.PERMISSION_FILE_NAME).write_text("[1", encoding="utf-8")
    assert not main.browser_session_allowed()


def test_undoing_permission_closes_session_previews(client):
    class Closable:
        closed = False

        def close(self):
            self.closed = True

    main.allow_browser_session(True)
    with_session = main.Preview(Closable(), {"video": {"url": "https://exemplo.test/v"}}, CANONICAL, {}, uses_session=True)
    anonymous = main.Preview(Closable(), {"video": {}}, CANONICAL, {})
    main.previews.update(sessao=with_session, anonima=anonymous)

    answer = client.put("/api/browser-session", json={"allowed": False}).json()
    assert answer == {"allowed": False, "closed_previews": ["sessao"]}
    assert with_session.ydl.closed and not anonymous.ydl.closed
    assert list(main.previews) == ["anonima"]
    assert client.get("/api/previews/sessao/video").status_code == 404
    # Um pedido que já tinha pegado a prévia também não usa mais os cookies.
    with pytest.raises(main.HTTPException) as error:
        main.read_media(with_session, with_session.tracks["video"], 0, None)
    assert error.value.status_code == 404


def test_permission_undone_during_the_query(monkeypatch):
    main.allow_browser_session(True)
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",)])
    monkeypatch.setattr(main, "probe_track", lambda ydl, track: main.allow_browser_session(False))

    class Session(FakeYDL):
        def extract_info(self, url, download):
            return {"id": "1", "title": "x", "url": "https://exemplo.test/v"}

    monkeypatch.setattr(main, "YoutubeDL", Session)
    with pytest.raises(main.UserError, match="desfeita"):
        main.open_preview(CANONICAL, only_session=True)


@pytest.mark.parametrize("size, works", [
    ({"filesize_approx": 1.05}, True), ({"filesize_approx": 3}, True), ({"filesize_approx": 0.95}, True),
    ({"filesize": 1}, True), ({"filesize": 3}, False),
])
def test_probe_accepts_estimated_sizes(media_server, size, works):
    with main.YoutubeDL({"quiet": True}) as ydl:
        url = f"{media_server}/a.m4a"
        with ydl.urlopen(url) as response:
            real = len(response.read())
        track = {"url": url} | {key: int(real * factor) for key, factor in size.items()}
        if works:
            REAL_PROBE_TRACK(ydl, track)
        else:
            with pytest.raises(main.DownloadError):
                REAL_PROBE_TRACK(ydl, track)


@pytest.mark.parametrize("url, in_blocks", [
    (CANONICAL, True), ("https://www.tiktok.com/@a/video/1", False),
])
def test_clip_reads_youtube_in_blocks(tmp_path, url, in_blocks):
    job = main.Job("1", url, "mp4", tmp_path, 1, 3)
    arguments = main.clip_options(job)["external_downloader_args"]["ffmpeg_i"]
    assert ("-request_size" in arguments) is in_blocks


def test_probe_reports_a_refused_part(monkeypatch):
    """As partes são conferidas ao mesmo tempo, e a recusa de uma só já reprova o link."""
    class Remote:
        status = 206

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, size=-1):
            return b""

    class VDL:
        def urlopen(self, request):
            remote = Remote()
            remote.status = 403 if request.headers["Range"].startswith("bytes=5000000-") else 206
            return remote

    with pytest.raises(main.DownloadError, match="403"):
        REAL_PROBE_TRACK(VDL(), {"url": "https://exemplo.test/v", "filesize": 10_000_000})


def test_keeps_only_recent_players_of_this_version():
    folder = main.cache_dir() / "challenge-solver"
    old_version = main.cache_dir().parent / "2020.01.01"
    for path in (folder, old_version):
        path.mkdir(parents=True)
    for index in range(main.PLAYERS_KEPT + 2):
        (folder / f"player{index}.json").write_text("{}")
        os.utime(folder / f"player{index}.json", (index, index))
    main.prune_players()
    assert {p.name for p in folder.iterdir()} == {f"player{i}.json" for i in range(2, main.PLAYERS_KEPT + 2)}
    assert not old_version.exists()


def test_pruning_without_a_cache_is_harmless():
    main.prune_players()


def test_player_cache_is_on_and_in_the_app_folder(tmp_path):
    assert main.EJSBaseJCP._ENABLE_PREPROCESSED_PLAYER_CACHE is True
    assert main.ydl_options(make_job(tmp_path))["cachedir"].startswith(str(main.data_dir()))


def test_opens_even_if_ytdlp_drops_the_player_cache():
    """O programa atualiza o yt-dlp sozinho: uma mudança interna dele não pode impedir a abertura."""
    code = ("import sys; sys.modules['yt_dlp.extractor.youtube.jsc._builtin.ejs'] = None\n"
            "from api import main; assert main.app")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


BOT_CHECK = "ERROR: [youtube] x: Sign in to confirm you're not a bot"
UNAVAILABLE = "ERROR: [youtube] x: Video unavailable. This video is not available"


@pytest.fixture
def youtube_answers(client, monkeypatch):
    """Cada cliente recebe a próxima resposta da lista (a última se repete), na prévia ou no download."""
    monkeypatch.setattr(main, "browser_cookie_sources", lambda: [("firefox",)])

    def ask(kind, *answers):
        calls = []

        class Answers(FakeYDL):
            def extract_info(self, url, download):
                calls.append(self.options.get("cookiesfrombrowser"))
                raise main.DownloadError(answers[min(len(calls), len(answers)) - 1])

        monkeypatch.setattr(main, "YoutubeDL", Answers)
        if kind == "prévia":
            body = client.post("/api/previews", json={"url": CANONICAL}).json()
            return body["detail"], body["ask_browsers"], calls
        job = wait(client, client.post("/api/jobs", json={"url": CANONICAL, "format": "mp4"}).json()["id"])
        return job["error"], job["ask_browsers"], calls

    return ask


@pytest.mark.parametrize("kind", ["prévia", "download"])
def test_unavailable_after_a_block_is_still_a_block(youtube_answers, kind):
    error, browsers, calls = youtube_answers(kind, BOT_CHECK, UNAVAILABLE)
    assert "bloqueou" in error
    assert browsers == ["Firefox"]
    assert len(calls) == len(main.YOUTUBE_CLIENTS)


@pytest.mark.parametrize("kind", ["prévia", "download"])
def test_unavailable_after_a_block_still_reaches_the_allowed_session(youtube_answers, kind):
    main.allow_browser_session(True)
    error, browsers, calls = youtube_answers(kind, BOT_CHECK, UNAVAILABLE)
    assert calls[-1] == ("firefox",)
    assert "bloqueou" in error and browsers == []


@pytest.mark.parametrize("kind", ["prévia", "download"])
@pytest.mark.parametrize("answers, tries", [
    ([UNAVAILABLE], 1),
    ([BOT_CHECK, "ERROR: [youtube] x: Private video. Sign in if you've been granted access"], 2),
    ([BOT_CHECK, "ERROR: [youtube] x: Video unavailable. This video has been removed by the uploader"], 2),
    ([BOT_CHECK, "ERROR: [youtube] x: Sign in to confirm your age"], 2),
])
def test_definitive_answers_stop_right_away(youtube_answers, kind, answers, tries):
    error, browsers, calls = youtube_answers(kind, *answers)
    assert len(calls) == tries
    assert "bloqueou" not in error and browsers == []
