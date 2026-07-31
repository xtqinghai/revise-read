from __future__ import annotations

from pathlib import Path

import fitz
from ebooklib import epub

from reading_notes.database import Database
from reading_notes.document_import_service import DocumentImportService
from reading_notes.note_service import NoteService
from reading_notes.organize_service import OrganizeService
from reading_notes.package_service import ReaderPackService
from reading_notes.topic_service import TopicService


def test_excerpt_history_and_trash_restore(tmp_path: Path) -> None:
    database = Database(tmp_path / ".reader" / "index.db")
    try:
        notes = NoteService(tmp_path, database)
        book = notes.create_book("历史测试")
        excerpt = notes.add_excerpt(book.id, "最初版本")
        excerpt.content = "修改后的版本"
        notes.update_excerpt(excerpt)
        versions = notes.history.list_versions(excerpt.id)
        assert versions
        assert "最初版本" in versions[0].path.read_text(encoding="utf-8")

        notes.history.restore(excerpt.id, versions[0].path, Path(excerpt.markdown_path))
        notes.rebuild_index()
        restored_version = database.get_excerpt(excerpt.id)
        assert restored_version is not None
        assert restored_version.content == "最初版本"

        notes.delete_excerpt(excerpt.id)
        entries = notes.trash.list_entries()
        assert entries[0].kind == "excerpt"
        assert database.get_excerpt(excerpt.id) is None
        notes.trash.restore(entries[0].id)
        notes.rebuild_index()
        assert database.get_excerpt(excerpt.id) is not None
    finally:
        database.close()


def test_pdf_import_preserves_page_and_source_file(tmp_path: Path) -> None:
    pdf_path = tmp_path / "source.pdf"
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "First paragraph from a PDF document.")
    document.save(pdf_path)
    document.close()
    info = DocumentImportService().inspect(pdf_path)
    assert info.units[0].page == 1
    assert "First paragraph" in info.units[0].text

    library = tmp_path / "library"
    database = Database(library / ".reader" / "index.db")
    try:
        notes = NoteService(library, database)
        book = notes.create_book("PDF 书籍")
        excerpt = notes.add_document_excerpt(
            book.id,
            info.units[0].text,
            pdf_path,
            page=info.units[0].page,
        )
        assert excerpt.source_page == 1
        assert Path(excerpt.source_path).exists()
        markdown = Path(excerpt.markdown_path).read_text(encoding="utf-8")
        assert "source_page: 1" in markdown
        notes.rebuild_index()
        restored = database.get_excerpt(excerpt.id)
        assert restored is not None
        assert restored.source_page == 1
        assert Path(restored.source_path).exists()
    finally:
        database.close()


def test_epub_import_extracts_metadata_and_chapters(tmp_path: Path) -> None:
    epub_path = tmp_path / "source.epub"
    book = epub.EpubBook()
    book.set_identifier("test-book")
    book.set_title("EPUB 测试书")
    book.set_language("zh")
    book.add_author("测试作者")
    chapter = epub.EpubHtml(title="第一章", file_name="chapter.xhtml", lang="zh")
    chapter.content = "<h1>第一章</h1><p>这是 EPUB 的第一段。</p><p>这是第二段。</p>"
    book.add_item(chapter)
    book.spine = ["nav", chapter]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    epub.write_epub(str(epub_path), book)

    info = DocumentImportService().inspect(epub_path)

    assert info.title == "EPUB 测试书"
    assert info.author == "测试作者"
    assert info.units[0].chapter == "第一章"
    assert "这是 EPUB 的第一段" in info.units[0].text


def test_batch_tags_move_and_tag_merge(tmp_path: Path) -> None:
    database = Database(tmp_path / ".reader" / "index.db")
    try:
        notes = NoteService(tmp_path, database)
        first = notes.create_book("第一本", tags=["管理"])
        second = notes.create_book("第二本")
        one = notes.add_excerpt(first.id, "第一条批量处理内容")
        two = notes.add_excerpt(first.id, "第二条批量处理内容")
        organize = OrganizeService(notes, database)
        assert organize.add_tags([one.id, two.id], ["团队", "管理"]) == 2
        organize.rename_tag("团队", "协作")
        assert "协作" in database.get_excerpt(one.id).tags  # type: ignore[union-attr]

        moved = notes.move_excerpts([one.id, two.id], second.id)

        assert moved == 2
        assert database.get_excerpt(one.id).book_id == second.id  # type: ignore[union-attr]
        assert len(database.list_excerpts(first.id)) == 0
        assert len(database.list_excerpts(second.id)) == 2
    finally:
        database.close()


def test_topic_backlinks_are_included_in_readerpack(tmp_path: Path) -> None:
    source = tmp_path / "topic-source"
    database = Database(source / ".reader" / "index.db")
    try:
        notes = NoteService(source, database)
        book = notes.create_book("专题书籍")
        first = notes.add_excerpt(book.id, "关于目标管理的第一条摘录")
        second = notes.add_excerpt(book.id, "关于反馈机制的第二条摘录")
        topics = TopicService(source, database)
        topic = topics.create("团队管理专题", [first.id, second.id])
        assert topics.backlinks(first)[0].id == topic.id
        raw = Path(topic.path).read_text(encoding="utf-8")
        assert f"[[excerpt:{first.id}|" in raw

        package = source / "topic.readerpack"
        ReaderPackService(notes, database).export_package(package)
        target = tmp_path / "topic-target"
        target_database = Database(target / ".reader" / "index.db")
        try:
            target_notes = NoteService(target, target_database)
            ReaderPackService(target_notes, target_database).import_package(package)
            assert len(TopicService(target, target_database).list_topics()) == 1
        finally:
            target_database.close()
    finally:
        database.close()


def test_local_vector_search_related_and_similar_detection(tmp_path: Path) -> None:
    database = Database(tmp_path / ".reader" / "index.db")
    try:
        notes = NoteService(tmp_path, database)
        book = notes.create_book("向量检索")
        first = notes.add_excerpt(book.id, "团队管理需要明确目标并持续提供反馈")
        second = notes.add_excerpt(book.id, "清晰的团队目标和及时反馈能够改善管理")
        notes.add_excerpt(book.id, "今天的天气晴朗，适合外出散步")

        search = database.semantic_search("团队目标反馈", book.id)
        related = database.related_excerpts(first.id)
        similar = database.find_similar_excerpts(
            "团队管理需要明确目标，并且持续给予反馈", book.id, threshold=0.45
        )

        assert search[0].id in {first.id, second.id}
        assert second.id in {item.id for item in related}
        assert first.id in {item.id for item, _score in similar}
    finally:
        database.close()
