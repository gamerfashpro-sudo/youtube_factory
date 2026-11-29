"""Cut a moment out of a YouTube video and turn it into a vertical 9:16 Short.

Two steps, both replaceable in tests:
1. download only the needed time range with yt-dlp (no full download);
2. re-encode that range to 1080x1920 with ffmpeg.
"""

from __future__ import annotations

import logging
import queue
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from youtube_factory.data.paths import data_dir
from youtube_factory.services import tools
from youtube_factory.services.exporter import safe_filename

log = logging.getLogger(__name__)

WIDTH, HEIGHT = 1080, 1920
LEAD_IN_S = 0.4  # start a little before the first word
TAIL_S = 0.6  # and end a little after the last one
STYLES = ("blur", "crop", "fit")
DEFAULT_STYLE = "blur"
DOWNLOAD_SHARE = 0.7  # part of the progress bar used by the download step
FORMAT_SELECTOR = "bv*[height<=1080]+ba/b[height<=1080]/b"
SUPPORTED_PROTOCOLS = frozenset({"http", "https", "m3u8", "m3u8_native"})
STREAM_CACHE_TTL_S = 20 * 60  # stream addresses stay valid for hours; this is on the safe side
NET_STALL_US = 15_000_000  # ffmpeg gives up on a silent connection after 15 s
POLL_S = 0.1

Progress = Callable[[float], None]
Cancelled = Callable[[], bool]


class ClipError(RuntimeError):
    """A clip could not be made. `code` is a stable key for the user-facing message."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ClipCancelled(Exception):
    """The user cancelled while a clip was being made."""


@dataclass(frozen=True, slots=True)
class ClipRequest:
    url: str
    title: str
    index: int
    start_sec: float
    end_sec: float
    out_dir: Path
    style: str = DEFAULT_STYLE
    video_duration: float = 0.0


# --- helpers ---------------------------------------------------------------
def ffmpeg_path() -> str:
    """Our downloaded ffmpeg, one on PATH, or the one bundled with imageio-ffmpeg."""
    found = tools.find_tool("ffmpeg")
    if found is None:
        raise ClipError("ffmpeg_missing")
    return str(found)


def ytdlp_tool_options() -> dict:
    """yt-dlp options pointing at our ffmpeg and Deno (needed for full YouTube support)."""
    options: dict = {}
    ffmpeg = tools.find_tool("ffmpeg")
    if ffmpeg:
        options["ffmpeg_location"] = str(ffmpeg)
    deno = tools.find_tool("deno")
    if deno:
        options["js_runtimes"] = {"deno": {"path": str(deno)}}
    return options


def padded_range(start: float, end: float, duration: float = 0.0) -> tuple[float, float]:
    """Widen the range slightly and keep it inside the video."""
    start = max(0.0, start - LEAD_IN_S)
    end = end + TAIL_S
    if duration > 0:
        end = min(end, duration)
    return start, max(end, start + 1.0)


def clip_path(req: ClipRequest) -> Path:
    """Output file name: <title>_<NN>_<start>-<end>.mp4, never overwriting an existing file."""
    base = f"{safe_filename(req.title, 50)}_{req.index:02d}_{int(req.start_sec)}-{int(req.end_sec)}"
    path = req.out_dir / f"{base}.mp4"
    n = 2
    while path.exists():
        path = req.out_dir / f"{base}_{n}.mp4"
        n += 1
    return path


def vertical_filter(style: str) -> str:
    """ffmpeg -vf chain producing a 1080x1920 frame."""
    if style == "crop":  # fill the frame, cutting the sides
        return f"scale=-2:{HEIGHT},crop={WIDTH}:{HEIGHT},setsar=1"
    if style == "fit":  # whole frame on black
        return f"scale={WIDTH}:-2,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    # blur: whole frame over a blurred copy of itself. The blur runs at 1/4 size, which is
    # much cheaper and looks the same once scaled back up.
    small_w, small_h = WIDTH // 4, HEIGHT // 4
    return (
        "split=2[bg][fg];"
        f"[bg]scale={small_w}:{small_h}:force_original_aspect_ratio=increase,"
        f"crop={small_w}:{small_h},boxblur=8:2,scale={WIDTH}:{HEIGHT}[blurred];"
        f"[fg]scale={WIDTH}:-2[sharp];"
        "[blurred][sharp]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )


def _popen_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


# --- running ffmpeg -------------------------------------------------------------
_NETWORK_WORDS = (
    "server returned",
    "http error",
    "connection",
    "timed out",
    "timeout",
    "failed to resolve",
    "name or service",
    "network is unreachable",
    "end of file",
    "forbidden",
    "i/o error",
)


def _failure_code(stderr_tail: str) -> str:
    """Tell a network problem from a conversion problem by what ffmpeg said."""
    low = stderr_tail.lower()
    return (
        "clip_download_failed" if any(w in low for w in _NETWORK_WORDS) else "clip_convert_failed"
    )


def _run_ffmpeg(
    cmd: list[str],
    length_sec: float,
    dst: Path,
    progress: Progress | None,
    is_cancelled: Cancelled | None,
    failure_code: Callable[[str], str] = lambda _tail: "clip_convert_failed",
) -> None:
    """Run ffmpeg with `-progress pipe:1`; cancelling kills it within a fraction of a second."""
    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
                cmd,
                stdout=subprocess.PIPE,
                stderr=err,
                encoding="utf-8",
                errors="replace",
                creationflags=_popen_flags(),
            )
        except OSError as exc:
            raise ClipError("ffmpeg_missing") from exc
        assert proc.stdout is not None
        lines: queue.Queue[str | None] = queue.Queue()

        def pump() -> None:  # a thread, so that waiting for output can never block cancelling
            try:
                for line in proc.stdout:  # type: ignore[union-attr]
                    lines.put(line)
            finally:
                lines.put(None)

        threading.Thread(target=pump, daemon=True).start()
        try:
            finished = False
            while not finished:
                if is_cancelled and is_cancelled():
                    proc.kill()
                    raise ClipCancelled
                try:
                    line = lines.get(timeout=POLL_S)
                except queue.Empty:
                    continue
                if line is None:
                    finished = True
                    continue
                key, _, value = line.strip().partition("=")
                if (
                    progress
                    and key in {"out_time_us", "out_time_ms"}
                    and value.lstrip("-").isdigit()
                ):
                    done = int(value) / 1_000_000
                    progress(min(1.0, max(0.0, done / max(length_sec, 0.1))))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdout.close()
        if proc.returncode != 0:
            err.seek(0)
            tail = err.read().decode("utf-8", "replace")[-800:]
            log.error("ffmpeg failed (%s): %s", proc.returncode, tail)
            dst.unlink(missing_ok=True)
            raise ClipError(failure_code(tail))
    if progress:
        progress(1.0)


_ENCODE_ARGS = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
    "-movflags", "+faststart",
]  # fmt: skip


# --- step 2: vertical conversion --------------------------------------------
def make_vertical(
    src: Path,
    dst: Path,
    style: str,
    length_sec: float,
    progress: Progress | None = None,
    is_cancelled: Cancelled | None = None,
) -> None:
    """Re-encode `src` to a 1080x1920 H.264/AAC mp4 at `dst`."""
    if style not in STYLES:
        style = DEFAULT_STYLE
    cmd = [
        ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
        "-i", str(src),
        "-vf", vertical_filter(style),
        *_ENCODE_ARGS,
        str(dst),
    ]  # fmt: skip
    _run_ffmpeg(cmd, length_sec, dst, progress, is_cancelled)


# --- step 1: download a section ------------------------------------------------
def download_section(
    url: str,
    start: float,
    end: float,
    dest_dir: Path,
    progress: Progress | None = None,
    is_cancelled: Cancelled | None = None,
) -> Path:
    """Download only [start, end] of the video. Returns the downloaded file."""
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled, download_range_func

    def hook(data: dict) -> None:
        if is_cancelled and is_cancelled():
            raise DownloadCancelled
        if progress and data.get("status") == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            if total:
                progress(min(1.0, data.get("downloaded_bytes", 0) / total))

    options = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "format": FORMAT_SELECTOR,
        "merge_output_format": "mp4",
        "outtmpl": str(dest_dir / "section.%(ext)s"),
        "download_ranges": download_range_func(None, [(start, end)]),
        "force_keyframes_at_cuts": True,  # exact cut points instead of the nearest keyframe
        "progress_hooks": [hook],
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 4,
        **ytdlp_tool_options(),
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([url])
    except DownloadCancelled as exc:
        raise ClipCancelled from exc
    except ClipCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises several unrelated types
        from youtube_factory.integrations.youtube import classify_error

        log.warning("Section download failed: %s", exc)
        code = classify_error(str(exc))
        raise ClipError(code if code != "net_error" else "clip_download_failed") from exc
    files = [
        f
        for f in dest_dir.glob("section.*")
        if f.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}
    ]
    if not files:
        raise ClipError("clip_download_failed")
    return max(files, key=lambda f: f.stat().st_size)


# --- direct path: one ffmpeg reads the streams and writes the vertical file ------------
class Unsupported(Exception):  # noqa: N818 - control flow, not an error
    """The video cannot be read by ffmpeg directly; use the slower yt-dlp download."""


@dataclass(frozen=True, slots=True)
class Stream:
    url: str
    headers: tuple[tuple[str, str], ...]
    has_video: bool
    has_audio: bool


_stream_cache: dict[str, tuple[float, list[Stream]]] = {}


def run_cancellable(func: Callable[[], object], is_cancelled: Cancelled | None) -> object:
    """Run a blocking call in a thread and give up on it at once when cancelled.

    The abandoned thread ends by itself; it only holds a network request.
    """
    box: dict[str, object] = {}

    def target() -> None:
        try:
            box["value"] = func()
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    while thread.is_alive():
        thread.join(POLL_S)
        if is_cancelled and is_cancelled():
            raise ClipCancelled
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box.get("value")


def streams_from_info(info: dict) -> list[Stream]:
    """Pick the addresses and headers ffmpeg needs out of a yt-dlp info dict."""
    items = info.get("requested_formats") or [info]
    streams: list[Stream] = []
    for item in items:
        url = item.get("url")
        if not url or str(item.get("protocol") or "https") not in SUPPORTED_PROTOCOLS:
            raise Unsupported
        headers = {**(info.get("http_headers") or {}), **(item.get("http_headers") or {})}
        vcodec, acodec = item.get("vcodec"), item.get("acodec")
        if len(items) == 1 and vcodec is None and acodec is None:
            has_video = has_audio = True  # a plain file: yt-dlp does not say what is inside
        else:
            has_video = vcodec not in (None, "none")
            has_audio = acodec not in (None, "none")
        streams.append(Stream(str(url), tuple(headers.items()), has_video, has_audio))
    if not any(s.has_video for s in streams):
        raise Unsupported
    return streams


def resolve_streams(url: str, is_cancelled: Cancelled | None = None) -> list[Stream]:
    """Ask yt-dlp where the video and audio live. Cached for a while: a batch asks once."""
    cached = _stream_cache.get(url)
    if cached and time.monotonic() - cached[0] < STREAM_CACHE_TTL_S:
        return cached[1]

    def work() -> dict:
        import yt_dlp

        options = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": FORMAT_SELECTOR,
            "socket_timeout": 15,
            "retries": 3,
            **ytdlp_tool_options(),
        }
        with yt_dlp.YoutubeDL(options) as ydl:
            return ydl.extract_info(url, download=False)

    try:
        info = run_cancellable(work, is_cancelled)
    except ClipCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises several unrelated types
        from youtube_factory.integrations.youtube import classify_error

        log.warning("Could not resolve streams: %s", exc)
        code = classify_error(str(exc))
        raise ClipError(code if code != "net_error" else "clip_download_failed") from exc
    streams = streams_from_info(info)  # type: ignore[arg-type]
    _stream_cache[url] = (time.monotonic(), streams)
    return streams


def _input_options(stream: Stream) -> list[str]:
    """Network options for reading one stream: stall timeout, reconnects, request headers."""
    headers = dict(stream.headers)
    opts = [
        "-rw_timeout", str(NET_STALL_US),
        "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
    ]  # fmt: skip
    if headers.get("User-Agent"):
        opts += ["-user_agent", headers["User-Agent"]]
    extra = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k != "User-Agent")
    if extra:
        opts += ["-headers", extra]
    return opts


def ffmpeg_command(
    streams: list[Stream], start: float, end: float, style: str, dst: Path
) -> list[str]:
    """ffmpeg arguments: read just [start, end] from every stream, write the vertical file."""
    if style not in STYLES:
        style = DEFAULT_STYLE
    length = end - start
    cmd = [
        ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
    ]  # fmt: skip
    for stream in streams:
        cmd += _input_options(stream)
        cmd += ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", stream.url]
    video = next(i for i, s in enumerate(streams) if s.has_video)
    audio = next((i for i, s in enumerate(streams) if s.has_audio), None)
    cmd += ["-map", f"{video}:v:0"]
    if audio is not None:
        cmd += ["-map", f"{audio}:a:0?"]
    cmd += ["-vf", vertical_filter(style), *_ENCODE_ARGS, str(dst)]
    return cmd


def make_direct(
    req: ClipRequest, progress: Progress | None, is_cancelled: Cancelled | None
) -> Path:
    """Download and convert in one ffmpeg pass: real progress, instant cancel, one encode."""
    start, end = padded_range(req.start_sec, req.end_sec, req.video_duration)
    for attempt in (1, 2):
        streams = resolve_streams(req.url, is_cancelled)
        target = clip_path(req)
        cmd = ffmpeg_command(streams, start, end, req.style, target)
        try:
            _run_ffmpeg(cmd, end - start, target, progress, is_cancelled, _failure_code)
        except ClipCancelled:
            target.unlink(missing_ok=True)
            raise
        except ClipError as exc:
            if exc.code == "clip_download_failed" and attempt == 1:
                _stream_cache.pop(req.url, None)  # the cached address may have expired
                continue
            raise
        return target
    raise ClipError("clip_download_failed")  # pragma: no cover - the loop always returns


# --- preview frames ----------------------------------------------------------------
FRAME_WIDTH = 384
FRAMES_PER_SHORT = 3


def frame_times(start: float, end: float, duration: float = 0.0) -> list[float]:
    """Moments that show what happens in a Short: near the start, the middle, near the end."""
    length = max(end - start, 0.0)
    edge = min(1.5, length * 0.1)
    times = [start + edge, start + length / 2, end - edge]
    if duration > 0:
        times = [min(t, max(duration - 0.5, 0.0)) for t in times]
    return [round(max(t, 0.0), 1) for t in times]


def frame_path(video_id: str, sec: float) -> Path:
    """Where the preview frame for this second of this video is kept (a cache between runs)."""
    safe = "".join(ch for ch in video_id if ch.isalnum() or ch in "-_") or "video"
    folder = data_dir() / "frames"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{safe}_{int(round(sec * 10))}.jpg"


def frame_command(stream: Stream, t: float, dst: Path) -> list[str]:
    """ffmpeg arguments: seek to `t` in the video stream and write one small JPEG."""
    return [
        ffmpeg_path(), "-y", "-hide_banner", "-loglevel", "error",
        *_input_options(stream),
        "-ss", f"{t:.3f}", "-i", stream.url,
        "-frames:v", "1", "-an", "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "4", str(dst),
    ]  # fmt: skip


def make_frame(url: str, video_id: str, t: float, is_cancelled: Cancelled | None = None) -> Path:
    """One picture from the video at second `t`, without downloading the video."""
    target = frame_path(video_id, t)
    if target.is_file() and target.stat().st_size > 0:
        return target
    for attempt in (1, 2):
        streams = resolve_streams(url, is_cancelled)
        stream = next((s for s in streams if s.has_video), None)
        if stream is None:
            raise ClipError("clip_download_failed")
        part = target.with_suffix(".part.jpg")
        try:
            _run_ffmpeg(
                frame_command(stream, t, part), 1.0, part, None, is_cancelled, _failure_code
            )
        except ClipCancelled:
            part.unlink(missing_ok=True)
            raise
        except ClipError as exc:
            if exc.code == "clip_download_failed" and attempt == 1:
                _stream_cache.pop(url, None)
                continue
            raise
        if not part.is_file() or part.stat().st_size == 0:
            raise ClipError("clip_convert_failed")
        part.replace(target)
        return target
    raise ClipError("clip_download_failed")  # pragma: no cover


# --- whole job ---------------------------------------------------------------------
Downloader = Callable[[str, float, float, Path, Progress | None, Cancelled | None], Path]
Converter = Callable[[Path, Path, str, float, Progress | None, Cancelled | None], None]


def make_clip(
    req: ClipRequest,
    progress: Progress | None = None,
    is_cancelled: Cancelled | None = None,
    downloader: Downloader = download_section,
    converter: Converter = make_vertical,
) -> Path:
    """Download the moment and convert it. Returns the finished file."""
    try:
        req.out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ClipError("clip_folder") from exc
    if downloader is download_section and converter is make_vertical:
        try:
            return make_direct(req, progress, is_cancelled)
        except Unsupported:
            log.info("Using the yt-dlp download for %s", req.url)
        except OSError as exc:
            raise ClipError("clip_folder") from exc
    start, end = padded_range(req.start_sec, req.end_sec, req.video_duration)
    target = clip_path(req)

    def report(share_from: float, share_to: float) -> Progress:
        def inner(fraction: float) -> None:
            if progress:
                progress(share_from + (share_to - share_from) * fraction)

        return inner

    with tempfile.TemporaryDirectory(prefix="yf-clip-", ignore_cleanup_errors=True) as tmp:
        section = downloader(
            req.url, start, end, Path(tmp), report(0.0, DOWNLOAD_SHARE), is_cancelled
        )
        try:
            converter(
                section, target, req.style, end - start,
                report(DOWNLOAD_SHARE, 1.0), is_cancelled,
            )  # fmt: skip
        except ClipCancelled:
            target.unlink(missing_ok=True)
            raise
        except OSError as exc:
            target.unlink(missing_ok=True)
            raise ClipError("clip_folder") from exc
    return target
