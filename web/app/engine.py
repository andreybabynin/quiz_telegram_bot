"""Quiz logic without any networking: participants, questions, timer, scoring.

All state lives in memory; every change is mirrored to the Store so the quiz
survives a container restart.
"""

import os
import re
import secrets
import time
from dataclasses import dataclass, field

import yaml

LOBBY = "lobby"
QUESTION = "question"
REVEAL = "reveal"
FINISHED = "finished"

VIEW_QUESTION = "question"
VIEW_LEADERBOARD = "leaderboard"

# Answers that arrive a little after the visible zero (network lag) still count.
GRACE_SECONDS = 0.3
NAME_MAX = 30


class QuizError(Exception):
    pass


@dataclass
class Question:
    id: str
    text: str
    options: list  # [(label, key), ...]
    correct: str
    image: str | None = None
    video: str | None = None  # plays on the big screen only
    time: int | None = None  # seconds, overrides the default timer
    section: str | None = None  # block title shown next to the question number
    details: str | None = None  # smaller multi-line text under the question
    code: str | None = None  # monospace code block
    link: str | None = None  # clickable link for phones (e.g. a video)
    link_text: str | None = None
    answer_title: str | None = None  # shown after the question is closed
    answer_text: str | None = None
    answer_image: str | None = None

    def option_label(self, key):
        for label, k in self.options:
            if k == key:
                return label
        return None


@dataclass
class Participant:
    id: int
    token: str
    name: str
    joined_at: float


@dataclass
class Answer:
    key: str
    ms: int  # time from question start to answer


OPTIONAL_TEXT = ("image", "video", "section", "details", "code", "link", "link_text",
                 "answer_title", "answer_text", "answer_image")


def load_questions(path):
    """Read the same YAML format the Telegram bot uses, plus optional presentation fields."""
    if not os.path.exists(path) and os.path.exists(path + ".example"):
        path = path + ".example"
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    questions = []
    for qid, q in data.items():
        qid = str(qid)
        try:
            options = [(str(label), str(key)) for label, key in q["options"]]
            correct = str(q["correct"])
            text = str(q["text"])
        except (KeyError, TypeError, ValueError) as e:
            raise QuizError(f"Вопрос {qid}: неверный формат ({e})") from e
        if correct not in {k for _, k in options}:
            raise QuizError(f"Вопрос {qid}: правильный ответ {correct!r} не среди вариантов")
        t = q.get("time")
        extra = {k: str(q[k]).strip() for k in OPTIONAL_TEXT if q.get(k)}
        questions.append(Question(
            id=qid, text=text.strip(), options=options, correct=correct,
            time=int(t) if t is not None else None, **extra,
        ))
    if not questions:
        raise QuizError(f"В {path} нет вопросов")
    return questions


def clean_name(name):
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    return name[:NAME_MAX]


@dataclass
class Quiz:
    questions: list
    store: object = None
    clock: object = time.time
    default_time: int = 30

    participants: dict = field(default_factory=dict)  # id -> Participant
    answers: dict = field(default_factory=dict)  # qid -> {pid: Answer}
    phase: str = LOBBY
    view: str = VIEW_QUESTION
    current: str | None = None
    opened_at: float | None = None
    deadline: float | None = None
    duration: int | None = None  # seconds allotted in total (incl. "+15 s"), for the progress bar
    paused_left: float | None = None  # set while the timer is paused: seconds that were left
    closed: list = field(default_factory=list)  # qids in the order they were closed
    _next_id: int = 1

    def __post_init__(self):
        self._by_token = {p.token: p for p in self.participants.values()}

    # ---------------------------------------------------------------- lookup

    @property
    def by_id(self):
        return {q.id: q for q in self.questions}

    def question(self, qid):
        q = self.by_id.get(qid)
        if q is None:
            raise QuizError(f"Нет вопроса {qid}")
        return q

    def index_of(self, qid):
        for i, q in enumerate(self.questions):
            if q.id == qid:
                return i
        return None

    def participant_by_token(self, token):
        return self._by_token.get(token)

    # ---------------------------------------------------------- participants

    def join(self, name):
        name = clean_name(name)
        if not name:
            raise QuizError("Введите имя")
        taken = {p.name.lower() for p in self.participants.values()}
        base, n = name, 2
        while name.lower() in taken:
            suffix = f" ({n})"
            name = base[:NAME_MAX - len(suffix)] + suffix
            n += 1
        p = Participant(self._next_id, secrets.token_urlsafe(16), name, self.clock())
        self._next_id += 1
        self.participants[p.id] = p
        self._by_token[p.token] = p
        if self.store:
            self.store.add_participant(p)
        return p

    def kick(self, pid):
        p = self.participants.pop(pid, None)
        if p is None:
            return None
        self._by_token.pop(p.token, None)
        for per_q in self.answers.values():
            per_q.pop(pid, None)
        if self.store:
            self.store.remove_participant(pid)
        return p

    # --------------------------------------------------------------- answers

    def answer(self, pid, qid, key):
        if pid not in self.participants:
            raise QuizError("Участник не найден")
        if self.phase != QUESTION or qid != self.current:
            raise QuizError("Этот вопрос уже закрыт")
        now = self.clock()
        if self.deadline is not None and now > self.deadline + GRACE_SECONDS:
            raise QuizError("Время вышло")
        q = self.question(qid)
        if key not in {k for _, k in q.options}:
            raise QuizError("Нет такого варианта")
        per_q = self.answers.setdefault(qid, {})
        old = per_q.get(pid)
        if old is not None and old.key == key:
            return old, False
        # The answer can be changed until time is up; the time of the last change counts.
        a = Answer(key, int((now - self.opened_at) * 1000))
        per_q[pid] = a
        if self.store:
            self.store.add_answer(pid, qid, a)
        return a, old is None

    def answered_count(self, qid=None):
        return len(self.answers.get(qid or self.current, {}))

    def distribution(self, qid):
        q = self.question(qid)
        counts = {k: 0 for _, k in q.options}
        for a in self.answers.get(qid, {}).values():
            if a.key in counts:
                counts[a.key] += 1
        return counts

    # ------------------------------------------------------------ quiz flow

    def open_question(self, qid, seconds=None):
        q = self.question(qid)
        if seconds is None:
            seconds = q.time if q.time is not None else self.default_time
        now = self.clock()
        self.phase = QUESTION
        self.view = VIEW_QUESTION
        self.current = qid
        self.opened_at = now
        self.duration = int(seconds) if seconds else None
        self.deadline = now + seconds if seconds else None
        self.paused_left = None
        if qid in self.closed:
            self.closed.remove(qid)
        self._save()
        return q

    def next_question_id(self):
        start = 0
        if self.current is not None:
            idx = self.index_of(self.current)
            start = idx + 1 if idx is not None else 0
        for q in self.questions[start:] + self.questions[:start]:
            if q.id not in self.closed and q.id != self.current:
                return q.id
        return None

    def close_question(self):
        if self.phase != QUESTION:
            raise QuizError("Сейчас нет открытого вопроса")
        self.phase = REVEAL
        self.deadline = self.paused_left = None
        if self.current not in self.closed:
            self.closed.append(self.current)
        self._save()

    def add_time(self, seconds):
        if self.phase != QUESTION:
            raise QuizError("Сейчас нет открытого вопроса")
        now = self.clock()
        if self.paused_left is not None:
            self.paused_left += seconds
        elif self.deadline is None:
            self.deadline = now + seconds
            self.duration = 0
        else:
            self.deadline = max(self.deadline, now) + seconds
        self.duration = (self.duration or 0) + seconds
        self._save()

    def pause_timer(self):
        if self.phase != QUESTION:
            raise QuizError("Сейчас нет открытого вопроса")
        if self.paused_left is not None:
            return
        if self.deadline is None:
            raise QuizError("У этого вопроса нет таймера")
        self.paused_left = max(0.0, self.deadline - self.clock())
        self.deadline = None  # no deadline while paused: answers are still accepted
        self._save()

    def resume_timer(self):
        if self.phase != QUESTION or self.paused_left is None:
            return
        self.deadline = self.clock() + self.paused_left
        self.paused_left = None
        self._save()

    def timer_expired(self):
        return (self.phase == QUESTION and self.deadline is not None
                and self.clock() >= self.deadline + GRACE_SECONDS)

    def set_view(self, view):
        if view not in (VIEW_QUESTION, VIEW_LEADERBOARD):
            raise QuizError("Неизвестный режим экрана")
        self.view = view
        self._save()

    def set_default_time(self, seconds):
        seconds = int(seconds)
        if not 0 <= seconds <= 3600:
            raise QuizError("Таймер должен быть от 0 до 3600 секунд")
        self.default_time = seconds
        self._save()

    def finish(self):
        if self.phase == QUESTION:
            self.close_question()
        self.phase = FINISHED
        self.view = VIEW_LEADERBOARD
        self._save()

    def reset(self, questions=None):
        if questions is not None:
            self.questions = questions
        self.participants.clear()
        self._by_token.clear()
        self.answers.clear()
        self.phase, self.view = LOBBY, VIEW_QUESTION
        self.current = self.opened_at = self.deadline = self.duration = self.paused_left = None
        self.closed = []
        if self.store:
            self.store.clear()
        self._save()

    def replace_questions(self, questions):
        if self.phase == QUESTION:
            raise QuizError("Сначала закройте текущий вопрос")
        self.questions = questions
        ids = {q.id for q in questions}
        self.closed = [qid for qid in self.closed if qid in ids]
        if self.current not in ids:
            self.current = None
            if self.phase == REVEAL:
                self.phase = LOBBY
        self._save()

    # --------------------------------------------------------------- scores

    def leaderboard(self):
        """Sorted rows: correct answers desc, then total time of correct answers asc.

        Only closed questions count, so the leaderboard never leaks the answer
        to the question that is still open.
        """
        ids = self.by_id
        rows = {pid: [0, 0] for pid in self.participants}
        for qid in self.closed:
            q = ids.get(qid)
            if q is None:
                continue
            for pid, a in self.answers.get(qid, {}).items():
                if pid in rows and a.key == q.correct:
                    rows[pid][0] += 1
                    rows[pid][1] += a.ms
        ordered = sorted(rows.items(), key=lambda r: (-r[1][0], r[1][1], self.participants[r[0]].joined_at))
        result, prev, rank = [], None, 0
        for i, (pid, (score, ms)) in enumerate(ordered, 1):
            if (score, ms) != prev:
                rank, prev = i, (score, ms)
            result.append({"id": pid, "name": self.participants[pid].name,
                           "score": score, "time_ms": ms, "rank": rank})
        return result

    # ---------------------------------------------------------- persistence

    def state_dict(self):
        return {
            "phase": self.phase, "view": self.view, "current": self.current,
            "opened_at": self.opened_at, "deadline": self.deadline,
            "duration": self.duration, "paused_left": self.paused_left, "closed": self.closed,
            "default_time": self.default_time,
        }

    def _save(self):
        if self.store:
            self.store.save_state(self.state_dict())

    @classmethod
    def restore(cls, questions, store, clock=time.time, default_time=30):
        participants = {p.id: p for p in store.load_participants()}
        answers = store.load_answers()
        quiz = cls(questions=questions, store=store, clock=clock, default_time=default_time,
                   participants=participants, answers=answers)
        quiz._next_id = max(participants, default=0) + 1
        state = store.load_state()
        if state:
            for k, v in state.items():
                if k in quiz.state_dict():
                    setattr(quiz, k, v)
        ids = quiz.by_id
        quiz.closed = [qid for qid in quiz.closed if qid in ids]
        if quiz.current is not None and quiz.current not in ids:
            quiz.current, quiz.phase = None, LOBBY
        return quiz
