from __future__ import annotations

from datetime import datetime
from pathlib import Path

from reading_notes.database import Database
from reading_notes.document_import_service import DocumentInfo, DocumentImportService
from reading_notes.models import ReaderState


class ReaderService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.importer = DocumentImportService()

    def open(self, path: Path) -> tuple[DocumentInfo, ReaderState]:
        resolved = str(path.resolve())
        document = self.importer.inspect(path)
        state = self.database.get_reader_state(resolved) or ReaderState(
            document_path=resolved,
            updated_at=self._now(),
        )
        if document.units:
            state.location = min(max(0, state.location), len(document.units) - 1)
        return document, state

    def save_state(self, state: ReaderState, label: str = "") -> None:
        state.location_label = label
        state.updated_at = self._now()
        state.bookmarks = sorted(set(state.bookmarks))
        self.database.upsert_reader_state(state)

    @staticmethod
    def outline(path: Path) -> list[tuple[str, int]]:
        if path.suffix.casefold() != ".pdf":
            return []
        try:
            import fitz
        except ImportError as exc:
            raise RuntimeError("未安装 PyMuPDF，无法读取目录") from exc
        with fitz.open(path) as document:
            return [
                (f"{'  ' * max(0, int(level) - 1)}{title}", max(0, int(page) - 1))
                for level, title, page, *_rest in document.get_toc()
                if int(page) > 0
            ]

    def add_annotation(
        self, state: ReaderState, page: int, text: str, note: str
    ) -> None:
        state.annotations.append(
            {
                "page": page,
                "text": text.strip(),
                "note": note.strip(),
                "created_at": self._now(),
            }
        )
        self.save_state(state, state.location_label)

    def delete_annotation(self, state: ReaderState, index: int) -> None:
        if 0 <= index < len(state.annotations):
            state.annotations.pop(index)
            self.save_state(state, state.location_label)

    @staticmethod
    def export_annotations(state: ReaderState, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = sorted(
            state.annotations,
            key=lambda item: (
                int(item.get("page", 0)),
                str(item.get("created_at", "")),
            ),
        )
        lines = [
            "# 阅读批注",
            "",
            f"文档：{state.document_path}",
            f"导出时间：{ReaderService._now()}",
            "",
        ]
        if not rows:
            lines.append("暂无批注。")
        for index, annotation in enumerate(rows, 1):
            text = str(annotation.get("text", "")).strip()
            note = str(annotation.get("note", "")).strip()
            page = int(annotation.get("page", 0)) + 1
            created_at = str(annotation.get("created_at", ""))
            quote = "\n".join(f"> {line}" if line else ">" for line in text.splitlines())
            lines.extend(
                [
                    f"## {index}. 第 {page} 页",
                    "",
                    quote,
                    "",
                    f"批注：{note}",
                    "",
                    f"时间：{created_at}",
                    "",
                ]
            )
        target.write_text("\n".join(lines), encoding="utf-8")
        return target

    @staticmethod
    def render_pdf_page(path: Path, page_index: int, zoom: float = 1.45) -> bytes:
        try:
            import fitz
        except ImportError as exc:
            raise RuntimeError("未安装 PyMuPDF，无法渲染 PDF") from exc
        with fitz.open(path) as document:
            if page_index < 0 or page_index >= len(document):
                raise ValueError("PDF 页码超出范围")
            pixmap = document[page_index].get_pixmap(
                matrix=fitz.Matrix(zoom, zoom), alpha=False
            )
            return pixmap.tobytes("png")

    @staticmethod
    def _now() -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")
