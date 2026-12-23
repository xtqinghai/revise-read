from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from reading_notes.models import (
    AiAnswerVersion,
    AiConversation,
    Book,
    CaptureItem,
    Excerpt,
    ReaderState,
    ReviewCard,
    TaskCompletion,
    TaskItem,
)
from reading_notes.text_utils import title_from_content
from reading_notes.vector_utils import cosine_similarity, text_vector


class DuplicateExcerptError(ValueError):
    pass


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self._review_card_backup: dict[str, ReviewCard] = {}
        self._initialize()

    def close(self) -> None:
        self.connection.close()

    def reset_index(self) -> None:
        self._review_card_backup = {
            card.excerpt_id: card for card in self.list_review_cards()
        }
        self.connection.execute("DELETE FROM excerpt_fts")
        self.connection.execute("DELETE FROM excerpt_vectors")
        self.connection.execute("DELETE FROM excerpts")
        self.connection.execute("DELETE FROM books")
        self.connection.commit()

    def _initialize(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT '',
                isbn TEXT NOT NULL DEFAULT '',
                publisher TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                notes TEXT NOT NULL DEFAULT '',
                directory TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS excerpts (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                source_type TEXT NOT NULL,
                source_app TEXT NOT NULL DEFAULT '',
                source_window TEXT NOT NULL DEFAULT '',
                source_path TEXT NOT NULL DEFAULT '',
                source_page INTEGER NOT NULL DEFAULT 0,
                source_chapter TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                ai_summary_hash TEXT NOT NULL DEFAULT '',
                thoughts TEXT NOT NULL DEFAULT '',
                questions_json TEXT NOT NULL DEFAULT '[]',
                keywords_json TEXT NOT NULL DEFAULT '[]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                markdown_path TEXT NOT NULL,
                image_path TEXT NOT NULL DEFAULT '',
                figure_path TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL,
                raw_hash TEXT NOT NULL,
                UNIQUE(book_id, content_hash)
            );

            CREATE INDEX IF NOT EXISTS idx_excerpts_book_created
                ON excerpts(book_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_excerpts_content_hash
                ON excerpts(content_hash);

            CREATE TABLE IF NOT EXISTS reader_states (
                document_path TEXT PRIMARY KEY,
                location INTEGER NOT NULL DEFAULT 0,
                location_label TEXT NOT NULL DEFAULT '',
                bookmarks_json TEXT NOT NULL DEFAULT '[]',
                zoom REAL NOT NULL DEFAULT 1.45,
                annotations_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS review_cards (
                excerpt_id TEXT PRIMARY KEY REFERENCES excerpts(id) ON DELETE CASCADE,
                due_at TEXT NOT NULL,
                interval_days INTEGER NOT NULL DEFAULT 0,
                ease_factor REAL NOT NULL DEFAULT 2.5,
                repetitions INTEGER NOT NULL DEFAULT 0,
                lapses INTEGER NOT NULL DEFAULT 0,
                last_rating INTEGER NOT NULL DEFAULT 0,
                reviewed_at TEXT NOT NULL DEFAULT ''
                ,deck TEXT NOT NULL DEFAULT '默认',
                suspended INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_review_cards_due ON review_cards(due_at);

            CREATE TABLE IF NOT EXISTS review_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                excerpt_id TEXT NOT NULL,
                book_id TEXT NOT NULL,
                deck TEXT NOT NULL DEFAULT '默认',
                rating INTEGER NOT NULL,
                interval_days INTEGER NOT NULL,
                reviewed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_review_events_reviewed
                ON review_events(reviewed_at DESC);

            CREATE TABLE IF NOT EXISTS capture_inbox (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                source_app TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                snapshot_path TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_capture_inbox_status_created
                ON capture_inbox(status, created_at DESC);

            CREATE TABLE IF NOT EXISTS ai_conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                book_ids_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_conversations_updated
                ON ai_conversations(updated_at DESC);

            CREATE TABLE IF NOT EXISTS ai_answer_versions (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES ai_conversations(id) ON DELETE CASCADE,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                citations_json TEXT NOT NULL DEFAULT '[]',
                keywords_json TEXT NOT NULL DEFAULT '[]',
                model TEXT NOT NULL DEFAULT '',
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                estimated_cost REAL NOT NULL DEFAULT 0,
                version INTEGER NOT NULL DEFAULT 1,
                parent_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ai_answers_conversation_created
                ON ai_answer_versions(conversation_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'task',
                scope TEXT NOT NULL DEFAULT 'today',
                urgency INTEGER NOT NULL DEFAULT 2,
                importance INTEGER NOT NULL DEFAULT 2,
                notes TEXT NOT NULL DEFAULT '',
                due_at TEXT NOT NULL DEFAULT '',
                recurrence TEXT NOT NULL DEFAULT 'none',
                recurrence_interval INTEGER NOT NULL DEFAULT 1,
                recurrence_day INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                completed_at TEXT NOT NULL DEFAULT '',
                notified_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_active_due
                ON tasks(active, due_at);

            CREATE TABLE IF NOT EXISTS task_completion_events (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                scheduled_for TEXT NOT NULL DEFAULT '',
                completed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_task_completion_events_completed
                ON task_completion_events(completed_at DESC);
            """
        )
        excerpt_columns = {
            row["name"] for row in self.connection.execute("PRAGMA table_info(excerpts)")
        }
        added_sort_order = False
        added_title = False
        if "title" not in excerpt_columns:
            self.connection.execute(
                "ALTER TABLE excerpts ADD COLUMN title TEXT NOT NULL DEFAULT ''"
            )
            added_title = True
        if "sort_order" not in excerpt_columns:
            self.connection.execute(
                "ALTER TABLE excerpts ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"
            )
            added_sort_order = True
        if "figure_path" not in excerpt_columns:
            self.connection.execute(
                "ALTER TABLE excerpts ADD COLUMN figure_path TEXT NOT NULL DEFAULT ''"
            )
        if "source_path" not in excerpt_columns:
            self.connection.execute(
                "ALTER TABLE excerpts ADD COLUMN source_path TEXT NOT NULL DEFAULT ''"
            )
        if "source_page" not in excerpt_columns:
            self.connection.execute(
                "ALTER TABLE excerpts ADD COLUMN source_page INTEGER NOT NULL DEFAULT 0"
            )
        if "source_chapter" not in excerpt_columns:
            self.connection.execute(
                "ALTER TABLE excerpts ADD COLUMN source_chapter TEXT NOT NULL DEFAULT ''"
            )
        if "ai_summary_hash" not in excerpt_columns:
            self.connection.execute(
                "ALTER TABLE excerpts ADD COLUMN ai_summary_hash TEXT NOT NULL DEFAULT ''"
            )
        if added_sort_order:
            book_ids = self.connection.execute("SELECT id FROM books").fetchall()
            for book_row in book_ids:
                excerpt_rows = self.connection.execute(
                    "SELECT id FROM excerpts WHERE book_id = ? ORDER BY created_at, id",
                    (book_row["id"],),
                ).fetchall()
                self.connection.executemany(
                    "UPDATE excerpts SET sort_order = ? WHERE id = ?",
                    ((index, row["id"]) for index, row in enumerate(excerpt_rows, 1)),
                )
        if added_title:
            rows = self.connection.execute("SELECT id, content FROM excerpts").fetchall()
            self.connection.executemany(
                "UPDATE excerpts SET title = ? WHERE id = ?",
                ((title_from_content(row["content"]), row["id"]) for row in rows),
            )
        reader_columns = {
            row["name"] for row in self.connection.execute("PRAGMA table_info(reader_states)")
        }
        if "zoom" not in reader_columns:
            self.connection.execute(
                "ALTER TABLE reader_states ADD COLUMN zoom REAL NOT NULL DEFAULT 1.45"
            )
        if "annotations_json" not in reader_columns:
            self.connection.execute(
                "ALTER TABLE reader_states ADD COLUMN annotations_json TEXT NOT NULL DEFAULT '[]'"
            )
        review_columns = {
            row["name"] for row in self.connection.execute("PRAGMA table_info(review_cards)")
        }
        if "deck" not in review_columns:
            self.connection.execute(
                "ALTER TABLE review_cards ADD COLUMN deck TEXT NOT NULL DEFAULT '默认'"
            )
        if "suspended" not in review_columns:
            self.connection.execute(
                "ALTER TABLE review_cards ADD COLUMN suspended INTEGER NOT NULL DEFAULT 0"
            )
        capture_columns = {
            row["name"] for row in self.connection.execute("PRAGMA table_info(capture_inbox)")
        }
        if "snapshot_path" not in capture_columns:
            self.connection.execute(
                "ALTER TABLE capture_inbox ADD COLUMN snapshot_path TEXT NOT NULL DEFAULT ''"
            )
        try:
            self.connection.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS excerpt_fts USING fts5(
                    excerpt_id UNINDEXED,
                    content,
                    summary,
                    thoughts,
                    book,
                    tags,
                    keywords,
                    tokenize='trigram'
                )
                """
            )
        except sqlite3.OperationalError:
            self.connection.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS excerpt_fts USING fts5(
                    excerpt_id UNINDEXED,
                    content,
                    summary,
                    thoughts,
                    book,
                    tags,
                    keywords,
                    tokenize='unicode61'
                )
                """
            )
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS excerpt_vectors (
                excerpt_id TEXT PRIMARY KEY,
                vector_json TEXT NOT NULL
            )
            """
        )
        self.connection.commit()

    def upsert_book(self, book: Book) -> None:
        self.connection.execute(
            """
            INSERT INTO books (
                id, title, author, isbn, publisher, tags_json, notes,
                directory, archived, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title=excluded.title,
                author=excluded.author,
                isbn=excluded.isbn,
                publisher=excluded.publisher,
                tags_json=excluded.tags_json,
                notes=excluded.notes,
                directory=excluded.directory,
                archived=excluded.archived,
                updated_at=excluded.updated_at
            """,
            (
                book.id,
                book.title,
                book.author,
                book.isbn,
                book.publisher,
                json.dumps(book.tags, ensure_ascii=False),
                book.notes,
                book.directory,
                int(book.archived),
                book.created_at,
                book.updated_at,
            ),
        )
        self.connection.commit()
        self.reindex_book(book.id)

    def get_book(self, book_id: str) -> Book | None:
        row = self.connection.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        return self._row_to_book(row) if row else None

    def list_books(self, include_archived: bool = False) -> list[Book]:
        where = "" if include_archived else "WHERE archived = 0"
        rows = self.connection.execute(
            f"SELECT * FROM books {where} ORDER BY title COLLATE NOCASE"  # noqa: S608
        ).fetchall()
        return [self._row_to_book(row) for row in rows]

    def delete_book(self, book_id: str) -> None:
        excerpt_ids = [
            row[0]
            for row in self.connection.execute(
                "SELECT id FROM excerpts WHERE book_id = ?", (book_id,)
            ).fetchall()
        ]
        self.connection.execute("DELETE FROM books WHERE id = ?", (book_id,))
        self.connection.executemany(
            "DELETE FROM excerpt_fts WHERE excerpt_id = ?", ((item,) for item in excerpt_ids)
        )
        self.connection.executemany(
            "DELETE FROM excerpt_vectors WHERE excerpt_id = ?",
            ((item,) for item in excerpt_ids),
        )
        self.connection.commit()

    def delete_excerpt(self, excerpt_id: str) -> None:
        row = self.connection.execute(
            "SELECT book_id FROM excerpts WHERE id = ?", (excerpt_id,)
        ).fetchone()
        self.connection.execute("DELETE FROM excerpts WHERE id = ?", (excerpt_id,))
        self.connection.execute("DELETE FROM excerpt_fts WHERE excerpt_id = ?", (excerpt_id,))
        self.connection.execute("DELETE FROM excerpt_vectors WHERE excerpt_id = ?", (excerpt_id,))
        if row:
            self._normalize_excerpt_order(row["book_id"])
        self.connection.commit()

    def insert_excerpt(self, excerpt: Excerpt) -> None:
        if excerpt.sort_order <= 0:
            excerpt.sort_order = self.next_excerpt_order(excerpt.book_id)
        try:
            self.connection.execute(
                """
                INSERT INTO excerpts (
                    id, book_id, content, created_at, updated_at, title, sort_order, source_type,
                    source_app, source_window, source_path, source_page, source_chapter,
                    summary, ai_summary_hash, thoughts, questions_json,
                    keywords_json, tags_json, markdown_path, image_path,
                    figure_path, content_hash, raw_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                self._excerpt_values(excerpt),
            )
        except sqlite3.IntegrityError as exc:
            if "content_hash" in str(exc) or "UNIQUE constraint" in str(exc):
                raise DuplicateExcerptError("当前书籍中已存在相同摘录") from exc
            raise
        self._upsert_fts(excerpt)
        self._upsert_vector(excerpt)
        self.connection.commit()
        backup_card = self._review_card_backup.pop(excerpt.id, None)
        if backup_card:
            self.upsert_review_card(backup_card)

    def has_duplicate_content(self, excerpt: Excerpt) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM excerpts WHERE book_id=? AND content_hash=? AND id<>?",
            (excerpt.book_id, excerpt.content_hash, excerpt.id),
        ).fetchone() is not None

    def update_excerpt(self, excerpt: Excerpt) -> None:
        try:
            self.connection.execute(
                """
                UPDATE excerpts SET
                    book_id=?, content=?, created_at=?, updated_at=?, title=?, sort_order=?, source_type=?,
                    source_app=?, source_window=?, source_path=?, source_page=?, source_chapter=?,
                    summary=?, ai_summary_hash=?, thoughts=?, questions_json=?,
                    keywords_json=?, tags_json=?, markdown_path=?, image_path=?,
                    figure_path=?, content_hash=?, raw_hash=?
                WHERE id=?
                """,
                self._excerpt_values(excerpt)[1:] + (excerpt.id,),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateExcerptError("当前书籍中已存在相同摘录") from exc
        self._upsert_fts(excerpt)
        self._upsert_vector(excerpt)
        self.connection.commit()

    def get_excerpt(self, excerpt_id: str) -> Excerpt | None:
        row = self.connection.execute(
            "SELECT * FROM excerpts WHERE id = ?", (excerpt_id,)
        ).fetchone()
        return self._row_to_excerpt(row) if row else None

    def list_excerpts(self, book_id: str | None = None, limit: int = 1000) -> list[Excerpt]:
        if book_id:
            rows = self.connection.execute(
                "SELECT * FROM excerpts WHERE book_id = ? "
                "ORDER BY sort_order, created_at, id LIMIT ?",
                (book_id, limit),
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM excerpts ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_excerpt(row) for row in rows]

    def search(self, query: str, book_id: str | None = None, limit: int = 200) -> list[Excerpt]:
        query = query.strip()
        if not query:
            return self.list_excerpts(book_id=book_id, limit=limit)
        pattern = f"%{query.replace('%', r'\%').replace('_', r'\_')}%"
        parameters: list[object] = [pattern] * 8
        book_filter = ""
        if book_id:
            book_filter = " AND e.book_id = ?"
            parameters.append(book_id)
        parameters.append(limit)
        rows = self.connection.execute(
            f"""
            SELECT DISTINCT e.*
            FROM excerpts e
            JOIN books b ON b.id = e.book_id
            WHERE (
                e.title LIKE ? ESCAPE '\\' OR
                e.content LIKE ? ESCAPE '\\' OR
                e.summary LIKE ? ESCAPE '\\' OR
                e.thoughts LIKE ? ESCAPE '\\' OR
                e.tags_json LIKE ? ESCAPE '\\' OR
                e.keywords_json LIKE ? ESCAPE '\\' OR
                b.title LIKE ? ESCAPE '\\' OR
                b.author LIKE ? ESCAPE '\\'
            ){book_filter}
            ORDER BY {"e.sort_order, e.created_at, e.id" if book_id else "e.created_at DESC"}
            LIMIT ?
            """,
            parameters,
        ).fetchall()
        return [self._row_to_excerpt(row) for row in rows]

    def next_excerpt_order(self, book_id: str) -> int:
        row = self.connection.execute(
            "SELECT COALESCE(MAX(sort_order), 0) + 1 AS next_order "
            "FROM excerpts WHERE book_id = ?",
            (book_id,),
        ).fetchone()
        return int(row["next_order"])

    def list_tags(self) -> list[str]:
        values: list[str] = []
        rows = self.connection.execute(
            "SELECT tags_json FROM books UNION ALL SELECT tags_json FROM excerpts"
        ).fetchall()
        for row in rows:
            values.extend(str(item).strip() for item in json.loads(row["tags_json"]))
        unique = {value.casefold(): value for value in values if value}
        return sorted(unique.values(), key=str.casefold)

    def semantic_search(
        self, query: str, book_id: str | None = None, limit: int = 100
    ) -> list[Excerpt]:
        query = query.strip()
        if not query:
            return self.list_excerpts(book_id=book_id, limit=limit)
        query_vector = text_vector(query)
        candidates = self.list_excerpts(book_id=book_id, limit=5000)
        scored = [
            (self._vector_similarity(query_vector, excerpt), excerpt)
            for excerpt in candidates
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        return [excerpt for score, excerpt in scored[:limit] if score > 0.05]

    def related_excerpts(self, excerpt_id: str, limit: int = 8) -> list[Excerpt]:
        source = self.get_excerpt(excerpt_id)
        if not source:
            return []
        source_vector = self._get_vector(source)
        candidates = [
            item
            for item in self.list_excerpts(limit=5000)
            if item.id != excerpt_id
        ]
        scored = [
            (cosine_similarity(source_vector, self._get_vector(item)), item)
            for item in candidates
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        return [item for score, item in scored[:limit] if score >= 0.18]

    def find_similar_excerpts(
        self, content: str, book_id: str, threshold: float = 0.68, limit: int = 5
    ) -> list[tuple[Excerpt, float]]:
        query_vector = text_vector(content)
        scored = [
            (item, cosine_similarity(query_vector, self._get_vector(item)))
            for item in self.list_excerpts(book_id=book_id, limit=5000)
        ]
        return sorted(
            ((item, score) for item, score in scored if score >= threshold),
            key=lambda item: item[1],
            reverse=True,
        )[:limit]

    def update_excerpt_order(self, book_id: str, excerpt_ids: list[str]) -> None:
        with self.connection:
            self.connection.executemany(
                "UPDATE excerpts SET sort_order = ? WHERE id = ? AND book_id = ?",
                (
                    (index, excerpt_id, book_id)
                    for index, excerpt_id in enumerate(excerpt_ids, 1)
                ),
            )

    def get_reader_state(self, document_path: str) -> ReaderState | None:
        row = self.connection.execute(
            "SELECT * FROM reader_states WHERE document_path = ?", (document_path,)
        ).fetchone()
        if not row:
            return None
        return ReaderState(
            document_path=row["document_path"],
            location=int(row["location"]),
            location_label=row["location_label"],
            bookmarks=[int(item) for item in json.loads(row["bookmarks_json"])],
            zoom=float(row["zoom"]),
            annotations=[dict(item) for item in json.loads(row["annotations_json"])],
            updated_at=row["updated_at"],
        )

    def upsert_reader_state(self, state: ReaderState) -> None:
        self.connection.execute(
            """
            INSERT INTO reader_states (
                document_path, location, location_label, bookmarks_json,
                zoom, annotations_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(document_path) DO UPDATE SET
                location=excluded.location,
                location_label=excluded.location_label,
                bookmarks_json=excluded.bookmarks_json,
                zoom=excluded.zoom,
                annotations_json=excluded.annotations_json,
                updated_at=excluded.updated_at
            """,
            (
                state.document_path,
                state.location,
                state.location_label,
                json.dumps(state.bookmarks),
                state.zoom,
                json.dumps(state.annotations, ensure_ascii=False),
                state.updated_at,
            ),
        )
        self.connection.commit()

    def get_review_card(self, excerpt_id: str) -> ReviewCard | None:
        row = self.connection.execute(
            "SELECT * FROM review_cards WHERE excerpt_id = ?", (excerpt_id,)
        ).fetchone()
        return self._row_to_review_card(row) if row else None

    def upsert_review_card(self, card: ReviewCard) -> None:
        self.connection.execute(
            """
            INSERT INTO review_cards (
                excerpt_id, due_at, interval_days, ease_factor, repetitions,
                lapses, last_rating, reviewed_at, deck, suspended
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(excerpt_id) DO UPDATE SET
                due_at=excluded.due_at,
                interval_days=excluded.interval_days,
                ease_factor=excluded.ease_factor,
                repetitions=excluded.repetitions,
                lapses=excluded.lapses,
                last_rating=excluded.last_rating,
                reviewed_at=excluded.reviewed_at,
                deck=excluded.deck,
                suspended=excluded.suspended
            """,
            (
                card.excerpt_id,
                card.due_at,
                card.interval_days,
                card.ease_factor,
                card.repetitions,
                card.lapses,
                card.last_rating,
                card.reviewed_at,
                card.deck,
                int(card.suspended),
            ),
        )
        self.connection.commit()

    def list_due_review_cards(
        self, due_at: str, book_id: str | None = None,
        deck: str | None = None, limit: int = 200
    ) -> list[ReviewCard]:
        book_filter = " AND e.book_id = ?" if book_id else ""
        parameters: list[object] = [due_at]
        if book_id:
            parameters.append(book_id)
        deck_filter = " AND r.deck = ?" if deck else ""
        if deck:
            parameters.append(deck)
        parameters.append(limit)
        rows = self.connection.execute(
            f"""
            SELECT r.* FROM review_cards r
            JOIN excerpts e ON e.id = r.excerpt_id
            WHERE r.due_at <= ? AND r.suspended = 0{book_filter}{deck_filter}
            ORDER BY r.due_at, e.sort_order LIMIT ?
            """,
            parameters,
        ).fetchall()
        return [self._row_to_review_card(row) for row in rows]

    def list_review_cards(
        self, book_id: str | None = None, include_suspended: bool = True
    ) -> list[ReviewCard]:
        suspended_filter = "" if include_suspended else " AND r.suspended = 0"
        if book_id:
            rows = self.connection.execute(
                "SELECT r.* FROM review_cards r JOIN excerpts e ON e.id = r.excerpt_id "
                f"WHERE e.book_id = ?{suspended_filter} ORDER BY r.due_at",
                (book_id,),
            ).fetchall()
        else:
            where = "" if include_suspended else "WHERE suspended = 0"
            rows = self.connection.execute(
                f"SELECT * FROM review_cards {where} ORDER BY due_at"
            ).fetchall()
        return [self._row_to_review_card(row) for row in rows]

    def set_review_suspended(self, excerpt_ids: list[str], suspended: bool) -> int:
        if not excerpt_ids:
            return 0
        changed = 0
        with self.connection:
            cursor = self.connection.executemany(
                "UPDATE review_cards SET suspended = ? WHERE excerpt_id = ?",
                ((int(suspended), excerpt_id) for excerpt_id in excerpt_ids),
            )
            changed = max(0, cursor.rowcount)
        return changed

    def add_review_event(
        self, excerpt_id: str, book_id: str, deck: str, rating: int,
        interval_days: int, reviewed_at: str
    ) -> None:
        self.connection.execute(
            "INSERT INTO review_events (excerpt_id, book_id, deck, rating, interval_days, reviewed_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (excerpt_id, book_id, deck, rating, interval_days, reviewed_at),
        )
        self.connection.commit()

    def list_review_events(self, book_id: str | None = None) -> list[sqlite3.Row]:
        if book_id:
            return self.connection.execute(
                "SELECT * FROM review_events WHERE book_id = ? ORDER BY reviewed_at DESC",
                (book_id,),
            ).fetchall()
        return self.connection.execute(
            "SELECT * FROM review_events ORDER BY reviewed_at DESC"
        ).fetchall()

    def upsert_ai_conversation(self, conversation: AiConversation) -> None:
        self.connection.execute(
            """
            INSERT INTO ai_conversations (
                id, title, book_ids_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title=excluded.title,
                book_ids_json=excluded.book_ids_json,
                updated_at=excluded.updated_at
            """,
            (
                conversation.id,
                conversation.title,
                json.dumps(conversation.book_ids, ensure_ascii=False),
                conversation.created_at,
                conversation.updated_at,
            ),
        )
        self.connection.commit()

    def list_ai_conversations(self, limit: int = 100) -> list[AiConversation]:
        rows = self.connection.execute(
            "SELECT * FROM ai_conversations ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_ai_conversation(row) for row in rows]

    def add_ai_answer_version(self, answer: AiAnswerVersion) -> None:
        self.connection.execute(
            """
            INSERT INTO ai_answer_versions (
                id, conversation_id, question, answer, citations_json, keywords_json,
                model, prompt_tokens, completion_tokens, estimated_cost, version,
                parent_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                answer.id,
                answer.conversation_id,
                answer.question,
                answer.answer,
                json.dumps(answer.citations, ensure_ascii=False),
                json.dumps(answer.keywords, ensure_ascii=False),
                answer.model,
                answer.prompt_tokens,
                answer.completion_tokens,
                answer.estimated_cost,
                answer.version,
                answer.parent_id,
                answer.created_at,
            ),
        )
        self.connection.commit()

    def list_ai_answer_versions(
        self, conversation_id: str | None = None, limit: int = 200
    ) -> list[AiAnswerVersion]:
        if conversation_id:
            rows = self.connection.execute(
                "SELECT * FROM ai_answer_versions WHERE conversation_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM ai_answer_versions ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_ai_answer_version(row) for row in rows]

    def get_ai_answer_version(self, answer_id: str) -> AiAnswerVersion | None:
        row = self.connection.execute(
            "SELECT * FROM ai_answer_versions WHERE id = ?", (answer_id,)
        ).fetchone()
        return self._row_to_ai_answer_version(row) if row else None

    def next_ai_answer_version(self, conversation_id: str) -> int:
        row = self.connection.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS next_version "
            "FROM ai_answer_versions WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        return int(row["next_version"])

    def insert_capture(self, item: CaptureItem) -> None:
        self.connection.execute(
            """
            INSERT INTO capture_inbox (
                id, title, content, url, source_app, tags_json, snapshot_path,
                status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.id,
                item.title,
                item.content,
                item.url,
                item.source_app,
                json.dumps(item.tags, ensure_ascii=False),
                item.snapshot_path,
                item.status,
                item.created_at,
            ),
        )
        self.connection.commit()

    def list_captures(self, status: str = "pending") -> list[CaptureItem]:
        rows = self.connection.execute(
            "SELECT * FROM capture_inbox WHERE status = ? ORDER BY created_at DESC",
            (status,),
        ).fetchall()
        return [self._row_to_capture(row) for row in rows]

    def update_capture_status(self, item_id: str, status: str) -> None:
        self.connection.execute(
            "UPDATE capture_inbox SET status = ? WHERE id = ?", (status, item_id)
        )
        self.connection.commit()

    def delete_capture(self, item_id: str) -> None:
        self.connection.execute("DELETE FROM capture_inbox WHERE id = ?", (item_id,))
        self.connection.commit()

    def upsert_task(self, task: TaskItem) -> None:
        self.connection.execute(
            """
            INSERT INTO tasks (
                id, title, kind, scope, urgency, importance, notes, due_at,
                recurrence, recurrence_interval, recurrence_day, sort_order,
                active, completed_at, notified_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title=excluded.title,
                kind=excluded.kind,
                scope=excluded.scope,
                urgency=excluded.urgency,
                importance=excluded.importance,
                notes=excluded.notes,
                due_at=excluded.due_at,
                recurrence=excluded.recurrence,
                recurrence_interval=excluded.recurrence_interval,
                recurrence_day=excluded.recurrence_day,
                sort_order=excluded.sort_order,
                active=excluded.active,
                completed_at=excluded.completed_at,
                notified_at=excluded.notified_at,
                updated_at=excluded.updated_at
            """,
            (
                task.id,
                task.title,
                task.kind,
                task.scope,
                task.urgency,
                task.importance,
                task.notes,
                task.due_at,
                task.recurrence,
                task.recurrence_interval,
                task.recurrence_day,
                task.sort_order,
                int(task.active),
                task.completed_at,
                task.notified_at,
                task.created_at,
                task.updated_at,
            ),
        )
        self.connection.commit()

    def get_task(self, task_id: str) -> TaskItem | None:
        row = self.connection.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self) -> list[TaskItem]:
        rows = self.connection.execute(
            "SELECT * FROM tasks ORDER BY sort_order, created_at, id"
        ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def next_task_order(self) -> int:
        row = self.connection.execute(
            "SELECT COALESCE(MAX(sort_order), 0) + 1 AS next_order FROM tasks"
        ).fetchone()
        return int(row["next_order"])

    def reorder_tasks(self, task_ids: list[str]) -> None:
        self.connection.executemany(
            "UPDATE tasks SET sort_order = ? WHERE id = ?",
            ((index, task_id) for index, task_id in enumerate(task_ids, 1)),
        )
        self.connection.commit()

    def delete_task(self, task_id: str) -> None:
        self.connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        self.connection.commit()

    def insert_task_completion(self, completion: TaskCompletion) -> None:
        self.connection.execute(
            "INSERT OR IGNORE INTO task_completion_events "
            "(id, task_id, scheduled_for, completed_at) VALUES (?, ?, ?, ?)",
            (
                completion.id,
                completion.task_id,
                completion.scheduled_for,
                completion.completed_at,
            ),
        )
        self.connection.commit()

    def list_task_completions(
        self, task_id: str | None = None, limit: int = 500
    ) -> list[TaskCompletion]:
        if task_id:
            rows = self.connection.execute(
                "SELECT * FROM task_completion_events WHERE task_id = ? "
                "ORDER BY completed_at DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM task_completion_events "
                "ORDER BY completed_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_task_completion(row) for row in rows]

    def _normalize_excerpt_order(self, book_id: str) -> None:
        rows = self.connection.execute(
            "SELECT id FROM excerpts WHERE book_id = ? ORDER BY sort_order, created_at, id",
            (book_id,),
        ).fetchall()
        self.connection.executemany(
            "UPDATE excerpts SET sort_order = ? WHERE id = ?",
            ((index, row["id"]) for index, row in enumerate(rows, 1)),
        )

    def _upsert_fts(self, excerpt: Excerpt) -> None:
        book = self.get_book(excerpt.book_id)
        self.connection.execute("DELETE FROM excerpt_fts WHERE excerpt_id = ?", (excerpt.id,))
        self.connection.execute(
            """
            INSERT INTO excerpt_fts (
                excerpt_id, content, summary, thoughts, book, tags, keywords
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                excerpt.id,
                excerpt.content,
                excerpt.summary,
                excerpt.thoughts,
                book.title if book else "",
                " ".join(excerpt.tags),
                " ".join(excerpt.keywords),
            ),
        )

    def _upsert_vector(self, excerpt: Excerpt) -> None:
        vector = text_vector(self._vector_text(excerpt))
        self.connection.execute(
            "INSERT INTO excerpt_vectors (excerpt_id, vector_json) VALUES (?, ?) "
            "ON CONFLICT(excerpt_id) DO UPDATE SET vector_json=excluded.vector_json",
            (excerpt.id, json.dumps(vector, separators=(",", ":"))),
        )

    def _get_vector(self, excerpt: Excerpt) -> list[float]:
        row = self.connection.execute(
            "SELECT vector_json FROM excerpt_vectors WHERE excerpt_id = ?",
            (excerpt.id,),
        ).fetchone()
        if row:
            return [float(item) for item in json.loads(row["vector_json"])]
        vector = text_vector(self._vector_text(excerpt))
        self._upsert_vector(excerpt)
        self.connection.commit()
        return vector

    def _vector_similarity(self, query_vector: list[float], excerpt: Excerpt) -> float:
        return cosine_similarity(query_vector, self._get_vector(excerpt))

    @staticmethod
    def _vector_text(excerpt: Excerpt) -> str:
        return "\n".join(
            [
                excerpt.title,
                excerpt.content,
                excerpt.summary,
                excerpt.thoughts,
                " ".join(excerpt.tags),
                " ".join(excerpt.keywords),
            ]
        )

    def reindex_book(self, book_id: str) -> None:
        for excerpt in self.list_excerpts(book_id):
            self._upsert_fts(excerpt)
            self._upsert_vector(excerpt)
        self.connection.commit()

    @staticmethod
    def _excerpt_values(excerpt: Excerpt) -> tuple[object, ...]:
        return (
            excerpt.id,
            excerpt.book_id,
            excerpt.content,
            excerpt.created_at,
            excerpt.updated_at,
            excerpt.title,
            excerpt.sort_order,
            excerpt.source_type,
            excerpt.source_app,
            excerpt.source_window,
            excerpt.source_path,
            excerpt.source_page,
            excerpt.source_chapter,
            excerpt.summary,
            excerpt.ai_summary_hash,
            excerpt.thoughts,
            json.dumps(excerpt.questions, ensure_ascii=False),
            json.dumps(excerpt.keywords, ensure_ascii=False),
            json.dumps(excerpt.tags, ensure_ascii=False),
            excerpt.markdown_path,
            excerpt.image_path,
            excerpt.figure_path,
            excerpt.content_hash,
            excerpt.raw_hash,
        )

    @staticmethod
    def _row_to_book(row: sqlite3.Row) -> Book:
        return Book(
            id=row["id"],
            title=row["title"],
            author=row["author"],
            isbn=row["isbn"],
            publisher=row["publisher"],
            tags=json.loads(row["tags_json"]),
            notes=row["notes"],
            directory=row["directory"],
            archived=bool(row["archived"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_excerpt(row: sqlite3.Row) -> Excerpt:
        return Excerpt(
            id=row["id"],
            book_id=row["book_id"],
            content=row["content"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            title=row["title"],
            sort_order=int(row["sort_order"]),
            source_type=row["source_type"],
            source_app=row["source_app"],
            source_window=row["source_window"],
            source_path=row["source_path"],
            source_page=int(row["source_page"]),
            source_chapter=row["source_chapter"],
            summary=row["summary"],
            ai_summary_hash=row["ai_summary_hash"],
            thoughts=row["thoughts"],
            questions=json.loads(row["questions_json"]),
            keywords=json.loads(row["keywords_json"]),
            tags=json.loads(row["tags_json"]),
            markdown_path=row["markdown_path"],
            image_path=row["image_path"],
            figure_path=row["figure_path"],
            content_hash=row["content_hash"],
            raw_hash=row["raw_hash"],
        )

    @staticmethod
    def _row_to_review_card(row: sqlite3.Row) -> ReviewCard:
        return ReviewCard(
            excerpt_id=row["excerpt_id"],
            due_at=row["due_at"],
            interval_days=int(row["interval_days"]),
            ease_factor=float(row["ease_factor"]),
            repetitions=int(row["repetitions"]),
            lapses=int(row["lapses"]),
            last_rating=int(row["last_rating"]),
            reviewed_at=row["reviewed_at"],
            deck=row["deck"],
            suspended=bool(row["suspended"]),
        )

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> TaskItem:
        return TaskItem(
            id=row["id"],
            title=row["title"],
            kind=row["kind"],
            scope=row["scope"],
            urgency=int(row["urgency"]),
            importance=int(row["importance"]),
            notes=row["notes"],
            due_at=row["due_at"],
            recurrence=row["recurrence"],
            recurrence_interval=int(row["recurrence_interval"]),
            recurrence_day=int(row["recurrence_day"]),
            sort_order=int(row["sort_order"]),
            active=bool(row["active"]),
            completed_at=row["completed_at"],
            notified_at=row["notified_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_task_completion(row: sqlite3.Row) -> TaskCompletion:
        return TaskCompletion(
            id=row["id"],
            task_id=row["task_id"],
            scheduled_for=row["scheduled_for"],
            completed_at=row["completed_at"],
        )

    @staticmethod
    def _row_to_capture(row: sqlite3.Row) -> CaptureItem:
        return CaptureItem(
            id=row["id"],
            title=row["title"],
            content=row["content"],
            url=row["url"],
            source_app=row["source_app"],
            tags=json.loads(row["tags_json"]),
            snapshot_path=row["snapshot_path"],
            status=row["status"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_ai_conversation(row: sqlite3.Row) -> AiConversation:
        return AiConversation(
            id=row["id"],
            title=row["title"],
            book_ids=json.loads(row["book_ids_json"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_ai_answer_version(row: sqlite3.Row) -> AiAnswerVersion:
        return AiAnswerVersion(
            id=row["id"],
            conversation_id=row["conversation_id"],
            question=row["question"],
            answer=row["answer"],
            citations=json.loads(row["citations_json"]),
            keywords=json.loads(row["keywords_json"]),
            model=row["model"],
            prompt_tokens=int(row["prompt_tokens"]),
            completion_tokens=int(row["completion_tokens"]),
            estimated_cost=float(row["estimated_cost"]),
            version=int(row["version"]),
            parent_id=row["parent_id"],
            created_at=row["created_at"],
        )
