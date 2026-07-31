from pathlib import Path
import shutil

import pytest

from reading_notes.database import Database, DuplicateExcerptError
from reading_notes.note_service import NoteService


@pytest.fixture()
def services(tmp_path: Path):
    database = Database(tmp_path / ".reader" / "index.db")
    notes = NoteService(tmp_path, database)
    yield database, notes
    database.close()


def test_create_book_and_markdown_excerpt(services) -> None:
    database, notes = services
    book = notes.create_book("测试书", author="作者")
    excerpt = notes.add_excerpt(book.id, "第一段读书摘录", source_type="clipboard")

    markdown = Path(excerpt.markdown_path).read_text(encoding="utf-8")
    assert "book: 测试书" in markdown
    assert "## 我的思考" in markdown
    assert database.search("第一段", book.id)[0].id == excerpt.id
    assert database.search("测试书")[0].id == excerpt.id


def test_duplicate_is_scoped_to_book(services) -> None:
    _database, notes = services
    first = notes.create_book("第一本")
    second = notes.create_book("第二本")
    notes.add_excerpt(first.id, "完全相同的摘录内容")
    with pytest.raises(DuplicateExcerptError):
        notes.add_excerpt(first.id, "完全相同的摘录内容")
    notes.add_excerpt(second.id, "完全相同的摘录内容")


def test_rebuild_index_from_markdown(services) -> None:
    database, notes = services
    book = notes.create_book("可恢复书籍")
    original = notes.add_excerpt(book.id, "可以从 Markdown 恢复的内容")
    database.reset_index()

    book_count, excerpt_count = notes.rebuild_index()

    assert (book_count, excerpt_count) == (1, 1)
    restored = database.get_excerpt(original.id)
    assert restored is not None
    assert restored.content == original.content


def test_delete_excerpt_moves_files_and_clears_index(services, monkeypatch, tmp_path: Path) -> None:
    database, notes = services
    monkeypatch.setattr("reading_notes.note_service.send2trash", _remove_test_path)
    book = notes.create_book("删除摘录测试")
    image = tmp_path / "source.png"
    image.write_bytes(b"test-image")
    figure = tmp_path / "figure.png"
    figure.write_bytes(b"test-figure")
    excerpt = notes.add_excerpt(
        book.id,
        "准备删除的摘录内容",
        image_source=image,
        figure_source=figure,
    )
    markdown_path = Path(excerpt.markdown_path)
    image_path = Path(excerpt.image_path)
    figure_path = Path(excerpt.figure_path)
    markdown = markdown_path.read_text(encoding="utf-8")

    assert "## 图示" in markdown
    assert "![识别图示]" in markdown
    assert "[查看原始截图]" in markdown

    notes.delete_excerpt(excerpt.id)

    assert database.get_excerpt(excerpt.id) is None
    assert not markdown_path.exists()
    assert not image_path.exists()
    assert not figure_path.exists()
    assert database.search("准备删除", book.id) == []


def test_delete_book_moves_directory_and_clears_index(services, monkeypatch) -> None:
    database, notes = services
    monkeypatch.setattr("reading_notes.note_service.send2trash", _remove_test_path)
    book = notes.create_book("删除书籍测试")
    notes.add_excerpt(book.id, "随书籍一起删除的内容")
    directory = Path(book.directory)

    notes.delete_book(book.id)

    assert database.get_book(book.id) is None
    assert not directory.exists()
    assert database.search("随书籍一起删除") == []


def test_default_book_is_not_recreated_when_only_archived_book_exists(services) -> None:
    database, notes = services
    book = notes.create_book("已归档书籍")
    book.archived = True
    notes.update_book(book)

    selected = notes.ensure_default_book()

    assert selected.id == book.id
    assert len(database.list_books(include_archived=True)) == 1


def test_reocr_updates_text_and_figure_without_replacing_original(
    services, monkeypatch, tmp_path: Path
) -> None:
    database, notes = services
    monkeypatch.setattr("reading_notes.note_service.send2trash", _remove_test_path)
    book = notes.create_book("重新识别测试")
    image = tmp_path / "original.png"
    image.write_bytes(b"original")
    excerpt = notes.add_excerpt(book.id, "旧的堆叠文字", image_source=image)
    original_path = excerpt.image_path
    figure = tmp_path / "detected-figure.png"
    figure.write_bytes(b"figure")

    updated = notes.update_ocr_excerpt(
        excerpt.id,
        "第一段正文。\n\n第二段正文。",
        figure,
    )

    assert updated.image_path == original_path
    assert Path(updated.image_path).exists()
    assert Path(updated.figure_path).exists()
    assert updated.content == "第一段正文。\n\n第二段正文。"
    markdown = Path(updated.markdown_path).read_text(encoding="utf-8")
    assert "第一段正文。\n\n第二段正文。" in markdown


def test_excerpt_titles_and_order_are_persisted_to_markdown(
    services, monkeypatch
) -> None:
    database, notes = services
    monkeypatch.setattr("reading_notes.note_service.send2trash", _remove_test_path)
    book = notes.create_book("顺序测试")
    first = notes.add_excerpt(book.id, "第一条摘录的正文内容")
    second = notes.add_excerpt(book.id, "第二条摘录的正文内容")
    third = notes.add_excerpt(book.id, "第三条摘录的正文内容")

    assert [item.sort_order for item in database.list_excerpts(book.id)] == [1, 2, 3]
    assert first.title == "第一条摘录的正文内容"
    assert "order: 1" in Path(first.markdown_path).read_text(encoding="utf-8")

    notes.reorder_excerpts(book.id, [third.id, first.id, second.id])

    reordered = database.list_excerpts(book.id)
    assert [item.id for item in reordered] == [third.id, first.id, second.id]
    assert [item.sort_order for item in reordered] == [1, 2, 3]
    assert "order: 1" in Path(third.markdown_path).read_text(encoding="utf-8")
    assert database.search(third.title, book.id)[0].id == third.id

    notes.delete_excerpt(first.id)
    assert [item.sort_order for item in database.list_excerpts(book.id)] == [1, 2]


def test_existing_tags_are_available_for_dropdown(services) -> None:
    database, notes = services
    notes.create_book("标签书籍", tags=["管理", "认知"])
    book = notes.create_book("摘录书籍")
    notes.add_excerpt(book.id, "标签测试内容", tags=["习惯", "认知"])

    assert set(database.list_tags()) == {"管理", "认知", "习惯"}


def _remove_test_path(value: str) -> None:
    path = Path(value)
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
