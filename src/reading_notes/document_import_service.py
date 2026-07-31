from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from reading_notes.text_utils import normalize_text


@dataclass(slots=True)
class DocumentUnit:
    label: str
    text: str
    page: int = 0
    chapter: str = ""


@dataclass(slots=True)
class DocumentInfo:
    path: Path
    title: str
    author: str = ""
    units: list[DocumentUnit] = field(default_factory=list)


class DocumentImportError(ValueError):
    pass


class DocumentImportService:
    def inspect(self, path: Path) -> DocumentInfo:
        suffix = path.suffix.casefold()
        if suffix == ".pdf":
            return self._inspect_pdf(path)
        if suffix == ".epub":
            return self._inspect_epub(path)
        raise DocumentImportError("仅支持 PDF 和 EPUB 文件")

    @staticmethod
    def _inspect_pdf(path: Path) -> DocumentInfo:
        try:
            import fitz
        except ImportError as exc:
            raise DocumentImportError("未安装 PyMuPDF，无法读取 PDF") from exc
        units: list[DocumentUnit] = []
        try:
            with fitz.open(path) as document:
                metadata = document.metadata or {}
                for index, page in enumerate(document, 1):
                    blocks = sorted(
                        page.get_text("blocks"), key=lambda item: (item[1], item[0])
                    )
                    paragraphs = [
                        normalize_text(str(block[4]))
                        for block in blocks
                        if normalize_text(str(block[4]))
                    ]
                    units.append(
                        DocumentUnit(
                            label=f"第 {index} 页",
                            text="\n\n".join(paragraphs),
                            page=index,
                        )
                    )
                return DocumentInfo(
                    path=path,
                    title=str(metadata.get("title") or path.stem),
                    author=str(metadata.get("author") or ""),
                    units=units,
                )
        except Exception as exc:
            raise DocumentImportError(f"PDF 读取失败：{exc}") from exc

    @staticmethod
    def _inspect_epub(path: Path) -> DocumentInfo:
        try:
            from bs4 import BeautifulSoup
            from ebooklib import ITEM_DOCUMENT, epub
        except ImportError as exc:
            raise DocumentImportError("未安装 EbookLib，无法读取 EPUB") from exc
        try:
            book = epub.read_epub(str(path))
            title_values = book.get_metadata("DC", "title")
            author_values = book.get_metadata("DC", "creator")
            title = str(title_values[0][0]) if title_values else path.stem
            author = str(author_values[0][0]) if author_values else ""
            units: list[DocumentUnit] = []
            for index, item in enumerate(book.get_items_of_type(ITEM_DOCUMENT), 1):
                soup = BeautifulSoup(item.get_content(), "html.parser")
                heading = soup.find(["h1", "h2", "h3"])
                chapter = (
                    normalize_text(heading.get_text(" ", strip=True))
                    if heading
                    else f"章节 {index}"
                )
                paragraphs = [
                    normalize_text(element.get_text(" ", strip=True))
                    for element in soup.find_all(["p", "li", "blockquote"])
                ]
                text = "\n\n".join(value for value in paragraphs if value)
                if text:
                    units.append(
                        DocumentUnit(
                            label=chapter,
                            text=text,
                            chapter=chapter,
                        )
                    )
            return DocumentInfo(path=path, title=title, author=author, units=units)
        except Exception as exc:
            raise DocumentImportError(f"EPUB 读取失败：{exc}") from exc
