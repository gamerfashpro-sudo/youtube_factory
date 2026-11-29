"""Local heuristic engine that proposes Shorts from a timed transcript.

The engine is deterministic and works offline. Generated texts are in Russian because
they are shown directly in the user interface.

How a moment is chosen
----------------------
1. The transcript is cut into *units* (roughly sentences). Real speech and automatic
   captions often have no punctuation, so pauses and cue borders are used as well.
2. Every unit gets an *interest value* from small Russian/English lexicons: questions,
   myths and "on the contrary" claims, surprises, concrete numbers, results, advice,
   emotion. Greetings, "like and subscribe", sponsor reads, meta talk ("what else
   to say") and filler words are marked as *dead air* instead.
3. Every window of units 20-58 s long is scored: how strong the first seconds are
   (a Short is won or lost there), how interesting the body is, whether the idea is
   self-contained and pays off, whether it starts and ends cleanly, plus length and
   pace. Dead air cuts the score hard.
4. The best windows are picked greedily, skipping overlaps and near-duplicates of what
   is already chosen. Beyond the first few, only really good moments are added.

Nothing here calls the network; the weights were tuned on labelled transcripts
(see tests/analyzer_corpus.py).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from youtube_factory.models import Short, TranscriptSegment

MIN_WINDOW_SEC = 15.0
MAX_WINDOW_SEC = 58.0
IDEAL_MIN_SEC = 28.0
IDEAL_MAX_SEC = 45.0
MIN_WORDS_TOTAL = 30
MIN_SHORTS = 5
MAX_SHORTS = 10
MIN_GUARANTEED = 3  # even a dull video gets this many, the best it has
ACCEPT_FLOOR = 30.0  # after that, nothing below this is offered
EXTRA_SHORT_FLOOR = 45.0  # beyond MIN_SHORTS only moments at least this good are added
EXTRA_SHORT_RELATIVE = 0.6  # ...and at least this share of the best moment's score

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+(?:-[A-Za-zА-Яа-яЁё0-9]+)*")
_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")
_TERMINAL = (".", "!", "?", "…")

_LENGTH_CLASSES = (25.0, 35.0, 45.0)  # seconds; candidates are kept per class
STRONG_INTEREST = 3.5  # a unit this interesting carries a moment
_BODY_SIGNALS = frozenset({"numbers", "result", "surprise", "story", "advice", "reaction"})
PAUSE_SEC = 0.4  # a silence at least this long is treated as a sentence border
SOFT_UNIT_WORDS = 18  # a unit this long ends at the next cue border
HARD_UNIT_WORDS = 40

STOPWORDS = frozenset(
    """
    это как что так вот все всё его она они мы вы для при над под или если когда потому очень
    тоже есть быть был была были будет может можно нужно который которая которые только уже еще
    ещё даже там тут здесь себя свой наш ваш этот эта эти того меня тебя нас вас мне тебе нам
    вам него неё них ним ней них такой такая такие какой какая какие чтобы чего кого тогда
    после перед между через этого этой этом этих также this that with from have your they them
    what when then than just very will would there about into
    """.split()
)

# --- lexicons ------------------------------------------------------------------------------------


def _rx(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE)


# Text is lower-cased and "ё" → "е" before matching, so patterns are written with "е".
# Captions without punctuation never show a "?", so a question is guessed from its first words.
# Only openers that are almost always real questions: "what/when/как/что" start statements too.
_QUESTION_WORDS = _rx(
    r"^(почему|зачем|сколько|можно ли|правда ли|а что если|что если|как вы думаете|"
    r"why|what if|is it true|can you|did you|do you|have you|would you|how come)\b"
)
_MYTH = _rx(
    r"\bмиф",
    r"на самом деле",
    r"\bвсе думают",
    r"\bмногие думают",
    r"\bобычно (думают|считают)",
    r"\bникто не (знает|говорит|ожидал|рассказывает)",
    r"\bправда в том",
    r"\bвсе ошибаются",
    r"\bworst\b|\bmyth\b|\bactually\b|\bnobody\b",
    r"\bthe truth is\b|\bhere.s the thing\b|\bwhat nobody tells you\b|\bmost people (think|believe)\b",
    r"\bcontrary to\b|\bthat.s (not|a lie)\b|\bwrong\b",
)
_MISTAKE = _rx(r"\bошибк", r"\bне делайте\b", r"\bникогда не\b", r"\bхудш", r"\bmistake")
_SURPRISE = _rx(
    r"\bнеожиданн",
    r"\bвдруг\b",
    r"\bвнезапно\b",
    r"\bоказалось\b",
    r"не пове(рил|рила|рили)",
    r"\bшок",
    r"\bневероятн",
    r"\bне ожидал",
    r"\bудивил",
    r"\bслучилось\b",
    r"\bсамое (неожиданное|странное|важное|главное|страшное)",
    r"\bunexpected|\bsuddenly|\bshocking|\bincredible|\bcouldn.t believe",
    r"\byou won.t believe\b|\bturns out\b|\bout of nowhere\b|\bi was (shocked|stunned)\b",
    r"\bwhat happened next\b|\bI never expected\b",
)
_ADVICE = _rx(
    r"\bзапомните\b",
    r"\bпростое правило\b",
    r"\bправило\b",
    r"\bсовет\b",
    r"\bлайфхак",
    r"\bсделайте\b",
    r"\bпопробуйте\b",
    r"\bсамое (главное|важное)\b",
    r"\bсекрет",
    r"\bрешают все\b",
    r"\bremember\b|\btip\b|\bsecret\b|\brule\b",
    r"\bthe (key|trick) is\b|\bstop doing\b|\bdon.t (ever )?(do|start)\b|\bhere.s how\b",
    r"\bnumber one\b|\bthe most important\b|\bhere.s what (to do|works)\b",
)
_RESULT = _rx(
    r"\bв итоге\b",
    r"\bрезультат",
    r"\bпривел[аио]?\b",
    r"\bвыросл[аио]?\b",
    r"\bстало\b",
    r"\bзаработал",
    r"\bнабрал",
    r"\bполучил",
    r"в (два|три|четыре|пять|шесть|семь|восемь|девять|десять|\d+) раз",
    r"\bвсего\b.*\d",
    r"\bresult\b|\bended up\b|\bturned out\b",
)
_STORY = _rx(
    r"^и (вот )?(тогда|тут|вдруг)",
    r"\bоднажды\b",
    r"\bя (начал|начала|пробовал|пробовала|решил|решила|проснулся|проснулась|открыл|открыла)\b",
    r"\bпотом я\b",
    r"\bтогда случилось\b",
    r"\bкогда я\b",
    r"\bonce\b|\bi started\b|\bthen i\b",
)
_EMOTION = _rx(
    r"\bневероятно",
    r"\bужас",
    r"\bкруто\b",
    r"\bпотрясающе",
    r"\bстрашно\b",
    r"\bлучший\b|\bлучшее\b",
    r"\bогромн",
    r"\bбесплатно\b",
    r"\bопасно\b",
    r"\bamazing|\bhuge\b|\bfree\b",
)
_CONTRAST = _rx(r"\bно\b", r"\bоднако\b", r"\bзато\b", r"\bхотя\b", r"\bbut\b", r"\bhowever\b")
_QUANTITY = _rx(
    r"\d",
    r"\b(тысяч|тысячи|тысяча|миллион\w*|миллиард\w*|процент\w*|сотн\w+)\b",
    r"\bв (два|три|четыре|пять|десять|сто) раза?\b",
)

# Dead air: things nobody wants as the content of a Short.
_GREETING = _rx(
    r"^(всем )?(привет|здравствуйте|добрый (день|вечер))",
    r"\bменя зовут\b",
    r"\bв этом (видео|ролике|выпуске)\b",
    r"\bсегодня (мы|я) (поговорим|расскажу|разберем|посмотрим)",
    r"\bдобро пожаловать\b",
    r"\bустраивайтесь\b",
    r"\bпоехали\b",
    r"\bwelcome (back )?to\b|\bin this video\b|\bhey guys\b|\bhello everyone\b",
    r"^(hi|hey|hello)\b|\bwhat.s up\b|\bbefore we (start|begin|get started)\b|\blet.s get (into|started)\b",
    r"\bmy name is\b|\btoday (we|i).(re|m|ll)? ?(going to|gonna)?\b.*\b(talk|show|look)",
)
_OUTRO = _rx(
    r"\bспасибо за просмотр",
    r"\bподписывайтесь\b",
    r"\bподпишитесь\b",
    r"\bставьте лайк",
    r"\bколокольчик",
    r"\bдо встречи\b",
    r"\bвсем пока\b",
    r"\bна этом (все|всё)\b",
    r"\bв комментариях\b",
    r"\bthanks for watching\b|\bsubscribe\b|\bsee you (in the )?next\b|\bsmash\b",
    r"\bhit the (like|bell)\b|\bleave a comment\b|\bdon.t forget to\b|\bcheck out my\b",
    r"\bsee you (later|soon|next time)\b|\bbye\b",
)
_SPONSOR = _rx(
    r"\bспонсор",
    r"\bпромокод",
    r"\bскидк",
    r"\bреклам",
    r"\bпартнер",
    r"\bпо ссылке\b",
    r"\bссылка в описании\b",
    r"\bв описании\b",
    r"\bsponsor",
    r"\bpromo code\b|\bdiscount\b|\bsponsored\b|\blink in the description\b",
    r"\bbrought to you by\b|\buse (the )?code\b|\bthis video is\b.*\bsponsor|\bpercent off\b",
)
_META = _rx(
    r"\bчто еще сказать\b",
    r"\bдальше мы (немного )?поговорим\b",
    r"\bтеперь (про|о) ",
    r"\bперейдем к\b",
    r"\bмного людей\b",
    r"\bвсе было хорошо\b",
    r"\bвроде бы\b",
    r"\bне так важно\b",
    r"\bобычн(ый|ая|ое|ые|ую)\b.*\bобычн",
    r"\blet.s move on\b|\bnext topic\b",
    r"\bwhat else (can i|to) say\b|\bnext,? (we|i) (will|ll)\b|\bit does not matter\b",
    r"\b(a|the) (regular|normal|usual) (microphone|camera|lamp|light)\b|\bthere were (a lot|many)\b",
    r"\bnow,? (about|let.s talk about)\b|\beverything was (fine|good)\b|\bi think\.?$",
)
_FILLER_WORDS = frozenset(
    "ну короче вот значит типа собственно типо блин эээ ээ эм мм um uh basically literally".split()
)
_FILLER_PHRASES = re.compile(r"(как бы|в общем|в принципе|you know|i mean)")

# Openers that only make sense after the previous sentence.
_DEPENDENT_STRONG = _rx(
    r"^(и|а|но|да|же|ведь|потому|поэтому|либо|или|если|чтобы|который|которая|которые|то есть|"
    r"так что|либо|and|but|so|because)\b"
)
_DEPENDENT_WEAK = _rx(
    r"^(он|она|оно|они|его|ее|их|этот|эта|эти|там|тут|тогда|так|еще|также|значит|вот|кстати)\b"
)
# A sentence that only announces the next topic: it must not be the last line of a Short.
_TRANSITION = re.compile(
    r"^(а )?(теперь|дальше|далее|следующ\w+|перейд\w+|итак|now|next|so let.s)\b"
)
_ANAPHORA = re.compile(r"\b(это|этот|эта|эти|он|она|оно|они|его|ее|их|там|тот|та|те)\b")
_DANGLING_END = frozenset(
    """
    и а но что чтобы как потому если или который в на с к по за для от из у о об же бы ли не то
    and or but the of to in on with
    """.split()
)


# Sound descriptions that captions put in brackets: [Music], [Laughter], ♪, (аплодисменты)
_SOUND_TAG = re.compile(
    r"\[[^\]]{1,40}\]|♪+|♫+|\((?:music|applause|laughter|музыка|аплодисменты|смех)\)", re.I
)
_REACTION = re.compile(
    r"laugh|applause|cheer|gasp|смех|смеются|аплодисмент|овации|хохот|\bаха\b", re.I
)
REACTION_WINDOW_SEC = 3.0  # a laugh this soon after a line is the audience reacting to it

# --- data ----------------------------------------------------------------------------------------


class AnalysisError(ValueError):
    """Raised when the transcript is too short or has nothing to analyse."""


class AnalysisCancelled(Exception):
    """Raised when the caller cancels the analysis."""


@dataclass(slots=True)
class _Unit:
    start: float
    end: float
    text: str
    norm: str  # lower case, "ё" → "е", no punctuation
    n_words: int
    terminal: bool  # ends with . ! ? …
    pause_before: bool
    pause_after: bool = False
    stems: frozenset[str] = frozenset()
    interest: float = 0.0
    opener: float = 0.0  # how well this unit works as the first line of a Short
    dead: float = 0.0  # 0..1, share of this unit that is greeting/outro/sponsor/filler
    signals: frozenset[str] = frozenset()
    question: bool = False
    reaction: bool = False  # the audience laughed or applauded right after this line

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(slots=True)
class _Candidate:
    first: int
    last: int
    start_sec: float
    end_sec: float
    score: float
    signals: list[str] = field(default_factory=list)


# --- text helpers --------------------------------------------------------------------------------


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(text)]


def _norm(text: str) -> str:
    return " ".join(_words(text.lower().replace("ё", "е")))


def _stem(word: str) -> str:
    return word[:5]


def _content_stems(norm: str) -> frozenset[str]:
    return frozenset(_stem(w) for w in norm.split() if len(w) >= 4 and w not in STOPWORDS)


def _keywords(text: str, limit: int) -> list[str]:
    counts = Counter(w for w in _words(text) if len(w) >= 4 and w not in STOPWORDS)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    return [w for w, _ in ranked[:limit]]


# --- 1. units ------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Piece:
    start: float
    end: float
    text: str
    cue_end: bool  # the cue (not just the sentence) ends here


def _clean_segments(segments: list[TranscriptSegment]) -> list[TranscriptSegment]:
    """Drop empty cues, sort, and make sure cues never overlap in time."""
    cues = sorted(
        (
            TranscriptSegment(s.start_sec, s.end_sec, _SOUND_TAG.sub(" ", s.text))
            for s in segments
            if s.end_sec > s.start_sec
        ),
        key=lambda s: (s.start_sec, s.end_sec),
    )
    cues = [c for c in cues if c.text.strip()]
    out: list[TranscriptSegment] = []
    for i, cue in enumerate(cues):
        end = cue.end_sec
        if i + 1 < len(cues) and cues[i + 1].start_sec < end:
            end = max(cue.start_sec + 0.2, cues[i + 1].start_sec)
        out.append(TranscriptSegment(cue.start_sec, end, re.sub(r"\s+", " ", cue.text).strip()))
    return out


def _pieces(cues: list[TranscriptSegment]) -> list[_Piece]:
    """Split cues at sentence ends, sharing the cue's time by text length."""
    pieces: list[_Piece] = []
    for cue in cues:
        parts = [p for p in _SENTENCE_RE.split(cue.text) if p]
        total = sum(len(p) for p in parts) or 1
        t = cue.start_sec
        span = cue.end_sec - cue.start_sec
        for k, part in enumerate(parts):
            end = cue.end_sec if k == len(parts) - 1 else t + span * len(part) / total
            pieces.append(_Piece(t, end, part, cue_end=k == len(parts) - 1))
            t = end
    return pieces


def _build_units(segments: list[TranscriptSegment]) -> list[_Unit]:
    pieces = _pieces(_clean_segments(segments))
    units: list[_Unit] = []
    cur: list[_Piece] = []

    def flush() -> None:
        if not cur:
            return
        text = " ".join(p.text for p in cur)
        norm = _norm(text)
        if norm:
            prev_end = units[-1].end if units else None
            units.append(
                _Unit(
                    start=cur[0].start,
                    end=cur[-1].end,
                    text=text,
                    norm=norm,
                    n_words=len(norm.split()),
                    terminal=text.rstrip().endswith(_TERMINAL),
                    pause_before=prev_end is None or cur[0].start - prev_end >= PAUSE_SEC,
                )
            )
        cur.clear()

    for k, piece in enumerate(pieces):
        cur.append(piece)
        nxt = pieces[k + 1] if k + 1 < len(pieces) else None
        if nxt is None:
            break
        words = sum(len(p.text.split()) for p in cur)
        gap = nxt.start - piece.end
        ends_sentence = piece.text.rstrip().endswith(_TERMINAL)
        if (
            ends_sentence
            or gap >= PAUSE_SEC
            or (words >= SOFT_UNIT_WORDS and piece.cue_end)
            or words >= HARD_UNIT_WORDS
        ):
            flush()
    flush()
    for a, b in zip(units, units[1:], strict=False):
        a.pause_after = b.pause_before
    if units:
        units[-1].pause_after = True
    return units


def _mark_reactions(units: list[_Unit], segments: list[TranscriptSegment]) -> None:
    """[Laughter] and [Applause] cues point at the line that was just said."""
    times = sorted(s.start_sec for s in segments if _REACTION.search(s.text))
    if not times:
        return
    k = 0
    for unit in units:
        while k < len(times) and times[k] < unit.start:
            k += 1
        unit.reaction = k < len(times) and times[k] <= unit.end + REACTION_WINDOW_SEC


# --- 2. unit values ------------------------------------------------------------------------------


def _has(rx: re.Pattern[str], text: str) -> bool:
    return rx.search(text) is not None


def _is_punctuated(segments: list[TranscriptSegment]) -> bool:
    texts = [s.text.rstrip() for s in segments if s.text.strip()]
    if not texts:
        return False
    return sum(t.endswith(_TERMINAL) for t in texts) / len(texts) >= 0.3


def _score_unit(unit: _Unit, punctuated: bool) -> None:
    text = unit.norm
    signals: set[str] = set()
    interest = 0.0
    opener = 0.0

    asks = unit.text.rstrip().endswith("?") or (
        not punctuated and _has(_QUESTION_WORDS, text) and unit.n_words >= 3
    )
    unit.question = asks
    if asks:
        signals.add("question")
        opener += 10.0 if unit.text.rstrip().endswith("?") else 5.5
        interest += 2.0
    if _has(_MYTH, text):
        signals.add("myth")
        opener += 9.0
        interest += 3.0
    if _has(_MISTAKE, text):
        signals.add("mistake")
        opener += 7.0
        interest += 2.5
    if _has(_SURPRISE, text):
        signals.add("surprise")
        opener += 7.5
        interest += 3.0
    if _has(_ADVICE, text):
        signals.add("advice")
        opener += 6.5
        interest += 2.5
    if _has(_RESULT, text):
        signals.add("result")
        opener += 3.0
        interest += 2.5
    if _has(_STORY, text):
        signals.add("story")
        opener += 4.0
        interest += 1.5
    if _has(_QUANTITY, text):
        signals.add("numbers")
        opener += 3.5
        interest += 2.0
    if _has(_EMOTION, text):
        signals.add("emotion")
        opener += 1.5
        interest += 1.5
    if _has(_CONTRAST, text):
        signals.add("contrast")
        interest += 1.0
    if unit.reaction:
        signals.add("reaction")
        opener += 3.0
        interest += 3.0
    if "!" in unit.text:
        interest += 0.5

    # information density: share of distinct content stems among the words
    density = len(unit.stems) / max(1, unit.n_words)
    interest += 2.0 * min(1.0, density / 0.5) - 0.5

    filler = sum(1 for w in unit.norm.split() if w in _FILLER_WORDS)
    filler += 2 * len(_FILLER_PHRASES.findall(unit.norm))
    filler_share = filler / max(1, unit.n_words)
    dead = 0.0
    for rx in (_GREETING, _OUTRO, _SPONSOR, _META):
        if _has(rx, text):
            dead = 1.0
    if filler_share >= 0.18:
        dead = max(dead, min(1.0, filler_share * 3))
    if unit.n_words <= 3:
        dead = max(dead, 0.4)  # "Вроде бы." and other crumbs carry nothing
    if dead and signals - {"numbers"}:
        # "…промокод старт, чтобы получить скидку": an ad or a CTA does not become interesting
        # just because it contains a number or an imperative.
        signals &= {"numbers"}

    # "На самом деле это худшее…": "это" needs the sentence before it to mean anything
    if _ANAPHORA.search(" ".join(text.split()[:5])) and "story" not in signals:
        opener -= 8.0
    if _has(_DEPENDENT_STRONG, text) and "story" not in signals:
        opener -= 10.0
    elif _has(_DEPENDENT_WEAK, text) and "story" not in signals:
        opener -= 4.0

    unit.signals = frozenset(signals)
    unit.interest = max(0.0, min(7.0, interest)) * (1.0 - dead)
    unit.opener = max(-12.0, min(14.0, opener)) if not dead else -12.0
    unit.dead = dead


# --- 3. windows ----------------------------------------------------------------------------------


def _length_points(duration: float) -> float:
    if IDEAL_MIN_SEC <= duration <= IDEAL_MAX_SEC:
        return 10.0
    if duration < IDEAL_MIN_SEC:
        return max(0.0, 8.0 * (duration - MIN_WINDOW_SEC) / (IDEAL_MIN_SEC - MIN_WINDOW_SEC))
    return max(2.0, 10.0 - 8.0 * (duration - IDEAL_MAX_SEC) / (MAX_WINDOW_SEC - IDEAL_MAX_SEC))


def _score_window(
    units: list[_Unit], i: int, j: int, repeated: int, distinct: int
) -> tuple[float, list[str]]:
    win = units[i : j + 1]
    first = win[0]
    duration = win[-1].end - first.start
    words = sum(u.n_words for u in win)
    signals: list[str] = []

    # first seconds: the opener, with a smaller share from the second unit
    opener = first.opener
    if len(win) > 1:
        opener = max(opener, win[1].opener * 0.55)
    opener = max(-12.0, min(14.0, opener))
    if opener >= 6:
        signals.extend(sorted(first.signals | (win[1].signals if len(win) > 1 else frozenset())))

    # body
    interests = [u.interest for u in win]
    body = sum(interests) / len(interests) * 4.2 + max(interests) * 1.4
    for unit in win:
        for name in sorted(unit.signals & _BODY_SIGNALS):
            if name not in signals:
                signals.append(name)

    # fluff after the last strong line only makes the Short longer, not better
    strong = [k for k, u in enumerate(win) if u.interest >= STRONG_INTEREST]
    if strong:
        body -= 3.0 * (len(win) - 1 - strong[-1])

    # payoff: the idea is delivered, not just announced
    payoff = 0.0
    tail = win[len(win) // 2 :]
    if any("result" in u.signals or "numbers" in u.signals for u in tail):
        payoff += 6.0
        signals.append("payoff")
    if first.question and len(win) >= 3 and not win[1].question:
        payoff += 5.0
        signals.append("answer")
    if any("surprise" in u.signals for u in win) and any("story" in u.signals for u in win):
        payoff += 3.0

    cohesion = 10.0 * min(1.0, 1.6 * repeated / distinct) if distinct else 0.0

    boundary = 0.0
    if first.pause_before:
        boundary += 3.0
    last = win[-1]
    if last.terminal or last.pause_after:
        boundary += 4.0
    if last.norm.split()[-1] in _DANGLING_END and not last.terminal:
        boundary -= 6.0
    if last.dead:
        boundary -= 8.0
    if _TRANSITION.search(last.norm) and last is not first:
        boundary -= 9.0

    pace = words / duration if duration > 0 else 0.0
    pace_points = 4.0 if 1.9 <= pace <= 3.6 else (1.0 if 1.4 <= pace <= 4.2 else -3.0)

    raw = (
        20.0 + opener + body + payoff + cohesion + boundary + _length_points(duration) + pace_points
    )

    dead_share = sum(u.dead * u.duration for u in win) / duration if duration > 0 else 0.0
    raw *= max(0.0, 1.0 - 1.3 * dead_share)
    if first.dead:
        raw *= 0.45
    if "myth" in signals or "mistake" in signals:
        signals.append("claim")
    return max(0.0, min(100.0, raw)), signals


def _build_candidates(units: list[_Unit]) -> list[_Candidate]:
    """For every first unit keep its best window in each length class.

    Several lengths per start matter: the single best window of a start may swallow a
    neighbour that is better, and a shorter one is then the only way to use both.
    """
    best: list[_Candidate] = []
    n = len(units)
    for i in range(n):
        start = units[i].start
        stems: Counter[str] = Counter()
        repeated = 0
        top: dict[int, _Candidate] = {}
        for j in range(i, n):
            duration = units[j].end - start
            if duration > MAX_WINDOW_SEC and j > i:
                break
            for stem in units[j].stems:
                stems[stem] += 1
                if stems[stem] == 2:
                    repeated += 1
            if duration < MIN_WINDOW_SEC or duration > MAX_WINDOW_SEC:
                continue
            score, signals = _score_window(units, i, j, repeated, len(stems))
            bucket = sum(duration >= edge for edge in _LENGTH_CLASSES)
            if bucket not in top or score > top[bucket].score + 1e-9:
                top[bucket] = _Candidate(i, j, start, units[j].end, score, signals)
        best.extend(top.values())
    return best


# --- 4. selection --------------------------------------------------------------------------------


def _target_count(total_sec: float, available: int) -> int:
    wanted = max(MIN_SHORTS, min(MAX_SHORTS, round(total_sec / 90)))
    return min(wanted, available)


def _overlaps(cand: _Candidate, chosen: list[_Candidate]) -> bool:
    return any(cand.start_sec < c.end_sec and c.start_sec < cand.end_sec for c in chosen)


def _window_stems(units: list[_Unit], cand: _Candidate) -> frozenset[str]:
    out: set[str] = set()
    for u in units[cand.first : cand.last + 1]:
        out |= u.stems
    return frozenset(out)


def _similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _select(units: list[_Unit], candidates: list[_Candidate], count: int) -> list[_Candidate]:
    """Greedy pick of the best windows: no overlaps, no near-duplicates of what is chosen."""
    chosen: list[_Candidate] = []
    cache: dict[tuple[int, int], frozenset[str]] = {}

    def stems_of(c: _Candidate) -> frozenset[str]:
        key = (c.first, c.last)
        if key not in cache:
            cache[key] = _window_stems(units, c)
        return cache[key]

    pool = sorted(candidates, key=lambda c: (-c.score, c.start_sec))
    while len(chosen) < count:
        best: tuple[float, _Candidate] | None = None
        for cand in pool:
            if best is not None and cand.score <= best[0]:
                break  # pool is sorted; the penalty can only lower the score
            if _overlaps(cand, chosen):
                continue
            penalty = 0.0
            if chosen:
                sim = max(_similarity(stems_of(cand), stems_of(c)) for c in chosen)
                penalty = 25.0 * max(0.0, sim - 0.25)
            adjusted = cand.score - penalty
            if best is None or adjusted > best[0]:
                best = (adjusted, cand)
        if best is None:
            break
        adjusted, cand = best
        if len(chosen) >= MIN_SHORTS:
            top_score = chosen[0].score
            if adjusted < EXTRA_SHORT_FLOOR or cand.score < EXTRA_SHORT_RELATIVE * top_score:
                break
        elif len(chosen) >= MIN_GUARANTEED and adjusted < ACCEPT_FLOOR:
            break
        chosen.append(cand)
    return sorted((_trim_edges(units, c) for c in chosen), key=lambda c: (-c.score, c.start_sec))


def _trim_edges(units: list[_Unit], cand: _Candidate) -> _Candidate:
    """Cut greeting/"subscribe"/filler units off the ends while the Short stays long enough."""
    first, last = cand.first, cand.last
    while (
        last > first
        and (units[last].dead >= 0.6 or _TRANSITION.search(units[last].norm))
        and units[last - 1].end - units[first].start >= MIN_WINDOW_SEC
    ):
        last -= 1
    while (
        first < last
        and units[first].dead >= 0.6
        and units[last].end - units[first + 1].start >= MIN_WINDOW_SEC
    ):
        first += 1
    if (first, last) == (cand.first, cand.last):
        return cand
    return _Candidate(first, last, units[first].start, units[last].end, cand.score, cand.signals)


# --- texts ---------------------------------------------------------------------------------------


def _trim(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    # prefer to stop at a clause border (comma, dash, colon) when it is not too early
    border = max(head.rfind(", "), head.rfind(" — "), head.rfind(": "), head.rfind("; "))
    cut = head[:border] if border >= limit * 0.55 else head.rsplit(" ", 1)[0]
    return cut.rstrip(",;:-— ") + "…"


_LEADING_JUNK = re.compile(
    r"^(?:(?:и вот|а вот|и тут|и|а|но|ну|так вот|так|вот|итак|значит|короче|в общем|"
    r"кстати|тогда|потом)\b[\s,]*)+",
    re.IGNORECASE,
)


def _sentence_case(text: str) -> str:
    text = _LEADING_JUNK.sub("", text.strip()).strip(" ,;:-—")
    return text[:1].upper() + text[1:] if text else text


def _display(unit: _Unit, punctuated: bool, limit: int) -> str:
    """A unit as a readable line: capital letter, no trailing full stop, trimmed on a word."""
    text = _sentence_case(unit.text)
    if not punctuated and unit.question and not text.endswith("?"):
        text += "?"
    text = text.rstrip(".,;:-— ")
    return _trim(text, limit)


def _readable(win: list[_Unit], punctuated: bool) -> str:
    """The words of a moment as a text a person can skim: capitals and full stops added."""
    lines: list[str] = []
    for u in win:
        text = re.sub(r"\s+", " ", u.text).strip()
        text = text[:1].upper() + text[1:]
        if not text.endswith(_TERMINAL):
            text += "?" if (u.question and not punctuated) else "."
        lines.append(text)
    return " ".join(lines)


def _pick_title_unit(win: list[_Unit]) -> _Unit:
    def value(k: int, u: _Unit) -> float:
        length_ok = 1.5 if 25 <= len(u.text) <= 75 else (0.0 if len(u.text) <= 110 else -1.5)
        early = 1.2 if k == 0 else (0.6 if k < 3 else 0.0)
        teaser = 3.0 if _TRANSITION.search(u.norm) else 0.0
        return u.interest + u.opener * 0.25 + length_ok + early - 6 * u.dead - teaser

    return max(enumerate(win), key=lambda kv: (value(*kv), -kv[0]))[1]


_MYTH_TITLE = re.compile(r"\bмиф,?\s+что\s+(.+)", re.IGNORECASE)

_TITLE_FALLBACKS = (
    "{a}: главное за {sec} сек",
    "Всё про {a} и {b}",
    "{a} — вот что важно",
    "Как это работает: {a}",
    "{a} и {b}: коротко и по делу",
)

_SIGNAL_TEXT = {
    "question": "начинается с вопроса, на который сразу есть ответ",
    "answer": "вопрос в начале и ответ дальше — зритель досмотрит до ответа",
    "myth": "разбирает заблуждение — такое любят обсуждать",
    "claim": "смелое утверждение в начале",
    "mistake": "про типичную ошибку — это хочется проверить на себе",
    "surprise": "есть неожиданный поворот",
    "advice": "практический совет, который можно применить сразу",
    "numbers": "конкретные цифры вместо общих слов",
    "payoff": "есть результат, а не только рассуждения",
    "story": "рассказана как история",
    "emotion": "эмоциональная подача",
    "contrast": "есть противопоставление, которое держит внимание",
    "reaction": "зал отреагировал смехом или аплодисментами",
}
_SIGNAL_ORDER = (
    "reaction",
    "answer",
    "question",
    "myth",
    "mistake",
    "surprise",
    "advice",
    "payoff",
    "numbers",
    "story",
    "claim",
    "emotion",
    "contrast",
    "reaction",
)


def _make_title(
    win: list[_Unit], punctuated: bool, used: set[str], index: int, sec: int, kws: list[str]
) -> str:
    unit = _pick_title_unit(win)
    myth = _MYTH_TITLE.search(unit.text)
    if myth:
        body = _sentence_case(myth.group(1)).rstrip(".!?… ")
        title = _trim("Миф: " + body[:1].lower() + body[1:], 70)
    else:
        title = _display(unit, punctuated, 70)
    if len(title) < 12 or title.lower() in used:
        a = (kws[0] if kws else "видео").capitalize()
        b = kws[1] if len(kws) > 1 else a.lower()
        title = _TITLE_FALLBACKS[index % len(_TITLE_FALLBACKS)].format(a=a, b=b, sec=sec)
    used.add(title.lower())
    return title


def _make_reason(cand: _Candidate, win: list[_Unit], duration: float) -> str:
    signals = list(dict.fromkeys(cand.signals))
    if "answer" in signals:
        signals = [x for x in signals if x != "question"]  # "answer" already says it
    if "myth" in signals or "mistake" in signals:
        signals = [x for x in signals if x != "claim"]
    reasons = [_SIGNAL_TEXT[s] for s in _SIGNAL_ORDER if s in signals][:3]
    if reasons:
        text = "; ".join(reasons)
        return text[:1].upper() + text[1:] + "."
    if win[-1].terminal or win[-1].pause_after:
        return "Законченная мысль подходящей длины, её удобно смотреть отдельно."
    return "Подходящая длина и спокойный темп, мысль можно смотреть отдельно от всего видео."


def _make_short(
    cand: _Candidate,
    units: list[_Unit],
    index: int,
    whole_text: str,
    punctuated: bool,
    used_titles: set[str],
) -> Short:
    win = units[cand.first : cand.last + 1]
    text = " ".join(u.text for u in win)
    kws = _keywords(text, 4) or _keywords(whole_text, 4) or ["видео"]
    duration = cand.end_sec - cand.start_sec
    title = _make_title(win, punctuated, used_titles, index, int(round(duration)), kws)
    hook = _display(win[0], punctuated, 90)
    body = _sentence_case(text)
    description = _trim(body, 160) + " Полное видео — на канале."
    excerpt = _readable(win, punctuated)
    tags = ["#shorts"] + [f"#{w}" for w in kws[:4]]
    return Short(
        start_sec=cand.start_sec,
        end_sec=cand.end_sec,
        hook=hook or title,
        title=title,
        description=description,
        hashtags=tags,
        score=int(round(cand.score)),
        reason=_make_reason(cand, win, duration),
        excerpt=excerpt,
    )


# --- public API ----------------------------------------------------------------------------------


def analyze_segments(
    segments: list[TranscriptSegment],
    progress: Callable[[int], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> list[Short]:
    """Return up to 10 Shorts, best first (at least 5 when the transcript allows it)."""

    def check() -> None:
        if is_cancelled and is_cancelled():
            raise AnalysisCancelled

    def report(step: int) -> None:
        if progress:
            progress(step)

    segments = [s for s in segments if s.text.strip()]
    whole_text = " ".join(s.text for s in segments)
    if len(_words(whole_text)) < MIN_WORDS_TOTAL:
        raise AnalysisError("too_short")
    check()
    report(2)

    punctuated = _is_punctuated(segments)
    units = _build_units(segments)
    _mark_reactions(units, segments)
    for unit in units:
        unit.stems = _content_stems(unit.norm)
        _score_unit(unit, punctuated)
    check()
    candidates = _build_candidates(units)
    if not candidates:
        raise AnalysisError("no_candidates")
    check()
    report(3)

    total = units[-1].end - units[0].start
    chosen = _select(units, candidates, _target_count(total, len(candidates)))
    check()
    used: set[str] = set()
    shorts = [_make_short(c, units, i, whole_text, punctuated, used) for i, c in enumerate(chosen)]
    report(4)
    return shorts


def format_time(seconds: float) -> str:
    """Format seconds as MM:SS, or H:MM:SS for long videos."""
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def format_range(start: float, end: float) -> str:
    return f"{format_time(start)} – {format_time(end)}"
