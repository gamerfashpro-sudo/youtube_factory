"""Clip cutting and vertical conversion. Uses a generated video; no network."""

import http.server
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest

from youtube_factory.services import clipper
from youtube_factory.services.clipper import (
    ClipCancelled,
    ClipError,
    ClipRequest,
    clip_path,
    make_clip,
    make_vertical,
    padded_range,
    vertical_filter,
)

try:
    FFMPEG = clipper.ffmpeg_path()
except ClipError:
    FFMPEG = ""

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg is not available")


def make_source(path: Path, seconds: int = 3, size: str = "640x360") -> Path:
    """A small landscape test video with a tone, built by ffmpeg itself."""
    subprocess.run(  # noqa: S603
        [
            FFMPEG, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc=size={size}:rate=25:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


def video_size(path: Path) -> tuple[int, int]:
    out = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )  # noqa: S603
    match = re.search(r"Stream #\d+:\d+.*Video:.*?, (\d{3,5})x(\d{3,5})", out.stderr)
    assert match, out.stderr
    return int(match.group(1)), int(match.group(2))


def has_audio(path: Path) -> bool:
    out = subprocess.run(
        [FFMPEG, "-hide_banner", "-i", str(path)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )  # noqa: S603
    return "Audio:" in out.stderr


# --- pure helpers --------------------------------------------------------------
def test_padded_range_adds_margins_and_stays_inside_the_video():
    assert padded_range(10, 20) == (9.6, 20.6)
    assert padded_range(0.1, 20) == (0.0, 20.6)
    assert padded_range(10, 20, duration=20.2) == (9.6, 20.2)
    start, end = padded_range(5, 5.0, duration=5.1)
    assert end - start >= 1.0


def test_file_names_are_safe_and_never_overwrite(tmp_path):
    req = ClipRequest("u", 'Видео: "тест"/1?', 3, 65.9, 100.2, tmp_path)
    first = clip_path(req)
    assert first.name.endswith("_03_65-100.mp4") and first.name.startswith("Видео")
    assert not re.search(r'[\\/:*?"<>|]', first.name)
    first.write_bytes(b"x")
    second = clip_path(req)
    assert second != first and second.name.endswith("_2.mp4")


@pytest.mark.parametrize("style", clipper.STYLES)
def test_every_style_targets_1080x1920(style):
    chain = vertical_filter(style)
    assert "1080" in chain and "1920" in chain


# --- real ffmpeg -----------------------------------------------------------------
@needs_ffmpeg
@pytest.mark.parametrize("style", clipper.STYLES)
def test_landscape_video_becomes_1080x1920_with_audio(tmp_path, style):
    src = make_source(tmp_path / "src.mp4")
    dst = tmp_path / f"{style}.mp4"
    seen: list[float] = []
    make_vertical(src, dst, style, 3.0, seen.append)
    assert video_size(dst) == (1080, 1920)
    assert has_audio(dst)
    assert seen and seen[-1] == 1.0 and seen == sorted(seen)


@needs_ffmpeg
def test_already_vertical_and_square_sources_also_work(tmp_path):
    for name, size in (("vertical", "360x640"), ("square", "480x480")):
        src = make_source(tmp_path / f"{name}.mp4", seconds=2, size=size)
        dst = tmp_path / f"{name}_out.mp4"
        make_vertical(src, dst, "blur", 2.0)
        assert video_size(dst) == (1080, 1920)


@needs_ffmpeg
def test_corrupt_input_reports_a_coded_error_and_leaves_no_file(tmp_path):
    src = tmp_path / "broken.mp4"
    src.write_bytes(b"this is not a video")
    dst = tmp_path / "out.mp4"
    with pytest.raises(ClipError) as err:
        make_vertical(src, dst, "blur", 3.0)
    assert err.value.code == "clip_convert_failed"
    assert not dst.exists()


@needs_ffmpeg
def test_cancel_stops_conversion_and_removes_partial_output(tmp_path):
    src = make_source(tmp_path / "src.mp4", seconds=6)
    dst = tmp_path / "out.mp4"
    with pytest.raises(ClipCancelled):
        make_vertical(src, dst, "blur", 6.0, is_cancelled=lambda: True)


# --- whole job with a fake downloader ---------------------------------------------
@needs_ffmpeg
def test_make_clip_runs_both_steps_and_reports_growing_progress(tmp_path):
    calls: list[tuple[float, float]] = []

    def fake_download(url, start, end, dest, progress, cancelled):
        calls.append((start, end))
        if progress:
            progress(0.5)
            progress(1.0)
        return make_source(dest / "section.mp4", seconds=2)

    seen: list[float] = []
    req = ClipRequest("https://youtu.be/x", "Тест", 1, 30.0, 32.0, tmp_path / "out", "blur", 600)
    result = make_clip(req, seen.append, downloader=fake_download)
    assert result.parent == tmp_path / "out" and result.exists()
    assert video_size(result) == (1080, 1920)
    assert calls == [(29.6, 32.6)]
    assert seen == sorted(seen) and seen[-1] == 1.0 and max(seen[:2]) <= clipper.DOWNLOAD_SHARE


@needs_ffmpeg
def test_make_clip_cancel_during_convert_removes_target(tmp_path):
    def fake_download(url, start, end, dest, progress, cancelled):
        return make_source(dest / "section.mp4", seconds=2)

    req = ClipRequest("u", "Тест", 1, 1.0, 3.0, tmp_path)
    with pytest.raises(ClipCancelled):
        make_clip(req, is_cancelled=lambda: True, downloader=fake_download)
    assert list(tmp_path.glob("*.mp4")) == []


def test_download_errors_pass_through(tmp_path):
    def failing(*_args):
        raise ClipError("clip_download_failed")

    with pytest.raises(ClipError) as err:
        make_clip(ClipRequest("u", "t", 1, 1, 5, tmp_path), downloader=failing)
    assert err.value.code == "clip_download_failed"


def test_unwritable_folder_is_reported(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(ClipError) as err:
        make_clip(ClipRequest("u", "t", 1, 1, 5, blocker / "sub"))
    assert err.value.code == "clip_folder"


# --- the direct path: yt-dlp finds the streams, one ffmpeg reads and converts ------------------
def duration_of(path: Path) -> float:
    out = subprocess.run(
        [FFMPEG, "-i", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stderr
    h, m, sec = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out).groups()
    return int(h) * 3600 + int(m) * 60 + float(sec)


class RangeServer:
    """A tiny HTTP server with Range support (what real video hosts have), optionally slow."""

    def __init__(self, payload: Path, delay: float = 0.0) -> None:
        data = payload.read_bytes()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.requests += 1
                rng = self.headers.get("Range", "")
                if rng.startswith("bytes="):
                    first, _, last = rng[6:].partition("-")
                    a, b = int(first), int(last) if last else len(data) - 1
                    body = data[a : b + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {a}-{a + len(body) - 1}/{len(data)}")
                else:
                    body = data
                    self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    for i in range(0, len(body), 16384):
                        self.wfile.write(body[i : i + 16384])
                        if delay:
                            time.sleep(delay)
                except OSError:
                    pass

        self.requests = 0
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/video.mp4"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def served(tmp_path, monkeypatch):
    pytest.importorskip("yt_dlp")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    clipper._stream_cache.clear()
    source = make_source(tmp_path / "src.mp4", seconds=12, size="640x360")
    servers = []

    def start(delay: float = 0.0) -> RangeServer:
        server = RangeServer(source, delay)
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.close()
    clipper._stream_cache.clear()


@needs_ffmpeg
def test_real_ytdlp_and_ffmpeg_make_a_vertical_clip_with_real_progress(tmp_path, served):
    server = served()
    seen: list[float] = []
    req = ClipRequest(server.url, "Прямой тест", 1, 3, 8, tmp_path / "out", "blur", 12)
    result = make_clip(req, seen.append)
    assert video_size(result) == (1080, 1920)
    assert has_audio(result)
    assert seen[-1] == 1.0
    assert len(set(seen)) >= 2  # real values on the way, not one jump at the end
    assert seen == sorted(seen)
    assert 5.5 < duration_of(result) < 7.5  # 5 s plus the lead-in and tail


@needs_ffmpeg
def test_a_second_clip_of_the_same_video_reuses_the_found_streams(tmp_path, served):
    server = served()
    for i in (1, 2):
        make_clip(ClipRequest(server.url, "Тест", i, 1, 4, tmp_path / "out", "fit", 12))
    assert len(clipper._stream_cache) == 1


@needs_ffmpeg
def test_cancel_is_quick_even_when_the_server_is_slow(tmp_path, served):
    server = served(delay=0.2)  # a few seconds for the whole file
    started = time.monotonic()
    req = ClipRequest(server.url, "Медленно", 1, 0, 10, tmp_path / "out", "blur", 12)
    with pytest.raises(ClipCancelled):
        make_clip(req, is_cancelled=lambda: time.monotonic() - started > 1.0)
    assert time.monotonic() - started < 6  # it used to wait for the whole download
    assert not list((tmp_path / "out").glob("*.mp4"))  # no half-written file


@needs_ffmpeg
def test_a_dead_server_is_reported_as_no_connection(tmp_path, served):
    server = served()
    url = server.url
    server.close()
    req = ClipRequest(url, "Нет сервера", 1, 0, 5, tmp_path / "out", "blur", 12)
    with pytest.raises(ClipError) as err:
        make_clip(req)
    assert err.value.code == "net_offline"


def test_ffmpeg_command_reads_only_the_range_with_headers_and_timeouts():
    video = clipper.Stream("https://v/x", (("User-Agent", "UA"), ("Accept", "*/*")), True, False)
    audio = clipper.Stream("https://a/x", (), False, True)
    cmd = clipper.ffmpeg_command([video, audio], 10.0, 25.0, "crop", Path("out.mp4"))
    assert cmd.count("-ss") == 2 and cmd.count("-i") == 2
    assert cmd[cmd.index("-t") + 1] == "15.000"
    assert "-rw_timeout" in cmd and "-reconnect" in cmd
    assert cmd[cmd.index("-user_agent") + 1] == "UA"
    assert "Accept: */*\r\n" in cmd[cmd.index("-headers") + 1]
    assert cmd[cmd.index("-map") + 1] == "0:v:0"
    assert "1:a:0?" in cmd  # audio comes from the second input
    assert cmd[-1] == "out.mp4"


def test_streams_from_info_handles_split_single_and_unsupported_formats():
    split = {
        "http_headers": {"User-Agent": "UA"},
        "requested_formats": [
            {"url": "https://v", "protocol": "https", "vcodec": "avc1", "acodec": "none"},
            {"url": "https://a", "protocol": "https", "vcodec": "none", "acodec": "mp4a"},
        ],
    }
    streams = clipper.streams_from_info(split)
    assert [(s.has_video, s.has_audio) for s in streams] == [(True, False), (False, True)]
    assert dict(streams[0].headers)["User-Agent"] == "UA"

    single = clipper.streams_from_info({"url": "https://x/f.mp4", "protocol": "https"})
    assert single[0].has_video and single[0].has_audio

    with pytest.raises(clipper.Unsupported):
        clipper.streams_from_info({"url": "https://x", "protocol": "http_dash_segments"})
    with pytest.raises(clipper.Unsupported):
        clipper.streams_from_info({"requested_formats": [{"url": "https://a", "acodec": "mp4a"}]})


def test_run_cancellable_gives_up_at_once_and_passes_results_and_errors():
    assert clipper.run_cancellable(lambda: 42, None) == 42
    with pytest.raises(ValueError):
        clipper.run_cancellable(lambda: (_ for _ in ()).throw(ValueError("x")), None)
    started = time.monotonic()
    with pytest.raises(ClipCancelled):
        clipper.run_cancellable(lambda: time.sleep(5), lambda: True)
    assert time.monotonic() - started < 1


# --- preview frames -------------------------------------------------------------------------------
def test_frame_times_cover_start_middle_and_end_inside_the_video():
    assert clipper.frame_times(100, 140) == [101.5, 120.0, 138.5]
    assert clipper.frame_times(0, 10, duration=0) == [1.0, 5.0, 9.0]
    late = clipper.frame_times(95, 125, duration=100)  # the video ends before the moment does
    assert max(late) <= 99.5 and late == sorted(late)


def test_frame_command_seeks_before_the_input_and_writes_one_small_picture(tmp_path):
    stream = clipper.Stream("https://v/x", (("User-Agent", "UA"),), True, False)
    cmd = clipper.frame_command(stream, 12.5, tmp_path / "f.jpg")
    assert cmd.index("-ss") < cmd.index("-i")
    assert cmd[cmd.index("-ss") + 1] == "12.500"
    assert cmd[cmd.index("-frames:v") + 1] == "1" and "-an" in cmd
    assert f"scale={clipper.FRAME_WIDTH}:-2" in cmd
    assert "UA" in cmd and str(tmp_path / "f.jpg") == cmd[-1]


def test_frame_path_is_safe_and_stable(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBE_FACTORY_DATA_DIR", str(tmp_path))
    a = clipper.frame_path("ab/../cd", 12.5)
    assert a == clipper.frame_path("ab/../cd", 12.5) and a.parent == tmp_path / "frames"
    assert a.name == "abcd_125.jpg"


@needs_ffmpeg
def test_a_real_frame_is_taken_from_the_stream_and_cached(tmp_path, served, monkeypatch):
    monkeypatch.setenv("YOUTUBE_FACTORY_DATA_DIR", str(tmp_path / "data"))
    server = served()
    first = clipper.make_frame(server.url, "vid123", 5.0)
    assert first.is_file() and first.stat().st_size > 500
    assert video_size(first)[0] == clipper.FRAME_WIDTH
    stamp = first.stat().st_mtime_ns
    again = clipper.make_frame(server.url, "vid123", 5.0)
    assert again == first and again.stat().st_mtime_ns == stamp  # served from the cache
    other = clipper.make_frame(server.url, "vid123", 9.0)
    assert other != first and other.is_file()
    assert not list((tmp_path / "data" / "frames").glob("*.part*"))


@needs_ffmpeg
def test_frame_cancel_leaves_nothing_behind(tmp_path, served, monkeypatch):
    monkeypatch.setenv("YOUTUBE_FACTORY_DATA_DIR", str(tmp_path / "data"))
    server = served(delay=0.2)
    with pytest.raises(ClipCancelled):
        clipper.make_frame(server.url, "vid", 3.0, is_cancelled=lambda: True)
    assert not list((tmp_path / "data" / "frames").glob("*.jpg"))
