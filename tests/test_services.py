import csv
import json

import pytest

from youtube_factory.models import Short, TranscriptSegment, VideoInfo
from youtube_factory.services import analyzer, demo, exporter
from youtube_factory.services.transcript_parser import (
    TranscriptError,
    parse_transcript,
    read_transcript_file,
)
from youtube_factory.services.url_parser import InvalidUrlError, extract_video_id

VID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "text",
    [
        f"https://www.youtube.com/watch?v={VID}",
        f"https://youtube.com/watch?v={VID}&t=42s&list=abc",
        f"https://youtu.be/{VID}?si=xyz",
        f"https://www.youtube.com/shorts/{VID}",
        f"https://www.youtube.com/embed/{VID}",
        f"m.youtube.com/watch?v={VID}",
        f"  {VID}  ",
    ],
)
def test_extract_video_id(text):
    assert extract_video_id(text) == VID


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "hello",
        "https://example.com/watch?v=" + VID,
        "https://www.youtube.com/watch?v=short",
        "https://www.youtube.com/",
    ],
)
def test_extract_video_id_invalid(text):
    with pytest.raises(InvalidUrlError):
        extract_video_id(text)


SRT = """1
00:00:01,000 --> 00:00:05,500
Привет, это <i>тест</i>.

2
00:00:05,500 --> 00:00:10,000
Второй субтитр!
"""

VTT = """WEBVTT

00:00:01.000 --> 00:00:04.000
Первая строка

00:00:04.000 --> 00:01:10.250
Вторая строка
"""


def test_parse_srt():
    segs, timed = parse_transcript(SRT)
    assert timed
    assert len(segs) == 2
    assert segs[0].text == "Привет, это тест."
    assert segs[1].start_sec == 5.5


def test_parse_vtt_with_bom():
    segs, timed = parse_transcript("﻿" + VTT)
    assert timed and len(segs) == 2
    assert segs[1].end_sec == pytest.approx(70.25)


def test_parse_plain_has_estimated_timing():
    segs, timed = parse_transcript("Первое предложение. Второе предложение! Третье?")
    assert not timed
    assert len(segs) == 3
    assert segs[1].start_sec == pytest.approx(segs[0].end_sec)


def test_empty_transcript():
    with pytest.raises(TranscriptError):
        parse_transcript("  \n ")


def test_read_file_cyrillic_name_and_cp1251(tmp_path):
    p = tmp_path / "субтитры.srt"
    p.write_bytes(SRT.encode("cp1251"))
    segs, timed = read_transcript_file(p)
    assert timed and "тест" in segs[0].text


def test_read_file_wrong_type(tmp_path):
    p = tmp_path / "x.docx"
    p.write_text("a")
    with pytest.raises(TranscriptError):
        read_transcript_file(p)


def test_read_file_missing(tmp_path):
    with pytest.raises(TranscriptError):
        read_transcript_file(tmp_path / "нет.txt")


def test_demo_analysis_is_valid_and_deterministic():
    segs = demo.demo_segments()
    a = analyzer.analyze_segments(segs)
    b = analyzer.analyze_segments(segs)
    assert [s.title for s in a] == [s.title for s in b]
    assert 5 <= len(a) <= 10
    for s in a:
        assert 0 <= s.score <= 100
        assert s.hook and s.title and s.description and s.reason
        assert s.hashtags[0] == "#shorts"
        assert 15 <= s.end_sec - s.start_sec <= 60.5
    spans = sorted((s.start_sec, s.end_sec) for s in a)
    assert all(spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1))


def test_analysis_too_short():
    with pytest.raises(analyzer.AnalysisError):
        analyzer.analyze_segments([TranscriptSegment(0, 5, "слишком коротко")])


def test_analysis_cancel():
    with pytest.raises(analyzer.AnalysisCancelled):
        analyzer.analyze_segments(demo.demo_segments(), is_cancelled=lambda: True)


def test_format_range():
    assert analyzer.format_range(134, 182) == "02:14 – 03:02"
    assert analyzer.format_time(3725) == "1:02:05"


def _shorts():
    return [
        Short(
            134,
            182,
            "Хук «тест»",
            "Название; с точкой",
            "Описание\nв две строки",
            ["#shorts", "#тест"],
            77,
            "Причина",
            is_favorite=True,
        )
    ]


def test_export_csv_has_bom_and_cyrillic(tmp_path):
    p = tmp_path / "экспорт.csv"
    exporter.export_csv(p, _shorts())
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(raw.decode("utf-8-sig").splitlines(), delimiter=";"))
    assert rows[0] == exporter.CSV_HEADERS
    assert rows[1][0] == "02:14 – 03:02" and rows[1][-1] == "да"


def test_export_json_roundtrip(tmp_path):
    p = tmp_path / "out.json"
    video = VideoInfo(VID, "https://youtu.be/" + VID, "Заголовок", "Канал", 300)
    exporter.export_json(p, video, _shorts())
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["video"]["title"] == "Заголовок"
    assert data["shorts"][0]["score"] == 77
    assert "Хук" in p.read_text(encoding="utf-8")


def test_export_error(tmp_path):
    with pytest.raises(exporter.ExportError):
        exporter.export_csv(tmp_path / "нет" / "папки" / "a.csv", _shorts())


def test_short_to_text_contains_all_fields():
    text = exporter.short_to_text(_shorts()[0])
    for part in ("02:14 – 03:02", "Хук", "Название", "Описание", "#тест", "77/100", "Причина"):
        assert part in text


# --- quality of the moment finder (labelled transcript in tests/analyzer_corpus.py) -------------
import analyzer_corpus as corpus  # noqa: E402


def _ranked(punctuated, lang="ru"):
    data = corpus.build(punctuated, lang)
    return data, analyzer.analyze_segments(data.segments)


CASES = [
    (True, "ru"),
    (False, "ru"),
    (True, "en"),
    (False, "en"),
]
CASE_IDS = ["ru", "ru-auto-captions", "en", "en-auto-captions"]


@pytest.mark.parametrize(("punctuated", "lang"), CASES, ids=CASE_IDS)
def test_best_moments_are_the_planted_great_ones(punctuated, lang):
    data, shorts = _ranked(punctuated, lang)
    top = shorts[:4]
    found = {
        name
        for name, rng in data.good.items()
        for s in top
        if corpus.overlap((s.start_sec, s.end_sec), rng) >= 0.6 * (s.end_sec - s.start_sec)
        and corpus.overlap((s.start_sec, s.end_sec), rng) >= 0.5 * (rng[1] - rng[0])
    }
    assert found == set(data.good), f"only found {sorted(found)}"


@pytest.mark.parametrize(("punctuated", "lang"), CASES, ids=CASE_IDS)
def test_greeting_sponsor_filler_and_outro_are_never_offered(punctuated, lang):
    data, shorts = _ranked(punctuated, lang)
    for s in shorts:
        length = s.end_sec - s.start_sec
        wasted = sum(corpus.overlap((s.start_sec, s.end_sec), r) for r in data.trash.values())
        assert wasted <= 0.25 * length, f"{s.title!r} is {wasted / length:.0%} dead air"
    for name in ("intro", "sponsor", "outro"):
        assert all(
            corpus.overlap((s.start_sec, s.end_sec), data.ranges[name]) < 5 for s in shorts
        ), name


def test_shorts_start_where_a_sentence_starts():
    data, shorts = _ranked(True)
    for s in shorts:
        assert min(abs(s.start_sec - t) for t in data.sentence_starts) < 0.05


def test_titles_and_hooks_are_readable_and_distinct():
    _data, shorts = _ranked(False)  # auto-captions: lower case, no punctuation
    titles = [s.title for s in shorts]
    assert len(set(titles)) == len(titles)
    for s in shorts:
        assert s.hook[:1].isupper() and s.title[:1].isupper()
        assert len(s.title) <= 70 and len(s.hook) <= 91
        assert not s.hook.lower().startswith(("и ", "а ", "но ", "ну "))


def test_reasons_are_specific_not_generic():
    _data, shorts = _ranked(True)
    assert len({s.reason for s in shorts[:4]}) >= 3


def test_scores_are_spread_not_a_wall_of_the_same_number():
    _data, shorts = _ranked(True)
    scores = [s.score for s in shorts]
    assert scores == sorted(scores, reverse=True)
    assert max(scores) - min(scores) >= 15 and max(scores) < 100


def test_overlapping_and_unsorted_cues_are_tolerated():
    segs = [
        TranscriptSegment(10.0, 16.0, "почему большинство каналов не растёт дальше первой сотни?"),
        TranscriptSegment(0.0, 5.0, "всем привет меня зовут алексей и в этом видео мы поговорим"),
        TranscriptSegment(14.0, 22.0, "я проверил сорок семь каналов за два года и нашёл причину"),
        TranscriptSegment(21.0, 30.0, "после этого просмотры выросли в три раза за месяц"),
        TranscriptSegment(
            30.0, 40.0, "вопрос в начале работает лучше любого заголовка, запомните это"
        ),
    ]
    shorts = analyzer.analyze_segments(segs)
    assert shorts and all(s.end_sec > s.start_sec for s in shorts)


def test_long_video_is_analysed_quickly():
    import time

    base = corpus.build(True).segments
    length = base[-1].end_sec + 2
    segs = [
        TranscriptSegment(s.start_sec + k * length, s.end_sec + k * length, s.text)
        for k in range(40)  # ~2 hours
        for s in base
    ]
    started = time.perf_counter()
    shorts = analyzer.analyze_segments(segs)
    assert time.perf_counter() - started < 8
    assert 5 <= len(shorts) <= 10


def test_every_short_carries_a_readable_text_of_what_is_said():
    _data, shorts = _ranked(False)  # auto-captions: no capitals, no full stops
    for s in shorts:
        assert s.excerpt[:1].isupper() and s.excerpt.rstrip().endswith((".", "!", "?"))
        assert len(s.excerpt) > 60


def test_a_moment_includes_the_setup_its_first_sentence_refers_to():
    # "На самом деле это худшее…" is meaningless without "Есть миф, что нужно выпускать каждый день"
    data, shorts = _ranked(True)
    rng = data.ranges["good_myth"]
    mine = [s for s in shorts if corpus.overlap((s.start_sec, s.end_sec), rng) > 10]
    assert mine and mine[0].excerpt.lower().startswith("есть миф")


def test_a_moment_never_ends_by_announcing_the_next_topic():
    for s in analyzer.analyze_segments(demo.demo_segments()):
        last_line = s.excerpt.rstrip(".!? ").split(". ")[-1].lower()
        assert not last_line.startswith(("теперь", "дальше", "далее", "итак")), s.excerpt


def test_sound_tags_are_not_words_and_a_laugh_points_at_the_line_before_it():
    def cue(t, text):
        return TranscriptSegment(t, t + 4.0, text)

    plain = [
        cue(0, "we tested the new editor on a normal tuesday afternoon with the whole team"),
        cue(5, "the first export took about eleven minutes which was perfectly fine for us"),
        cue(10, "then we moved the project to another folder and opened it again later"),
        cue(15, "the colour settings stayed exactly as they were before the move happened"),
        cue(20, "after that the support team answered our question within a couple of hours"),
        cue(25, "so the whole week was calm and the schedule was kept without any trouble"),
        cue(30, "on friday we simply wrote down what went well and what could be better"),
        cue(35, "and honestly nobody had any complaints about the tools we were using then"),
        cue(40, "at the end of the month we planned the next round of small experiments"),
        cue(45, "that plan was shared with everybody before the weekend started for real"),
    ]
    funny = list(plain)
    funny[6] = cue(
        30, "on friday the intern deleted the entire project and blamed the cat [Laughter]"
    )
    funny.insert(7, cue(34.5, "[Laughter] [Music]"))
    base = analyzer.analyze_segments(plain)
    shorts = analyzer.analyze_segments(funny)
    assert all("[" not in s.excerpt and "music" not in s.excerpt.lower() for s in shorts)
    assert any("reaction" in s.reason or "зал" in s.reason for s in shorts)
    assert shorts[0].score >= base[0].score
    assert shorts[0].start_sec <= 30 <= shorts[0].end_sec


def test_a_question_word_alone_is_not_a_hook_without_punctuation():
    # "what else can I say" and "when I started" begin statements, not questions
    segs = [
        TranscriptSegment(0, 4, "what else can i say about the weather in the north"),
        TranscriptSegment(5, 9, "when i started i had no idea where the road would lead"),
    ] + corpus.build(False, "en").segments[:0]
    units = analyzer._build_units(segs)
    for u in units:
        analyzer._score_unit(u, punctuated=False)
    assert not any(u.question for u in units)
