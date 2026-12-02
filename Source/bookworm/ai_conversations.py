"""Local DeepSeek conversation history and attachment ownership."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from bookworm import paths


@dataclass(frozen=True)
class Attachment:
    name: str
    path: Path | None = None
    image: bytes | None = None

    def read(self):
        suffix = Path(self.name).suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            purpose, limit = "user_data", 64
        elif suffix in {".pdf", ".doc", ".docx", ".ppt", ".pptx", ".bmp", ".tif", ".tiff"}:
            purpose, limit = "rich_layout_recognition", 100
        else:
            purpose, limit = "user_data", 32
        if self.path is None:
            data = self.image or b""
        else:
            with self.path.open("rb") as source:
                data = source.read(limit * 1024**2 + 1)
        if not data or len(data) > limit * 1024**2:
            raise ValueError(f"{self.name} 为空或超过此类附件的 {limit} MiB 上限。")
        if purpose == "user_data" and limit == 32 and suffix not in {
            ".xls", ".xlsx", ".epub", ".mobi"
        } and b"\x00" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise ValueError(f"DeepSeek 不支持这个附件格式：{self.name}")
        return purpose, data


class Conversations:
    def __init__(self, path=None):
        self.path = path or paths.data_path("deepseek_conversations.sqlite3")
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value INTEGER);
                CREATE TABLE IF NOT EXISTS chats (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT);
                CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, chat INTEGER NOT NULL
                    REFERENCES chats ON DELETE CASCADE, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS uploads (chat INTEGER NOT NULL REFERENCES chats ON DELETE CASCADE,
                    digest TEXT, file_id TEXT NOT NULL, PRIMARY KEY(chat, digest));
                CREATE TABLE IF NOT EXISTS cleanup (file_id TEXT PRIMARY KEY);
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            yield db

    def setting(self, key, default):
        with self.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row[0] if row else default

    def set_setting(self, key, value):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))

    def new(self):
        with self.connect() as db:
            chat = db.execute("INSERT INTO chats(title) VALUES ('')").lastrowid
            db.execute("INSERT OR REPLACE INTO settings VALUES ('active',?)", (chat,))
            return chat

    def current(self):
        return self.setting("active", 0) or self.new()

    def list(self):
        with self.connect() as db:
            return db.execute("SELECT id,title FROM chats WHERE title != '' ORDER BY id DESC").fetchall()

    def turns(self, chat):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM turns WHERE chat=? ORDER BY id", (chat,))]

    def last_usage(self, chat):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM turns WHERE chat=? ORDER BY id DESC LIMIT 1",
                             (chat,)).fetchone()
            return json.loads(row[0])["usage"] if row else {}

    def add_turn(self, chat, turn):
        with self.connect() as db:
            db.execute("INSERT INTO turns(chat,payload) VALUES (?,?)",
                       (chat, json.dumps(turn, ensure_ascii=False)))
            db.execute("UPDATE chats SET title=? WHERE id=? AND title=''",
                       (" ".join(turn["question"].split())[:48], chat))

    def attach(self, chat, attachment, upload):
        purpose, data = attachment.read()
        digest = purpose + ":" + hashlib.sha256(data).hexdigest()
        with self.connect() as db:
            found = db.execute("SELECT file_id FROM uploads WHERE chat=? AND digest=?",
                               (chat, digest)).fetchone()
            if found:
                return found[0]
            file_id = upload(attachment.name, purpose, data)
            db.execute("INSERT INTO uploads VALUES (?,?,?)", (chat, digest, file_id))
            db.execute("UPDATE chats SET title=? WHERE id=? AND title=''", (attachment.name, chat))
            return file_id

    def has_uploads(self, chat=None):
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM uploads WHERE (? IS NULL OR chat=?) LIMIT 1",
                                   (chat, chat)).fetchone())

    def clear(self, chat, *, delete_files):
        with self.connect() as db:
            if delete_files:
                db.execute("INSERT OR IGNORE INTO cleanup SELECT file_id FROM uploads "
                           "WHERE (? IS NULL OR chat=?)", (chat, chat))
            db.execute("DELETE FROM chats WHERE (? IS NULL OR id=?)", (chat, chat))
            db.execute("DELETE FROM settings WHERE key='active' AND value NOT IN (SELECT id FROM chats)")

    def pending_deletions(self):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT file_id FROM cleanup")]

    def deleted(self, file_id):
        with self.connect() as db:
            db.execute("DELETE FROM cleanup WHERE file_id=?", (file_id,))
