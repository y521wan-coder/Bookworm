"""Persistent bookmarks for online books, including the rules needed to reopen them."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from bookworm import paths

from .engine import SearchResult


@dataclass(frozen=True)
class FavoriteBook:
    id: int
    result: SearchResult


class FavoriteBookStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or paths.config_path("book_favorites.sqlite3"))

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS favorites (
                id INTEGER PRIMARY KEY,
                source_key TEXT NOT NULL,
                book_url TEXT NOT NULL,
                name TEXT NOT NULL,
                author TEXT NOT NULL,
                intro TEXT NOT NULL,
                kind TEXT NOT NULL,
                last_chapter TEXT NOT NULL,
                cover_url TEXT NOT NULL,
                source_name TEXT NOT NULL,
                source_json TEXT NOT NULL,
                UNIQUE(source_key, book_url)
            )
        """)
        return connection

    def add(self, result: SearchResult) -> bool:
        if not result.book_url or not result.source:
            raise ValueError("这本书缺少在线地址或书源规则，无法收藏。")
        source_json = json.dumps(result.source, ensure_ascii=False)
        source_key = json.dumps([
            result.source.get("bookSourceName") or result.source_name,
            result.source.get("bookSourceUrl") or "",
        ], ensure_ascii=False)
        with closing(self._connect()) as connection, connection:
            existing = connection.execute(
                "SELECT id FROM favorites WHERE source_key = ? AND book_url = ?",
                (source_key, result.book_url),
            ).fetchone()
            if existing:
                connection.execute("""
                    UPDATE favorites SET name = ?, author = ?, intro = ?, kind = ?,
                        last_chapter = ?, cover_url = ?, source_name = ?, source_json = ?
                    WHERE id = ?
                """, (result.name, result.author, result.intro, result.kind,
                      result.last_chapter, result.cover_url, result.source_name,
                      source_json, existing[0]))
                return False
            connection.execute("""
                INSERT INTO favorites (source_key, book_url, name, author, intro, kind,
                    last_chapter, cover_url, source_name, source_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (source_key, result.book_url, result.name, result.author, result.intro,
                  result.kind, result.last_chapter, result.cover_url, result.source_name,
                  source_json))
            return True

    def list(self) -> list[FavoriteBook]:
        with closing(self._connect()) as connection, connection:
            rows = connection.execute("""
                SELECT id, book_url, name, author, intro, kind, last_chapter,
                    cover_url, source_name, source_json
                FROM favorites ORDER BY id DESC
            """).fetchall()
        return [FavoriteBook(row[0], SearchResult(
            name=row[2], book_url=row[1], author=row[3], intro=row[4],
            kind=row[5], last_chapter=row[6], cover_url=row[7],
            source_name=row[8], source=json.loads(row[9]),
        )) for row in rows]

    def remove(self, favorite_id: int) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM favorites WHERE id = ?", (favorite_id,))


@dataclass(frozen=True)
class OnlineReadingPosition:
    chapter_url: str
    chapter_name: str


class OnlineReadingPositionStore:
    """Remember online reading independently of whether a book is a favorite."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or paths.config_path("book_favorites.sqlite3"))

    @staticmethod
    def _key(result: SearchResult) -> tuple[str, str]:
        source = result.source or {}
        source_key = json.dumps([
            source.get("bookSourceName") or result.source_name,
            source.get("bookSourceUrl") or "",
        ], ensure_ascii=False)
        return source_key, result.book_url

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS online_reading_positions (
                source_key TEXT NOT NULL,
                book_url TEXT NOT NULL,
                chapter_url TEXT NOT NULL,
                chapter_name TEXT NOT NULL,
                text_offset INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (source_key, book_url)
            )
        """)
        return connection

    def get(self, result: SearchResult) -> OnlineReadingPosition | None:
        return self.get_many([result])[0]

    def get_many(self, results: list[SearchResult]) -> list[OnlineReadingPosition | None]:
        """Read a displayed batch using one connection, without retaining stale positions."""
        if not any(result.book_url for result in results):
            return [None] * len(results)
        positions = []
        with closing(self._connect()) as connection:
            for result in results:
                row = connection.execute("""
                    SELECT chapter_url, chapter_name
                    FROM online_reading_positions
                    WHERE source_key = ? AND book_url = ?
                """, self._key(result)).fetchone() if result.book_url else None
                positions.append(OnlineReadingPosition(*row) if row else None)
        return positions

    def save(self, result: SearchResult, chapter) -> None:
        if not result.book_url or not chapter.url:
            return
        with closing(self._connect()) as connection, connection:
            connection.execute("""
                INSERT INTO online_reading_positions
                    (source_key, book_url, chapter_url, chapter_name, text_offset)
                VALUES (?, ?, ?, ?, 0)
                ON CONFLICT(source_key, book_url) DO UPDATE SET
                    chapter_url = excluded.chapter_url,
                    chapter_name = excluded.chapter_name,
                    text_offset = 0
            """, (*self._key(result), chapter.url, chapter.name))
