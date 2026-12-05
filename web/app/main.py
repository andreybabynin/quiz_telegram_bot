"""Web server for the live quiz: participants (/), big screen (/screen), host panel (/admin).

One process holds the quiz in memory and pushes full state snapshots over
WebSocket. Each connection keeps only the latest snapshot, so a slow phone
never delays everyone else and never receives a backlog of stale updates.
"""

import asyncio
import contextlib
import csv
import hmac
import io
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen

import qrcode
import qrcode.image.svg
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .engine import (FINISHED, LOBBY, QUESTION, REVEAL, VIEW_LEADERBOARD, Quiz,
                     QuizError, load_questions)
from .store import Store

log = logging.getLogger("quiz")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BASE = Path(__file__).resolve().parent.parent
STATIC = BASE / "static"
QUESTIONS_FILE = os.environ.get("QUESTIONS_FILE", str(BASE.parent / "questions.yaml"))
# images live in media/ next to the questions file unless MEDIA_DIR says otherwise
MEDIA_DIR = os.environ.get("MEDIA_DIR") or str(Path(QUESTIONS_FILE).parent / "media")
QUIZ_TITLE = os.environ.get("QUIZ_TITLE", "Квиз")
DB_PATH = os.environ.get("DB_PATH", str(BASE / "data" / "quiz.db"))
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
TUNNEL_METRICS_URL = os.environ.get("TUNNEL_METRICS_URL", "").rstrip("/")
DEFAULT_TIME = int(os.environ.get("DEFAULT_TIME", "30"))
RESUME_ON_START = os.environ.get("RESUME_ON_START", "0").lower() in ("1", "true", "yes")
SCREEN_TOP = 10
MONITOR_THROTTLE = 0.3  # seconds between "answered N/M" refreshes on screen/admin
SEND_TIMEOUT = 10

if not ADMIN_PASSWORD:
    raise SystemExit("ADMIN_PASSWORD не задан — укажите его в .env")


# =============================================================================
# CONNECTIONS
# =============================================================================

class Conn:
    def __init__(self, ws, role, pid=None):
        self.ws, self.role, self.pid = ws, role, pid
        self.latest = None
        self.events = []  # one-off messages (errors, kicked) sent before the snapshot
        self.wake = asyncio.Event()

    def push(self, msg):
        self.latest = msg
        self.wake.set()

    def event(self, msg):
        self.events.append(json.dumps(msg, ensure_ascii=False))
        self.wake.set()

    async def sender(self):
        while True:
            await self.wake.wait()
            self.wake.clear()
            events, self.events = self.events, []
            msg, self.latest = self.latest, None
            for text in events + ([msg] if msg else []):
                await asyncio.wait_for(self.ws.send_text(text), SEND_TIMEOUT)


class Hub:
    def __init__(self, quiz):
        self.quiz = quiz
        self.conns = set()
        self.tunnel_url = None
        self._monitor_pending = False

    # ------------------------------------------------------------ snapshots

    def join_url(self):
        return PUBLIC_URL or self.tunnel_url

    def base(self):
        q = self.quiz
        data = {
            "type": "state", "phase": q.phase, "view": q.view,
            "server_now": time.time(), "participants": len(q.participants),
            "total_questions": len(q.questions), "done_questions": len(q.closed),
            "question": None, "title": QUIZ_TITLE,
        }
        if q.current is not None and q.phase in (QUESTION, REVEAL):
            cur = q.question(q.current)
            media = lambda name: f"/media/{name}" if name else None
            data["question"] = {
                "id": cur.id, "number": q.index_of(cur.id) + 1, "text": cur.text,
                "options": [{"key": k, "label": label} for label, k in cur.options],
                "image": media(cur.image), "video": media(cur.video), "section": cur.section, "details": cur.details,
                "code": cur.code, "link": cur.link, "link_text": cur.link_text,
                "deadline": q.deadline, "duration": q.duration, "paused_left": q.paused_left,
                "answered": q.answered_count(),
            }
            if q.phase == REVEAL:
                data["question"].update(
                    correct=cur.correct, distribution=q.distribution(cur.id),
                    answer_title=cur.answer_title, answer_text=cur.answer_text,
                    answer_image=media(cur.answer_image),
                )
        return data

    def participant_view(self, base, board_by_id, pid):
        q = self.quiz
        p = q.participants.get(pid)
        if p is None:
            return None
        row = board_by_id.get(pid, {})
        mine = q.answers.get(q.current, {}).get(pid) if q.current else None
        return {**base, "role": "play", "me": {
            "name": p.name, "score": row.get("score", 0), "rank": row.get("rank"),
            "answer": mine.key if mine else None,
        }}

    def screen_view(self, base, board):
        data = {**base, "role": "screen", "join_url": self.join_url()}
        if self.quiz.phase == LOBBY:
            data["names"] = [p.name for p in self.quiz.participants.values()]
        if self.quiz.view == VIEW_LEADERBOARD or self.quiz.phase == FINISHED:
            data["leaderboard"] = board[:SCREEN_TOP]
        return data

    def admin_view(self, base, board):
        q = self.quiz
        return {
            **base, "role": "admin", "join_url": self.join_url(),
            "default_time": q.default_time, "leaderboard": board,
            "current_correct": q.question(q.current).correct if q.current else None,
            "current_distribution": q.distribution(q.current) if q.current else None,
            "next_id": q.next_question_id(),
            "questions": [{
                "id": x.id, "text": x.text, "correct": x.correct,
                "correct_label": x.option_label(x.correct), "time": x.time,
                "image": x.image, "done": x.id in q.closed, "current": x.id == q.current,
                "answered": q.answered_count(x.id),
            } for x in q.questions],
            "people": [{"id": p.id, "name": p.name} for p in q.participants.values()],
        }

    # ------------------------------------------------------------ broadcast

    def broadcast(self, roles=("play", "screen", "admin")):
        base = self.base()
        board = self.quiz.leaderboard()
        board_by_id = {r["id"]: r for r in board}
        cache = {}
        for c in list(self.conns):
            if c.role not in roles:
                continue
            if c.role == "play":
                msg = self.participant_view(base, board_by_id, c.pid)
                if msg is None:
                    continue
                c.push(json.dumps(msg, ensure_ascii=False))
            else:
                if c.role not in cache:
                    view = self.screen_view(base, board) if c.role == "screen" else self.admin_view(base, board)
                    cache[c.role] = json.dumps(view, ensure_ascii=False)
                c.push(cache[c.role])

    def send_to_participant(self, pid):
        base = self.base()
        board_by_id = {r["id"]: r for r in self.quiz.leaderboard()}
        msg = self.participant_view(base, board_by_id, pid)
        if msg is None:
            return
        text = json.dumps(msg, ensure_ascii=False)
        for c in self.conns:
            if c.role == "play" and c.pid == pid:
                c.push(text)

    def refresh_monitors(self):
        """Throttled update for screen/admin (answer counters, lobby names)."""
        if self._monitor_pending:
            return
        self._monitor_pending = True

        async def later():
            await asyncio.sleep(MONITOR_THROTTLE)
            self._monitor_pending = False
            self.broadcast(roles=("screen", "admin"))

        asyncio.get_running_loop().create_task(later())

    def kick_connections(self, pid):
        for c in list(self.conns):
            if c.role == "play" and (pid is None or c.pid == pid):
                c.event({"type": "kicked"})

    # ------------------------------------------------------------- commands

    def admin_command(self, msg):
        q = self.quiz
        t = msg.get("type")
        if t == "open":
            q.open_question(str(msg["qid"]), msg.get("seconds"))
        elif t == "next":
            nxt = q.next_question_id()
            if nxt is None:
                raise QuizError("Все вопросы уже были")
            q.open_question(nxt)
        elif t == "close":
            q.close_question()
        elif t == "pause_timer":
            q.pause_timer()
        elif t == "resume_timer":
            q.resume_timer()
        elif t == "add_time":
            q.add_time(int(msg.get("seconds", 15)))
        elif t == "view":
            q.set_view(msg["view"])
        elif t == "default_time":
            q.set_default_time(msg["seconds"])
        elif t == "finish":
            q.finish()
        elif t == "lobby":
            if q.phase == QUESTION:
                q.close_question()
            q.phase, q.current = LOBBY, None
            q.set_view("question")
        elif t == "video":
            if msg.get("action") not in ("play", "pause", "restart"):
                raise QuizError("Неизвестное действие с видео")
            for c in self.conns:
                if c.role == "screen":
                    c.event({"type": "video", "action": msg["action"]})
            return
        elif t == "kick":
            pid = int(msg["id"])
            if q.kick(pid):
                self.kick_connections(pid)
        elif t == "reset":
            q.reset(load_questions(QUESTIONS_FILE))
            self.kick_connections(None)
        elif t == "reload":
            q.replace_questions(load_questions(QUESTIONS_FILE))
        else:
            raise QuizError(f"Неизвестная команда {t}")
        log.info("admin: %s", t)
        self.broadcast()


def load_quiz():
    """Every start is a fresh quiz in the lobby: no participants, no answers, no open question.

    RESUME_ON_START=1 continues the previous game instead (e.g. the server crashed mid-quiz).
    """
    store = Store(DB_PATH)
    questions = load_questions(QUESTIONS_FILE)
    if RESUME_ON_START:
        quiz = Quiz.restore(questions, store, default_time=DEFAULT_TIME)
        log.info("Продолжаем прошлую игру: вопросов %d, участников %d, фаза %s",
                 len(quiz.questions), len(quiz.participants), quiz.phase)
    else:
        quiz = Quiz(questions, store=store, default_time=DEFAULT_TIME)
        quiz.reset()
        log.info("Новый квиз: вопросов %d, ждём участников", len(quiz.questions))
    return quiz


hub = Hub(load_quiz())


# =============================================================================
# BACKGROUND TASKS
# =============================================================================

async def timer_loop():
    while True:
        await asyncio.sleep(0.1)
        try:
            if hub.quiz.timer_expired():
                hub.quiz.close_question()
                log.info("Время вышло: вопрос %s закрыт", hub.quiz.current)
                hub.broadcast()
        except Exception:
            log.exception("timer loop")


async def tunnel_loop():
    """Ask cloudflared for its random trycloudflare.com address to show on the screen."""
    while True:
        try:
            raw = await asyncio.to_thread(lambda: urlopen(f"{TUNNEL_METRICS_URL}/quicktunnel", timeout=3).read())
            host = json.loads(raw).get("hostname")
            url = f"https://{host}" if host else None
            if url and url != hub.tunnel_url:
                hub.tunnel_url = url
                log.info("Публичная ссылка: %s", url)
                hub.broadcast(roles=("screen", "admin"))
        except Exception:
            pass
        await asyncio.sleep(60 if hub.tunnel_url else 3)


@contextlib.asynccontextmanager
async def lifespan(app):
    tasks = [asyncio.create_task(timer_loop())]
    if TUNNEL_METRICS_URL:
        tasks.append(asyncio.create_task(tunnel_loop()))
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
if os.path.isdir(MEDIA_DIR):
    app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")


# =============================================================================
# HTTP
# =============================================================================

def check_password(password):
    return hmac.compare_digest(str(password or "").encode(), ADMIN_PASSWORD.encode())


@app.get("/")
async def play_page():
    return FileResponse(STATIC / "play.html")


@app.get("/screen")
async def screen_page():
    return FileResponse(STATIC / "screen.html")


@app.get("/admin")
async def admin_page():
    return FileResponse(STATIC / "admin.html")


@app.get("/api/health")
async def health():
    return {"ok": True, "participants": len(hub.quiz.participants), "connections": len(hub.conns)}


@app.post("/api/join")
async def join(request: Request):
    body = await request.json()
    try:
        p = hub.quiz.join(body.get("name"))
    except QuizError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    log.info("Новый участник: %s", p.name)
    hub.refresh_monitors()
    return {"token": p.token, "name": p.name}


@app.get("/api/qr.svg")
async def qr(data: str):
    if len(data) > 500:
        raise HTTPException(400)
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    return Response(img.to_string(), media_type="image/svg+xml")


@app.get("/api/export.csv")
async def export(request: Request):
    if not check_password(request.headers.get("x-admin-password")):
        raise HTTPException(403)
    q = hub.quiz
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Участник", "Вопрос", "Ответ", "Правильно?", "Время, с"])
    for p in q.participants.values():
        for question in q.questions:
            a = q.answers.get(question.id, {}).get(p.id)
            if a:
                w.writerow([p.name, question.id, question.option_label(a.key) or a.key,
                            "да" if a.key == question.correct else "нет", f"{a.ms / 1000:.1f}"])
    w.writerow([])
    w.writerow(["Место", "Участник", "Баллы", "Время верных ответов, с"])
    for r in q.leaderboard():
        w.writerow([r["rank"], r["name"], r["score"], f"{r['time_ms'] / 1000:.1f}"])
    name = f"quiz_results_{datetime.now():%Y%m%d_%H%M}.csv"
    # BOM so Excel opens Cyrillic correctly
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# =============================================================================
# WEBSOCKET
# =============================================================================

@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
    except Exception:
        await ws.close()
        return

    role = hello.get("role")
    pid = None
    if role == "play":
        p = hub.quiz.participant_by_token(hello.get("token"))
        if p is None:
            await ws.send_text(json.dumps({"type": "kicked"}))
            await ws.close()
            return
        pid = p.id
    elif role == "admin":
        if not check_password(hello.get("password")):
            await ws.send_text(json.dumps({"type": "auth_failed"}))
            await ws.close()
            return
    elif role != "screen":
        await ws.close()
        return

    conn = Conn(ws, role, pid)
    hub.conns.add(conn)
    sender = asyncio.create_task(conn.sender())
    if role == "play":
        hub.send_to_participant(pid)
    else:
        hub.broadcast(roles=(role,))

    try:
        while True:
            receiver = asyncio.ensure_future(ws.receive_text())
            done, _ = await asyncio.wait({receiver, sender}, return_when=asyncio.FIRST_COMPLETED)
            if sender in done:  # send failed or timed out: drop the connection, client reconnects
                receiver.cancel()
                break
            try:
                msg = json.loads(receiver.result())
            except ValueError:
                continue
            if msg.get("type") == "ping":
                continue
            try:
                if role == "play" and msg.get("type") == "answer":
                    _, new = hub.quiz.answer(pid, str(msg.get("qid")), str(msg.get("key")))
                    hub.send_to_participant(pid)
                    if new:
                        hub.refresh_monitors()
                elif role == "admin":
                    hub.admin_command(msg)
            except QuizError as e:
                conn.event({"type": "error", "message": str(e)})
                if role == "play":
                    hub.send_to_participant(pid)
            except (KeyError, TypeError, ValueError) as e:
                conn.event({"type": "error", "message": f"Неверная команда: {e}"})
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("ws error")
    finally:
        hub.conns.discard(conn)
        sender.cancel()
        with contextlib.suppress(Exception):
            await ws.close()
