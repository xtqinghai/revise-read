from __future__ import annotations

import shutil
import uuid
import logging
import os
import re
import hashlib
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import yaml
from send2trash import send2trash

from reading_notes.database import Database
from reading_notes.history_service import HistoryService, TrashService
from reading_notes.models import Book, Excerpt
from reading_notes.text_utils import (
    content_hash,
    normalize_text,
    safe_filename,
    title_from_content,
)


LOGGER = logging.getLogger(__name__)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class NoteService:
    def __init__(self, library_dir: Path, database: Database) -> None:
        self.library_dir = library_dir
        self.database = database
        self.books_dir = library_dir / "books"
        self.books_dir.mkdir(parents=True, exist_ok=True)
        self.history = HistoryService(library_dir)
        self.trash = TrashService(library_dir)

    def ensure_default_book(self) -> Book:
        books = self.database.list_books(include_archived=True)
        if books:
            return books[0]
        return self.create_book("未分类摘录")

    def create_book(
        self,
        title: str,
        author: str = "",
        isbn: str = "",
        publisher: str = "",
        tags: list[str] | None = None,
        notes: str = "",
    ) -> Book:
        timestamp = now_iso()
        book_id = uuid.uuid4().hex[:12]
        directory = self.books_dir / f"{book_id}-{safe_filename(title)}"
        directory.mkdir(parents=True, exist_ok=False)
        (directory / "notes").mkdir()
        (directory / "assets").mkdir()
        book = Book(
            id=book_id,
            title=title.strip() or "未命名书籍",
            author=author.strip(),
            isbn=isbn.strip(),
            publisher=publisher.strip(),
            tags=tags or [],
            notes=notes.strip(),
            directory=str(directory),
            created_at=timestamp,
            updated_at=timestamp,
        )
        self._write_book_metadata(book)
        self.database.upsert_book(book)
        return book

    def update_book(self, book: Book) -> Book:
        book.title = book.title.strip() or "未命名书籍"
        book.updated_at = now_iso()
        Path(book.directory).mkdir(parents=True, exist_ok=True)
        (Path(book.directory) / "notes").mkdir(exist_ok=True)
        (Path(book.directory) / "assets").mkdir(exist_ok=True)
        self._write_book_metadata(book)
        self.database.upsert_book(book)
        return book

    def add_excerpt(
        self,
        book_id: str,
        content: str,
        source_type: str = "manual",
        source_app: str = "",
        source_window: str = "",
        source_path: str = "",
        source_page: int = 0,
        source_chapter: str = "",
        image_source: Path | None = None,
        figure_source: Path | None = None,
        tags: list[str] | None = None,
    ) -> Excerpt:
        book = self._require_book(book_id)
        raw_content = content.strip()
        normalized = normalize_text(raw_content)
        if not normalized:
            raise ValueError("摘录内容不能为空")

        created = datetime.now().astimezone()
        excerpt_id = uuid.uuid4().hex
        notes_dir = Path(book.directory) / "notes" / f"{created:%Y}" / f"{created:%m}"
        notes_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{created:%Y%m%d-%H%M%S}-{excerpt_id[:8]}.md"
        markdown_path = notes_dir / filename
        image_path = ""
        figure_path = ""
        if image_source:
            assets_dir = Path(book.directory) / "assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            target = assets_dir / f"{created:%Y%m%d-%H%M%S}-{excerpt_id[:8]}.png"
            if image_source.resolve() != target.resolve():
                shutil.copy2(image_source, target)
            image_path = str(target)
        if figure_source:
            assets_dir = Path(book.directory) / "assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            target = assets_dir / f"{created:%Y%m%d-%H%M%S}-{excerpt_id[:8]}-figure.png"
            if figure_source.resolve() != target.resolve():
                shutil.copy2(figure_source, target)
            figure_path = str(target)

        timestamp = created.isoformat(timespec="seconds")
        excerpt = Excerpt(
            id=excerpt_id,
            book_id=book_id,
            content=normalized,
            created_at=timestamp,
            updated_at=timestamp,
            title=title_from_content(normalized),
            sort_order=self.database.next_excerpt_order(book_id),
            source_type=source_type,
            source_app=source_app,
            source_window=source_window,
            source_path=source_path,
            source_page=source_page,
            source_chapter=source_chapter,
            tags=tags or [],
            markdown_path=str(markdown_path),
            image_path=image_path,
            figure_path=figure_path,
            content_hash=content_hash(normalized),
            raw_hash=content_hash(raw_content),
        )
        self.write_excerpt_markdown(excerpt, book)
        try:
            self.database.insert_excerpt(excerpt)
        except Exception:
            markdown_path.unlink(missing_ok=True)
            if image_path:
                Path(image_path).unlink(missing_ok=True)
            if figure_path:
                Path(figure_path).unlink(missing_ok=True)
            raise
        return excerpt

    def update_excerpt(self, excerpt: Excerpt) -> Excerpt:
        book = self._require_book(excerpt.book_id)
        excerpt.content = normalize_text(excerpt.content)
        if not excerpt.content:
            raise ValueError("摘录内容不能为空")
        excerpt.title = excerpt.title.strip() or title_from_content(excerpt.content)
        excerpt.content_hash = content_hash(excerpt.content)
        if self.database.has_duplicate_content(excerpt):
            raise DuplicateExcerptError("当前书籍中已存在相同摘录")
        self.history.capture(excerpt.id, Path(excerpt.markdown_path))
        excerpt.updated_at = now_iso()
        self.write_excerpt_markdown(excerpt, book)
        self.database.update_excerpt(excerpt)
        return excerpt

    def update_ocr_excerpt(
        self,
        excerpt_id: str,
        content: str,
        figure_source: Path | None,
    ) -> Excerpt:
        excerpt = self.database.get_excerpt(excerpt_id)
        if not excerpt or not excerpt.image_path:
            raise ValueError("指定截图摘录不存在")
        old_figure = Path(excerpt.figure_path) if excerpt.figure_path else None
        new_figure_path = ""
        if figure_source:
            book = self._require_book(excerpt.book_id)
            target = Path(book.directory) / "assets" / f"{excerpt.id[:8]}-figure.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            if figure_source.resolve() != target.resolve():
                shutil.copy2(figure_source, target)
            new_figure_path = str(target)
        if old_figure and old_figure.exists() and str(old_figure) != new_figure_path:
            send2trash(str(old_figure))
        excerpt.content = content
        excerpt.figure_path = new_figure_path
        return self.update_excerpt(excerpt)

    def delete_excerpt(self, excerpt_id: str) -> None:
        excerpt = self.database.get_excerpt(excerpt_id)
        if not excerpt:
            raise ValueError("指定摘录不存在")
        paths = [Path(excerpt.markdown_path)]
        if excerpt.image_path:
            paths.append(Path(excerpt.image_path))
        if excerpt.figure_path:
            paths.append(Path(excerpt.figure_path))
        self.trash.put(
            "excerpt",
            excerpt.id,
            excerpt.title or excerpt.content[:40],
            paths,
        )
        self.database.delete_excerpt(excerpt_id)
        self._sync_book_orders(excerpt.book_id)

    def reorder_excerpts(self, book_id: str, excerpt_ids: list[str]) -> None:
        self._require_book(book_id)
        self.database.update_excerpt_order(book_id, excerpt_ids)
        self._sync_book_orders(book_id)

    def delete_book(self, book_id: str) -> None:
        book = self._require_book(book_id)
        directory = Path(book.directory)
        if directory.exists():
            self.trash.put("book", book.id, book.title, [directory])
        self.database.delete_book(book_id)

    def add_document_excerpt(
        self,
        book_id: str,
        content: str,
        document_path: Path,
        *,
        page: int = 0,
        chapter: str = "",
        image_source: Path | None = None,
    ) -> Excerpt:
        book = self._require_book(book_id)
        source = document_path.resolve()
        documents_dir = Path(book.directory) / "assets" / "documents"
        documents_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()[:10]
        target = documents_dir / f"{digest}-{safe_filename(source.name)}"
        if not target.exists():
            shutil.copy2(source, target)
        source_type = source.suffix.casefold().removeprefix(".") or "document"
        return self.add_excerpt(
            book_id,
            content,
            source_type=source_type,
            source_path=str(target),
            source_page=page,
            source_chapter=chapter,
            image_source=image_source,
        )

    def add_web_excerpt(
        self,
        book_id: str,
        content: str,
        *,
        title: str,
        url: str,
        tags: list[str],
        snapshot_source: Path | None = None,
    ) -> Excerpt:
        source_path = url
        if snapshot_source and snapshot_source.exists():
            book = self._require_book(book_id)
            snapshot_dir = Path(book.directory) / "assets" / "web"
            snapshot_dir.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(snapshot_source.read_bytes()).hexdigest()[:10]
            target = snapshot_dir / f"{digest}-{safe_filename(title)}.html"
            if not target.exists():
                shutil.copy2(snapshot_source, target)
            source_path = str(target)
        return self.add_excerpt(
            book_id,
            content,
            source_type="web",
            source_app="浏览器扩展",
            source_window=f"{title} | {url}" if url else title,
            source_path=source_path,
            tags=tags,
        )

    def move_excerpts(self, excerpt_ids: list[str], target_book_id: str) -> int:
        target_book = self._require_book(target_book_id)
        selected = [
            excerpt
            for excerpt_id in excerpt_ids
            if (excerpt := self.database.get_excerpt(excerpt_id)) is not None
            and excerpt.book_id != target_book_id
        ]
        target_hashes = {
            item.content_hash for item in self.database.list_excerpts(target_book_id)
        }
        duplicate = next(
            (item for item in selected if item.content_hash in target_hashes), None
        )
        if duplicate:
            raise ValueError(f"目标书籍中已存在相同摘录：{duplicate.title}")
        source_book_ids: set[str] = set()
        moved = 0
        for excerpt in selected:
            source_book_ids.add(excerpt.book_id)
            self.history.capture(excerpt.id, Path(excerpt.markdown_path))
            old_markdown = Path(excerpt.markdown_path)
            created = excerpt.created_datetime
            target_notes = (
                Path(target_book.directory)
                / "notes"
                / f"{created:%Y}"
                / f"{created:%m}"
            )
            target_notes.mkdir(parents=True, exist_ok=True)
            new_markdown = target_notes / old_markdown.name
            if new_markdown.exists():
                new_markdown = target_notes / f"{old_markdown.stem}-{excerpt.id[:8]}.md"
            if old_markdown.exists():
                shutil.move(str(old_markdown), str(new_markdown))
            excerpt.markdown_path = str(new_markdown)
            for field_name in ("image_path", "figure_path"):
                old_value = getattr(excerpt, field_name)
                if not old_value:
                    continue
                old_path = Path(old_value)
                new_path = Path(target_book.directory) / "assets" / old_path.name
                if new_path.exists():
                    new_path = new_path.with_name(
                        f"{new_path.stem}-{excerpt.id[:8]}{new_path.suffix}"
                    )
                new_path.parent.mkdir(parents=True, exist_ok=True)
                if old_path.exists():
                    shutil.move(str(old_path), str(new_path))
                setattr(excerpt, field_name, str(new_path))
            if excerpt.source_path and Path(excerpt.source_path).exists():
                source_file = Path(excerpt.source_path)
                document_dir = Path(target_book.directory) / "assets" / "documents"
                document_dir.mkdir(parents=True, exist_ok=True)
                target_file = document_dir / source_file.name
                if not target_file.exists():
                    shutil.copy2(source_file, target_file)
                excerpt.source_path = str(target_file)
            excerpt.book_id = target_book_id
            excerpt.sort_order = self.database.next_excerpt_order(target_book_id)
            self.update_excerpt(excerpt)
            moved += 1
        for book_id in source_book_ids | {target_book_id}:
            ids = [item.id for item in self.database.list_excerpts(book_id)]
            if ids:
                self.reorder_excerpts(book_id, ids)
        return moved

    def rebuild_index(self) -> tuple[int, int]:
        self.database.reset_index()
        book_count = 0
        excerpt_count = 0
        for metadata_path in self.books_dir.glob("*/book.yaml"):
            try:
                raw = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
                timestamp = now_iso()
                book = Book(
                    id=str(raw.get("id") or metadata_path.parent.name.split("-", 1)[0]),
                    title=str(raw.get("title") or "未命名书籍"),
                    author=str(raw.get("author") or ""),
                    isbn=str(raw.get("isbn") or ""),
                    publisher=str(raw.get("publisher") or ""),
                    tags=[str(item) for item in raw.get("tags", [])],
                    notes=str(raw.get("notes") or ""),
                    directory=str(metadata_path.parent),
                    archived=bool(raw.get("archived", False)),
                    created_at=str(raw.get("created_at") or timestamp),
                    updated_at=str(raw.get("updated_at") or timestamp),
                )
                self.database.upsert_book(book)
                book_count += 1
                for markdown_path in (metadata_path.parent / "notes").rglob("*.md"):
                    try:
                        excerpt = self._parse_excerpt(markdown_path, book)
                        self.database.insert_excerpt(excerpt)
                        excerpt_count += 1
                    except Exception:
                        LOGGER.exception("重建索引时跳过文件：%s", markdown_path)
            except Exception:
                LOGGER.exception("重建索引时跳过书籍：%s", metadata_path)
        return book_count, excerpt_count

    def write_excerpt_markdown(self, excerpt: Excerpt, book: Book | None = None) -> None:
        book = book or self._require_book(excerpt.book_id)
        markdown_path = Path(excerpt.markdown_path)
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        image_link = ""
        figure_link = ""
        if excerpt.image_path:
            image_link = Path(
                os.path.relpath(excerpt.image_path, markdown_path.parent)
            ).as_posix()
        if excerpt.figure_path:
            figure_link = Path(
                os.path.relpath(excerpt.figure_path, markdown_path.parent)
            ).as_posix()
        frontmatter = {
            "id": excerpt.id,
            "book_id": excerpt.book_id,
            "book": book.title,
            "title": excerpt.title,
            "order": excerpt.sort_order,
            "created_at": excerpt.created_at,
            "updated_at": excerpt.updated_at,
            "source_type": excerpt.source_type,
            "source_app": excerpt.source_app,
            "source_window": excerpt.source_window,
            "source_path": self._relative_source_path(excerpt, markdown_path),
            "source_page": excerpt.source_page,
            "source_chapter": excerpt.source_chapter,
            "tags": excerpt.tags,
            "keywords": excerpt.keywords,
        }
        if excerpt.ai_summary_hash:
            frontmatter["ai_summary_hash"] = excerpt.ai_summary_hash
        if image_link:
            frontmatter["image"] = image_link
        if figure_link:
            frontmatter["figure"] = figure_link
        yaml_text = yaml.safe_dump(
            frontmatter,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        ).strip()
        questions = "\n".join(f"- {item}" for item in excerpt.questions)
        if figure_link:
            media_section = (
                f"## 图示\n\n![识别图示]({figure_link})\n\n"
                f"[查看原始截图]({image_link})\n\n" if image_link else
                f"## 图示\n\n![识别图示]({figure_link})\n\n"
            )
        elif image_link:
            media_section = f"## 原始截图\n\n![原始截图]({image_link})\n\n"
        else:
            media_section = ""
        markdown = (
            f"---\n{yaml_text}\n---\n\n"
            f"{media_section}"
            f"## 摘录\n\n{excerpt.content}\n\n"
            f"## 一句话总结\n\n{excerpt.summary}\n\n"
            f"## 思考问题\n\n{questions}\n\n"
            f"## 我的思考\n\n{excerpt.thoughts}\n"
        )
        temporary = markdown_path.with_suffix(".tmp")
        temporary.write_text(markdown, encoding="utf-8")
        temporary.replace(markdown_path)

    def _write_book_metadata(self, book: Book) -> None:
        path = Path(book.directory) / "book.yaml"
        data = asdict(book)
        data.pop("directory", None)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        temporary.replace(path)

    def _parse_excerpt(self, path: Path, book: Book) -> Excerpt:
        raw_text = path.read_text(encoding="utf-8")
        parts = raw_text.split("---", 2)
        if len(parts) < 3:
            raise ValueError("Markdown 缺少 YAML frontmatter")
        metadata = yaml.safe_load(parts[1]) or {}
        body = parts[2].lstrip()

        def section(title: str) -> str:
            match = re.search(
                rf"^## {re.escape(title)}\s*\n(.*?)(?=^## |\Z)",
                body,
                flags=re.MULTILINE | re.DOTALL,
            )
            return match.group(1).strip() if match else ""

        content = re.sub(r"\n*!\[原始截图\]\([^\n]+\)\s*$", "", section("摘录")).strip()
        created_at = str(metadata.get("created_at") or now_iso())
        image_path = ""
        figure_path = ""
        if metadata.get("image"):
            image_path = str((path.parent / str(metadata["image"])).resolve())
        if metadata.get("figure"):
            figure_path = str((path.parent / str(metadata["figure"])).resolve())
        questions = [
            line.strip().removeprefix("- ").strip()
            for line in section("思考问题").splitlines()
            if line.strip()
        ]
        normalized = normalize_text(content)
        return Excerpt(
            id=str(metadata.get("id") or uuid.uuid4().hex),
            book_id=book.id,
            content=normalized,
            created_at=created_at,
            updated_at=str(metadata.get("updated_at") or created_at),
            title=str(metadata.get("title") or title_from_content(normalized)),
            sort_order=int(metadata.get("order") or 0),
            source_type=str(metadata.get("source_type") or "manual"),
            source_app=str(metadata.get("source_app") or ""),
            source_window=str(metadata.get("source_window") or ""),
            source_path=self._resolve_source_path(path, metadata.get("source_path")),
            source_page=int(metadata.get("source_page") or 0),
            source_chapter=str(metadata.get("source_chapter") or ""),
            summary=section("一句话总结"),
            ai_summary_hash=str(metadata.get("ai_summary_hash") or ""),
            thoughts=section("我的思考"),
            questions=questions,
            keywords=[str(item) for item in metadata.get("keywords", [])],
            tags=[str(item) for item in metadata.get("tags", [])],
            markdown_path=str(path),
            image_path=image_path,
            figure_path=figure_path,
            content_hash=content_hash(normalized),
            raw_hash=content_hash(content),
        )

    def _require_book(self, book_id: str) -> Book:
        book = self.database.get_book(book_id)
        if not book:
            raise ValueError("指定书籍不存在")
        return book

    def _sync_book_orders(self, book_id: str) -> None:
        book = self._require_book(book_id)
        for excerpt in self.database.list_excerpts(book_id):
            self.write_excerpt_markdown(excerpt, book)

    @staticmethod
    def _relative_source_path(excerpt: Excerpt, markdown_path: Path) -> str:
        if not excerpt.source_path:
            return ""
        try:
            return Path(os.path.relpath(excerpt.source_path, markdown_path.parent)).as_posix()
        except ValueError:
            return excerpt.source_path

    @staticmethod
    def _resolve_source_path(path: Path, value: object) -> str:
        if not value:
            return ""
        source = Path(str(value))
        if source.is_absolute():
            return str(source)
        return str((path.parent / source).resolve())
