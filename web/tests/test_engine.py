import pytest

from app.engine import (FINISHED, LOBBY, QUESTION, REVEAL, Question, Quiz, QuizError,
                        load_questions)
from app.store import Store


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_questions():
    return [
        Question("q1", "Two plus two?", [("3", "A"), ("4", "B")], "B"),
        Question("q2", "Capital of France?", [("Paris", "A"), ("Rome", "B")], "A", time=10),
        Question("q3", "Sky colour?", [("Blue", "A"), ("Green", "B")], "A"),
    ]


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def quiz(clock):
    return Quiz(make_questions(), store=Store(":memory:"), clock=clock, default_time=20)


def test_join_dedupes_names_and_trims(quiz):
    a = quiz.join("  Anna  ")
    b = quiz.join("anna")
    assert a.name == "Anna"
    assert b.name == "anna (2)"
    assert quiz.participant_by_token(b.token) is b
    with pytest.raises(QuizError):
        quiz.join("   ")


def test_default_and_per_question_timer(quiz, clock):
    quiz.open_question("q1")
    assert quiz.deadline == clock.t + 20
    quiz.close_question()
    quiz.open_question("q2")
    assert quiz.deadline == clock.t + 10
    quiz.close_question()
    quiz.set_default_time(0)
    quiz.open_question("q3")
    assert quiz.deadline is None
    assert not quiz.timer_expired()


def test_answer_changeable_only_while_open(quiz, clock):
    p = quiz.join("Anna")
    with pytest.raises(QuizError):
        quiz.answer(p.id, "q1", "B")
    quiz.open_question("q1")
    clock.t += 2.5
    a, new = quiz.answer(p.id, "q1", "B")
    assert new and a.ms == 2500
    clock.t += 1
    a, new = quiz.answer(p.id, "q1", "B")  # same key again: nothing changes
    assert not new and a.ms == 2500
    a, new = quiz.answer(p.id, "q1", "A")  # changed: last change time counts
    assert not new and a.ms == 3500
    assert quiz.answers["q1"][p.id].key == "A"
    assert quiz.answered_count("q1") == 1
    with pytest.raises(QuizError):
        quiz.answer(p.id, "q1", "Z")


def test_late_answer_rejected_and_timer_expires(quiz, clock):
    p = quiz.join("Anna")
    quiz.open_question("q1")
    clock.t += 20.1  # within grace period
    quiz.answer(p.id, "q1", "B")
    q = quiz.join("Bob")
    clock.t += 1
    assert quiz.timer_expired()
    with pytest.raises(QuizError):
        quiz.answer(q.id, "q1", "B")
    with pytest.raises(QuizError):  # no changing the answer after time is up either
        quiz.answer(p.id, "q1", "A")
    assert quiz.answers["q1"][p.id].key == "B"


def test_add_time(quiz, clock):
    quiz.open_question("q1")
    clock.t += 15
    quiz.add_time(15)
    assert quiz.deadline == 1000 + 35
    clock.t += 15  # past the original deadline, before the new one
    assert not quiz.timer_expired()


def test_leaderboard_counts_only_closed_questions_and_breaks_ties_by_speed(quiz, clock):
    anna, bob, cat = quiz.join("Anna"), quiz.join("Bob"), quiz.join("Cat")
    quiz.open_question("q1")
    clock.t += 5
    quiz.answer(bob.id, "q1", "B")
    clock.t += 1
    quiz.answer(anna.id, "q1", "B")
    quiz.answer(cat.id, "q1", "A")
    assert all(r["score"] == 0 for r in quiz.leaderboard())  # still open: nothing leaks
    quiz.close_question()
    board = quiz.leaderboard()
    assert [(r["name"], r["score"], r["rank"]) for r in board] == [("Bob", 1, 1), ("Anna", 1, 2), ("Cat", 0, 3)]
    assert quiz.distribution("q1") == {"A": 1, "B": 2}


def test_next_question_skips_closed(quiz):
    assert quiz.next_question_id() == "q1"
    quiz.open_question("q2")
    quiz.close_question()
    assert quiz.next_question_id() == "q3"
    quiz.open_question("q3")
    quiz.close_question()
    assert quiz.next_question_id() == "q1"
    quiz.open_question("q1")
    quiz.close_question()
    assert quiz.next_question_id() is None


def test_kick_removes_answers(quiz):
    p = quiz.join("Troll")
    quiz.open_question("q1")
    quiz.answer(p.id, "q1", "B")
    quiz.kick(p.id)
    assert quiz.participant_by_token(p.token) is None
    assert quiz.answered_count("q1") == 0


def test_finish_and_reset(quiz):
    quiz.join("Anna")
    quiz.open_question("q1")
    quiz.finish()
    assert quiz.phase == FINISHED and "q1" in quiz.closed
    quiz.reset()
    assert quiz.phase == LOBBY and not quiz.participants and not quiz.closed


def test_restore_after_restart(tmp_path, clock):
    db = str(tmp_path / "quiz.db")
    quiz = Quiz(make_questions(), store=Store(db), clock=clock)
    anna = quiz.join("Anna")
    quiz.open_question("q1")
    clock.t += 3
    quiz.answer(anna.id, "q1", "A")
    clock.t += 1
    quiz.answer(anna.id, "q1", "B")  # the changed answer is what gets persisted
    quiz.close_question()
    quiz.open_question("q2")

    again = Quiz.restore(make_questions(), Store(db), clock=clock)
    assert again.phase == QUESTION and again.current == "q2"
    assert (again.answers["q1"][anna.id].key, again.answers["q1"][anna.id].ms) == ("B", 4000)
    assert again.participant_by_token(anna.token).name == "Anna"
    assert again.leaderboard()[0]["score"] == 1
    assert again.join("Bob").id == anna.id + 1
    again.close_question()
    assert again.phase == REVEAL


def test_load_questions_reads_bot_format(tmp_path):
    path = tmp_path / "questions.yaml"
    path.write_text(
        'q1:\n  text: "Hi?"\n  options:\n    - [Yes, A]\n    - [No, B]\n  correct: A\n'
        '  image: pic.jpg\n  time: 15\n', encoding="utf-8")
    [q] = load_questions(str(path))
    assert (q.id, q.correct, q.image, q.time) == ("q1", "A", "pic.jpg", 15)
    path.write_text('q1:\n  text: "Hi?"\n  options:\n    - [Yes, A]\n  correct: C\n', encoding="utf-8")
    with pytest.raises(QuizError):
        load_questions(str(path))


def test_load_questions_presentation_fields(tmp_path):
    path = tmp_path / "questions.yaml"
    path.write_text(
        'q1:\n  section: Block\n  text: "Code?"\n  code: |-\n    a = 1\n    print(a)\n'
        '  options:\n    - ["1,6", A]\n    - [No, B]\n  correct: A\n'
        '  answer_title: Why\n  answer_text: Because\n  answer_image: a.png\n', encoding="utf-8")
    [q] = load_questions(str(path))
    assert q.options[0] == ("1,6", "A")
    assert (q.section, q.code, q.answer_title, q.answer_image) == ("Block", "a = 1\nprint(a)", "Why", "a.png")


def test_pause_and_resume_timer(quiz, clock):
    p = quiz.join("Anna")
    quiz.open_question("q1")  # 20 s
    clock.t += 5
    quiz.pause_timer()
    assert quiz.paused_left == 15
    clock.t += 600  # long pause: timer must not run out
    assert not quiz.timer_expired()
    quiz.answer(p.id, "q1", "B")  # answers are accepted while paused
    quiz.add_time(10)
    assert quiz.paused_left == 25 and quiz.duration == 30
    quiz.resume_timer()
    assert quiz.deadline == clock.t + 25 and quiz.paused_left is None
    clock.t += 25.5
    assert quiz.timer_expired()


def test_pause_survives_restart_and_close_clears_it(tmp_path, clock):
    db = str(tmp_path / "quiz.db")
    quiz = Quiz(make_questions(), store=Store(db), clock=clock)
    quiz.open_question("q1")
    clock.t += 3
    quiz.pause_timer()
    again = Quiz.restore(make_questions(), Store(db), clock=clock)
    assert again.paused_left == quiz.paused_left and again.deadline is None
    again.close_question()
    assert again.paused_left is None


def test_pause_without_timer_is_an_error(quiz):
    quiz.set_default_time(0)
    quiz.open_question("q1")
    with pytest.raises(QuizError):
        quiz.pause_timer()
