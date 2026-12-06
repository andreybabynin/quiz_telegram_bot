"""End-to-end through HTTP + WebSocket using FastAPI's TestClient."""

import importlib

import pytest
from fastapi.testclient import TestClient

QUESTIONS = """
q1:
  text: "Two plus two?"
  options:
    - [Three, A]
    - [Four, B]
  correct: B
q2:
  text: "Sky?"
  options:
    - [Blue, A]
    - [Green, B]
  correct: A
"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    qfile = tmp_path / "questions.yaml"
    qfile.write_text(QUESTIONS, encoding="utf-8")
    monkeypatch.setenv("QUESTIONS_FILE", str(qfile))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "quiz.db"))
    monkeypatch.setenv("ADMIN_PASSWORD", "secret")
    monkeypatch.delenv("TUNNEL_METRICS_URL", raising=False)
    import app.main
    main = importlib.reload(app.main)
    with TestClient(main.app) as c:
        yield c


def recv_state(ws):
    while True:
        msg = ws.receive_json()
        if msg["type"] == "state":
            return msg


def test_full_round(client):
    tokens = [client.post("/api/join", json={"name": n}).json()["token"] for n in ("Anna", "Bob")]
    assert client.post("/api/join", json={"name": " "}).status_code == 400

    with client.websocket_connect("/ws") as admin, \
         client.websocket_connect("/ws") as anna, \
         client.websocket_connect("/ws") as screen:
        admin.send_json({"role": "admin", "password": "secret"})
        state = recv_state(admin)
        assert state["participants"] == 2 and state["phase"] == "lobby"

        anna.send_json({"role": "play", "token": tokens[0]})
        assert recv_state(anna)["me"]["name"] == "Anna"
        screen.send_json({"role": "screen"})
        assert recv_state(screen)["names"] == ["Anna", "Bob"]

        admin.send_json({"type": "next"})
        state = recv_state(anna)
        assert state["phase"] == "question"
        q = state["question"]
        assert q["id"] == "q1" and "correct" not in q  # participants never see the answer early

        anna.send_json({"type": "answer", "qid": "q1", "key": "A"})
        assert recv_state(anna)["me"]["answer"] == "A"
        anna.send_json({"type": "answer", "qid": "q1", "key": "B"})  # changed mind before time is up
        assert recv_state(anna)["me"]["answer"] == "B"

        admin.send_json({"type": "close"})
        state = recv_state(anna)
        assert state["phase"] == "reveal" and state["question"]["correct"] == "B"
        assert state["me"]["score"] == 1 and state["me"]["rank"] == 1

        admin.send_json({"type": "view", "view": "leaderboard"})
        while True:
            s = recv_state(screen)
            if s["view"] == "leaderboard":
                break
        assert s["leaderboard"][0]["name"] == "Anna"

    csv = client.get("/api/export.csv", headers={"X-Admin-Password": "secret"})
    assert csv.status_code == 200 and "Anna" in csv.text
    assert client.get("/api/export.csv").status_code == 403


def test_wrong_password_and_unknown_token(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"role": "admin", "password": "nope"})
        assert ws.receive_json()["type"] == "auth_failed"
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"role": "play", "token": "bogus"})
        assert ws.receive_json()["type"] == "kicked"


def test_pages_and_qr(client):
    for path in ("/", "/screen", "/admin"):
        assert client.get(path).status_code == 200
    assert client.get("/api/qr.svg", params={"data": "http://x"}).text.startswith("<svg")


def start_app(tmp_path, monkeypatch, resume):
    """Leave an open question in the database, then start the server like a container restart."""
    from app.engine import Quiz, load_questions
    from app.store import Store
    qfile = tmp_path / "questions.yaml"
    qfile.write_text(QUESTIONS, encoding="utf-8")
    db = tmp_path / "quiz.db"
    old = Quiz(load_questions(str(qfile)), store=Store(str(db)))
    token = old.join("Old player").token
    old.open_question("q2")
    for k, v in {"QUESTIONS_FILE": str(qfile), "DB_PATH": str(db), "ADMIN_PASSWORD": "secret",
                 "RESUME_ON_START": "1" if resume else "0"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("TUNNEL_METRICS_URL", raising=False)
    import app.main
    return importlib.reload(app.main), token


def test_container_start_is_a_fresh_lobby(tmp_path, monkeypatch):
    main, old_token = start_app(tmp_path, monkeypatch, resume=False)
    with TestClient(main.app) as c:
        token = c.post("/api/join", json={"name": "Anna"}).json()["token"]
        with c.websocket_connect("/ws") as ws:
            ws.send_json({"role": "play", "token": token})
            state = recv_state(ws)
            assert state["phase"] == "lobby" and state["question"] is None
            assert state["participants"] == 1
        with c.websocket_connect("/ws") as ws:  # phones from the previous game must re-enter their name
            ws.send_json({"role": "play", "token": old_token})
            assert ws.receive_json()["type"] == "kicked"


def test_resume_on_start_keeps_the_game(tmp_path, monkeypatch):
    main, old_token = start_app(tmp_path, monkeypatch, resume=True)
    with TestClient(main.app) as c, c.websocket_connect("/ws") as ws:
        ws.send_json({"role": "play", "token": old_token})
        state = recv_state(ws)
        assert state["phase"] == "question" and state["question"]["id"] == "q2"
