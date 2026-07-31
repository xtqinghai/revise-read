from __future__ import annotations

import re
import uuid
from datetime import datetime
from pathlib import Path

import yaml
from send2trash import send2trash

from reading_notes.database import Database
from reading_notes.models import Excerpt, TopicNote
from reading_notes.text_utils import safe_filename


class TopicService:
    def __init__(self, library_dir: Path, database: Database) -> None:
        self.library_dir = library_dir
        self.database = database
        self.root = library_dir / "topics"
        self.root.mkdir(parents=True, exist_ok=True)

    def create(self, title: str, excerpt_ids: list[str]) -> TopicNote:
        excerpts = [
            excerpt
            for excerpt_id in excerpt_ids
            if (excerpt := self.database.get_excerpt(excerpt_id)) is not None
        ]
        if not excerpts:
            raise ValueError("请至少选择一条摘录")
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        topic_id = uuid.uuid4().hex
        path = self.root / f"{safe_filename(title)}-{topic_id[:8]}.md"
        note = TopicNote(
            id=topic_id,
            title=title.strip() or "未命名专题",
            path=str(path),
            excerpt_ids=[item.id for item in excerpts],
            created_at=timestamp,
            updated_at=timestamp,
        )
        self._write(note, excerpts)
        return note

    def create_generated(self, title: str, body: str, excerpt_ids: list[str]) -> TopicNote:
        excerpts = [
            excerpt
            for excerpt_id in excerpt_ids
            if (excerpt := self.database.get_excerpt(excerpt_id)) is not None
        ]
        if not excerpts:
            raise ValueError("AI 专题至少需要一条有效引用")
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        topic_id = uuid.uuid4().hex
        path = self.root / f"{safe_filename(title)}-{topic_id[:8]}.md"
        note = TopicNote(
            id=topic_id,
            title=title.strip() or "AI 整理",
            path=str(path),
            excerpt_ids=[item.id for item in excerpts],
            created_at=timestamp,
            updated_at=timestamp,
        )
        metadata = {
            "id": note.id,
            "title": note.title,
            "excerpt_ids": note.excerpt_ids,
            "created_at": note.created_at,
            "updated_at": note.updated_at,
            "generated_by": "ai",
        }
        yaml_text = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).strip()
        references = "\n".join(
            f"- [[excerpt:{item.id}|{item.title}]]" for item in excerpts
        )
        Path(note.path).write_text(
            f"---\n{yaml_text}\n---\n\n# {note.title}\n\n{body.strip()}\n\n"
            f"## 引用摘录\n\n{references}\n\n## 我的补充\n\n",
            encoding="utf-8",
        )
        return note

    def list_topics(self) -> list[TopicNote]:
        topics: list[TopicNote] = []
        for path in self.root.glob("*.md"):
            try:
                topics.append(self._parse(path))
            except (OSError, ValueError, yaml.YAMLError):
                continue
        return sorted(topics, key=lambda item: item.updated_at, reverse=True)

    def backlinks(self, excerpt: Excerpt) -> list[TopicNote]:
        id_pattern = f"[[excerpt:{excerpt.id}|"
        title_pattern = f"[[{excerpt.title}]]"
        output: list[TopicNote] = []
        for topic in self.list_topics():
            raw = Path(topic.path).read_text(encoding="utf-8")
            if (
                excerpt.id in topic.excerpt_ids
                or id_pattern in raw
                or title_pattern in raw
            ):
                output.append(topic)
        return output

    def delete(self, topic_id: str) -> None:
        topic = next((item for item in self.list_topics() if item.id == topic_id), None)
        if not topic:
            raise ValueError("专题笔记不存在")
        send2trash(topic.path)

    def _write(self, topic: TopicNote, excerpts: list[Excerpt]) -> None:
        books: dict[str, str] = {}
        sections: list[str] = []
        for excerpt in excerpts:
            book = self.database.get_book(excerpt.book_id)
            if book:
                books[book.id] = book.title
            quoted = "\n".join(f"> {line}" if line else ">" for line in excerpt.content.splitlines())
            sections.append(
                f"### [[excerpt:{excerpt.id}|{excerpt.title}]]\n\n"
                f"{quoted}\n\n"
                f"来源：[[book:{excerpt.book_id}|{book.title if book else '未知书籍'}]]"
            )
        metadata = {
            "id": topic.id,
            "title": topic.title,
            "excerpt_ids": topic.excerpt_ids,
            "created_at": topic.created_at,
            "updated_at": topic.updated_at,
        }
        yaml_text = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).strip()
        book_links = "\n".join(f"- [[book:{key}|{value}]]" for key, value in books.items())
        markdown = (
            f"---\n{yaml_text}\n---\n\n# {topic.title}\n\n"
            f"## 关联书籍\n\n{book_links}\n\n"
            f"## 摘录\n\n{'\n\n'.join(sections)}\n\n"
            "## 我的整理\n\n"
        )
        Path(topic.path).write_text(markdown, encoding="utf-8")

    @staticmethod
    def _parse(path: Path) -> TopicNote:
        raw = path.read_text(encoding="utf-8")
        parts = raw.split("---", 2)
        if len(parts) < 3:
            raise ValueError("专题笔记缺少 YAML frontmatter")
        metadata = yaml.safe_load(parts[1]) or {}
        return TopicNote(
            id=str(metadata.get("id") or path.stem),
            title=str(metadata.get("title") or path.stem),
            path=str(path),
            excerpt_ids=[str(item) for item in metadata.get("excerpt_ids", [])],
            created_at=str(metadata.get("created_at") or ""),
            updated_at=str(metadata.get("updated_at") or ""),
        )
