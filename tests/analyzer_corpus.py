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

PARAGRAPHS_EN: list[tuple[str, str]] = [
    (
        "intro",
        "Hey guys, welcome back to the channel! My name is Alex, and in this video we are going to talk about growing a channel. Before we get started, make yourself comfortable.",
    ),
    (
        "sponsor",
        "But first, a quick word from today's sponsor. This video is brought to you by an editing service that makes cutting clips faster. Use the code START for twenty percent off, and check the link in the description.",
    ),
    (
        "boring_1",
        "So, yeah, I have wanted to make this video for a while. Basically, I kept thinking about whether I should. Anyway, you know, I decided that I would. And that is kind of what we are doing today, I guess.",
    ),
    (
        "good_question",
        "Why do most channels never grow past their first hundred subscribers? I studied forty seven channels over two years and found one common reason. They publish videos without a single idea that a viewer could answer. When I started every video with one concrete question, my views tripled in a month. A question at the start works better than any title.",
    ),
    (
        "boring_2",
        "Next, we will talk a bit about gear. I use a regular microphone and a regular camera. The light is a lamp near the window. People ask what camera I have, but it does not matter much. As long as you can be seen and heard.",
    ),
    (
        "good_myth",
        "There is a myth that you must post every single day. The truth is that this is the worst thing a beginner can do. I tried it: a hundred days in a row, and I gained only two hundred subscribers. Then I posted once a week, but spent ten times longer on each video. The result: fifteen thousand subscribers in three months.",
    ),
    (
        "boring_3",
        "Now about editing. Editing takes time. I use a program for editing. You can download the program from the website. There is a free version and a paid version.",
    ),
    (
        "good_story",
        "And then something happened that I never expected. One of my videos suddenly got two million views overnight. I woke up, opened my phone and could not believe my eyes. It turns out it was featured in the news. But the most surprising part came later: that one random video brought forty thousand subscribers, ten times more than all my effort before it.",
    ),
    (
        "boring_4",
        "What else can I say. There were other moments too. For example, we went to a conference. There were a lot of people. Everything was fine. I think.",
    ),
    (
        "good_advice",
        "Remember this simple rule for Shorts. The first three seconds decide everything. Do not start with a greeting and do not introduce yourself. Show the strongest moment immediately and leave the explanations for later. Here is the second tip: show the result in the first frames, not at the end of the video. A viewer decides in a second whether to keep watching. That is how I got twice as many views on every video.",
    ),
    (
        "outro",
        "That is all for today. Thanks for watching! If this was useful, hit the like button, subscribe to the channel and hit the bell. See you in the next video, bye everyone!",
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


def build(punctuated: bool = True, lang: str = "ru") -> Corpus:
    """Timed cues for the paragraphs above.

    punctuated=False imitates automatic captions: lower case, no punctuation, and long
    sentences cut into two cues with no pause between them.
    """
    segments: list[TranscriptSegment] = []
    ranges: dict[str, tuple[float, float]] = {}
    starts: list[float] = []
    t = 0.0
    for label, text in PARAGRAPHS_EN if lang == "en" else PARAGRAPHS:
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
