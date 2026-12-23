from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QInputDialog,
    QMessageBox,
    QPushButton,
)

from reading_notes.app import application_icon, install_chinese_translation
from reading_notes import main_window
from reading_notes.config import AppConfig, ConfigStore
from reading_notes.database import Database
from reading_notes.feature_dialogs import CaptureInboxDialog
from reading_notes.hotkey_service import HotkeyService
from reading_notes.main_window import MainWindow
from reading_notes.models import AiResult
from reading_notes.note_service import NoteService


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    install_chinese_translation(application)
    application.setWindowIcon(application_icon())
    return application


@pytest.fixture
def window(app, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(MainWindow, "_build_tray", lambda self: None)
    monkeypatch.setattr(HotkeyService, "start", lambda self, hotkey: None)
    config = AppConfig(
        library_dir=str(tmp_path),
        capture_server_enabled=False,
        clipboard_enabled=False,
        backup_enabled=False,
    )
    database = Database(tmp_path / ".reader" / "index.db")
    notes = NoteService(tmp_path, database)
    config.current_book_id = notes.create_book("测试书籍").id
    notes.add_excerpt(config.current_book_id, "旧摘录", tags=["旧标签"])
    widget = MainWindow(ConfigStore(tmp_path / "config.toml"), config, database, notes)
    widget.excerpt_list.setCurrentRow(0)
    yield widget
    widget.deleteLater()
    app.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
    database.close()


@pytest.mark.parametrize("query", ["", "旧摘录", "摘录"])
def test_new_note_loads_editor_and_selects_new_row(window, monkeypatch, query):
    window.search_edit.setText(query)
    old = window.current_excerpt
    assert window.content_edit.toPlainText() == "旧摘录"
    text = "关于性能优化的新摘录\n先采集运行数据。"
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args: (text, True))
    window.new_note()

    new = window.current_excerpt
    assert new.id != old.id
    assert window.excerpt_list.currentItem().data(Qt.ItemDataRole.UserRole) == new.id
    assert window.title_edit.text() == new.title
    assert window.content_edit.toPlainText() == text
    assert not window.tags_edit.text()
    assert window.search_edit.text() == ("摘录" if query == "摘录" else "")
    window.thoughts_edit.setPlainText("尚未保存的想法")
    window.refresh_excerpts()
    assert window.thoughts_edit.toPlainText() == "尚未保存的想法"
    assert window.save_current_excerpt()
    assert window.database.get_excerpt(new.id).content == text
    assert window.database.get_excerpt(old.id).content == "旧摘录"


def test_new_note_beyond_search_limit(window, monkeypatch):
    for index in range(2, 201):
        window.notes.add_excerpt(window.config.current_book_id, f"记录第 {index} 次测量")
    text = "夜空中的北斗七星"
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args: (text, True))
    window.new_note()
    assert window.excerpt_list.currentRow() == 200
    assert window.content_edit.toPlainText() == text


def test_capture_inbox_stays_open_until_closed(window, monkeypatch):
    target = window.notes.create_book("目标书籍")
    for title in ("第一篇", "第二篇"):
        window.web_capture.add(title=title, html=f"<p>{title}正文</p>")
    open_url = Mock()
    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)

    def exercise(dialog):
        dialog.show()
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        dialog.book_combo.setCurrentIndex(dialog.book_combo.findData(target.id))
        buttons["查看网页快照"].click()
        open_url.assert_called_once()
        assert dialog.isVisible() and dialog.items.count() == 2
        with monkeypatch.context() as patch:
            patch.setattr(window.web_capture, "delete", Mock(side_effect=OSError("删除失败")))
            buttons["删除"].click()
            warning.assert_called_once()
            assert dialog.isVisible() and dialog.items.count() == 2
        buttons["删除"].click()
        assert dialog.isVisible() and dialog.items.count() == 1
        (remaining,) = window.database.list_captures()
        assert remaining.content in dialog.preview.toPlainText()
        assert dialog.selected_book_id() == target.id
        buttons["转为摘录"].click()
        assert dialog.isVisible() and dialog.items.count() == 0
        assert not dialog.preview.toPlainText()
        assert not any(button.isEnabled() for button in dialog.action_buttons)
        assert not window.database.list_captures()
        assert window.database.list_captures("imported")[0].id == remaining.id
        assert window.current_excerpt.book_id == target.id
        assert window.content_edit.toPlainText() == remaining.content
        buttons["关闭"].click()
        assert not dialog.isVisible()

    monkeypatch.setattr(CaptureInboxDialog, "exec", exercise)
    window.open_capture_inbox()


def test_standard_buttons_use_chinese(app):
    standard = QDialogButtonBox.StandardButton
    buttons = QDialogButtonBox(standard.Save | standard.Cancel | standard.Ok)
    assert buttons.button(standard.Save).text() == "保存"
    assert buttons.button(standard.Cancel).text() == "取消"
    assert buttons.button(standard.Ok).text() == "确定"


@pytest.mark.parametrize("batch", [False, True])
def test_ai_summary_label_follows_generated_text(window, monkeypatch, batch):
    monkeypatch.setattr(window, "notify", Mock())
    excerpt_id = window.current_excerpt.id
    result = AiResult("要点", "先测量，再优化。", [], [], [])
    window.summary_edit.setPlainText("之前手写的总结")
    assert window.save_current_excerpt()
    assert window.summary_label.text() == "一句话总结"
    if batch:
        window._batch_ai_ready([(excerpt_id, result)])
    else:
        window._ai_ready(excerpt_id, result)
    assert window.summary_label.text() == "AI 一句话总结"
    assert window.summary_edit.toPlainText() == result.summary
    window.thoughts_edit.setPlainText("补充笔记")
    assert window.save_current_excerpt()
    window.notes.rebuild_index()
    window.refresh_excerpts(focus=window.database.get_excerpt(excerpt_id))
    assert window.summary_label.text() == "AI 一句话总结"
    window.summary_edit.setPlainText("我修改了总结")
    assert window.summary_label.text() == "一句话总结"
    assert window.save_current_excerpt()
    window.notes.rebuild_index()
    window.refresh_excerpts(focus=window.database.get_excerpt(excerpt_id))
    assert window.summary_label.text() == "一句话总结"
    assert window.summary_edit.toPlainText() == "我修改了总结"


def test_backlinks_open_the_topic_that_cites_the_excerpt(window, monkeypatch):
    open_url = Mock()
    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: ("学习笔记", True))
    assert window.backlink_list.count() == 0
    window.create_topic()
    assert window.backlink_list.count() == 1
    topic = window.backlink_list.item(0)
    assert topic.text() == "学习笔记"
    url = open_url.call_args.args[0]
    open_url.reset_mock()
    window.backlink_list.itemDoubleClicked.emit(topic)
    open_url.assert_called_once_with(url)


def test_window_inherits_application_icon(window, app):
    assert not app.windowIcon().isNull()
    assert window.windowIcon().cacheKey() == app.windowIcon().cacheKey()
    assert {16, 32, 48, 256} <= {s.width() for s in app.windowIcon().availableSizes()}


def test_mac_capture_denied_keeps_editor_available(window, monkeypatch):
    quartz = Mock()
    quartz.CGPreflightScreenCaptureAccess.return_value = False
    quartz.CGRequestScreenCaptureAccess.return_value = False
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    monkeypatch.setattr(main_window, "sys", SimpleNamespace(platform="darwin"))
    message = Mock()
    overlay = Mock()
    monkeypatch.setattr(QMessageBox, "information", message)
    monkeypatch.setattr(main_window, "CaptureOverlay", overlay)
    window.start_capture()
    quartz.CGRequestScreenCaptureAccess.assert_called_once()
    overlay.assert_not_called()
    message.assert_called_once()
    assert window.content_edit.isEnabled()
    assert window.capture_overlay is None


def test_autosave_writes_once_without_resetting_editor(window):
    excerpt = window.current_excerpt
    window.notes.add_excerpt(excerpt.book_id, "第二条记录")
    window.refresh_excerpts()
    window.excerpt_list.item(1).setSelected(True)
    assert window.autosave_timer.interval() == 5000
    window.autosave_timer.timeout.emit()
    assert not window.notes.history.list_versions(excerpt.id)

    window.title_edit.setText("新标题")
    window.content_edit.setPlainText("修改后的正文")
    window.summary_edit.setPlainText("每五秒保存一次")
    window.keywords_edit.setText("自动保存, 计时器")
    window.tags_edit.setText("测试")
    window.questions_edit.setPlainText("何时保存？")
    window.thoughts_edit.setPlainText("不打断输入")
    cursor = window.summary_edit.textCursor()
    cursor.setPosition(3)
    window.summary_edit.setTextCursor(cursor)
    selected = window.excerpt_list.currentItem()
    assert QSignalSpy(window.autosave_timer.timeout).wait(7500)
    saved = window.database.get_excerpt(excerpt.id)
    assert saved.title == "新标题" and saved.content == "修改后的正文"
    assert saved.summary == "每五秒保存一次"
    assert saved.keywords == ["自动保存", "计时器"]
    assert saved.tags == ["测试"] and saved.questions == ["何时保存？"]
    assert saved.thoughts == "不打断输入"
    assert saved.summary in Path(saved.markdown_path).read_text(encoding="utf-8")
    assert window.summary_edit.textCursor().position() == 3
    assert window.excerpt_list.currentItem() is selected
    assert len(window.excerpt_list.selectedItems()) == 2
    assert "新标题" in selected.text()
    window.autosave_timer.timeout.emit()
    assert len(window.notes.history.list_versions(excerpt.id)) == 1


def test_switching_excerpt_book_and_closing_flushes_edits(window, monkeypatch):
    first = window.current_excerpt
    second = window.notes.add_excerpt(first.book_id, "另一段正文")
    window.notes.create_book("另一本书")
    window.refresh_books()
    window.summary_edit.setPlainText("第一条的总结")
    window.excerpt_list.setCurrentRow(1)
    assert window.database.get_excerpt(first.id).summary == "第一条的总结"
    assert window.summary_edit.toPlainText() == ""
    window.summary_edit.setPlainText("第二条的总结")
    window.book_list.setCurrentRow(1 - window.book_list.currentRow())
    assert window.database.get_excerpt(second.id).summary == "第二条的总结"
    window.book_list.setCurrentRow(1 - window.book_list.currentRow())
    window.excerpt_list.setCurrentRow(0)
    window.thoughts_edit.setPlainText("关闭前的修改")
    monkeypatch.setattr(window, "notify", Mock())
    window.close()
    assert window.database.get_excerpt(first.id).thoughts == "关闭前的修改"


def test_failed_autosave_preserves_draft_and_retries(window, monkeypatch):
    first = window.current_excerpt
    window.notes.add_excerpt(first.book_id, "另一条摘录")
    window.refresh_excerpts()
    path = Path(first.markdown_path)
    original = path.read_text(encoding="utf-8")
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    window.summary_edit.setPlainText("保留这份草稿")
    window.content_edit.setPlainText("另一条摘录")
    window.autosave_timer.timeout.emit()
    warning.assert_not_called()
    assert "自动保存失败" in window.statusBar().currentMessage()
    assert path.read_text(encoding="utf-8") == original
    assert not window.notes.history.list_versions(first.id)
    window.excerpt_list.setCurrentRow(1)
    warning.assert_called_once()
    assert window.excerpt_list.currentRow() == 0
    assert window.current_excerpt.id == first.id
    assert window.summary_edit.toPlainText() == "保留这份草稿"
    window.content_edit.setPlainText("更正为不重复的正文")
    window.autosave_timer.timeout.emit()
    assert window.database.get_excerpt(first.id).summary == "保留这份草稿"


def test_quit_retries_unsaved_changes_after_write_failure(window, monkeypatch):
    excerpt_id = window.current_excerpt.id
    monkeypatch.setattr(window, "tray", Mock(), raising=False)
    monkeypatch.setattr(window, "show_and_activate", Mock())
    monkeypatch.setattr(QMessageBox, "warning", Mock())
    quit_app = Mock()
    monkeypatch.setattr(QApplication, "quit", quit_app)
    window.summary_edit.setPlainText("退出前最后一笔修改")
    with monkeypatch.context() as patch:
        patch.setattr(window.notes, "update_excerpt", Mock(side_effect=OSError("写入失败")))
        window.quit_application()
        quit_app.assert_not_called()
        assert window.autosave_timer.isActive()
        assert not window.database.get_excerpt(excerpt_id).summary
    window.quit_application()
    assert window.database.get_excerpt(excerpt_id).summary == "退出前最后一笔修改"
    assert not window.autosave_timer.isActive()
    quit_app.assert_called_once()
