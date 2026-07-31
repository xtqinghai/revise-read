from __future__ import annotations

from pathlib import Path

from reading_notes.ai_service import AiService
from reading_notes.config import AppConfig
from reading_notes.database import Database
from reading_notes.export_service import MultiFormatExportService
from reading_notes.models import AiAnswerVersion, AiConversation, ReaderState
from reading_notes.note_service import NoteService
from reading_notes.reader_service import ReaderService
from reading_notes.review_service import ReviewService
from reading_notes.web_capture_service import WebCaptureService, clean_article_html


def make_library(tmp_path: Path) -> tuple[Database, NoteService, str, str]:
    database = Database(tmp_path / ".reader" / "index.db")
    notes = NoteService(tmp_path, database)
    book = notes.create_book("测试书", author="作者")
    excerpt = notes.add_excerpt(book.id, "第一段内容。\n\n第二段内容。", tags=["测试"])
    return database, notes, book.id, excerpt.id


def test_reader_state_and_review_schedule(tmp_path: Path) -> None:
    database, _notes, book_id, excerpt_id = make_library(tmp_path)
    state = ReaderState("C:/books/demo.pdf", 4, "第 5 页", [4, 1], "2026-01-01")
    database.upsert_reader_state(state)
    loaded = database.get_reader_state(state.document_path)
    assert loaded is not None
    assert loaded.location == 4
    assert loaded.bookmarks == [4, 1]

    reviews = ReviewService(database)
    assert reviews.ensure_cards(book_id) == 1
    assert reviews.ensure_cards(book_id) == 0
    assert reviews.due_excerpts(book_id)[0][1].id == excerpt_id
    card = reviews.rate(excerpt_id, 3)
    assert card.interval_days == 3
    assert not reviews.due_excerpts(book_id)
    database.close()


def test_ai_answer_only_keeps_valid_citations(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    database, _notes, book_id, excerpt_id = make_library(tmp_path)
    excerpt = database.get_excerpt(excerpt_id)
    assert excerpt is not None
    service = AiService(AppConfig(ai_base_url="http://unused", ai_model="test"))
    monkeypatch.setattr(
        service,
        "_request_json",
        lambda _prompt: {
            "title": "主题",
            "answer": "回答",
            "citations": [excerpt_id, "invalid-id", excerpt_id],
            "keywords": ["关键"],
        },
    )
    answer = service.ask("问题", [excerpt])
    assert answer.citations == [excerpt_id]
    database.close()


def test_web_capture_cleanup_dedup_and_export(tmp_path: Path) -> None:
    database, _notes, book_id, _excerpt_id = make_library(tmp_path)
    html = """
    <html><body><nav>菜单</nav><article><h1>标题</h1>
    <p>第一段。</p><script>ignore()</script><p>第二段。</p></article></body></html>
    """
    assert clean_article_html(html) == "标题\n\n第一段。\n\n第二段。"
    captures = WebCaptureService(database)
    first = captures.add(title="文章", html=html, url="https://example.com/a")
    second = captures.add(title="文章", html=html, url="https://example.com/a")
    assert first.id == second.id
    assert len(database.list_captures()) == 1

    exporter = MultiFormatExportService(database)
    html_path = exporter.export_book(book_id, tmp_path / "out" / "book.html", "html")
    assert "测试书" in html_path.read_text(encoding="utf-8")
    vault = exporter.export_book(book_id, tmp_path / "vault", "obsidian")
    assert list((vault / "书籍" / "测试书" / "摘录").glob("*.md"))
    database.close()


def test_annotations_decks_statistics_and_snapshot(tmp_path: Path) -> None:
    database, _notes, book_id, excerpt_id = make_library(tmp_path)
    from reading_notes.reader_service import ReaderService

    reader = ReaderService(database)
    state = ReaderState(document_path="C:/book.pdf")
    reader.add_annotation(state, 2, "高亮原文", "我的批注")
    loaded = database.get_reader_state(state.document_path)
    assert loaded is not None
    assert loaded.annotations[0]["note"] == "我的批注"
    reader.delete_annotation(loaded, 0)
    assert database.get_reader_state(state.document_path).annotations == []  # type: ignore[union-attr]

    reviews = ReviewService(database)
    reviews.ensure_cards(book_id)
    assert reviews.set_deck([excerpt_id], "核心概念") == 1
    assert "核心概念" in reviews.decks(book_id)
    reviews.rate(excerpt_id, 1)
    stats = reviews.statistics(book_id)
    assert stats.reviewed_today == 1
    assert stats.streak_days == 1
    assert stats.difficult_titles
    _notes.rebuild_index()
    restored_card = database.get_review_card(excerpt_id)
    assert restored_card is not None and restored_card.deck == "核心概念"

    captures = WebCaptureService(database)
    item = captures.add(
        title="快照文章",
        content="正文",
        html="<article><p>正文</p></article>",
        url="https://example.com/snapshot",
    )
    snapshot = Path(item.snapshot_path).read_text(encoding="utf-8")
    assert "<!doctype html>" in snapshot and "正文" in snapshot
    captures.delete(item.id)
    assert not Path(item.snapshot_path).exists()
    database.close()


def test_ai_rerank_partial_stream_and_incremental_export(tmp_path: Path) -> None:
    database, notes, book_id, excerpt_id = make_library(tmp_path)
    for index in range(130):
        notes.add_excerpt(book_id, f"普通摘录 {index}，用于上下文采样。")
    target = notes.add_excerpt(book_id, "量子计算与量子纠缠是本条摘录的核心。")
    excerpts = database.list_excerpts(book_id, limit=1000)
    service = AiService(AppConfig())
    ranked = service.prepare_context("量子纠缠", excerpts, limit=10)
    assert target.id in {item.id for item in ranked}
    assert service._partial_answer('{"answer":"第一行\\n第二行') == "第一行\n第二行"

    exporter = MultiFormatExportService(database)
    vault = tmp_path / "incremental-vault"
    exporter.export_book(book_id, vault, "obsidian", template="review", incremental=True)
    note_path = next((vault / "书籍" / "测试书" / "摘录").glob("*.md"))
    first_mtime = note_path.stat().st_mtime_ns
    exporter.export_book(book_id, vault, "obsidian", template="review", incremental=True)
    assert note_path.stat().st_mtime_ns == first_mtime
    assert (vault / ".reading-notes-export.json").exists()
    database.close()


def test_review_suspend_goal_heatmap_and_ai_history(tmp_path: Path) -> None:
    database, _notes, book_id, excerpt_id = make_library(tmp_path)
    reviews = ReviewService(database)
    reviews.ensure_cards(book_id)

    assert reviews.suspend_cards([excerpt_id]) == 1
    assert reviews.due_excerpts(book_id) == []
    stats = reviews.statistics(book_id)
    assert stats.suspended_count == 1

    assert reviews.resume_all(book_id) == 1
    assert reviews.due_excerpts(book_id)
    reviews.rate(excerpt_id, 3)
    stats = reviews.statistics(book_id)
    assert stats.reviewed_today == 1
    assert stats.heatmap[-1][1] == 1

    service = AiService(
        AppConfig(ai_input_price_per_1m=2.0, ai_output_price_per_1m=8.0)
    )
    assert service.estimate_cost(1000, 2000) == 0.018
    conversation = AiConversation(
        id="conversation-1",
        title="测试问答",
        book_ids=[book_id],
        created_at="2026-01-01T00:00:00+08:00",
        updated_at="2026-01-01T00:00:00+08:00",
    )
    database.upsert_ai_conversation(conversation)
    answer = AiAnswerVersion(
        id="answer-1",
        conversation_id=conversation.id,
        question="问题",
        answer="回答",
        citations=[excerpt_id],
        keywords=["测试"],
        model="test-model",
        prompt_tokens=1000,
        completion_tokens=2000,
        estimated_cost=0.018,
        version=database.next_ai_answer_version(conversation.id),
        created_at="2026-01-01T00:00:01+08:00",
    )
    database.add_ai_answer_version(answer)

    loaded = database.get_ai_answer_version(answer.id)
    assert loaded is not None
    assert loaded.citations == [excerpt_id]
    assert database.list_ai_conversations()[0].title == "测试问答"
    assert database.next_ai_answer_version(conversation.id) == 2
    database.close()


def test_ai_reading_card_and_review_card_generation(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    database, _notes, book_id, excerpt_id = make_library(tmp_path)
    excerpt = database.get_excerpt(excerpt_id)
    assert excerpt is not None
    service = AiService(AppConfig(ai_base_url="http://unused", ai_model="test"))

    monkeypatch.setattr(
        service,
        "_request_json",
        lambda _prompt: {
            "title": "测试书读书卡片",
            "answer": "## 核心观点\n\n有结构地整理摘录。",
            "citations": [excerpt_id, "missing"],
            "keywords": ["整理"],
        },
    )
    card = service.reading_card("测试书", [excerpt])
    assert card.title == "测试书读书卡片"
    assert card.citations == [excerpt_id]

    monkeypatch.setattr(
        service,
        "_request_json",
        lambda _prompt: {
            "cards": [
                {
                    "question": "为什么要分段整理摘录？",
                    "answer": "因为结构能帮助回忆。",
                    "excerpt_id": excerpt_id,
                    "tags": ["结构"],
                    "difficulty": "hard",
                },
                {
                    "question": "为什么要分段整理摘录？",
                    "answer": "重复问题应被忽略。",
                    "excerpt_id": excerpt_id,
                },
                {
                    "question": "无效引用如何处理？",
                    "answer": "保留卡片，但清空无效摘录 ID。",
                    "excerpt_id": "missing",
                    "difficulty": "unknown",
                },
            ]
        },
    )
    cards = service.review_cards([excerpt], count=5)
    assert len(cards) == 2
    assert cards[0].excerpt_id == excerpt_id
    assert cards[0].difficulty == "hard"
    assert cards[1].excerpt_id == ""
    assert cards[1].difficulty == "normal"
    database.close()


def test_v1_template_export_annotation_export_and_review_reset(tmp_path: Path) -> None:
    database, _notes, book_id, excerpt_id = make_library(tmp_path)
    exporter = MultiFormatExportService(database)
    target = tmp_path / "custom.md"
    exporter.export_book_template(
        book_id,
        target,
        "# {{book.title}}\n\n{{#excerpts}}- {{excerpt.index}} {{excerpt.title}}：{{excerpt.summary}}\n{{/excerpts}}",
    )
    exported = target.read_text(encoding="utf-8")
    assert "# 测试书" in exported
    assert "1 第一段内容" in exported

    state = ReaderState("C:/books/demo.pdf")
    reader = ReaderService(database)
    reader.add_annotation(state, 2, "被批注的原文", "我的批注")
    annotation_path = tmp_path / "annotations.md"
    reader.export_annotations(state, annotation_path)
    annotations = annotation_path.read_text(encoding="utf-8")
    assert "第 3 页" in annotations
    assert "> 被批注的原文" in annotations
    assert "批注：我的批注" in annotations

    reviews = ReviewService(database)
    reviews.ensure_cards(book_id)
    reviews.rate(excerpt_id, 3)
    card = reviews.reset_card(excerpt_id)
    assert card.interval_days == 0
    assert card.repetitions == 0
    assert card.reviewed_at == ""
    assert reviews.due_excerpts(book_id)
    database.close()
