"""A labelled Russian transcript for judging the moment finder.

Good moments (`good_*`) are what a viewer would want to watch on their own. Trash
(`intro`, `sponsor`, `boring_*`, `outro`) is what must not be offered as a Short.
Timings are built from the speech rate, with pauses between sentences and paragraphs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from youtube_factory.models import TranscriptSegment

PARAGRAPHS: list[tuple[str, str]] = [
    (
        "intro",
        "Всем привет! Меня зовут Алексей, и в этом видео я расскажу про рост канала. Сегодня мы поговорим о том, как всё устроено. Устраивайтесь поудобнее и поехали.",
    ),
    (
        "sponsor",
        "Но сначала несколько слов о спонсоре этого выпуска. Сервис монтажа помогает делать ролики быстрее. Переходите по ссылке в описании и используйте промокод старт, чтобы получить скидку двадцать процентов на первый месяц.",
    ),
    (
        "boring_1",
        "Ну, в общем, я давно хотел снять такое видео. Как бы, всё это время я думал, стоит ли. Короче, вот, значит, я решил, что стоит. Ну и это, собственно, то, о чём мы сегодня поговорим. Вот так вот, в принципе.",
    ),
    (
        "good_question",
        "Почему большинство каналов не растёт дальше первой сотни подписчиков? Я проанализировал сорок семь каналов за два года и нашёл одну общую причину. Они выкладывают ролики без единой идеи, на которую зритель мог бы ответить. Когда я начал каждый ролик с одного конкретного вопроса, просмотры выросли в три раза за месяц. Вопрос в начале работает лучше любого заголовка.",
    ),
    (
        "boring_2",
        "Дальше мы немного поговорим про оборудование. Я использую обычный микрофон и обычную камеру. Свет тоже обычный, лампа около окна. Многие спрашивают, что у меня за камера, но это не так важно. Главное, чтобы было слышно и видно.",
    ),
    (
        "good_myth",
        "Есть миф, что нужно выпускать ролики каждый день. На самом деле это худшее, что можно сделать новичку. Я пробовал: сто дней подряд, и за это время набрал всего двести подписчиков. Потом я снимал по одному ролику в неделю, но тратил на каждый в десять раз больше времени. Результат: за три месяца пятнадцать тысяч подписчиков.",
    ),
    (
        "boring_3",
        "Теперь про монтаж. Монтаж занимает время. Для монтажа я использую программу. Программу можно скачать на сайте. Есть бесплатная версия и платная версия.",
    ),
    (
        "good_story",
        "И вот тогда случилось то, чего я совсем не ожидал. Один из моих роликов вдруг набрал два миллиона просмотров за ночь. Я проснулся, открыл телефон и не поверил своим глазам. Оказалось, что его выложили в новостях. Но самое неожиданное было потом: именно этот случайный ролик привёл сорок тысяч подписчиков, а все мои старания до этого дали в десять раз меньше.",
    ),
    (
        "boring_4",
        "Что ещё сказать. Были и другие моменты. Например, мы ездили на конференцию. Там было много людей. Всё было хорошо. Вроде бы.",
    ),
    (
        "good_advice",
        "Запомните простое правило для Shorts. Первые три секунды решают всё. Не начинайте с приветствия и не представляйтесь. Покажите самый сильный момент сразу, а объяснения оставьте на потом. Второй совет: показывайте результат в первых кадрах, а не в конце ролика. Зритель решает за секунду, стоит ли смотреть дальше. Так я получил в два раза больше досмотров на каждом видео.",
    ),
    (
        "outro",
        "На этом всё на сегодня. Спасибо за просмотр! Если было полезно, ставьте лайк, подписывайтесь на канал и нажимайте на колокольчик. До встречи в следующем видео, всем пока!",
    ),
]

WORDS_PER_SEC = 2.6
SENTENCE_PAUSE = 0.45
PARAGRAPH_PAUSE = 1.3


@dataclass(slots=True)
class Corpus:
    segments: list[TranscriptSegment]
    ranges: dict[str, tuple[float, float]]
    sentence_starts: list[float]

    @property
    def good(self) -> dict[str, tuple[float, float]]:
        return {k: v for k, v in self.ranges.items() if k.startswith("good_")}

    @property
    def trash(self) -> dict[str, tuple[float, float]]:
        return {k: v for k, v in self.ranges.items() if not k.startswith("good_")}


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s]


def build(punctuated: bool = True) -> Corpus:
    """Timed cues for the paragraphs above.

    punctuated=False imitates automatic captions: lower case, no punctuation, and long
    sentences cut into two cues with no pause between them.
    """
    segments: list[TranscriptSegment] = []
    ranges: dict[str, tuple[float, float]] = {}
    starts: list[float] = []
    t = 0.0
    for label, text in PARAGRAPHS:
        first = t
        for sentence in _sentences(text):
            words = sentence.split()
            length = max(1.2, len(words) / WORDS_PER_SEC)
            starts.append(t)
            if punctuated:
                segments.append(TranscriptSegment(t, t + length, sentence))
            else:
                plain = re.sub(r"[.,!?…:;—-]", "", sentence).lower().split()
                if len(plain) > 12:
                    half = len(plain) // 2
                    mid = t + length * half / len(plain)
                    segments.append(TranscriptSegment(t, mid, " ".join(plain[:half])))
                    segments.append(TranscriptSegment(mid, t + length, " ".join(plain[half:])))
                else:
                    segments.append(TranscriptSegment(t, t + length, " ".join(plain)))
            t += length + SENTENCE_PAUSE
        ranges[label] = (first, t - SENTENCE_PAUSE)
        t += PARAGRAPH_PAUSE - SENTENCE_PAUSE
    return Corpus(segments, ranges, starts)


def overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Seconds shared by two ranges."""
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
