import os
import time

import pytest
from fastapi.testclient import TestClient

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
