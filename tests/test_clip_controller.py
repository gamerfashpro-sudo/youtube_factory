"""Batch clip making through the controller, with a fake clip maker (no ffmpeg, no network)."""

import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from youtube_factory import strings_ru as ru  # noqa: E402
from youtube_factory.app.controller import AppController  # noqa: E402
from youtube_factory.data import db  # noqa: E402
from youtube_factory.data.repositories import AnalysisRepository  # noqa: E402
from youtube_factory.data.settings_store import Settings, SettingsStore  # noqa: E402
from youtube_factory.models import Short, VideoInfo  # noqa: E402
from youtube_factory.services import clipper  # noqa: E402
from youtube_factory.services.clipper import ClipCancelled, ClipError  # noqa: E402

VIDEO = VideoInfo("dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Тест", "К", 600)


def make_shorts(n: int = 3) -> list[Short]:
    return [Short(10.0 * i, 10.0 * i + 8, f"h{i}", f"t{i}", "d") for i in range(n)]


@pytest.fixture
def controller(tmp_path):
    repo = AnalysisRepository(db.connect(tmp_path / "h.sqlite3"))
    ctrl = AppController(repo, SettingsStore(tmp_path / "s.json"))
    ctrl.update_settings(Settings(clips_dir=str(tmp_path / "clips"), clip_style="crop"))
    ctrl.ensure_tools = lambda progress, cancelled: None  # tools are tested separately
    yield ctrl
    ctrl.wait()


def test_demo_video_cannot_be_clipped(controller):
    assert not controller.can_make_clips(VideoInfo("", "", "Демо"))
    assert controller.start_clips(VideoInfo("", "", "Демо"), make_shorts()) is False
    assert controller.can_make_clips(VIDEO)


def test_batch_reports_each_clip_and_a_summary(qtbot, controller, tmp_path):
    requests = []

    def fake(req, progress, cancelled):
        requests.append(req)
        progress(0.5)
        if req.index == 2:
            raise ClipError("clip_download_failed")
        return req.out_dir / f"clip{req.index}.mp4"

    controller.clip_maker = fake
    done, failed, started = [], [], []
    controller.clip_done.connect(lambda s, p: done.append((s.hook, p)))
    controller.clip_failed.connect(lambda s, r: failed.append((s.hook, r)))
    controller.clip_started.connect(lambda s: started.append(s.hook))
    shorts = make_shorts()
    with qtbot.waitSignal(controller.clips_finished, timeout=5000) as blocker:
        assert controller.start_clips(VIDEO, shorts)
    assert blocker.args == [2, 1, False, str(tmp_path / "clips")]
    assert started == ["h0", "h1", "h2"]
    assert [d[0] for d in done] == ["h0", "h2"]
    assert failed == [("h1", ru.ERR_CLIP_DOWNLOAD)]
    # Settings reach the request.
    assert {r.style for r in requests} == {"crop"}
    assert [r.index for r in requests] == [1, 2, 3]
    assert requests[0].url == VIDEO.url and requests[0].video_duration == 600


def test_unexpected_error_in_one_clip_does_not_stop_the_batch(qtbot, controller):
    def fake(req, progress, cancelled):
        if req.index == 1:
            raise RuntimeError("boom")
        return req.out_dir / "x.mp4"

    controller.clip_maker = fake
    failed = []
    controller.clip_failed.connect(lambda s, r: failed.append(r))
    with qtbot.waitSignal(controller.clips_finished, timeout=5000) as blocker:
        controller.start_clips(VIDEO, make_shorts(2))
    assert blocker.args[:3] == [1, 1, False]
    assert failed == [ru.ERR_UNKNOWN.rstrip(".").lower()]


def test_cancel_stops_the_queue(qtbot, controller):
    gate = threading.Event()

    def fake(req, progress, cancelled):
        gate.wait(5)
        if cancelled():
            raise ClipCancelled
        return req.out_dir / "x.mp4"

    controller.clip_maker = fake
    with qtbot.waitSignal(controller.clips_finished, timeout=5000) as blocker:
        controller.start_clips(VIDEO, make_shorts(3))
        controller.cancel_clips()
        gate.set()
    assert blocker.args[:3] == [0, 0, True]
    assert not controller.clips_running


def test_second_batch_is_ignored_while_one_runs(qtbot, controller):
    gate = threading.Event()
    controller.clip_maker = lambda req, progress, cancelled: (gate.wait(5), req.out_dir / "x.mp4")[
        1
    ]
    assert controller.start_clips(VIDEO, make_shorts(1))
    assert controller.start_clips(VIDEO, make_shorts(1)) is False
    with qtbot.waitSignal(controller.clips_finished, timeout=5000):
        gate.set()


def test_default_folder_and_style_are_used_when_unset(tmp_path):
    repo = AnalysisRepository(db.connect(tmp_path / "h.sqlite3"))
    ctrl = AppController(repo, SettingsStore(tmp_path / "s2.json"))
    assert ctrl.settings.clip_style == "blur"
    assert ctrl.clips_folder().endswith("YouTube Factory")
    bad = Settings(clip_style="nonsense").normalized()
    assert bad.clip_style == "blur"


def test_failed_tool_download_fails_every_clip_with_a_clear_reason(qtbot, controller):
    from youtube_factory.services.tools import ToolsError

    def no_internet(progress, cancelled):
        progress("ffmpeg", 0.3)
        raise ToolsError("tools_download_failed")

    controller.ensure_tools = no_internet
    controller.clip_maker = lambda *a: pytest.fail("no clip may start without tools")
    preparing, failed = [], []
    controller.clips_preparing.connect(lambda t, f: preparing.append((t, f)))
    controller.clip_failed.connect(lambda s, r: failed.append(r))
    with qtbot.waitSignal(controller.clips_finished, timeout=5000) as blocker:
        controller.start_clips(VIDEO, make_shorts(2))
    assert preparing == [("ffmpeg", 0.3)]
    assert failed == [ru.ERR_TOOLS_DOWNLOAD] * 2
    assert blocker.args[:3] == [0, 2, False]


def test_demo_mode_never_makes_clips_even_with_a_real_video_id(controller):
    from youtube_factory.models import AnalysisMode

    assert not controller.can_make_clips(VIDEO, AnalysisMode.DEMO)
    assert controller.start_clips(VIDEO, make_shorts(1), AnalysisMode.DEMO) is False
    assert not controller.clips_running


def test_a_crash_in_tool_preparation_still_finishes_the_batch(qtbot, controller):
    """A thread that dies silently used to leave the screen waiting and Stop useless."""
    import http.client

    def exploding(progress, cancelled):
        raise http.client.IncompleteRead(b"", 5)  # not a ToolsError

    controller.ensure_tools = exploding
    failures = []
    controller.clip_failed.connect(lambda short, reason: failures.append(reason))
    with qtbot.waitSignal(controller.clips_finished, timeout=5000) as done:
        assert controller.start_clips(VIDEO, make_shorts(2))
    assert done.args[:3] == [0, 2, False]
    assert len(failures) == 2
    qtbot.waitUntil(lambda: not controller.clips_running, timeout=3000)


def test_a_crash_inside_one_clip_does_not_stop_the_others(qtbot, controller, tmp_path):
    def fake(req, progress, cancelled):
        if req.index == 1:
            raise RuntimeError("boom")
        return tmp_path / "ok.mp4"

    controller.clip_maker = fake
    with qtbot.waitSignal(controller.clips_finished, timeout=5000) as done:
        controller.start_clips(VIDEO, make_shorts(3))
    assert done.args[:3] == [2, 1, False]


# --- preview frames -------------------------------------------------------------------------------
def test_frames_arrive_one_by_one_and_the_batch_ends_with_a_summary(qtbot, controller):
    asked = []

    def fake(url, video_id, t, cancelled):
        asked.append((url, video_id, t))
        if t > 25 and len(asked) % 2 == 0:
            raise ClipError("clip_download_failed")
        return Path(f"/frames/{video_id}_{t}.jpg")

    controller.frame_maker = fake
    got = []
    controller.frame_ready.connect(lambda s, slot, p: got.append((s.hook, slot)))
    shorts = make_shorts(2)
    with qtbot.waitSignal(controller.frames_finished, timeout=5000) as blocker:
        assert controller.start_frames(VIDEO, shorts)
    ok, failed, cancelled, reason = blocker.args
    assert ok == len(got) and ok + failed == 6 and not cancelled
    assert {h for h, _ in got} == {"h0", "h1"}
    assert {a[1] for a in asked} == {VIDEO.video_id}
    assert asked[0][2] == controller.frame_times(VIDEO, shorts[0])[0]


def test_frames_give_up_when_every_frame_fails(qtbot, controller):
    calls = []

    def fake(url, video_id, t, cancelled):
        calls.append(t)
        raise ClipError("net_offline")

    controller.frame_maker = fake
    with qtbot.waitSignal(controller.frames_finished, timeout=5000) as blocker:
        controller.start_frames(VIDEO, make_shorts(5))
    assert len(calls) == 3  # not fifteen slow timeouts in a row
    assert blocker.args[0] == 0 and blocker.args[1] == 3 and blocker.args[3]


def test_frames_stop_quickly_on_cancel(qtbot, controller):
    started = threading.Event()

    def fake(url, video_id, t, cancelled):
        started.set()
        while not cancelled():
            time.sleep(0.01)
        raise ClipCancelled

    controller.frame_maker = fake
    with qtbot.waitSignal(controller.frames_finished, timeout=5000) as blocker:
        controller.start_frames(VIDEO, make_shorts(2))
        assert started.wait(3)
        controller.cancel_frames()
    assert blocker.args[2] is True


def test_demo_video_gets_no_frames_and_clips_have_priority(qtbot, controller):
    assert controller.start_frames(VideoInfo("", "", "Демо"), make_shorts()) is False
    release = threading.Event()

    def slow_clip(req, progress, cancelled):
        release.wait(3)
        return req.out_dir / "x.mp4"

    controller.clip_maker = slow_clip
    controller.frame_maker = lambda *a: Path("/x.jpg")
    with qtbot.waitSignal(controller.clips_finished, timeout=5000):
        assert controller.start_clips(VIDEO, make_shorts(1))
        assert controller.start_frames(VIDEO, make_shorts(1)) is False
        release.set()


def test_cached_frames_are_found_without_any_work(controller, tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBE_FACTORY_DATA_DIR", str(tmp_path / "d"))
    short = make_shorts(1)[0]
    times = controller.frame_times(VIDEO, short)
    assert controller.cached_frames(VIDEO, short) == [None, None, None]
    clipper.frame_path(VIDEO.video_id, times[1]).write_bytes(b"\xff\xd8 jpeg")
    found = controller.cached_frames(VIDEO, short)
    assert found[0] is None and found[1].endswith(".jpg") and found[2] is None
