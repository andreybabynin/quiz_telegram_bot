"""SQLite mirror of the quiz state so a restart does not lose participants or answers."""

import json
import os
import sqlite3

from .engine import Answer, Participant

SCHEMA = """
CREATE TABLE IF NOT EXISTS participants (
    id INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL, name TEXT NOT NULL, joined_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS answers (
    pid INTEGER NOT NULL, qid TEXT NOT NULL, key TEXT NOT NULL, ms INTEGER NOT NULL,
    PRIMARY KEY (pid, qid)
);
CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL);
"""


class Store:
    def __init__(self, path):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)

    def add_participant(self, p):
        self.db.execute("INSERT INTO participants VALUES (?, ?, ?, ?)", (p.id, p.token, p.name, p.joined_at))

    def remove_participant(self, pid):
        self.db.execute("DELETE FROM participants WHERE id = ?", (pid,))
        self.db.execute("DELETE FROM answers WHERE pid = ?", (pid,))

    def add_answer(self, pid, qid, a):
        self.db.execute("INSERT OR REPLACE INTO answers VALUES (?, ?, ?, ?)", (pid, qid, a.key, a.ms))

    def save_state(self, state):
        self.db.execute("INSERT OR REPLACE INTO state VALUES (1, ?)", (json.dumps(state),))

    def clear(self):
        self.db.execute("DELETE FROM participants")
        self.db.execute("DELETE FROM answers")

    def load_participants(self):
        rows = self.db.execute("SELECT id, token, name, joined_at FROM participants ORDER BY id")
        return [Participant(*row) for row in rows]

    def load_answers(self):
        answers = {}
        for pid, qid, key, ms in self.db.execute("SELECT pid, qid, key, ms FROM answers"):
            answers.setdefault(qid, {})[pid] = Answer(key, ms)
        return answers

    def load_state(self):
        row = self.db.execute("SELECT data FROM state WHERE id = 1").fetchone()
        return json.loads(row[0]) if row else None
