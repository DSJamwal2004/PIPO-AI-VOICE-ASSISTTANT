"""Conversation history, user-approved facts and the tool audit log (SQLite).

* Short-term context: the last N turns of the *current* conversation, capped by characters.
* Persistent memory: only facts the user explicitly asked PIPO to remember.
* History persistence can be switched off (``save_history``); then messages live in RAM only.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started REAL NOT NULL,
    title TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL UNIQUE,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    tool TEXT NOT NULL,
    args TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT DEFAULT ''
);
"""


class MemoryStore:
    def __init__(self, path: Path | str, *, save_history: bool = True) -> None:
        self.path = str(path)
        self.save_history = save_history
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)
        self._db.commit()
        self._ram: list[dict[str, Any]] = []
        self.conversation_id = self.new_conversation()

    # ------------------------------------------------------------ conversations
    def new_conversation(self) -> int:
        with self._lock:
            self._ram = []
            cur = self._db.execute("INSERT INTO conversations(started) VALUES (?)", (time.time(),))
            self._db.commit()
            self.conversation_id = int(cur.lastrowid)
            return self.conversation_id

    def add_message(self, role: str, content: str) -> None:
        content = content.strip()
        if not content:
            return
        with self._lock:
            self._ram.append({"role": role, "content": content, "ts": time.time()})
            if self.save_history:
                self._db.execute(
                    "INSERT INTO messages(conversation_id, role, content, ts) VALUES (?,?,?,?)",
                    (self.conversation_id, role, content, time.time()),
                )
                if role == "user":
                    self._db.execute(
                        "UPDATE conversations SET title = ? WHERE id = ? AND title = ''",
                        (content[:60], self.conversation_id),
                    )
                self._db.commit()

    def context_window(self, turns: int, max_chars: int) -> list[dict[str, str]]:
        """Most recent messages of the current conversation, newest kept first when trimming."""
        with self._lock:
            msgs = [{"role": m["role"], "content": m["content"]} for m in self._ram[-turns * 2:]]
        out: list[dict[str, str]] = []
        total = 0
        for m in reversed(msgs):
            total += len(m["content"])
            if total > max_chars and out:
                break
            out.append(m)
        out.reverse()
        # Never start the window with an assistant message (keeps role alternation sane).
        while out and out[0]["role"] != "user":
            out.pop(0)
        return out

    def list_conversations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT c.id, c.started, c.title, COUNT(m.id) AS n FROM conversations c "
                "LEFT JOIN messages m ON m.conversation_id = c.id GROUP BY c.id "
                "HAVING n > 0 ORDER BY c.id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, conv_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT role, content, ts FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def current_messages(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._ram)

    def clear_history(self) -> int:
        """Delete all stored conversations and start a fresh one. Returns messages deleted."""
        with self._lock:
            n = self._db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            self._db.execute("DELETE FROM messages")
            self._db.execute("DELETE FROM conversations")
            self._db.commit()
            self.new_conversation()
            return int(n) + 0

    # -------------------------------------------------------------------- facts
    def add_fact(self, text: str) -> bool:
        text = " ".join(text.split()).strip(" .")
        if not text:
            return False
        with self._lock:
            try:
                self._db.execute("INSERT INTO facts(text, created) VALUES (?,?)", (text, time.time()))
                self._db.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def list_facts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute("SELECT id, text, created FROM facts ORDER BY id")]

    def delete_fact(self, fact_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
            self._db.commit()
            return cur.rowcount > 0

    def forget_matching(self, query: str) -> list[str]:
        q = query.strip().lower()
        removed = []
        for f in self.list_facts():
            if q and q in f["text"].lower():
                self.delete_fact(f["id"])
                removed.append(f["text"])
        return removed

    def clear_facts(self) -> int:
        with self._lock:
            cur = self._db.execute("DELETE FROM facts")
            self._db.commit()
            return cur.rowcount

    # -------------------------------------------------------------------- audit
    def audit(self, tool: str, args: dict[str, Any], status: str, detail: str = "") -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO audit(ts, tool, args, status, detail) VALUES (?,?,?,?,?)",
                (time.time(), tool, json.dumps(args, default=str)[:2000], status, detail),
            )
            self._db.commit()

    def recent_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, tool, args, status, detail FROM audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------- export
    def export(self) -> dict[str, Any]:
        convs = []
        for c in self.list_conversations(limit=10_000):
            convs.append({**c, "messages": self.get_conversation(c["id"])})
        return {"facts": self.list_facts(), "conversations": convs}

    def close(self) -> None:
        with self._lock:
            self._db.close()
