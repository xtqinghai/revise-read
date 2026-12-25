from __future__ import annotations

import logging
import os
import sys
import hashlib
import json
import uuid
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import qtawesome as qta
from PySide6.QtCore import (
    QRect,
    QSignalBlocker,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QFont,
    QIcon,
    QImage,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextImageFormat,
    QTextListFormat,
)
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QSystemTrayIcon,
    QTextEdit,
    QToolButton,
    QToolBar,
    QVBoxLayout,
    QWidget,
    QMenu,
)

from reading_notes.ai_service import AiService
from reading_notes.backup_service import BackupService
from reading_notes.capture_overlay import CaptureOverlay
from reading_notes.clipboard_service import ClipboardService
from reading_notes.config import AppConfig, ConfigStore
from reading_notes.database import Database, DuplicateExcerptError
from reading_notes.document_import_service import DocumentImportService
from reading_notes.export_service import MultiFormatExportService
from reading_notes.feature_dialogs import (
    BookAiDialog,
    CaptureInboxDialog,
    MultiFormatExportDialog,
    ReaderDialog,
    ReviewDialog,
    SyncConflictDialog,
    TemplateExportDialog,
)
from reading_notes.dialogs import (
    BookDialog,
    ClickableImageLabel,
    DocumentImportDialog,
    ExportDialog,
    HistoryDialog,
    ImagePreviewDialog,
    OcrReviewDialog,
    SettingsDialog,
    TagSelector,
    TagManagerDialog,
    TopicManagerDialog,
    TrashDialog,
)
from reading_notes.hotkey_service import HotkeyService
from reading_notes.models import (
    AiAnswer,
    AiAnswerVersion,
    AiConversation,
    AiResult,
    AiReviewCard,
    Book,
    Excerpt,
    OcrResult,
)
from reading_notes.note_service import NoteService
from reading_notes.ocr_service import OcrService
from reading_notes.organize_service import OrganizeService
from reading_notes.package_service import PackagePreview, ReaderPackService
from reading_notes.reader_service import ReaderService
from reading_notes.review_service import ReviewService
from reading_notes.sync_service import (
    LocalDirectoryBackend,
    SyncResult,
    SyncService,
    WebDavBackend,
)
from reading_notes.task_dialogs import TaskManagerDialog
from reading_notes.task_service import TaskService
from reading_notes.topic_service import TopicService
from reading_notes.text_utils import content_hash, parse_csv, safe_filename
from reading_notes.window_source import WindowSource
from reading_notes.workers import FunctionWorker, ProgressWorker
from reading_notes.web_capture_service import WebCaptureService


LOGGER = logging.getLogger(__name__)


class ExcerptTextEdit(QTextEdit):
    """Rich text editor that turns pasted clipboard images into note images."""

    image_paste_requested = Signal()

    def canInsertFromMimeData(self, source) -> bool:  # type: ignore[no-untyped-def]
        return bool(source.hasImage()) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:  # type: ignore[no-untyped-def]
        if source.hasImage():
            self.image_paste_requested.emit()
            return
        super().insertFromMimeData(source)


class MainWindow(QMainWindow):
    def __init__(
        self,
        config_store: ConfigStore,
        config: AppConfig,
        database: Database,
        notes: NoteService,
    ) -> None:
        super().__init__()
        self.config_store = config_store
        self.config = config
        self.database = database
        self.notes = notes
        self.current_excerpt: Excerpt | None = None
        self._content_source_markdown = ""
        self._content_baseline_html = ""
        self._content_fullscreen_dialog: QDialog | None = None
        self._saved_editor_values: dict[str, str | list[str]] = {}
        self.capture_overlay: CaptureOverlay | None = None
        self.thread_pool = QThreadPool.globalInstance()
        self._workers: set[FunctionWorker | ProgressWorker] = set()
        self._force_close = False
        self._book_ai_dialog: BookAiDialog | None = None
        self.web_capture = WebCaptureService(database, config.capture_server_port)
        self.task_service = TaskService(database)

        self.setWindowTitle("读书笔记")
        self.resize(1320, 820)
        self.setMinimumSize(980, 620)
        self._build_ui()
        self._build_tray()
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(5000)
        self.autosave_timer.timeout.connect(lambda: self.save_current_excerpt(automatic=True))
        self.autosave_timer.start()
        self.task_reminder_timer = QTimer(self)
        self.task_reminder_timer.setInterval(30_000)
        self.task_reminder_timer.timeout.connect(self._check_task_reminders)
        self.task_reminder_timer.start()
        QTimer.singleShot(2000, self._check_task_reminders)

        if config.capture_server_enabled:
            try:
                self.web_capture.start()
            except OSError:
                LOGGER.exception("网页剪藏服务启动失败")

        self.clipboard_service = ClipboardService(QApplication.clipboard(), config)
        self.clipboard_service.text_copied.connect(self._save_clipboard_text)
        self.hotkey_service = HotkeyService()
        self.hotkey_service.capture_requested.connect(self.start_capture)
        self.hotkey_service.registration_failed.connect(
            lambda error: self.notify("快捷键注册失败", error)
        )
        self.hotkey_service.start(config.capture_hotkey)

        books = database.list_books(include_archived=True)
        config_changed = False
        if not self.config.library_initialized:
            if not books:
                books = [self.notes.ensure_default_book()]
            self.config.library_initialized = True
            config_changed = True
        if not database.get_book(config.current_book_id):
            self.config.current_book_id = books[0].id if books else ""
            config_changed = True
        if config_changed:
            self.config_store.save(self.config)
        self.refresh_books()
        QTimer.singleShot(1500, self._run_automatic_tasks)

    def _build_ui(self) -> None:
        toolbar = QToolBar("工具栏")
        toolbar.setMovable(False)
        toolbar.setIconSize(QSize(24, 24))
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        toolbar.setStyleSheet(
            """
            QToolBar {
                spacing: 3px;
                padding: 4px 6px;
                border-bottom: 1px solid #d0d5dd;
                background: #f8fafc;
            }
            QToolBar QToolButton {
                min-width: 56px;
                min-height: 46px;
                padding: 2px 5px;
                border: 1px solid transparent;
                border-radius: 4px;
            }
            QToolBar QToolButton:hover {
                border-color: #b2ccff;
                background: #eaf2ff;
            }
            QToolBar QToolButton:pressed,
            QToolBar QToolButton:checked {
                border-color: #f5b97d;
                background: #fff3e0;
            }
            """
        )
        self.addToolBar(toolbar)

        self.new_book_action = self._action(
            "新建书籍", "fa5s.book-medical", "#0b65d8", self.new_book
        )
        self.edit_book_action = self._action(
            "编辑书籍", "fa5s.book-open", "#344054", self.edit_book
        )
        self.delete_book_action = self._action(
            "删除书籍", "fa5s.trash-alt", "#c62828", self.delete_book
        )
        self.new_note_action = self._action(
            "新建摘录", "fa5s.file-medical", "#0b65d8", self.new_note
        )
        self.delete_note_action = self._action(
            "删除摘录", "fa5s.file-excel", "#c62828", self.delete_note
        )
        self.capture_action = self._action(
            "截图 OCR", "fa5s.camera", "#027a48", self.start_capture
        )
        self.ai_action = self._action(
            "AI 总结", "fa5s.magic", "#7a3e9d", self.generate_ai
        )
        self.settings_action = self._action(
            "设置", "fa5s.cog", "#475467", self.open_settings
        )
        self.rebuild_action = self._action(
            "重建索引", "fa5s.sync-alt", "#006d77", self.rebuild_index
        )
        self.export_action = self._action(
            "导出", "fa5s.file-export", "#0b65d8", self.export_readerpack
        )
        self.import_action = self._action(
            "导入", "fa5s.file-import", "#027a48", self.import_readerpack
        )
        self.backup_action = self._action(
            "立即备份", "fa5s.archive", "#475467", self.create_backup
        )
        self.restore_action = self._action(
            "恢复备份", "fa5s.history", "#b54708", self.restore_backup
        )
        self.migrate_action = self._action(
            "迁移书库", "fa5s.people-carry", "#7a3e9d", self.migrate_library
        )
        self.sync_action = self._action(
            "立即同步", "fa5s.cloud-upload-alt", "#006d77", self.sync_now
        )
        self.document_action = self._action(
            "导入文档", "fa5s.file-pdf", "#b42318", self.import_document
        )
        self.reader_action = self._action(
            "内置阅读", "fa5s.book-reader", "#0b65d8", self.open_reader
        )
        self.review_action = self._action(
            "今日复习", "fa5s.brain", "#027a48", self.open_review
        )
        self.task_action = self._action(
            "任务与打卡", "fa5s.tasks", "#b54708", self.open_tasks
        )
        self.book_ai_action = self._action(
            "书籍问答", "fa5s.comments", "#7a3e9d", self.open_book_ai
        )
        self.reading_card_action = self._action(
            "生成读书卡片", "fa5s.clipboard-list", "#0b65d8", self.generate_reading_card
        )
        self.review_cards_action = self._action(
            "生成复习卡", "fa5s.question-circle", "#027a48", self.generate_review_cards
        )
        self.inbox_action = self._action(
            "剪藏收件箱", "fa5s.inbox", "#b54708", self.open_capture_inbox
        )
        self.multi_export_action = self._action(
            "多格式导出", "fa5s.file-word", "#006d77", self.export_multiple_formats
        )
        self.template_export_action = self._action(
            "模板导出", "fa5s.file-code", "#0b65d8", self.export_with_template
        )
        self.history_action = self._action(
            "版本历史", "fa5s.history", "#b54708", self.show_history
        )
        self.trash_action = self._action(
            "回收站", "fa5s.trash-restore", "#475467", self.show_trash
        )
        self.sync_conflicts_action = self._action(
            "同步冲突", "fa5s.exclamation-triangle", "#b54708", self.show_sync_conflicts
        )
        self.tag_manager_action = self._action(
            "标签管理", "fa5s.tags", "#7a3e9d", self.manage_tags
        )
        self.batch_move_action = self._action(
            "批量移动", "fa5s.exchange-alt", "#0b65d8", self.batch_move
        )
        self.batch_add_tags_action = self._action(
            "批量添加标签", "fa5s.tag", "#027a48", self.batch_add_tags
        )
        self.batch_remove_tags_action = self._action(
            "批量移除标签", "fa5s.tags", "#b54708", self.batch_remove_tags
        )
        self.batch_export_action = self._action(
            "批量导出", "fa5s.file-export", "#006d77", self.batch_export
        )
        self.batch_ai_action = self._action(
            "批量 AI", "fa5s.magic", "#7a3e9d", self.batch_ai
        )
        self.batch_delete_action = self._action(
            "批量删除", "fa5s.trash-alt", "#c62828", self.batch_delete
        )
        self.create_topic_action = self._action(
            "合并为专题", "fa5s.project-diagram", "#006d77", self.create_topic
        )
        self.topic_manager_action = self._action(
            "专题笔记", "fa5s.sitemap", "#344054", self.manage_topics
        )
        for action in (self.new_book_action, self.edit_book_action, self.delete_book_action):
            toolbar.addAction(action)
        toolbar.addSeparator()
        for action in (self.new_note_action, self.delete_note_action):
            toolbar.addAction(action)
        toolbar.addSeparator()
        toolbar.addAction(self.capture_action)
        toolbar.addAction(self.document_action)
        toolbar.addAction(self.ai_action)
        toolbar.addAction(self.task_action)
        toolbar.addSeparator()
        paused = not self.config.clipboard_enabled
        self.pause_action = QAction(
            self._icon("fa5s.play-circle" if paused else "fa5s.pause-circle", "#b54708"),
            "恢复监听" if paused else "暂停监听",
            self,
        )
        self.pause_action.setToolTip("恢复剪贴板监听" if paused else "暂停剪贴板监听")
        self.pause_action.setCheckable(True)
        self.pause_action.setChecked(paused)
        self.pause_action.toggled.connect(self.toggle_clipboard)
        toolbar.addAction(self.pause_action)
        toolbar.addSeparator()
        toolbar.addAction(self.export_action)
        toolbar.addAction(self.import_action)
        toolbar.addAction(self.sync_action)
        toolbar.addSeparator()
        toolbar.addAction(self.rebuild_action)
        toolbar.addAction(self.settings_action)

        self.data_menu = self.menuBar().addMenu("数据")
        self.data_menu.addAction(self.export_action)
        self.data_menu.addAction(self.import_action)
        self.data_menu.addAction(self.multi_export_action)
        self.data_menu.addAction(self.template_export_action)
        self.data_menu.addSeparator()
        self.data_menu.addAction(self.backup_action)
        self.data_menu.addAction(self.restore_action)
        self.data_menu.addAction(self.trash_action)
        self.data_menu.addAction(self.migrate_action)
        self.data_menu.addSeparator()
        self.data_menu.addAction(self.sync_action)
        self.data_menu.addAction(self.sync_conflicts_action)

        self.organize_menu = self.menuBar().addMenu("整理")
        self.organize_menu.addAction(self.history_action)
        self.organize_menu.addAction(self.tag_manager_action)
        self.organize_menu.addSeparator()
        self.organize_menu.addAction(self.batch_move_action)
        self.organize_menu.addAction(self.batch_add_tags_action)
        self.organize_menu.addAction(self.batch_remove_tags_action)
        self.organize_menu.addAction(self.batch_export_action)
        self.organize_menu.addAction(self.batch_ai_action)
        self.organize_menu.addAction(self.batch_delete_action)
        self.organize_menu.addSeparator()
        self.organize_menu.addAction(self.create_topic_action)
        self.organize_menu.addAction(self.topic_manager_action)

        self.learning_menu = self.menuBar().addMenu("阅读与学习")
        self.learning_menu.addAction(self.reader_action)
        self.learning_menu.addAction(self.review_action)
        self.learning_menu.addSeparator()
        self.learning_menu.addAction(self.book_ai_action)
        self.learning_menu.addAction(self.reading_card_action)
        self.learning_menu.addAction(self.review_cards_action)
        self.learning_menu.addAction(self.inbox_action)

        self.task_menu = self.menuBar().addMenu("任务")
        self.task_menu.addAction(self.task_action)
        if sys.platform == "darwin":
            self.settings_action.setMenuRole(QAction.MenuRole.PreferencesRole)
            self.data_menu.addAction(self.settings_action)
            quit_action = QAction("退出读书笔记", self)
            quit_action.setMenuRole(QAction.MenuRole.QuitRole)
            quit_action.triggered.connect(self.quit_application)
            self.data_menu.addAction(quit_action)

        self.book_list = QListWidget()
        self.book_list.setMinimumWidth(180)
        self.book_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.book_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.book_list.currentItemChanged.connect(self._book_selected)

        books_panel = QWidget()
        books_layout = QVBoxLayout(books_panel)
        books_layout.setContentsMargins(0, 0, 0, 0)
        books_layout.addWidget(QLabel("书籍"))
        books_layout.addWidget(self.book_list, 1)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索摘录、书名或标签")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.refresh_excerpts)
        self.semantic_search_check = QCheckBox("语义")
        self.semantic_search_check.setToolTip("使用本地向量相似度搜索")
        self.semantic_search_check.toggled.connect(self.refresh_excerpts)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.semantic_search_check)
        self.excerpt_list = QListWidget()
        # Keep the excerpt list compact so the editor has more room for the
        # content fields. The splitter still allows the user to widen it when
        # needed.
        self.excerpt_list.setMinimumWidth(220)
        self.excerpt_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.excerpt_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.excerpt_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.excerpt_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.excerpt_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.excerpt_list.setDropIndicatorShown(True)
        self.excerpt_list.currentItemChanged.connect(self._excerpt_selected)
        self.excerpt_list.itemDoubleClicked.connect(self.open_excerpt_markdown)
        self.excerpt_list.model().rowsMoved.connect(
            lambda *_args: QTimer.singleShot(0, self._persist_excerpt_order)
        )
        self.move_up_button = QToolButton()
        self.move_up_button.setIcon(self._icon("fa5s.arrow-up", "#344054"))
        self.move_up_button.setToolTip("上移摘录")
        self.move_up_button.clicked.connect(lambda: self.move_current_excerpt(-1))
        self.move_down_button = QToolButton()
        self.move_down_button.setIcon(self._icon("fa5s.arrow-down", "#344054"))
        self.move_down_button.setToolTip("下移摘录")
        self.move_down_button.clicked.connect(lambda: self.move_current_excerpt(1))
        order_buttons = QHBoxLayout()
        order_buttons.addStretch(1)
        order_buttons.addWidget(self.move_up_button)
        order_buttons.addWidget(self.move_down_button)

        excerpts_panel = QWidget()
        excerpts_layout = QVBoxLayout(excerpts_panel)
        excerpts_layout.setContentsMargins(0, 0, 0, 0)
        excerpts_layout.addLayout(search_row)
        excerpts_layout.addWidget(self.excerpt_list, 1)
        excerpts_layout.addLayout(order_buttons)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("摘录标题")
        self.content_edit = ExcerptTextEdit()
        self.content_edit.setPlaceholderText("摘录内容")
        self.content_edit.setAcceptRichText(True)
        self.content_edit.setMinimumHeight(200)
        self.content_edit.image_paste_requested.connect(self._paste_content_image)
        self.bold_content_button = QPushButton(
            self._icon("fa5s.bold", "#344054"), "加粗"
        )
        self.bold_content_button.setToolTip("切换选中文本的加粗效果")
        self.bold_content_button.clicked.connect(self._toggle_bold)
        self.italic_content_button = QPushButton(
            self._icon("fa5s.italic", "#344054"), "斜体"
        )
        self.italic_content_button.setToolTip("切换选中文本的斜体效果")
        self.italic_content_button.clicked.connect(self._toggle_italic)
        self.underline_content_button = QPushButton(
            self._icon("fa5s.underline", "#344054"), "下划线"
        )
        self.underline_content_button.setToolTip("切换选中文本的下划线效果")
        self.underline_content_button.clicked.connect(self._toggle_underline)
        self.strike_content_button = QPushButton(
            self._icon("fa5s.strikethrough", "#344054"), "删除线"
        )
        self.strike_content_button.setToolTip("切换选中文本的删除线效果")
        self.strike_content_button.clicked.connect(self._toggle_strike)
        self.bullet_content_button = QPushButton(
            self._icon("fa5s.list-ul", "#344054"), "项目符号"
        )
        self.bullet_content_button.setToolTip("创建项目符号列表")
        self.bullet_content_button.clicked.connect(self._insert_bullet_list)
        self.number_content_button = QPushButton(
            self._icon("fa5s.list-ol", "#344054"), "编号列表"
        )
        self.number_content_button.setToolTip("创建编号列表")
        self.number_content_button.clicked.connect(self._insert_numbered_list)
        self.link_content_button = QPushButton(
            self._icon("fa5s.link", "#344054"), "插入链接"
        )
        self.link_content_button.setToolTip("为选中文本添加链接")
        self.link_content_button.clicked.connect(self._insert_content_link)
        self.image_content_button = QPushButton(
            self._icon("fa5s.image", "#344054"), "插入图片"
        )
        self.image_content_button.setToolTip("从文件选择图片并插入摘录")
        self.image_content_button.clicked.connect(self._insert_content_image)
        self.paste_image_content_button = QPushButton(
            self._icon("fa5s.paste", "#344054"), "粘贴图片"
        )
        self.paste_image_content_button.setToolTip("把剪贴板图片复制到当前书籍并插入摘录")
        self.paste_image_content_button.clicked.connect(self._paste_content_image)
        self.fullscreen_content_button = QPushButton(
            self._icon("fa5s.expand", "#344054"), "全屏"
        )
        self.fullscreen_content_button.setToolTip("全屏编辑当前摘录")
        self.fullscreen_content_button.clicked.connect(self._toggle_content_fullscreen)
        content_tools = QHBoxLayout()
        content_tools.setContentsMargins(0, 0, 0, 2)
        content_tools.setSpacing(4)
        content_tools.addWidget(self.bold_content_button)
        content_tools.addWidget(self.italic_content_button)
        content_tools.addWidget(self.underline_content_button)
        content_tools.addWidget(self.strike_content_button)
        content_tools.addWidget(self.bullet_content_button)
        content_tools.addWidget(self.number_content_button)
        content_tools.addWidget(self.link_content_button)
        content_tools.addWidget(self.image_content_button)
        content_tools.addWidget(self.paste_image_content_button)
        content_tools.addWidget(self.fullscreen_content_button)
        content_tools.addStretch(1)
        self.content_tools_widget = QWidget()
        self.content_tools_widget.setLayout(content_tools)
        content_editor = QWidget()
        content_editor_layout = QVBoxLayout(content_editor)
        self.content_editor_layout = content_editor_layout
        content_editor_layout.setContentsMargins(0, 0, 0, 0)
        content_editor_layout.setSpacing(2)
        content_editor_layout.addWidget(self.content_tools_widget)
        content_editor_layout.addWidget(self.content_edit)
        self.summary_label = QLabel("AI 一句话总结")
        self.summary_edit = QTextEdit()
        self.summary_edit.setFixedHeight(72)
        self.summary_edit.setPlaceholderText("点击工具栏的“AI 总结”生成，也可以手动填写")
        self.summary_edit.textChanged.connect(self._update_summary_label)
        self.keywords_edit = QLineEdit()
        self.tags_edit = TagSelector()
        self.questions_edit = QTextEdit()
        self.questions_edit.setFixedHeight(108)
        self.thoughts_edit = QTextEdit()
        self.thoughts_edit.setFixedHeight(140)
        self.thoughts_edit.setPlaceholderText("我的思考")
        self.source_label = QLabel()
        self.source_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.source_button = QPushButton(
            self._icon("fa5s.external-link-alt", "#0b65d8"), "打开来源"
        )
        self.source_button.clicked.connect(self.open_source)
        self.source_button.setVisible(False)
        self.related_list = QListWidget()
        self.related_list.setFixedHeight(48)
        self.related_list.itemDoubleClicked.connect(self._open_related_excerpt)
        self.backlink_list = QListWidget()
        self.backlink_list.setFixedHeight(48)
        self.backlink_list.setToolTip("这里列出引用当前摘录的专题笔记。双击标题打开专题。")
        self.backlink_list.itemDoubleClicked.connect(self._open_backlink_topic)
        self.media_preview = ClickableImageLabel()
        self.media_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.media_preview.setMaximumHeight(170)
        self.media_preview.setStyleSheet(
            "border: 1px solid #d0d5dd; background: #f8fafc; padding: 4px;"
        )
        self.media_preview.setVisible(False)
        self.media_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.media_preview.clicked.connect(self.open_image_preview)
        self.preview_image_path = ""
        self.image_button = QPushButton("打开原图")
        self.image_button.clicked.connect(self.open_image)
        self.image_button.setVisible(False)
        self.reocr_button = QPushButton(
            self._icon("fa5s.redo", "#027a48"), "重新 OCR"
        )
        self.reocr_button.clicked.connect(self.reocr_current)
        self.reocr_button.setVisible(False)
        self.markdown_button = QPushButton("打开 Markdown")
        self.markdown_button.clicked.connect(self.open_markdown)
        self.save_button = QPushButton("保存")
        self.save_button.clicked.connect(lambda: self.save_current_excerpt(manual=True))

        editor_form = QFormLayout()
        editor_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        editor_form.addRow("标题", self.title_edit)
        editor_form.addRow("摘录", content_editor)
        editor_form.addRow(self.summary_label, self.summary_edit)
        editor_form.addRow("关键词", self.keywords_edit)
        editor_form.addRow("标签", self.tags_edit)
        editor_form.addRow("思考问题", self.questions_edit)
        editor_form.addRow("我的思考", self.thoughts_edit)
        editor_form.addRow("来源", self.source_label)
        editor_form.addRow("相关摘录", self.related_list)
        editor_form.addRow("反向链接", self.backlink_list)
        button_row = QHBoxLayout()
        button_row.addWidget(self.image_button)
        button_row.addWidget(self.reocr_button)
        button_row.addWidget(self.source_button)
        button_row.addWidget(self.markdown_button)
        button_row.addStretch(1)
        button_row.addWidget(self.save_button)

        editor_panel = QWidget()
        editor_layout = QVBoxLayout(editor_panel)
        editor_layout.setContentsMargins(4, 0, 0, 0)
        editor_layout.addWidget(self.media_preview)
        editor_layout.addLayout(editor_form, 1)
        editor_layout.addLayout(button_row)

        splitter = QSplitter()
        splitter.addWidget(books_panel)
        splitter.addWidget(excerpts_panel)
        splitter.addWidget(editor_panel)
        splitter.setSizes([210, 260, 850])
        splitter.setStretchFactor(2, 1)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.addWidget(splitter)
        self.setCentralWidget(container)
        self.statusBar().showMessage("就绪")
        self._set_editor_enabled(False)

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("读书笔记")
        menu = QMenu(self)
        show_action = menu.addAction("打开")
        show_action.triggered.connect(self.show_and_activate)
        menu.addAction(self.capture_action)
        menu.addAction(self.pause_action)
        menu.addAction(self.task_action)
        menu.addSeparator()
        quit_action = menu.addAction("退出")
        quit_action.triggered.connect(self.quit_application)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_and_activate()
            if reason == QSystemTrayIcon.ActivationReason.DoubleClick
            else None
        )
        self.tray.show()

    @staticmethod
    def _icon(name: str, color: str) -> QIcon:
        return qta.icon(name, color=color, color_disabled="#98a2b3")

    def _action(self, text: str, icon_name: str, color: str, slot) -> QAction:  # type: ignore[no-untyped-def]
        action = QAction(self._icon(icon_name, color), text, self)
        action.setToolTip(text)
        action.triggered.connect(slot)
        return action

    @staticmethod
    def _update_excerpt_item(item: QListWidgetItem, excerpt: Excerpt) -> None:
        title = excerpt.title or "未命名摘录"
        display_tags = excerpt.tags or excerpt.keywords
        tag_line = "  ".join(f"#{tag}" for tag in display_tags[:4])
        if not tag_line:
            tag_line = f"{excerpt.created_at[:10]} · {excerpt.source_type}"
        item.setText(f"{excerpt.sort_order}. {title}\n{tag_line}")
        item.setToolTip(excerpt.content)

    def refresh_books(self, *, focus: Excerpt | None = None) -> None:
        self.book_list.blockSignals(True)
        self.book_list.clear()
        current_item = None
        for book in self.database.list_books(include_archived=True):
            title = f"[已归档] {book.title}" if book.archived else book.title
            label = title if not book.author else f"{title}\n{book.author}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, book.id)
            item.setToolTip(book.title)
            self.book_list.addItem(item)
            if book.id == self.config.current_book_id:
                current_item = item
        self.book_list.setCurrentItem(current_item or self.book_list.item(0))
        self.book_list.blockSignals(False)
        selected = self.book_list.currentItem()
        selected_book_id = (
            str(selected.data(Qt.ItemDataRole.UserRole)) if selected else ""
        )
        if self.config.current_book_id != selected_book_id:
            self.config.current_book_id = selected_book_id
            self.config_store.save(self.config)
        has_book = selected is not None
        self.edit_book_action.setEnabled(has_book)
        self.delete_book_action.setEnabled(has_book)
        self.new_note_action.setEnabled(has_book)
        self.capture_action.setEnabled(has_book)
        self.refresh_excerpts(focus=focus)

    def refresh_excerpts(self, *, focus: Excerpt | None = None) -> None:
        if not self.save_current_excerpt():
            return
        book_id = self.config.current_book_id or None
        query = self.search_edit.text().strip()
        if query and self.semantic_search_check.isChecked():
            excerpts = self.database.semantic_search(query, book_id=book_id)
        else:
            # 书内按顺序展示全部摘录，避免新增项被搜索结果的数量上限截掉。
            limit = -1 if book_id and not query else 200
            excerpts = self.database.search(query, book_id=book_id, limit=limit)
        if query and focus and not any(item.id == focus.id for item in excerpts):
            with QSignalBlocker(self.search_edit):
                self.search_edit.clear()
            query = ""
            excerpts = self.database.list_excerpts(book_id=book_id, limit=-1)
        can_reorder = bool(book_id and not query)
        self.excerpt_list.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove
            if can_reorder
            else QAbstractItemView.DragDropMode.NoDragDrop
        )
        selected = focus or self.current_excerpt
        selected_id = selected.id if selected else ""
        self.excerpt_list.blockSignals(True)
        self.excerpt_list.clear()
        selected_item = None
        for excerpt in excerpts:
            item = QListWidgetItem()
            self._update_excerpt_item(item, excerpt)
            item.setData(Qt.ItemDataRole.UserRole, excerpt.id)
            self.excerpt_list.addItem(item)
            if excerpt.id == selected_id:
                selected_item = item
        self.excerpt_list.setCurrentItem(selected_item)
        self.excerpt_list.blockSignals(False)
        row = self.excerpt_list.currentRow()
        self.move_up_button.setEnabled(can_reorder and row > 0)
        self.move_down_button.setEnabled(
            can_reorder and row >= 0 and row < self.excerpt_list.count() - 1
        )
        if not selected_item:
            self.current_excerpt = None
            self._clear_editor()
        elif focus:
            # 重建列表时已屏蔽选中信号。只有显式跳转才重填编辑器，保留普通刷新时的草稿。
            self.current_excerpt = focus
            self._load_editor(focus)
            self.excerpt_list.scrollToItem(selected_item)

    def new_book(self) -> None:
        if not self.save_current_excerpt():
            return
        dialog = BookDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        archived = bool(values.pop("archived"))
        del archived
        book = self.notes.create_book(**values)  # type: ignore[arg-type]
        self.config.current_book_id = book.id
        self.config_store.save(self.config)
        self.refresh_books()

    def edit_book(self) -> None:
        book = self.database.get_book(self.config.current_book_id)
        if not book:
            return
        dialog = BookDialog(self, book)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        for key, value in values.items():
            setattr(book, key, value)
        self.notes.update_book(book)
        self.refresh_books()

    def delete_book(self) -> None:
        book = self.database.get_book(self.config.current_book_id)
        if not book:
            return
        answer = QMessageBox.warning(
            self,
            "删除书籍",
            f"确定删除《{book.title}》及其全部摘录和原图吗？\n\n"
            "书籍目录将移入应用回收站，可在“数据 > 回收站”恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.notes.delete_book(book.id)
        except Exception as exc:
            LOGGER.exception("删除书籍失败")
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        available = self.database.list_books(include_archived=True)
        self.config.current_book_id = available[0].id if available else ""
        self.config_store.save(self.config)
        self.current_excerpt = None
        self.refresh_books()
        self.notify("书籍已删除", f"《{book.title}》已移入应用回收站")

    def new_note(self) -> None:
        if not self._has_current_book("新建摘录") or not self.save_current_excerpt():
            return
        text, accepted = QInputDialog.getMultiLineText(self, "新建摘录", "摘录内容")
        if not accepted or not text.strip():
            return
        similar = self.database.find_similar_excerpts(
            text, self.config.current_book_id
        )
        if similar:
            answer = QMessageBox.question(
                self,
                "发现相似摘录",
                f"与“{similar[0][0].title}”较为相似，仍然保存吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            excerpt = self.notes.add_excerpt(self.config.current_book_id, text, "manual")
        except DuplicateExcerptError as exc:
            self.notify("未保存", str(exc))
            return
        self.refresh_excerpts(focus=excerpt)

    def delete_note(self) -> None:
        excerpt = self.current_excerpt
        if not excerpt:
            self.notify("删除摘录", "请先选择一条摘录")
            return
        preview = excerpt.content.replace("\n", " ")[:80]
        answer = QMessageBox.warning(
            self,
            "删除摘录",
            f"确定删除这条摘录吗？\n\n{preview}\n\nMarkdown 和原图将移入应用回收站。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.notes.delete_excerpt(excerpt.id)
        except Exception as exc:
            LOGGER.exception("删除摘录失败")
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self.current_excerpt = None
        self.refresh_excerpts()
        self.notify("摘录已删除", preview)

    def _book_selected(self, current: QListWidgetItem | None, previous=None) -> None:  # type: ignore[no-untyped-def]
        if not current:
            return
        if not self.save_current_excerpt():
            with QSignalBlocker(self.book_list):
                self.book_list.setCurrentItem(previous)
            return
        self.config.current_book_id = str(current.data(Qt.ItemDataRole.UserRole))
        self.config_store.save(self.config)
        self.current_excerpt = None
        self.refresh_excerpts()

    def _excerpt_selected(self, current: QListWidgetItem | None, previous=None) -> None:  # type: ignore[no-untyped-def]
        if not self.save_current_excerpt():
            with QSignalBlocker(self.excerpt_list):
                self.excerpt_list.setCurrentItem(previous)
            return
        if not current:
            self.current_excerpt = None
            self._clear_editor()
            return
        excerpt = self.database.get_excerpt(str(current.data(Qt.ItemDataRole.UserRole)))
        if excerpt:
            self.current_excerpt = excerpt
            self._load_editor(excerpt)
        can_reorder = not self.search_edit.text().strip()
        row = self.excerpt_list.currentRow()
        self.move_up_button.setEnabled(can_reorder and row > 0)
        self.move_down_button.setEnabled(
            can_reorder and row >= 0 and row < self.excerpt_list.count() - 1
        )

    def move_current_excerpt(self, offset: int) -> None:
        if not self.save_current_excerpt():
            return
        if self.search_edit.text().strip():
            self.notify("调整顺序", "请先清空搜索条件")
            return
        row = self.excerpt_list.currentRow()
        target = row + offset
        if row < 0 or target < 0 or target >= self.excerpt_list.count():
            return
        item = self.excerpt_list.takeItem(row)
        self.excerpt_list.insertItem(target, item)
        self.excerpt_list.setCurrentItem(item)
        self._persist_excerpt_order()

    def _persist_excerpt_order(self) -> None:
        if self.search_edit.text().strip() or not self.config.current_book_id:
            return
        excerpt_ids = [
            str(self.excerpt_list.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(self.excerpt_list.count())
        ]
        self.notes.reorder_excerpts(self.config.current_book_id, excerpt_ids)
        selected_id = self.current_excerpt.id if self.current_excerpt else ""
        if selected_id:
            self.current_excerpt = self.database.get_excerpt(selected_id)
        self.refresh_excerpts()
        if selected_id:
            self._select_excerpt(selected_id)

    def _select_excerpt(self, excerpt_id: str) -> None:
        for index in range(self.excerpt_list.count()):
            item = self.excerpt_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == excerpt_id:
                self.excerpt_list.setCurrentItem(item)
                return

    def open_excerpt_markdown(self, item: QListWidgetItem) -> None:
        excerpt = self.database.get_excerpt(
            str(item.data(Qt.ItemDataRole.UserRole))
        )
        if excerpt and Path(excerpt.markdown_path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(excerpt.markdown_path))

    def _load_editor(self, excerpt: Excerpt) -> None:
        self._set_editor_enabled(True)
        self.title_edit.setText(excerpt.title)
        self._set_content_editor(excerpt)
        self.summary_edit.setPlainText(excerpt.summary)
        self.keywords_edit.setText(", ".join(excerpt.keywords))
        self.tags_edit.set_available_tags(self.database.list_tags())
        self.tags_edit.setText(", ".join(excerpt.tags))
        self.questions_edit.setPlainText("\n".join(excerpt.questions))
        self.thoughts_edit.setPlainText(excerpt.thoughts)
        self._saved_editor_values = self._editor_values()
        source = excerpt.source_app
        if excerpt.source_window:
            source = f"{source} · {excerpt.source_window}" if source else excerpt.source_window
        source_details = [source or excerpt.source_type]
        if excerpt.source_chapter:
            source_details.append(excerpt.source_chapter)
        if excerpt.source_page:
            source_details.append(f"第 {excerpt.source_page} 页")
        self.source_label.setText(" · ".join(item for item in source_details if item))
        self.source_button.setVisible(
            bool(excerpt.source_path and Path(excerpt.source_path).exists())
        )
        self.related_list.clear()
        for related in self.database.related_excerpts(excerpt.id):
            item = QListWidgetItem(related.title)
            item.setData(Qt.ItemDataRole.UserRole, related.id)
            self.related_list.addItem(item)
        self._refresh_backlinks()
        self.image_button.setVisible(bool(excerpt.image_path))
        self.reocr_button.setVisible(bool(excerpt.image_path))
        preview_path = excerpt.figure_path or excerpt.image_path
        if preview_path and Path(preview_path).exists():
            pixmap = QPixmap(preview_path)
            self.media_preview.setPixmap(
                pixmap.scaled(
                    720,
                    160,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            self.media_preview.setToolTip(
                "点击放大识别到的图示" if excerpt.figure_path else "点击放大原始截图"
            )
            self.preview_image_path = preview_path
            self.media_preview.setVisible(True)
        else:
            self.media_preview.clear()
            self.preview_image_path = ""
            self.media_preview.setVisible(False)

    def _set_content_editor(self, excerpt: Excerpt) -> None:
        document = self.content_edit.document()
        document.setBaseUrl(QUrl.fromLocalFile(str(Path(excerpt.markdown_path).parent) + os.sep))
        if self._looks_like_markdown(excerpt.content):
            self.content_edit.setMarkdown(excerpt.content)
        else:
            self.content_edit.setPlainText(excerpt.content)
        self._content_source_markdown = excerpt.content
        self._content_baseline_html = document.toHtml()

    @staticmethod
    def _looks_like_markdown(content: str) -> bool:
        return any(
            marker in content
            for marker in ("![", "**", "__", "~~", "```", "](", "  \n")
        )

    def _toggle_char_format(self, attribute: str) -> None:
        cursor = self.content_edit.textCursor()
        fmt = self.content_edit.currentCharFormat()
        if attribute == "bold":
            enabled = fmt.fontWeight() < QFont.Weight.Bold
            fmt.setFontWeight(QFont.Weight.Bold if enabled else QFont.Weight.Normal)
        elif attribute == "italic":
            fmt.setFontItalic(not fmt.fontItalic())
        elif attribute == "underline":
            fmt.setFontUnderline(not fmt.fontUnderline())
        elif attribute == "strike":
            fmt.setFontStrikeOut(not fmt.fontStrikeOut())
        cursor.mergeCharFormat(fmt)
        self.content_edit.setCurrentCharFormat(fmt)
        self.content_edit.setFocus()

    def _toggle_bold(self) -> None:
        self._toggle_char_format("bold")

    def _toggle_italic(self) -> None:
        self._toggle_char_format("italic")

    def _toggle_underline(self) -> None:
        self._toggle_char_format("underline")

    def _toggle_strike(self) -> None:
        self._toggle_char_format("strike")

    def _insert_list(self, style: QTextListFormat.Style) -> None:
        cursor = self.content_edit.textCursor()
        list_format = QTextListFormat()
        list_format.setStyle(style)
        cursor.createList(list_format)
        self.content_edit.setFocus()

    def _insert_bullet_list(self) -> None:
        self._insert_list(QTextListFormat.Style.ListDisc)

    def _insert_numbered_list(self) -> None:
        self._insert_list(QTextListFormat.Style.ListDecimal)

    def _insert_content_link(self) -> None:
        cursor = self.content_edit.textCursor()
        selected = cursor.selectedText()
        text, accepted = QInputDialog.getText(self, "插入链接", "链接地址")
        if not accepted or not text.strip():
            return
        url = text.strip()
        if not selected:
            selected, accepted = QInputDialog.getText(self, "插入链接", "链接文字")
            if not accepted or not selected:
                return
            cursor.insertText(selected)
            cursor.movePosition(
                QTextCursor.MoveOperation.Left,
                QTextCursor.MoveMode.KeepAnchor,
                len(selected),
            )
        fmt = QTextCharFormat()
        fmt.setAnchor(True)
        fmt.setAnchorHref(url)
        fmt.setFontUnderline(True)
        cursor.mergeCharFormat(fmt)
        self.content_edit.setFocus()

    def _insert_content_image(self) -> None:
        if not self.current_excerpt:
            self.notify("插入图片", "请先选择一条摘录")
            return
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "选择要插入的图片",
            str(Path.home()),
            "图片 (*.png *.jpg *.jpeg *.gif *.webp *.bmp);;所有文件 (*)",
        )
        if not filename:
            return
        source = Path(filename)
        book = self.database.get_book(self.current_excerpt.book_id)
        if not book:
            self.notify("插入图片", "找不到当前书籍")
            return
        try:
            image = QImage(str(source))
            if image.isNull():
                raise OSError("无法读取图片")
            self._insert_content_image_data(image, source.stem, source.suffix)
        except OSError as exc:
            LOGGER.exception("插入图片失败")
            QMessageBox.warning(self, "插入图片失败", str(exc))

    def _paste_content_image(self) -> None:
        image = QApplication.clipboard().image()
        if image.isNull():
            self.notify("粘贴图片", "剪贴板中没有图片")
            return
        try:
            self._insert_content_image_data(image, "clipboard", ".png")
        except OSError as exc:
            LOGGER.exception("粘贴图片失败")
            QMessageBox.warning(self, "粘贴图片失败", str(exc))

    def _insert_content_image_data(
        self, image: QImage, stem: str, suffix: str
    ) -> None:
        if not self.current_excerpt:
            self.notify("插入图片", "请先选择一条摘录")
            return
        book = self.database.get_book(self.current_excerpt.book_id)
        if not book:
            raise OSError("找不到当前书籍")
        assets_dir = Path(book.directory) / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        normalized_suffix = suffix.lower() if suffix else ".png"
        if normalized_suffix not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}:
            normalized_suffix = ".png"
        target = assets_dir / (
            f"{uuid.uuid4().hex[:12]}-{safe_filename(stem)}{normalized_suffix}"
        )
        if not image.save(str(target)):
            raise OSError("无法保存图片到当前书籍")
        relative = Path(
            os.path.relpath(target, Path(self.current_excerpt.markdown_path).parent)
        ).as_posix()
        document = self.content_edit.document()
        document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(relative), image)
        document.addResource(
            QTextDocument.ResourceType.ImageResource,
            QUrl.fromLocalFile(str(target)),
            image,
        )
        image_format = QTextImageFormat()
        image_format.setName(relative)
        max_width, max_height = 640, 420
        width, height = image.width(), image.height()
        scale = min(max_width / max(width, 1), max_height / max(height, 1), 1.0)
        if scale < 1:
            image_format.setWidth(round(width * scale))
            image_format.setHeight(round(height * scale))
        self.content_edit.textCursor().insertImage(image_format)
        self.content_edit.setFocus()

    def _toggle_content_fullscreen(self) -> None:
        if self._content_fullscreen_dialog is not None:
            self._content_fullscreen_dialog.accept()
            return
        if not self.current_excerpt:
            self.notify("全屏编辑", "请先选择一条摘录")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("全屏编辑摘录")
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(12, 10, 12, 12)
        dialog_layout.setSpacing(6)
        dialog_layout.addWidget(self.content_tools_widget)
        dialog_layout.addWidget(self.content_edit, 1)
        self._content_fullscreen_dialog = dialog
        self.fullscreen_content_button.setText("退出全屏")
        self.fullscreen_content_button.setIcon(
            self._icon("fa5s.compress", "#344054")
        )
        dialog.showFullScreen()
        dialog.exec()

        dialog_layout.removeWidget(self.content_tools_widget)
        dialog_layout.removeWidget(self.content_edit)
        self.content_editor_layout.addWidget(self.content_tools_widget)
        self.content_editor_layout.addWidget(self.content_edit)
        self.fullscreen_content_button.setText("全屏")
        self.fullscreen_content_button.setIcon(self._icon("fa5s.expand", "#344054"))
        self._content_fullscreen_dialog = None
        self.content_edit.show()
        self.content_tools_widget.show()
        self.content_edit.setFocus()

    def _update_summary_label(self) -> None:
        text = self.summary_edit.toPlainText().strip()
        saved_hash = self.current_excerpt.ai_summary_hash if self.current_excerpt else ""
        generated = bool(saved_hash and saved_hash == content_hash(text))
        self.summary_label.setText("AI 一句话总结" if generated or not text else "一句话总结")
        self.summary_label.setToolTip(
            "这段总结由 AI 生成。" if generated else "仅在总结与 AI 生成的原文一致时标注 AI。"
        )

    def _refresh_backlinks(self) -> None:
        self.backlink_list.clear()
        if not self.current_excerpt:
            return
        topics = TopicService(Path(self.config.library_dir), self.database)
        for topic in topics.backlinks(self.current_excerpt):
            item = QListWidgetItem(topic.title)
            item.setData(Qt.ItemDataRole.UserRole, topic.path)
            self.backlink_list.addItem(item)

    def _clear_editor(self) -> None:
        self._saved_editor_values.clear()
        for editor in (self.content_edit, self.summary_edit, self.questions_edit, self.thoughts_edit):
            editor.clear()
        self.keywords_edit.clear()
        self.tags_edit.clear()
        self.title_edit.clear()
        self.source_label.clear()
        self.source_button.setVisible(False)
        self.related_list.clear()
        self.backlink_list.clear()
        self._content_source_markdown = ""
        self._content_baseline_html = ""
        self.media_preview.clear()
        self.preview_image_path = ""
        self.media_preview.setVisible(False)
        self.image_button.setVisible(False)
        self.reocr_button.setVisible(False)
        self._set_editor_enabled(False)

    def _set_editor_enabled(self, enabled: bool) -> None:
        for widget in (
            self.content_edit,
            self.title_edit,
            self.summary_edit,
            self.keywords_edit,
            self.tags_edit,
            self.questions_edit,
            self.thoughts_edit,
            self.bold_content_button,
            self.italic_content_button,
            self.underline_content_button,
            self.strike_content_button,
            self.bullet_content_button,
            self.number_content_button,
            self.link_content_button,
            self.image_content_button,
            self.paste_image_content_button,
            self.fullscreen_content_button,
            self.markdown_button,
            self.save_button,
        ):
            widget.setEnabled(enabled)

    def _editor_values(self) -> dict[str, str | list[str]]:
        return {
            "title": self.title_edit.text().strip(),
            "content": self._content_editor_value(),
            "summary": self.summary_edit.toPlainText().strip(),
            "keywords": parse_csv(self.keywords_edit.text()),
            "tags": parse_csv(self.tags_edit.text()),
            "questions": [
                line.strip().removeprefix("- ").strip()
                for line in self.questions_edit.toPlainText().splitlines()
                if line.strip()
            ],
            "thoughts": self.thoughts_edit.toPlainText().strip(),
        }

    def _content_editor_value(self) -> str:
        document = self.content_edit.document()
        current_html = document.toHtml()
        if self._content_baseline_html and current_html == self._content_baseline_html:
            return self._content_source_markdown
        plain = self.content_edit.toPlainText()
        if not self._document_has_rich_content():
            return plain
        return document.toMarkdown().strip()

    def _document_has_rich_content(self) -> bool:
        document = self.content_edit.document()
        block = document.begin()
        while block.isValid():
            if block.textList() is not None:
                return True
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.isValid():
                    fmt = fragment.charFormat()
                    if (
                        fmt.isImageFormat()
                        or fmt.fontWeight() >= QFont.Weight.Bold
                        or fmt.fontItalic()
                        or fmt.fontUnderline()
                        or fmt.fontStrikeOut()
                        or fmt.isAnchor()
                    ):
                        return True
                iterator += 1
            block = block.next()
        return False

    def save_current_excerpt(self, *, automatic: bool = False, manual: bool = False) -> bool:
        if not self.current_excerpt:
            return True
        values = self._editor_values()
        changes = {
            key: value for key, value in values.items()
            if value != self._saved_editor_values.get(key)
        }
        if not changes:
            if manual:
                self.statusBar().showMessage("已保存", 3000)
            return True
        try:
            # 只合并编辑过的字段，避免覆盖批量标签等操作写入的最新数据。
            latest = self.database.get_excerpt(self.current_excerpt.id)
            if not latest:
                raise ValueError("找不到当前摘录，请先复制并保留修改内容。")
            excerpt = self.notes.update_excerpt(replace(latest, **changes))
        except Exception as exc:
            if automatic:
                self.statusBar().showMessage(f"自动保存失败，将重试：{exc}", 5000)
            else:
                QMessageBox.warning(self, "保存失败", str(exc))
            return False
        self.current_excerpt = excerpt
        self._saved_editor_values = values
        self._content_source_markdown = str(values["content"])
        self._content_baseline_html = self.content_edit.document().toHtml()
        # 不重建列表或编辑区，保留输入光标、多选和滚动位置。
        for row in range(self.excerpt_list.count()):
            item = self.excerpt_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == excerpt.id:
                self._update_excerpt_item(item, excerpt)
                break
        self.statusBar().showMessage("已自动保存" if automatic else "已保存", 3000)
        return True

    def _save_clipboard_text(self, text: str, source: WindowSource) -> None:
        if QApplication.activeWindow() is not None:
            return
        if not self._has_current_book("剪贴板摘录"):
            return
        similar = self.database.find_similar_excerpts(
            text, self.config.current_book_id
        )
        try:
            excerpt = self.notes.add_excerpt(
                self.config.current_book_id,
                text,
                source_type="clipboard",
                source_app=source.app,
                source_window=source.title,
            )
        except DuplicateExcerptError:
            self.notify("已忽略重复摘录", "当前书籍中已存在相同内容")
            return
        except Exception as exc:
            LOGGER.exception("保存剪贴板摘录失败")
            self.notify("摘录保存失败", str(exc))
            return
        if self.isVisible():
            self.refresh_excerpts()
        self.notify("摘录已保存", excerpt.content[:80])
        if similar:
            self.notify("发现相似摘录", f"可能与“{similar[0][0].title}”重复")

    def start_capture(self) -> None:
        if not self._has_current_book("截图 OCR"):
            return
        if self.capture_overlay:
            return
        if sys.platform == "darwin":
            import Quartz

            if not (Quartz.CGPreflightScreenCaptureAccess() or Quartz.CGRequestScreenCaptureAccess()):
                QMessageBox.information(
                    self, "截图权限",
                    "请在“系统设置 → 隐私与安全性 → 屏幕与系统音频录制”中允许读书笔记"
                    "或启动它的终端录制屏幕，然后退出并重新打开程序。",
                )
                return
        self.capture_overlay = CaptureOverlay()
        if self.capture_overlay.background.isNull():
            self.capture_overlay.deleteLater()
            self.capture_overlay = None
            QMessageBox.warning(self, "截图失败", "未能获取屏幕图像，请检查屏幕录制权限。")
            return
        self.capture_overlay.captured.connect(self._capture_ready)
        self.capture_overlay.cancelled.connect(self._capture_cancelled)
        self.capture_overlay.destroyed.connect(lambda: setattr(self, "capture_overlay", None))
        self.capture_overlay.start()

    def _capture_cancelled(self) -> None:
        self.capture_overlay = None

    def _capture_ready(self, image: QImage) -> None:
        self.capture_overlay = None
        temp_dir = Path(self.config.library_dir) / ".reader" / "tmp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        temp_path = temp_dir / f"capture-{os.getpid()}-{id(image)}.png"
        if not image.save(str(temp_path), "PNG"):
            self.notify("截图失败", "无法写入临时图片")
            return
        self.statusBar().showMessage("正在识别截图...")
        service = OcrService(self.config.ocr_provider, self.config.ocr_model_dir)
        worker = FunctionWorker(lambda: service.recognize(temp_path))
        worker.signals.succeeded.connect(
            lambda result: self._ocr_ready(image, temp_path, result, None, True)
        )
        worker.signals.failed.connect(
            lambda error: self._review_ocr(
                image, temp_path, "", error, None, None, True
            )
        )
        self._start_worker(worker)

    def reocr_current(self) -> None:
        excerpt = self.current_excerpt
        if not excerpt or not excerpt.image_path or not Path(excerpt.image_path).exists():
            self.notify("重新 OCR", "当前摘录没有可用的原始截图")
            return
        image_path = Path(excerpt.image_path)
        image = QImage(str(image_path))
        if image.isNull():
            self.notify("重新 OCR", "无法读取原始截图")
            return
        self.reocr_button.setEnabled(False)
        self.statusBar().showMessage("正在重新识别截图...")
        service = OcrService(self.config.ocr_provider, self.config.ocr_model_dir)
        worker = FunctionWorker(lambda: service.recognize(image_path))
        worker.signals.succeeded.connect(
            lambda result: self._ocr_ready(
                image, image_path, result, excerpt.id, False
            )
        )
        worker.signals.failed.connect(
            lambda error: self._review_ocr(
                image, image_path, "", error, None, excerpt.id, False
            )
        )
        self._start_worker(worker)

    def _ocr_ready(
        self,
        image: QImage,
        source_path: Path,
        result: object,
        existing_excerpt_id: str | None,
        delete_source: bool,
    ) -> None:
        if not isinstance(result, OcrResult):
            self._review_ocr(
                image,
                source_path,
                "",
                "OCR 返回格式不正确",
                None,
                existing_excerpt_id,
                delete_source,
            )
            return
        self._review_ocr(
            image,
            source_path,
            result.text,
            "",
            result.figure_rect,
            existing_excerpt_id,
            delete_source,
        )

    def _review_ocr(
        self,
        image: QImage,
        source_path: Path,
        text: str,
        error: str,
        figure_rect: tuple[int, int, int, int] | None,
        existing_excerpt_id: str | None,
        delete_source: bool,
    ) -> None:
        self.statusBar().clearMessage()
        self.reocr_button.setEnabled(True)
        dialog = OcrReviewDialog(image, text, error, figure_rect, self)
        figure_temp_path: Path | None = None
        if dialog.exec() == QDialog.DialogCode.Accepted and self.save_current_excerpt():
            try:
                if figure_rect and dialog.keep_figure():
                    temp_dir = Path(self.config.library_dir) / ".reader" / "tmp"
                    temp_dir.mkdir(parents=True, exist_ok=True)
                    figure_temp_path = temp_dir / f"figure-{os.getpid()}-{id(image)}.png"
                    figure_image = image.copy(QRect(*figure_rect))
                    if not figure_image.save(str(figure_temp_path), "PNG"):
                        raise OSError("无法保存识别到的图示")
                if existing_excerpt_id:
                    excerpt = self.notes.update_ocr_excerpt(
                        existing_excerpt_id,
                        dialog.text(),
                        figure_temp_path,
                    )
                else:
                    excerpt = self.notes.add_excerpt(
                        self.config.current_book_id,
                        dialog.text(),
                        source_type="screenshot",
                        image_source=source_path,
                        figure_source=figure_temp_path,
                    )
            except DuplicateExcerptError as exc:
                self.notify("未保存", str(exc))
            except Exception as exc:
                LOGGER.exception("保存 OCR 摘录失败")
                QMessageBox.warning(self, "保存失败", str(exc))
            else:
                self.refresh_excerpts(focus=excerpt)
                self.notify("截图摘录已保存", excerpt.content[:80])
        if delete_source:
            source_path.unlink(missing_ok=True)
        if figure_temp_path:
            figure_temp_path.unlink(missing_ok=True)

    def generate_ai(self) -> None:
        if not self.current_excerpt:
            self.notify("AI 总结", "请先选择一条摘录")
            return
        if not self.save_current_excerpt():
            return
        excerpt_id = self.current_excerpt.id
        content = self.current_excerpt.content
        self.ai_action.setEnabled(False)
        self.statusBar().showMessage("正在生成 AI 总结...")
        service = AiService(self.config)
        worker = FunctionWorker(lambda: service.summarize(content))
        worker.signals.succeeded.connect(
            lambda result: self._ai_ready(excerpt_id, result)
        )
        worker.signals.failed.connect(self._ai_failed)
        self._start_worker(worker)

    def _ai_ready(self, excerpt_id: str, result: object) -> None:
        self.ai_action.setEnabled(True)
        self.statusBar().clearMessage()
        if not isinstance(result, AiResult):
            self._ai_failed("AI 返回了无法识别的结果")
            return
        if not self.save_current_excerpt():
            return
        excerpt = self.database.get_excerpt(excerpt_id)
        if not excerpt:
            return
        excerpt.title = result.title or excerpt.title
        excerpt.set_ai_summary(result.summary)
        excerpt.keywords = result.keywords
        excerpt.tags = list(dict.fromkeys([*excerpt.tags, *result.tags]))
        excerpt.questions = result.questions
        self.notes.update_excerpt(excerpt)
        if self.current_excerpt and self.current_excerpt.id == excerpt_id:
            self.current_excerpt = excerpt
            self._load_editor(excerpt)
        self.refresh_excerpts()
        self._select_excerpt(excerpt_id)
        self.notify("AI 总结已生成", result.summary)

    def _ai_failed(self, error: str) -> None:
        self.ai_action.setEnabled(True)
        self.statusBar().clearMessage()
        QMessageBox.warning(self, "AI 总结失败", error)

    def _start_worker(self, worker: FunctionWorker | ProgressWorker) -> None:
        self._workers.add(worker)
        worker.signals.succeeded.connect(lambda _result, item=worker: self._workers.discard(item))
        worker.signals.failed.connect(lambda _error, item=worker: self._workers.discard(item))
        self.thread_pool.start(worker)

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        old_library = self.config.library_dir
        old_capture_enabled = self.config.capture_server_enabled
        old_capture_port = self.config.capture_server_port
        self.config = dialog.config()
        if self.config.library_dir != old_library:
            self.config.library_initialized = False
            self.config.current_book_id = ""
        self.config_store.save(self.config)
        self.clipboard_service.update_config(self.config)
        self.pause_action.blockSignals(True)
        self.pause_action.setChecked(not self.config.clipboard_enabled)
        self.pause_action.setText(
            "恢复监听" if not self.config.clipboard_enabled else "暂停监听"
        )
        self.pause_action.setIcon(
            self._icon(
                "fa5s.play-circle"
                if not self.config.clipboard_enabled
                else "fa5s.pause-circle",
                "#b54708",
            )
        )
        self.pause_action.setToolTip(
            "恢复剪贴板监听" if not self.config.clipboard_enabled else "暂停剪贴板监听"
        )
        self.pause_action.blockSignals(False)
        self.hotkey_service.start(self.config.capture_hotkey)
        if (
            old_capture_enabled != self.config.capture_server_enabled
            or old_capture_port != self.config.capture_server_port
        ):
            self.web_capture.stop()
            self.web_capture = WebCaptureService(
                self.database, self.config.capture_server_port
            )
            if self.config.capture_server_enabled:
                try:
                    self.web_capture.start()
                except OSError as exc:
                    QMessageBox.warning(self, "网页剪藏", f"本地服务启动失败：{exc}")
        if self.config.library_dir != old_library:
            QMessageBox.information(self, "笔记目录", "笔记目录将在下次启动时生效。")

    def rebuild_index(self) -> None:
        if not self.save_current_excerpt():
            return
        answer = QMessageBox.question(
            self,
            "重建索引",
            "将重新扫描全部书籍和 Markdown 文件。笔记文件不会被修改，是否继续？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            book_count, excerpt_count = self.notes.rebuild_index()
        except Exception as exc:
            LOGGER.exception("重建索引失败")
            QMessageBox.warning(self, "重建失败", str(exc))
            return
        books = self.database.list_books(include_archived=True)
        if not self.database.get_book(self.config.current_book_id):
            self.config.current_book_id = books[0].id if books else ""
            self.config_store.save(self.config)
        self.current_excerpt = None
        self.refresh_books()
        QMessageBox.information(
            self,
            "重建完成",
            f"已索引 {book_count} 本书、{excerpt_count} 条摘录。",
        )

    def selected_excerpt_ids(self) -> list[str]:
        items = self.excerpt_list.selectedItems()
        if not items and self.excerpt_list.currentItem():
            items = [self.excerpt_list.currentItem()]
        return [str(item.data(Qt.ItemDataRole.UserRole)) for item in items]

    def open_reader(self) -> None:
        if not self._has_current_book("内置阅读") or not self.save_current_excerpt():
            return
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "打开 PDF 或 EPUB",
            str(Path.home()),
            "电子书 (*.pdf *.epub)",
        )
        if not filename:
            return

        def save_excerpt(
            text: str, page: int, chapter: str, image_path: Path | None
        ) -> None:
            try:
                excerpt = self.notes.add_document_excerpt(
                    self.config.current_book_id,
                    text,
                    Path(filename),
                    page=page,
                    chapter=chapter,
                    image_source=image_path,
                )
            except (ValueError, DuplicateExcerptError) as exc:
                QMessageBox.warning(self, "保存摘录失败", str(exc))
                return
            self.refresh_excerpts(focus=excerpt)
            self.statusBar().showMessage("已从阅读器保存摘录", 4000)

        try:
            ReaderDialog(
                Path(filename),
                ReaderService(self.database),
                OcrService(self.config.ocr_provider, self.config.ocr_model_dir),
                save_excerpt,
                self,
            ).exec()
        except Exception as exc:
            LOGGER.exception("打开内置阅读器失败")
            QMessageBox.warning(self, "打开失败", str(exc))

    def open_review(self) -> None:
        book_id = self.config.current_book_id if self.config.current_book_id else None
        ReviewDialog(
            ReviewService(self.database),
            self.database,
            book_id,
            self.config.review_daily_goal,
            self,
        ).exec()

    def open_tasks(self) -> None:
        TaskManagerDialog(self.task_service, self).exec()

    def _check_task_reminders(self) -> None:
        try:
            due = self.task_service.due_reminders()
        except Exception:
            LOGGER.exception("检查任务提醒失败")
            return
        if not due:
            return
        if len(due) == 1:
            task = due[0]
            self.notify("任务提醒", task.notes or task.title)
            return
        titles = "、".join(task.title for task in due[:5])
        suffix = f"等 {len(due)} 项" if len(due) > 5 else ""
        self.notify("任务提醒", f"{titles}{suffix}")

    def open_book_ai(self) -> None:
        books = self.database.list_books(include_archived=False)
        if not books:
            QMessageBox.information(self, "书籍 AI", "当前没有可分析的书籍。")
            return
        dialog = BookAiDialog(books, self.config.current_book_id, self)
        self._book_ai_dialog = dialog
        dialog.run_requested.connect(self._run_book_ai)
        dialog.save_requested.connect(self._save_ai_topic)
        dialog.citation_activated.connect(self._open_ai_citation)
        dialog.set_history(
            self.database.list_ai_conversations(),
            self.database.list_ai_answer_versions(limit=80),
        )
        dialog.exec()
        self._book_ai_dialog = None

    def _run_book_ai(
        self, question: str, book_ids: list[str], summary: bool, parent_id: str = ""
    ) -> None:
        excerpts = [
            excerpt
            for book_id in book_ids
            for excerpt in self.database.list_excerpts(book_id, limit=1500)
        ]
        if not excerpts:
            if self._book_ai_dialog:
                self._book_ai_dialog.set_error("所选书籍没有摘录")
            return

        service = AiService(self.config)
        prompt = (
            "请综合这些摘录，概括核心观点、观点之间的关系、可执行启示，并指出可能的矛盾或空白。"
            if summary
            else question
        )
        parent = self.database.get_ai_answer_version(parent_id) if parent_id else None
        if parent and not summary:
            prompt = (
                "请基于上一轮问答继续追问，但回答仍只能依据本次给定摘录上下文。\n\n"
                f"上一轮问题：{parent.question}\n\n上一轮回答：{parent.answer}\n\n"
                f"本轮问题：{question}"
            )
        selected = service.prepare_context(prompt, excerpts, summary=summary)
        if self._book_ai_dialog:
            self._book_ai_dialog.set_context_info(
                len(selected), len(excerpts), sum(len(item.content) for item in selected)
            )
        self._pending_book_ai = {
            "question": question or "综合总结",
            "book_ids": book_ids,
            "summary": summary,
            "parent_id": parent.id if parent else "",
            "conversation_id": parent.conversation_id if parent else self._ai_conversation_id(book_ids),
        }

        worker = ProgressWorker(
            lambda progress: service.ask_stream(prompt, selected, progress)
        )
        worker.signals.progress.connect(
            lambda text: self._book_ai_dialog.set_stream_text(text)
            if self._book_ai_dialog
            else None
        )
        worker.signals.succeeded.connect(self._book_ai_ready)
        worker.signals.failed.connect(self._book_ai_failed)
        self._start_worker(worker)

    def _book_ai_ready(self, value: object) -> None:
        if isinstance(value, AiAnswer) and self._book_ai_dialog:
            self._book_ai_dialog.set_result(value, self.database)
            version = self._save_ai_history(value)
            if version:
                self._book_ai_dialog.parent_answer_id = version.id
                self._book_ai_dialog.set_history(
                    self.database.list_ai_conversations(),
                    self.database.list_ai_answer_versions(limit=80),
                )

    def _book_ai_failed(self, error: str) -> None:
        if self._book_ai_dialog:
            self._book_ai_dialog.set_error(error)

    def _save_ai_topic(self, value: object) -> None:
        if not isinstance(value, AiAnswer):
            return
        try:
            topic = TopicService(
                Path(self.config.library_dir), self.database
            ).create_generated(value.title, value.answer, value.citations)
            self._refresh_backlinks()
            QDesktopServices.openUrl(QUrl.fromLocalFile(topic.path))
        except Exception as exc:
            QMessageBox.warning(self, "保存专题失败", str(exc))

    def _open_ai_citation(self, excerpt_id: str) -> None:
        if not self.save_current_excerpt():
            return
        excerpt = self.database.get_excerpt(excerpt_id)
        if not excerpt:
            return
        if self._book_ai_dialog:
            self._book_ai_dialog.accept()
        self.config.current_book_id = excerpt.book_id
        self.config_store.save(self.config)
        self.refresh_books(focus=excerpt)

    def _save_ai_history(self, value: AiAnswer) -> AiAnswerVersion | None:
        pending = getattr(self, "_pending_book_ai", {})
        book_ids = [str(item) for item in pending.get("book_ids", [])]
        if not book_ids:
            return None
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        conversation_id = str(
            pending.get("conversation_id") or self._ai_conversation_id(book_ids)
        )
        title = value.title or str(pending.get("question", "AI 问答"))[:30]
        conversation = AiConversation(
            id=conversation_id,
            title=title,
            book_ids=book_ids,
            created_at=now,
            updated_at=now,
        )
        version = AiAnswerVersion(
            id=str(uuid.uuid4()),
            conversation_id=conversation_id,
            question=str(pending.get("question", "综合总结")),
            answer=value.answer,
            citations=value.citations,
            keywords=value.keywords,
            model=self.config.ai_model,
            prompt_tokens=value.prompt_tokens,
            completion_tokens=value.completion_tokens,
            estimated_cost=value.estimated_cost,
            version=self.database.next_ai_answer_version(conversation_id),
            parent_id=str(pending.get("parent_id", "")),
            created_at=now,
        )
        try:
            self.database.upsert_ai_conversation(conversation)
            self.database.add_ai_answer_version(version)
        except Exception:
            LOGGER.exception("保存 AI 问答历史失败")
            return None
        return version

    @staticmethod
    def _ai_conversation_id(book_ids: list[str]) -> str:
        raw = ",".join(sorted(book_ids)).encode("utf-8")
        return "books-" + hashlib.sha1(raw).hexdigest()[:16]

    def generate_reading_card(self) -> None:
        if not self._has_current_book("生成读书卡片"):
            return
        book = self.database.get_book(self.config.current_book_id)
        if not book:
            return
        excerpts = self.database.list_excerpts(book.id, limit=5000)
        if not excerpts:
            QMessageBox.information(self, "生成读书卡片", "当前书籍还没有摘录。")
            return
        service = AiService(self.config)
        selected = service.prepare_context(book.title, excerpts, summary=True, limit=120)
        self.reading_card_action.setEnabled(False)
        self.statusBar().showMessage(f"正在生成《{book.title}》读书卡片...")
        worker = FunctionWorker(lambda: service.reading_card(book.title, selected))
        worker.signals.succeeded.connect(
            lambda value, item_ids=[item.id for item in selected]: self._reading_card_ready(
                value, item_ids
            )
        )
        worker.signals.failed.connect(self._reading_card_failed)
        self._start_worker(worker)

    def _reading_card_ready(self, value: object, fallback_ids: list[str]) -> None:
        self.reading_card_action.setEnabled(True)
        self.statusBar().clearMessage()
        if not isinstance(value, AiAnswer):
            self._reading_card_failed("AI 返回格式不正确")
            return
        excerpt_ids = value.citations or fallback_ids[:12]
        try:
            topic = TopicService(
                Path(self.config.library_dir), self.database
            ).create_generated(value.title or "AI 读书卡片", value.answer, excerpt_ids)
            self._refresh_backlinks()
            QDesktopServices.openUrl(QUrl.fromLocalFile(topic.path))
        except Exception as exc:
            QMessageBox.warning(self, "生成读书卡片失败", str(exc))
            return
        self.notify("读书卡片已生成", value.title)

    def _reading_card_failed(self, error: str) -> None:
        self.reading_card_action.setEnabled(True)
        self.statusBar().clearMessage()
        QMessageBox.warning(self, "生成读书卡片失败", error)

    def generate_review_cards(self) -> None:
        if not self._has_current_book("生成复习卡"):
            return
        selected_ids = self.selected_excerpt_ids()
        if len(selected_ids) > 1:
            excerpts = [
                item
                for excerpt_id in selected_ids
                if (item := self.database.get_excerpt(excerpt_id)) is not None
            ]
        else:
            excerpts = self.database.list_excerpts(self.config.current_book_id, limit=5000)
        if not excerpts:
            QMessageBox.information(self, "生成复习卡", "当前范围没有可用摘录。")
            return
        count, accepted = QInputDialog.getInt(
            self,
            "生成复习卡",
            "生成卡片数量",
            min(8, max(1, len(excerpts))),
            1,
            30,
        )
        if not accepted:
            return
        service = AiService(self.config)
        selected = service.prepare_context("生成复习问答卡", excerpts, limit=80)
        self.review_cards_action.setEnabled(False)
        self.statusBar().showMessage(f"正在生成 {count} 张复习问答卡...")
        worker = FunctionWorker(lambda: service.review_cards(selected, count))
        worker.signals.succeeded.connect(self._review_cards_ready)
        worker.signals.failed.connect(self._review_cards_failed)
        self._start_worker(worker)

    def _review_cards_ready(self, value: object) -> None:
        self.review_cards_action.setEnabled(True)
        self.statusBar().clearMessage()
        if not isinstance(value, list) or not all(
            isinstance(item, AiReviewCard) for item in value
        ):
            self._review_cards_failed("AI 返回格式不正确")
            return
        created: list[str] = []
        skipped = 0
        for card in value:
            source = self.database.get_excerpt(card.excerpt_id) if card.excerpt_id else None
            source_line = (
                f"\n\n依据摘录：[[excerpt:{source.id}|{source.title}]]"
                if source
                else ""
            )
            content = f"问题：{card.question}\n\n答案：{card.answer}{source_line}"
            try:
                excerpt = self.notes.add_excerpt(
                    self.config.current_book_id,
                    content,
                    source_type="ai_review_card",
                    source_app="AI 复习卡",
                    tags=list(
                        dict.fromkeys(
                            ["AI问答卡", f"难度-{card.difficulty}", *card.tags]
                        )
                    ),
                )
            except DuplicateExcerptError:
                skipped += 1
                continue
            excerpt.title = card.question[:60]
            excerpt.set_ai_summary(card.answer)
            excerpt.questions = [card.question]
            excerpt.keywords = card.tags
            self.notes.update_excerpt(excerpt)
            created.append(excerpt.id)
        reviews = ReviewService(self.database)
        reviews.ensure_cards(self.config.current_book_id)
        reviews.set_deck(created, "AI 问答卡")
        self.refresh_excerpts()
        QMessageBox.information(
            self,
            "生成复习卡",
            f"已生成 {len(created)} 张复习卡，跳过重复 {skipped} 张。",
        )

    def _review_cards_failed(self, error: str) -> None:
        self.review_cards_action.setEnabled(True)
        self.statusBar().clearMessage()
        QMessageBox.warning(self, "生成复习卡失败", error)

    def open_capture_inbox(self) -> None:
        if not self.save_current_excerpt():
            return
        captures = self.database.list_captures()
        if not captures:
            QMessageBox.information(
                self,
                "剪藏收件箱",
                f"收件箱为空。浏览器剪藏地址：http://127.0.0.1:{self.config.capture_server_port}/capture",
            )
            return
        books = self.database.list_books(include_archived=False)
        if not books:
            QMessageBox.information(self, "剪藏收件箱", "请先新建一本书。")
            return
        dialog = CaptureInboxDialog(captures, books, self)
        dialog.action_requested.connect(
            lambda action: self._handle_capture_action(dialog, action)
        )
        dialog.exec()
        dialog.deleteLater()

    def _handle_capture_action(self, dialog: CaptureInboxDialog, action: str) -> None:
        capture = dialog.selected_capture()
        if not capture:
            return
        if action == "delete":
            try:
                self.web_capture.delete(capture.id)
            except Exception as exc:
                QMessageBox.warning(dialog, "剪藏删除失败", str(exc))
                return
            dialog.remove_selected()
            return
        if action == "snapshot":
            if capture.snapshot_path and Path(capture.snapshot_path).exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(capture.snapshot_path))
            else:
                QMessageBox.information(dialog, "网页快照", "这条剪藏没有保存网页快照。")
            return
        if action != "import":
            return
        try:
            excerpt = self.notes.add_web_excerpt(
                dialog.selected_book_id(),
                capture.content,
                title=capture.title,
                url=capture.url,
                tags=capture.tags,
                snapshot_source=Path(capture.snapshot_path)
                if capture.snapshot_path
                else None,
            )
            self.database.update_capture_status(capture.id, "imported")
            dialog.remove_selected()
            self.config.current_book_id = excerpt.book_id
            self.config_store.save(self.config)
            self.refresh_books(focus=excerpt)
        except Exception as exc:
            QMessageBox.warning(dialog, "剪藏导入失败", str(exc))

    def export_multiple_formats(self) -> None:
        books = self.database.list_books(include_archived=False)
        if not books:
            QMessageBox.information(self, "多格式导出", "请先选择一本书。")
            return
        if not self.save_current_excerpt():
            return
        dialog = MultiFormatExportDialog(books, self.config.current_book_id, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            targets = MultiFormatExportService(self.database).export_books(
                dialog.selected_book_ids(),
                dialog.target(),
                dialog.format_name(),
                template=dialog.template_name(),
                incremental=dialog.incremental(),
            )
            QMessageBox.information(
                self,
                "导出完成",
                f"已导出 {len(dialog.selected_book_ids())} 本书、{len(targets)} 个目标。\n"
                f"目录：{dialog.target()}",
            )
        except Exception as exc:
            LOGGER.exception("多格式导出失败")
            QMessageBox.warning(self, "导出失败", str(exc))

    def export_with_template(self) -> None:
        books = self.database.list_books(include_archived=False)
        if not books:
            QMessageBox.information(self, "模板导出", "请先选择一本书。")
            return
        if not self.save_current_excerpt():
            return
        template_path = Path(self.config.library_dir) / ".reader" / "export-template.md"
        initial = (
            template_path.read_text(encoding="utf-8")
            if template_path.exists()
            else ""
        )
        dialog = TemplateExportDialog(books, self.config.current_book_id, initial, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            template_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = template_path.with_suffix(".tmp")
            temporary.write_text(dialog.template_text(), encoding="utf-8")
            temporary.replace(template_path)
            target = MultiFormatExportService(self.database).export_book_template(
                dialog.selected_book_id(), dialog.target(), dialog.template_text()
            )
            QMessageBox.information(self, "模板导出完成", f"已导出到：{target}")
        except Exception as exc:
            LOGGER.exception("模板导出失败")
            QMessageBox.warning(self, "模板导出失败", str(exc))

    def import_document(self) -> None:
        if not self._has_current_book("导入文档"):
            return
        if not self.save_current_excerpt():
            return
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "导入 PDF 或 EPUB",
            str(Path.home()),
            "电子书 (*.pdf *.epub)",
        )
        if not filename:
            return
        try:
            document = DocumentImportService().inspect(Path(filename))
        except Exception as exc:
            LOGGER.exception("文档读取失败")
            QMessageBox.warning(self, "文档读取失败", str(exc))
            return
        if not document.units:
            QMessageBox.information(self, "导入文档", "文档中没有可提取的正文。")
            return
        dialog = DocumentImportDialog(document, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        unit = dialog.unit()
        text = dialog.selected_text()
        similar = self.database.find_similar_excerpts(
            text, self.config.current_book_id
        )
        if similar:
            answer = QMessageBox.question(
                self,
                "发现相似摘录",
                f"与“{similar[0][0].title}”相似度较高，仍然导入吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            excerpt = self.notes.add_document_excerpt(
                self.config.current_book_id,
                text,
                document.path,
                page=unit.page,
                chapter=unit.chapter,
            )
        except (ValueError, DuplicateExcerptError) as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.refresh_excerpts(focus=excerpt)

    def show_history(self) -> None:
        excerpt = self.current_excerpt
        if not excerpt:
            QMessageBox.information(self, "版本历史", "请先选择一条摘录。")
            return
        if not self.save_current_excerpt():
            return
        excerpt = self.database.get_excerpt(excerpt.id) or excerpt
        versions = self.notes.history.list_versions(excerpt.id)
        if not versions:
            QMessageBox.information(self, "版本历史", "当前摘录还没有历史版本。")
            return
        dialog = HistoryDialog(versions, Path(excerpt.markdown_path), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected = dialog.selected_path()
        if not selected:
            return
        self.notes.history.restore(
            excerpt.id, selected, Path(excerpt.markdown_path)
        )
        self.notes.rebuild_index()
        self.current_excerpt = None
        self.refresh_books()
        self._select_excerpt(excerpt.id)

    def show_trash(self) -> None:
        if not self.save_current_excerpt():
            return
        dialog = TrashDialog(self.notes.trash.list_entries(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        entry = dialog.selected_entry()
        try:
            if dialog.action == "restore" and entry:
                self.notes.trash.restore(entry.id)
            elif dialog.action == "delete" and entry:
                answer = QMessageBox.warning(
                    self,
                    "永久删除",
                    f"确定永久删除“{entry.title}”吗？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                self.notes.trash.permanently_delete(entry.id)
            elif dialog.action == "empty":
                answer = QMessageBox.warning(
                    self,
                    "清空回收站",
                    "确定清空应用回收站吗？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                self.notes.trash.empty()
        except Exception as exc:
            LOGGER.exception("回收站操作失败")
            QMessageBox.warning(self, "回收站操作失败", str(exc))
            return
        self.notes.rebuild_index()
        self.current_excerpt = None
        self.refresh_books()

    def manage_tags(self) -> None:
        if not self.save_current_excerpt():
            return
        tags = self.database.list_tags()
        if not tags:
            QMessageBox.information(self, "标签管理", "当前书库还没有标签。")
            return
        dialog = TagManagerDialog(tags, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        operation, source, target = dialog.values()
        service = OrganizeService(self.notes, self.database)
        try:
            changed = (
                service.rename_tag(source, target)
                if operation == "rename"
                else service.delete_tag(source)
            )
        except Exception as exc:
            QMessageBox.warning(self, "标签操作失败", str(exc))
            return
        self.refresh_books()
        self.statusBar().showMessage(f"已更新 {changed} 个条目", 4000)

    def batch_add_tags(self) -> None:
        self._batch_tags(remove=False)

    def batch_remove_tags(self) -> None:
        self._batch_tags(remove=True)

    def _batch_tags(self, remove: bool) -> None:
        excerpt_ids = self.selected_excerpt_ids()
        if not excerpt_ids:
            return
        if not self.save_current_excerpt():
            return
        value, accepted = QInputDialog.getText(
            self,
            "批量移除标签" if remove else "批量添加标签",
            "标签（逗号分隔）",
        )
        if not accepted or not value.strip():
            return
        tags = parse_csv(value)
        service = OrganizeService(self.notes, self.database)
        changed = (
            service.remove_tags(excerpt_ids, tags)
            if remove
            else service.add_tags(excerpt_ids, tags)
        )
        self.refresh_excerpts()
        self.statusBar().showMessage(f"已更新 {changed} 条摘录", 4000)

    def batch_move(self) -> None:
        excerpt_ids = self.selected_excerpt_ids()
        books = self.database.list_books(include_archived=True)
        choices = {
            (
                f"{book.title} ({book.author}) [{book.id[:6]}]"
                if book.author
                else f"{book.title} [{book.id[:6]}]"
            ): book.id
            for book in books
        }
        if not excerpt_ids or not choices:
            return
        if not self.save_current_excerpt():
            return
        selected, accepted = QInputDialog.getItem(
            self, "批量移动", "目标书籍", list(choices), 0, False
        )
        if not accepted:
            return
        try:
            moved = self.notes.move_excerpts(excerpt_ids, choices[selected])
        except Exception as exc:
            LOGGER.exception("批量移动失败")
            QMessageBox.warning(self, "批量移动失败", str(exc))
            return
        self.config.current_book_id = choices[selected]
        self.config_store.save(self.config)
        self.current_excerpt = None
        self.refresh_books()
        self.statusBar().showMessage(f"已移动 {moved} 条摘录", 4000)

    def batch_delete(self) -> None:
        excerpt_ids = self.selected_excerpt_ids()
        if not excerpt_ids:
            return
        if not self.save_current_excerpt():
            return
        answer = QMessageBox.warning(
            self,
            "批量删除",
            f"确定将 {len(excerpt_ids)} 条摘录移入应用回收站吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        for excerpt_id in excerpt_ids:
            if self.database.get_excerpt(excerpt_id):
                self.notes.delete_excerpt(excerpt_id)
        self.current_excerpt = None
        self.refresh_excerpts()

    def batch_export(self) -> None:
        excerpt_ids = self.selected_excerpt_ids()
        if not excerpt_ids:
            return
        if not self.save_current_excerpt():
            return
        filename, _filter = QFileDialog.getSaveFileName(
            self,
            "批量导出摘录",
            str(Path(self.config.library_dir) / "exports" / "selected.readerpack"),
            "ReaderPack (*.readerpack)",
        )
        if not filename:
            return
        preview = ReaderPackService(self.notes, self.database).export_package(
            Path(filename), excerpt_ids=excerpt_ids, scope="excerpts"
        )
        QMessageBox.information(
            self, "导出完成", f"已导出 {preview.excerpt_count} 条摘录。"
        )

    def batch_ai(self) -> None:
        excerpt_ids = self.selected_excerpt_ids()
        if not self.save_current_excerpt():
            return
        excerpts = [
            item
            for excerpt_id in excerpt_ids
            if (item := self.database.get_excerpt(excerpt_id)) is not None
        ]
        if not excerpts:
            return
        self.batch_ai_action.setEnabled(False)
        self.statusBar().showMessage(f"正在总结 {len(excerpts)} 条摘录...")

        def summarize_all() -> list[tuple[str, object]]:
            service = AiService(self.config)
            return [(item.id, service.summarize(item.content)) for item in excerpts]

        worker = FunctionWorker(summarize_all)
        worker.signals.succeeded.connect(self._batch_ai_ready)
        worker.signals.failed.connect(self._batch_ai_failed)
        self._start_worker(worker)

    def _batch_ai_ready(self, value: object) -> None:
        self.batch_ai_action.setEnabled(True)
        if not isinstance(value, list):
            self._batch_ai_failed("批量 AI 返回格式不正确")
            return
        if not self.save_current_excerpt():
            return
        updated = 0
        for excerpt_id, result in value:
            if not isinstance(result, AiResult):
                continue
            excerpt = self.database.get_excerpt(str(excerpt_id))
            if not excerpt:
                continue
            excerpt.title = result.title or excerpt.title
            excerpt.set_ai_summary(result.summary)
            excerpt.keywords = result.keywords
            excerpt.tags = list(dict.fromkeys([*excerpt.tags, *result.tags]))
            excerpt.questions = result.questions
            self.notes.update_excerpt(excerpt)
            if self.current_excerpt and self.current_excerpt.id == excerpt.id:
                self.current_excerpt = excerpt
                self._load_editor(excerpt)
            updated += 1
        self.refresh_excerpts()
        self.statusBar().showMessage(f"已完成 {updated} 条 AI 总结", 5000)

    def _batch_ai_failed(self, error: str) -> None:
        self.batch_ai_action.setEnabled(True)
        self.statusBar().clearMessage()
        QMessageBox.warning(self, "批量 AI 失败", error)

    def create_topic(self) -> None:
        excerpt_ids = self.selected_excerpt_ids()
        if not excerpt_ids:
            QMessageBox.information(self, "合并为专题", "请先选择一条或多条摘录。")
            return
        if not self.save_current_excerpt():
            return
        title, accepted = QInputDialog.getText(self, "合并为专题", "专题标题")
        if not accepted or not title.strip():
            return
        topic = TopicService(
            Path(self.config.library_dir), self.database
        ).create(title, excerpt_ids)
        self._refresh_backlinks()
        QDesktopServices.openUrl(QUrl.fromLocalFile(topic.path))

    def manage_topics(self) -> None:
        service = TopicService(Path(self.config.library_dir), self.database)
        topics = service.list_topics()
        if not topics:
            QMessageBox.information(self, "专题笔记", "当前书库还没有专题笔记。")
            return
        dialog = TopicManagerDialog(topics, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        topic = dialog.selected_topic()
        if not topic:
            return
        if dialog.action == "open":
            QDesktopServices.openUrl(QUrl.fromLocalFile(topic.path))
        elif dialog.action == "delete":
            service.delete(topic.id)
            self._refresh_backlinks()

    def open_source(self) -> None:
        excerpt = self.current_excerpt
        if not excerpt or not excerpt.source_path:
            return
        url = (
            QUrl(excerpt.source_path)
            if excerpt.source_path.startswith(("http://", "https://"))
            else QUrl.fromLocalFile(excerpt.source_path)
        )
        if excerpt.source_page:
            url.setFragment(f"page={excerpt.source_page}")
        elif excerpt.source_chapter:
            url.setFragment(excerpt.source_chapter)
        QDesktopServices.openUrl(url)

    def _open_related_excerpt(self, item: QListWidgetItem) -> None:
        if not self.save_current_excerpt():
            return
        excerpt_id = str(item.data(Qt.ItemDataRole.UserRole))
        excerpt = self.database.get_excerpt(excerpt_id)
        if not excerpt:
            return
        self.config.current_book_id = excerpt.book_id
        self.config_store.save(self.config)
        self.refresh_books(focus=excerpt)

    def _open_backlink_topic(self, item: QListWidgetItem) -> None:
        path = str(item.data(Qt.ItemDataRole.UserRole))
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def export_readerpack(self) -> None:
        if not self.save_current_excerpt():
            return
        books = self.database.list_books(include_archived=True)
        if not books:
            QMessageBox.information(self, "导出", "当前书库没有可导出的书籍。")
            return
        dialog = ExportDialog(
            books,
            self.config.current_book_id,
            self.current_excerpt is not None,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        scope = dialog.scope()
        book_ids: list[str] | None = None
        excerpt_ids: list[str] | None = None
        if scope == "excerpt" and self.current_excerpt:
            excerpt_ids = [self.current_excerpt.id]
        elif scope == "book":
            book_ids = [self.config.current_book_id]
        elif scope == "books":
            book_ids = dialog.selected_book_ids()
        export_dir = Path(self.config.library_dir) / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        default_name = export_dir / f"reading-notes-{scope}.readerpack"
        filename, _filter = QFileDialog.getSaveFileName(
            self,
            "导出 ReaderPack",
            str(default_name),
            "ReaderPack (*.readerpack)",
        )
        if not filename:
            return
        try:
            preview = ReaderPackService(self.notes, self.database).export_package(
                Path(filename),
                book_ids=book_ids,
                excerpt_ids=excerpt_ids,
                scope=scope,
            )
        except Exception as exc:
            LOGGER.exception("导出 ReaderPack 失败")
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(
            self,
            "导出完成",
            f"已导出 {preview.book_count} 本书、{preview.excerpt_count} 条摘录。\n"
            f"文件：{preview.path}",
        )

    def import_readerpack(self) -> None:
        if not self.save_current_excerpt():
            return
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "导入 ReaderPack",
            str(Path(self.config.library_dir)),
            "ReaderPack (*.readerpack)",
        )
        if not filename:
            return
        service = ReaderPackService(self.notes, self.database)
        preview = service.preview_package(Path(filename))
        if not preview.valid:
            QMessageBox.warning(
                self, "数据包校验失败", "\n".join(preview.errors)
            )
            return
        labels = {
            "导入较新版本，旧版本跳过": "newer",
            "保留冲突双方": "keep_both",
            "跳过所有已存在摘录": "skip",
        }
        choice, accepted = QInputDialog.getItem(
            self,
            "确认导入",
            self._preview_text(preview) + "\n\n遇到重复摘录时：",
            list(labels),
            0,
            False,
        )
        if not accepted:
            return
        try:
            result = service.import_package(Path(filename), labels[choice])
        except Exception as exc:
            LOGGER.exception("导入 ReaderPack 失败")
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        self.current_excerpt = None
        self.refresh_books()
        QMessageBox.information(
            self,
            "导入完成",
            f"新增书籍 {result.imported_books} 本，新增摘录 {result.imported_excerpts} 条，"
            f"更新 {result.updated_excerpts} 条，跳过 {result.skipped_excerpts} 条，"
            f"冲突副本 {result.conflict_copies} 条。",
        )

    def create_backup(self) -> None:
        if not self.save_current_excerpt():
            return
        try:
            preview = BackupService(self.notes, self.database).create_backup()
        except Exception as exc:
            LOGGER.exception("创建备份失败")
            QMessageBox.warning(self, "备份失败", str(exc))
            return
        QMessageBox.information(
            self,
            "备份完成",
            self._preview_text(preview) + f"\n\n文件：{preview.path}",
        )

    def restore_backup(self) -> None:
        if not self.save_current_excerpt():
            return
        service = BackupService(self.notes, self.database)
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "选择备份",
            str(service.backup_dir),
            "ReaderPack (*.readerpack)",
        )
        if not filename:
            return
        preview = service.packages.preview_package(Path(filename))
        if not preview.valid:
            QMessageBox.warning(self, "备份校验失败", "\n".join(preview.errors))
            return
        answer = QMessageBox.warning(
            self,
            "恢复备份",
            self._preview_text(preview)
            + "\n\n恢复会以备份内容替换当前书库。当前书库会先放入回滚目录，"
            "成功后移入回收站。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            result = service.restore(Path(filename), replace=True)
        except Exception as exc:
            LOGGER.exception("恢复备份失败")
            QMessageBox.warning(self, "恢复失败", str(exc))
            return
        self.current_excerpt = None
        self.refresh_books()
        QMessageBox.information(
            self,
            "恢复完成",
            f"已恢复 {result.preview.book_count} 本书、"
            f"{result.preview.excerpt_count} 条摘录。",
        )

    def migrate_library(self) -> None:
        if not self.save_current_excerpt():
            return
        destination = QFileDialog.getExistingDirectory(
            self, "选择新的书库目录", str(Path(self.config.library_dir).parent)
        )
        if not destination:
            return
        answer = QMessageBox.question(
            self,
            "迁移书库",
            f"将完整迁移到：\n{destination}\n\n"
            "迁移完成后会在目标目录重建索引，并将其设为新的笔记目录。",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            preview, _result = ReaderPackService(
                self.notes, self.database
            ).migrate_library(Path(destination))
        except Exception as exc:
            LOGGER.exception("迁移书库失败")
            QMessageBox.warning(self, "迁移失败", str(exc))
            return
        self.config.library_dir = str(Path(destination).resolve())
        self.config.library_initialized = True
        self.config_store.save(self.config)
        QMessageBox.information(
            self,
            "迁移完成",
            f"已迁移 {preview.book_count} 本书、{preview.excerpt_count} 条摘录，"
            "并完成索引重建。请退出并重新启动软件以使用新书库。",
        )

    def sync_now(self, automatic: bool = False) -> None:
        if not self.save_current_excerpt(automatic=automatic):
            return
        try:
            service = self._make_sync_service()
        except ValueError as exc:
            if not automatic:
                QMessageBox.information(self, "同步未启用", str(exc))
            return
        self.sync_action.setEnabled(False)
        self.statusBar().showMessage("正在同步书库...")
        worker = FunctionWorker(service.synchronize)
        worker.signals.succeeded.connect(self._sync_ready)
        worker.signals.failed.connect(self._sync_failed)
        self._start_worker(worker)

    def _sync_ready(self, value: object) -> None:
        self.sync_action.setEnabled(True)
        self.statusBar().clearMessage()
        if not isinstance(value, SyncResult):
            self._sync_failed("同步返回格式不正确")
            return
        if not self.save_current_excerpt():
            return
        selected_id = self.current_excerpt.id if self.current_excerpt else ""
        self.notes.rebuild_index()
        self.current_excerpt = None
        self.refresh_books()
        if selected_id:
            self._select_excerpt(selected_id)
        message = (
            f"上传 {value.uploaded}，下载 {value.downloaded}，删除 {value.deleted}"
        )
        if value.conflicts:
            self._write_last_sync_conflicts(value.conflicts)
            message += f"，保留冲突副本 {len(value.conflicts)}"
            QMessageBox.warning(
                self,
                "同步完成（存在冲突）",
                message + "\n\n" + "\n".join(value.conflicts[:10]),
            )
        else:
            self.statusBar().showMessage(f"同步完成：{message}", 5000)

    def _sync_failed(self, error: str) -> None:
        self.sync_action.setEnabled(True)
        self.statusBar().clearMessage()
        LOGGER.error("同步失败：%s", error)
        QMessageBox.warning(self, "同步失败", error)

    def _make_sync_service(self) -> SyncService:
        if self.config.sync_mode == "local":
            if not self.config.sync_local_dir:
                raise ValueError("请先在设置中选择本地同步目录")
            sync_path = Path(self.config.sync_local_dir).expanduser().resolve()
            library_path = Path(self.config.library_dir).expanduser().resolve()
            if sync_path == library_path or library_path in sync_path.parents:
                raise ValueError("同步目录不能是当前书库或其子目录")
            backend = LocalDirectoryBackend(sync_path)
        elif self.config.sync_mode == "webdav":
            if not self.config.webdav_url:
                raise ValueError("请先在设置中填写 WebDAV 地址")
            backend = WebDavBackend(
                self.config.webdav_url,
                self.config.webdav_username,
                self.config.webdav_password,
            )
        else:
            raise ValueError("请先在设置的“备份与同步”中启用同步")
        return SyncService(
            Path(self.config.library_dir), backend, self.config.device_name
        )

    def show_sync_conflicts(self) -> None:
        conflicts = self._list_sync_conflicts()
        if not conflicts:
            QMessageBox.information(self, "同步冲突", "当前没有发现同步冲突副本。")
            return
        dialog = SyncConflictDialog(Path(self.config.library_dir), conflicts, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.action == "open":
            path = dialog.selected_path()
            if path.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        elif dialog.action == "rebuild":
            self.rebuild_index()

    def _list_sync_conflicts(self) -> list[str]:
        library = Path(self.config.library_dir)
        found: set[str] = set()
        for root in (library / "books", library / "topics"):
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if path.is_file() and "冲突" in path.name:
                    found.add(path.relative_to(library).as_posix())
        last_path = library / ".reader" / "last-sync-conflicts.json"
        if last_path.exists():
            try:
                data = json.loads(last_path.read_text(encoding="utf-8"))
                found.update(str(item) for item in data.get("conflicts", []))
            except (OSError, json.JSONDecodeError, AttributeError):
                LOGGER.exception("读取同步冲突记录失败")
        return sorted(found, key=str.casefold)

    def _write_last_sync_conflicts(self, conflicts: list[str]) -> None:
        path = Path(self.config.library_dir) / ".reader" / "last-sync-conflicts.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "conflicts": conflicts,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary.replace(path)

    def _run_automatic_tasks(self) -> None:
        if self.config.backup_enabled:
            try:
                BackupService(self.notes, self.database).create_if_due(
                    self.config.backup_interval_hours,
                    self.config.backup_retention,
                )
            except Exception:
                LOGGER.exception("自动备份失败")
        if self.config.sync_on_start and self.config.sync_mode != "none":
            self.sync_now(automatic=True)

    @staticmethod
    def _preview_text(preview: PackagePreview) -> str:
        status = "校验通过" if preview.valid else "校验失败"
        return (
            f"{status}\n书籍：{preview.book_count}\n摘录：{preview.excerpt_count}\n"
            f"专题：{preview.topic_count}\n任务：{preview.task_count}\n"
            f"打卡：{preview.task_completion_count}\n文件：{preview.file_count}\n大小：{preview.size_text}\n"
            f"创建时间：{preview.created_at}"
        )

    def toggle_clipboard(self, paused: bool) -> None:
        self.config.clipboard_enabled = not paused
        self.config_store.save(self.config)
        self.clipboard_service.update_config(self.config)
        self.pause_action.setText("恢复监听" if paused else "暂停监听")
        self.pause_action.setIcon(
            self._icon("fa5s.play-circle" if paused else "fa5s.pause-circle", "#b54708")
        )
        self.pause_action.setToolTip("恢复剪贴板监听" if paused else "暂停剪贴板监听")
        self.statusBar().showMessage("剪贴板监听已暂停" if paused else "剪贴板监听已启用", 3000)

    def open_image(self) -> None:
        if self.current_excerpt and self.current_excerpt.image_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.current_excerpt.image_path))

    def open_image_preview(self) -> None:
        if not self.preview_image_path or not Path(self.preview_image_path).exists():
            return
        ImagePreviewDialog(Path(self.preview_image_path), self).exec()

    def open_markdown(self) -> None:
        if self.current_excerpt:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.current_excerpt.markdown_path))

    def notify(self, title: str, message: str) -> None:
        self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 3500)

    def _has_current_book(self, operation: str) -> bool:
        if self.config.current_book_id and self.database.get_book(self.config.current_book_id):
            return True
        self.notify(operation, "请先新建或选择一本书")
        self.show_and_activate()
        return False

    def show_and_activate(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def on_mac_activation(self, state: Qt.ApplicationState) -> None:
        if (state == Qt.ApplicationState.ApplicationActive and not self.isVisible()
                and not self.capture_overlay and not self._force_close
                and not QApplication.activeModalWidget()):
            self.show_and_activate()

    def quit_application(self) -> None:
        if not self.save_current_excerpt():
            self.show_and_activate()
            return
        self.stop_services()
        QApplication.quit()

    def stop_services(self) -> None:
        if self._force_close:
            return
        self.save_current_excerpt(automatic=True)
        self._force_close = True
        self.autosave_timer.stop()
        self.hotkey_service.stop()
        self.web_capture.stop()
        self.tray.hide()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._force_close:
            event.accept()
            return
        event.ignore()
        if not self.save_current_excerpt():
            return
        self.hide()
        if sys.platform == "darwin":
            self.notify("读书笔记", "程序仍在后台运行，可从菜单栏重新打开")
        else:
            self.notify("读书笔记", "程序仍在后台监听剪贴板")
