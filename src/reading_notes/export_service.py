from __future__ import annotations

import html
import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path

from reading_notes.database import Database
from reading_notes.models import Book, Excerpt
from reading_notes.text_utils import safe_filename


class MultiFormatExportService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def export_book(
        self, book_id: str, target: Path, format_name: str,
        template: str = "full", incremental: bool = False
    ) -> Path:
        book = self.database.get_book(book_id)
        if not book:
            raise ValueError("指定书籍不存在")
        excerpts = self.database.list_excerpts(book_id, limit=10000)
        format_name = format_name.casefold()
        if format_name == "obsidian":
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
        if format_name == "html":
            target.write_text(self._html(book, excerpts, template), encoding="utf-8")
        elif format_name == "docx":
            self._docx(book, excerpts, target, template)
        elif format_name == "pdf":
            self._pdf(book, excerpts, target, template)
        elif format_name == "obsidian":
            self._obsidian(book, excerpts, target, template, incremental)
        else:
            raise ValueError(f"不支持的导出格式：{format_name}")
        return target

    def export_books(
        self,
        book_ids: list[str],
        target_dir: Path,
        format_name: str,
        template: str = "full",
        incremental: bool = False,
    ) -> list[Path]:
        if not book_ids:
            raise ValueError("请至少选择一本书")
        target_dir.mkdir(parents=True, exist_ok=True)
        output: list[Path] = []
        for book_id in book_ids:
            book = self.database.get_book(book_id)
            if not book:
                continue
            target = (
                target_dir
                if format_name == "obsidian"
                else target_dir / f"{safe_filename(book.title)}.{format_name}"
            )
            self.export_book(
                book_id, target, format_name, template=template, incremental=incremental
            )
            output.append(target)
        return list(dict.fromkeys(output))

    def export_book_template(
        self, book_id: str, target: Path, template_text: str
    ) -> Path:
        book = self.database.get_book(book_id)
        if not book:
            raise ValueError("指定书籍不存在")
        excerpts = self.database.list_excerpts(book_id, limit=10000)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            self.render_template(book, excerpts, template_text), encoding="utf-8"
        )
        return target

    @staticmethod
    def render_template(
        book: Book, excerpts: list[Excerpt], template_text: str
    ) -> str:
        text = template_text or DEFAULT_MARKDOWN_TEMPLATE
        block = ""
        start_marker = "{{#excerpts}}"
        end_marker = "{{/excerpts}}"
        if start_marker in text and end_marker in text:
            before, rest = text.split(start_marker, 1)
            block, after = rest.split(end_marker, 1)
            rendered = "".join(
                MultiFormatExportService._render_excerpt_block(block, item, index)
                for index, item in enumerate(excerpts, 1)
            )
            text = before + rendered + after
        else:
            excerpt_list = "\n\n".join(
                MultiFormatExportService._render_excerpt_block(
                    DEFAULT_EXCERPT_BLOCK, item, index
                )
                for index, item in enumerate(excerpts, 1)
            )
            text = text.replace("{{excerpt.list}}", excerpt_list)
        replacements = {
            "{{book.title}}": book.title,
            "{{book.author}}": book.author,
            "{{book.isbn}}": book.isbn,
            "{{book.publisher}}": book.publisher,
            "{{book.tags}}": ", ".join(book.tags),
            "{{book.notes}}": book.notes,
            "{{exported_at}}": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        for key, value in replacements.items():
            text = text.replace(key, value)
        return text

    @staticmethod
    def _render_excerpt_block(template: str, excerpt: Excerpt, index: int) -> str:
        values = {
            "{{excerpt.index}}": str(index),
            "{{excerpt.title}}": excerpt.title,
            "{{excerpt.content}}": excerpt.content,
            "{{excerpt.summary}}": excerpt.summary,
            "{{excerpt.thoughts}}": excerpt.thoughts,
            "{{excerpt.tags}}": ", ".join(excerpt.tags),
            "{{excerpt.keywords}}": ", ".join(excerpt.keywords),
            "{{excerpt.questions}}": "\n".join(f"- {item}" for item in excerpt.questions),
            "{{excerpt.created_at}}": excerpt.created_at,
            "{{excerpt.source}}": excerpt.source_window or excerpt.source_app or excerpt.source_type,
        }
        output = template
        for key, value in values.items():
            output = output.replace(key, value)
        return output

    @staticmethod
    def _html(book: Book, excerpts: list[Excerpt], template: str = "full") -> str:
        sections = []
        for index, excerpt in enumerate(excerpts, 1):
            paragraphs = "".join(
                f"<p>{html.escape(value)}</p>" for value in excerpt.content.split("\n\n")
            )
            tags = " ".join(f"#{html.escape(tag)}" for tag in excerpt.tags)
            if template == "review":
                questions = "".join(f"<li>{html.escape(item)}</li>" for item in excerpt.questions)
                body = (
                    f"<p>{html.escape(excerpt.summary or excerpt.content[:240])}</p>"
                    f"<ul>{questions}</ul>"
                )
            elif template == "excerpt":
                body = paragraphs
            else:
                body = (
                    f"{paragraphs}<h3>一句话总结</h3><p>{html.escape(excerpt.summary)}</p>"
                    f"<h3>我的思考</h3><p>{html.escape(excerpt.thoughts)}</p>"
                )
            sections.append(
                f"<article><h2>{index}. {html.escape(excerpt.title)}</h2>"
                f"<div class='meta'>{tags}</div>{body}</article>"
            )
        return (
            "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
            f"<title>{html.escape(book.title)}</title><style>"
            "body{font:16px/1.75 sans-serif;max-width:860px;margin:40px auto;padding:0 24px;color:#202124}"
            "article{border-top:1px solid #ddd;padding:22px 0}.meta{color:#667085}h1,h2,h3{line-height:1.35}"
            f"</style></head><body><h1>{html.escape(book.title)}</h1>"
            f"<p>{html.escape(book.author)}</p>{''.join(sections)}</body></html>"
        )

    def _docx(
        self, book: Book, excerpts: list[Excerpt], target: Path, template: str = "full"
    ) -> None:
        try:
            from docx import Document
        except ImportError as exc:
            raise RuntimeError("未安装 python-docx，无法导出 Word") from exc
        document = Document()
        document.add_heading(book.title, 0)
        if book.author:
            document.add_paragraph(book.author)
        for index, excerpt in enumerate(excerpts, 1):
            document.add_heading(f"{index}. {excerpt.title}", level=1)
            if template != "review":
                for paragraph in excerpt.content.split("\n\n"):
                    document.add_paragraph(paragraph)
            if excerpt.summary and template != "excerpt":
                document.add_heading("一句话总结", level=2)
                document.add_paragraph(excerpt.summary)
            if excerpt.thoughts and template == "full":
                document.add_heading("我的思考", level=2)
                document.add_paragraph(excerpt.thoughts)
            if excerpt.questions and template == "review":
                document.add_heading("思考问题", level=2)
                for question in excerpt.questions:
                    document.add_paragraph(question, style="List Bullet")
        document.save(target)

    def _pdf(
        self, book: Book, excerpts: list[Excerpt], target: Path, template: str = "full"
    ) -> None:
        from PySide6.QtGui import QTextDocument
        from PySide6.QtPrintSupport import QPrinter

        document = QTextDocument()
        document.setHtml(self._html(book, excerpts, template))
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(str(target))
        document.print_(printer)

    @staticmethod
    def _obsidian(
        book: Book, excerpts: list[Excerpt], target: Path,
        template: str = "full", incremental: bool = False
    ) -> None:
        book_dir = target / "书籍" / safe_filename(book.title)
        excerpt_dir = book_dir / "摘录"
        attachment_dir = target / "附件"
        excerpt_dir.mkdir(parents=True, exist_ok=True)
        attachment_dir.mkdir(parents=True, exist_ok=True)
        links: list[str] = []
        for index, excerpt in enumerate(excerpts, 1):
            filename = f"{index:03d}-{safe_filename(excerpt.title)}.md"
            links.append(f"- [[书籍/{safe_filename(book.title)}/摘录/{Path(filename).stem}]]")
            media = ""
            source_image = Path(excerpt.image_path) if excerpt.image_path else None
            if source_image and source_image.exists():
                image_name = f"{excerpt.id[:8]}-{source_image.name}"
                image_target = attachment_dir / image_name
                if not incremental or not image_target.exists() or (
                    source_image.stat().st_size != image_target.stat().st_size
                ):
                    shutil.copy2(source_image, image_target)
                media = f"\n\n![[{image_name}]]"
            if template == "review":
                questions = "\n".join(f"- {value}" for value in excerpt.questions)
                content = f"{excerpt.summary or excerpt.content[:240]}\n\n## 思考问题\n\n{questions}"
            elif template == "excerpt":
                content = excerpt.content
            else:
                content = (
                    f"{excerpt.content}{media}\n\n## 一句话总结\n\n{excerpt.summary}\n\n"
                    f"## 我的思考\n\n{excerpt.thoughts}"
                )
            body = (
                f"---\nexcerpt_id: {excerpt.id}\ntags: {excerpt.tags}\n---\n\n"
                f"# {excerpt.title}\n\n{content}\n"
            )
            MultiFormatExportService._write_text(
                excerpt_dir / filename, body, incremental
            )
        index_text = f"# {book.title}\n\n作者：{book.author}\n\n" + "\n".join(links) + "\n"
        MultiFormatExportService._write_text(
            book_dir / f"{safe_filename(book.title)}.md", index_text, incremental
        )
        manifest_path = target / ".reading-notes-export.json"
        manifest = {
            "version": 1,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "books": sorted(
                path.relative_to(target).as_posix()
                for path in (target / "书籍").rglob("*.md")
            ),
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @staticmethod
    def _write_text(path: Path, content: str, incremental: bool) -> None:
        encoded = content.encode("utf-8")
        if incremental and path.exists():
            current = path.read_bytes()
            if hashlib.sha256(current).digest() == hashlib.sha256(encoded).digest():
                return
        path.write_bytes(encoded)


DEFAULT_EXCERPT_BLOCK = """## {{excerpt.index}}. {{excerpt.title}}

{{excerpt.content}}

一句话总结：{{excerpt.summary}}

我的思考：{{excerpt.thoughts}}
"""


DEFAULT_MARKDOWN_TEMPLATE = """# {{book.title}}

作者：{{book.author}}
导出时间：{{exported_at}}

{{#excerpts}}
## {{excerpt.index}}. {{excerpt.title}}

标签：{{excerpt.tags}}

{{excerpt.content}}

### 一句话总结

{{excerpt.summary}}

### 思考问题

{{excerpt.questions}}

### 我的思考

{{excerpt.thoughts}}

{{/excerpts}}
"""
