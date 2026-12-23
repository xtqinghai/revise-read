from __future__ import annotations

import difflib
import sys
from dataclasses import replace
from pathlib import Path

import qtawesome as qta
from PySide6.QtCore import QPoint, QTimer, Qt, Signal
from PySide6.QtGui import QImage, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTextEdit,
    QToolButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from reading_notes.config import AppConfig
from reading_notes.document_import_service import DocumentInfo, DocumentUnit
from reading_notes.history_service import HistoryEntry, TrashEntry
from reading_notes.models import Book, TopicNote
from reading_notes.text_utils import parse_csv


class TagSelector(QWidget):
    def __init__(self, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.available_tags: list[str] = []
        self.line_edit = QLineEdit()
        self.line_edit.setPlaceholderText("输入或选择标签，使用逗号分隔")
        self.menu_button = QToolButton()
        self.menu_button.setIcon(qta.icon("fa5s.tags", color="#475467"))
        self.menu_button.setToolTip("选择已有标签")
        self.menu_button.clicked.connect(self._show_menu)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.line_edit, 1)
        layout.addWidget(self.menu_button)

    def text(self) -> str:
        return self.line_edit.text()

    def setText(self, value: str) -> None:
        self.line_edit.setText(value)

    def clear(self) -> None:
        self.line_edit.clear()

    def set_available_tags(self, tags: list[str]) -> None:
        self.available_tags = sorted(set(tags), key=str.casefold)

    def _show_menu(self) -> None:
        menu = QMenu(self)
        current = {tag.casefold(): tag for tag in parse_csv(self.line_edit.text())}
        if not self.available_tags:
            empty_action = menu.addAction("暂无已有标签")
            empty_action.setEnabled(False)
        for tag in self.available_tags:
            action = menu.addAction(tag)
            action.setCheckable(True)
            action.setChecked(tag.casefold() in current)
            action.triggered.connect(
                lambda checked, value=tag: self._toggle_tag(value, checked)
            )
        if current:
            menu.addSeparator()
            menu.addAction("清空标签").triggered.connect(self.clear)
        menu.exec(self.menu_button.mapToGlobal(QPoint(0, self.menu_button.height())))

    def _toggle_tag(self, tag: str, checked: bool) -> None:
        tags = parse_csv(self.line_edit.text())
        if checked and tag.casefold() not in {item.casefold() for item in tags}:
            tags.append(tag)
        elif not checked:
            tags = [item for item in tags if item.casefold() != tag.casefold()]
        self.line_edit.setText(", ".join(tags))


class ClickableImageLabel(QLabel):
    clicked = Signal()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ImagePreviewDialog(QDialog):
    def __init__(self, image_path: Path, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.setWindowTitle(image_path.name)
        self.resize(1040, 760)
        self.original = QPixmap(str(image_path))
        self.scale_factor = 1.0

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setStyleSheet("background: #202124;")
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidget(self.image_label)
        self.scroll_area.setWidgetResizable(False)
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll_area.setStyleSheet("QScrollArea { background: #202124; border: 0; }")

        controls = QHBoxLayout()
        controls.addStretch(1)
        controls.addWidget(self._button("fa5s.search-minus", "缩小", lambda: self.zoom(0.8)))
        controls.addWidget(self._button("fa5s.expand-arrows-alt", "适应窗口", self.fit_window))
        controls.addWidget(self._button("fa5s.image", "原始尺寸", self.actual_size))
        controls.addWidget(self._button("fa5s.search-plus", "放大", lambda: self.zoom(1.25)))
        controls.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(self.scroll_area, 1)
        QTimer.singleShot(0, self.fit_window)

    def _button(self, icon_name: str, tooltip: str, callback) -> QToolButton:  # type: ignore[no-untyped-def]
        button = QToolButton()
        button.setIcon(qta.icon(icon_name, color="#344054"))
        button.setToolTip(tooltip)
        button.clicked.connect(callback)
        return button

    def fit_window(self) -> None:
        if self.original.isNull():
            return
        viewport = self.scroll_area.viewport().size()
        self.scale_factor = min(
            max(1, viewport.width() - 24) / self.original.width(),
            max(1, viewport.height() - 24) / self.original.height(),
            1.0,
        )
        self._render()

    def actual_size(self) -> None:
        self.scale_factor = 1.0
        self._render()

    def zoom(self, multiplier: float) -> None:
        self.scale_factor = min(6.0, max(0.1, self.scale_factor * multiplier))
        self._render()

    def _render(self) -> None:
        width = max(1, round(self.original.width() * self.scale_factor))
        height = max(1, round(self.original.height() * self.scale_factor))
        self.image_label.setPixmap(
            self.original.scaled(
                width,
                height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        self.image_label.resize(width, height)


class BookDialog(QDialog):
    def __init__(self, parent=None, book: Book | None = None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.book = book
        self.setWindowTitle("编辑书籍" if book else "新建书籍")
        self.setMinimumWidth(460)

        self.title_edit = QLineEdit(book.title if book else "")
        self.author_edit = QLineEdit(book.author if book else "")
        self.isbn_edit = QLineEdit(book.isbn if book else "")
        self.publisher_edit = QLineEdit(book.publisher if book else "")
        self.tags_edit = QLineEdit(", ".join(book.tags) if book else "")
        self.notes_edit = QTextEdit(book.notes if book else "")
        self.notes_edit.setFixedHeight(90)
        self.archived_check = QCheckBox("已归档")
        self.archived_check.setChecked(bool(book and book.archived))
        self.archived_check.setVisible(book is not None)

        form = QFormLayout()
        form.addRow("书名", self.title_edit)
        form.addRow("作者", self.author_edit)
        form.addRow("ISBN", self.isbn_edit)
        form.addRow("出版社", self.publisher_edit)
        form.addRow("标签", self.tags_edit)
        form.addRow("备注", self.notes_edit)
        form.addRow("状态", self.archived_check)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def _validate(self) -> None:
        if not self.title_edit.text().strip():
            self.title_edit.setFocus()
            return
        self.accept()

    def values(self) -> dict[str, object]:
        return {
            "title": self.title_edit.text().strip(),
            "author": self.author_edit.text().strip(),
            "isbn": self.isbn_edit.text().strip(),
            "publisher": self.publisher_edit.text().strip(),
            "tags": parse_csv(self.tags_edit.text()),
            "notes": self.notes_edit.toPlainText().strip(),
            "archived": self.archived_check.isChecked(),
        }


class ExportDialog(QDialog):
    def __init__(
        self,
        books: list[Book],
        current_book_id: str,
        has_current_excerpt: bool,
        parent=None,
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.setWindowTitle("导出 ReaderPack")
        self.resize(520, 430)
        self.scope_combo = QComboBox()
        if has_current_excerpt:
            self.scope_combo.addItem("当前摘录", "excerpt")
        if current_book_id:
            self.scope_combo.addItem("当前书籍", "book")
        self.scope_combo.addItem("选择多本书籍", "books")
        self.scope_combo.addItem("整个书库", "library")
        self.book_list = QListWidget()
        self.book_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        for book in books:
            item = QListWidgetItem(book.title)
            item.setData(Qt.ItemDataRole.UserRole, book.id)
            self.book_list.addItem(item)
            if book.id == current_book_id:
                item.setSelected(True)
        self.scope_combo.currentIndexChanged.connect(self._update_scope)
        self._update_scope()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("导出范围"))
        layout.addWidget(self.scope_combo)
        layout.addWidget(QLabel("书籍（按 Ctrl 或 Shift 多选）"))
        layout.addWidget(self.book_list, 1)
        layout.addWidget(buttons)

    def scope(self) -> str:
        return str(self.scope_combo.currentData())

    def selected_book_ids(self) -> list[str]:
        return [
            str(item.data(Qt.ItemDataRole.UserRole))
            for item in self.book_list.selectedItems()
        ]

    def _update_scope(self) -> None:
        self.book_list.setEnabled(self.scope() == "books")

    def _validate(self) -> None:
        if self.scope() == "books" and not self.selected_book_ids():
            self.book_list.setFocus()
            return
        self.accept()


class DocumentImportDialog(QDialog):
    def __init__(self, document: DocumentInfo, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.document = document
        self.setWindowTitle(document.title)
        self.resize(820, 680)
        self.unit_combo = QComboBox()
        for unit in document.units:
            self.unit_combo.addItem(unit.label, unit)
        self.text_edit = QTextEdit()
        self.text_edit.setAcceptRichText(False)
        self.unit_combo.currentIndexChanged.connect(self._load_unit)
        self._load_unit()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        import_button = buttons.addButton(
            "导入选中内容", QDialogButtonBox.ButtonRole.AcceptRole
        )
        import_button.setIcon(qta.icon("fa5s.file-import", color="#027a48"))
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.unit_combo)
        layout.addWidget(self.text_edit, 1)
        layout.addWidget(buttons)

    def selected_text(self) -> str:
        cursor = self.text_edit.textCursor()
        value = cursor.selectedText().replace("\u2029", "\n")
        return (value or self.text_edit.toPlainText()).strip()

    def unit(self) -> DocumentUnit:
        value = self.unit_combo.currentData()
        if not isinstance(value, DocumentUnit):
            raise ValueError("未选择文档页或章节")
        return value

    def _load_unit(self) -> None:
        value = self.unit_combo.currentData()
        self.text_edit.setPlainText(value.text if isinstance(value, DocumentUnit) else "")

    def _validate(self) -> None:
        if not self.selected_text():
            self.text_edit.setFocus()
            return
        self.accept()


class HistoryDialog(QDialog):
    def __init__(
        self,
        versions: list[HistoryEntry],
        current_path: Path,
        parent=None,
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.versions = versions
        self.current_path = current_path
        self.setWindowTitle("摘录版本历史")
        self.resize(820, 620)
        self.version_list = QListWidget()
        for version in versions:
            item = QListWidgetItem(version.created_at)
            item.setData(Qt.ItemDataRole.UserRole, str(version.path))
            self.version_list.addItem(item)
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.version_list.currentItemChanged.connect(self._load_preview)
        if self.version_list.count():
            self.version_list.setCurrentRow(0)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        restore_button = buttons.addButton(
            "恢复此版本", QDialogButtonBox.ButtonRole.AcceptRole
        )
        restore_button.setIcon(qta.icon("fa5s.history", color="#b54708"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.version_list)
        layout.addWidget(self.preview, 1)
        layout.addWidget(buttons)

    def selected_path(self) -> Path | None:
        item = self.version_list.currentItem()
        return Path(str(item.data(Qt.ItemDataRole.UserRole))) if item else None

    def _load_preview(self, current: QListWidgetItem | None, _previous=None) -> None:  # type: ignore[no-untyped-def]
        if not current:
            self.preview.clear()
            return
        path = Path(str(current.data(Qt.ItemDataRole.UserRole)))
        version_lines = path.read_text(encoding="utf-8").splitlines()
        current_lines = (
            self.current_path.read_text(encoding="utf-8").splitlines()
            if self.current_path.exists()
            else []
        )
        difference = "\n".join(
            difflib.unified_diff(
                version_lines,
                current_lines,
                fromfile="历史版本",
                tofile="当前版本",
                lineterm="",
            )
        )
        self.preview.setPlainText(difference or "当前内容与此历史版本相同。")


class TrashDialog(QDialog):
    def __init__(self, entries: list[TrashEntry], parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.entries = {item.id: item for item in entries}
        self.action = ""
        self.setWindowTitle("回收站")
        self.resize(650, 460)
        self.entry_list = QListWidget()
        for entry in entries:
            kind = "书籍" if entry.kind == "book" else "摘录"
            item = QListWidgetItem(f"{entry.deleted_at}  [{kind}]  {entry.title}")
            item.setData(Qt.ItemDataRole.UserRole, entry.id)
            self.entry_list.addItem(item)
        restore = QPushButton(qta.icon("fa5s.trash-restore", color="#027a48"), "恢复")
        delete = QPushButton(qta.icon("fa5s.times", color="#c62828"), "永久删除")
        empty = QPushButton(qta.icon("fa5s.dumpster", color="#b42318"), "清空回收站")
        close = QPushButton("关闭")
        restore.clicked.connect(lambda: self._finish("restore", True))
        delete.clicked.connect(lambda: self._finish("delete", True))
        empty.clicked.connect(lambda: self._finish("empty", False))
        close.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(restore)
        row.addWidget(delete)
        row.addWidget(empty)
        row.addStretch(1)
        row.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.entry_list, 1)
        layout.addLayout(row)

    def selected_entry(self) -> TrashEntry | None:
        item = self.entry_list.currentItem()
        return self.entries.get(str(item.data(Qt.ItemDataRole.UserRole))) if item else None

    def _finish(self, action: str, requires_selection: bool) -> None:
        if requires_selection and not self.selected_entry():
            self.entry_list.setFocus()
            return
        self.action = action
        self.accept()


class TagManagerDialog(QDialog):
    def __init__(self, tags: list[str], parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.setWindowTitle("标签管理")
        self.resize(520, 430)
        self.tag_list = QListWidget()
        self.tag_list.addItems(tags)
        self.operation = QComboBox()
        self.operation.addItem("重命名或合并", "rename")
        self.operation.addItem("删除标签", "delete")
        self.target_edit = QLineEdit()
        self.target_edit.setPlaceholderText("新标签名称；输入已有标签即合并")
        self.operation.currentIndexChanged.connect(
            lambda: self.target_edit.setVisible(self.operation.currentData() == "rename")
        )
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tag_list, 1)
        layout.addWidget(self.operation)
        layout.addWidget(self.target_edit)
        layout.addWidget(buttons)

    def values(self) -> tuple[str, str, str]:
        item = self.tag_list.currentItem()
        return (
            str(self.operation.currentData()),
            item.text() if item else "",
            self.target_edit.text().strip(),
        )

    def _validate(self) -> None:
        operation, source, target = self.values()
        if not source:
            self.tag_list.setFocus()
            return
        if operation == "rename" and not target:
            self.target_edit.setFocus()
            return
        self.accept()


class TopicManagerDialog(QDialog):
    def __init__(self, topics: list[TopicNote], parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.topics = {item.id: item for item in topics}
        self.action = ""
        self.setWindowTitle("专题笔记")
        self.resize(620, 460)
        self.topic_list = QListWidget()
        for topic in topics:
            item = QListWidgetItem(
                f"{topic.title}\n{topic.updated_at} · {len(topic.excerpt_ids)} 条摘录"
            )
            item.setData(Qt.ItemDataRole.UserRole, topic.id)
            self.topic_list.addItem(item)
        open_button = QPushButton(qta.icon("fa5s.external-link-alt", color="#0b65d8"), "打开")
        delete_button = QPushButton(qta.icon("fa5s.trash-alt", color="#c62828"), "删除")
        close_button = QPushButton("关闭")
        open_button.clicked.connect(lambda: self._finish("open"))
        delete_button.clicked.connect(lambda: self._finish("delete"))
        close_button.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(open_button)
        row.addWidget(delete_button)
        row.addStretch(1)
        row.addWidget(close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.topic_list, 1)
        layout.addLayout(row)

    def selected_topic(self) -> TopicNote | None:
        item = self.topic_list.currentItem()
        return self.topics.get(str(item.data(Qt.ItemDataRole.UserRole))) if item else None

    def _finish(self, action: str) -> None:
        if not self.selected_topic():
            self.topic_list.setFocus()
            return
        self.action = action
        self.accept()


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.original = config
        self.setWindowTitle("设置")
        self.resize(700, 600)

        self.library_edit = QLineEdit(config.library_dir)
        browse = QPushButton("浏览")
        browse.clicked.connect(self._browse_library)
        library_row = QHBoxLayout()
        library_row.addWidget(self.library_edit)
        library_row.addWidget(browse)

        self.clipboard_check = QCheckBox("启用")
        self.clipboard_check.setChecked(config.clipboard_enabled)
        self.min_length = QSpinBox()
        self.min_length.setRange(1, 10000)
        self.min_length.setValue(config.clipboard_min_length)
        self.excluded_edit = QLineEdit(config.excluded_apps)
        self.hotkey_edit = QLineEdit(config.capture_hotkey)
        if sys.platform == "darwin":
            self.excluded_edit.setToolTip("填写应用名称，以英文逗号分隔，例如 1Password,Bitwarden")
            self.hotkey_edit.setToolTip("例如 <ctrl>+<alt>+s，alt 对应 Option，cmd 对应 Command")
        self.ocr_combo = QComboBox()
        self.ocr_combo.addItem("RapidOCR", "rapidocr")
        self.ocr_combo.setCurrentIndex(max(0, self.ocr_combo.findData(config.ocr_provider)))
        self.ocr_model_edit = QLineEdit(config.ocr_model_dir)
        self.ai_url_edit = QLineEdit(config.ai_base_url)
        self.ai_key_edit = QLineEdit(config.ai_api_key)
        self.ai_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.ai_model_edit = QLineEdit(config.ai_model)
        ollama_button = QPushButton("使用 Ollama 预设")
        ollama_button.clicked.connect(
            lambda: self._apply_ai_preset(
                "http://127.0.0.1:11434/v1", "llama3.1", ""
            )
        )
        lmstudio_button = QPushButton("使用 LM Studio 预设")
        lmstudio_button.clicked.connect(
            lambda: self._apply_ai_preset(
                "http://127.0.0.1:1234/v1", "local-model", ""
            )
        )
        ai_preset_row = QHBoxLayout()
        ai_preset_row.addWidget(ollama_button)
        ai_preset_row.addWidget(lmstudio_button)
        ai_preset_row.addStretch(1)
        self.ai_timeout = QSpinBox()
        self.ai_timeout.setRange(5, 600)
        self.ai_timeout.setValue(config.ai_timeout_seconds)
        self.ai_questions = QCheckBox("生成")
        self.ai_questions.setChecked(config.ai_generate_questions)
        self.ai_input_price = QDoubleSpinBox()
        self.ai_input_price.setRange(0, 9999)
        self.ai_input_price.setDecimals(4)
        self.ai_input_price.setSuffix(" / 百万输入 token")
        self.ai_input_price.setValue(config.ai_input_price_per_1m)
        self.ai_output_price = QDoubleSpinBox()
        self.ai_output_price.setRange(0, 9999)
        self.ai_output_price.setDecimals(4)
        self.ai_output_price.setSuffix(" / 百万输出 token")
        self.ai_output_price.setValue(config.ai_output_price_per_1m)
        self.review_goal = QSpinBox()
        self.review_goal.setRange(1, 1000)
        self.review_goal.setValue(config.review_daily_goal)
        self.capture_server_check = QCheckBox("启用本地网页剪藏服务")
        self.capture_server_check.setChecked(config.capture_server_enabled)
        self.capture_server_port = QSpinBox()
        self.capture_server_port.setRange(1024, 65535)
        self.capture_server_port.setValue(config.capture_server_port)

        self.backup_check = QCheckBox("启用自动备份")
        self.backup_check.setChecked(config.backup_enabled)
        self.backup_interval = QSpinBox()
        self.backup_interval.setRange(1, 24 * 365)
        self.backup_interval.setValue(config.backup_interval_hours)
        self.backup_retention = QSpinBox()
        self.backup_retention.setRange(1, 1000)
        self.backup_retention.setValue(config.backup_retention)
        self.device_name_edit = QLineEdit(config.device_name)
        self.sync_mode_combo = QComboBox()
        self.sync_mode_combo.addItem("不启用", "none")
        self.sync_mode_combo.addItem("本地同步目录", "local")
        self.sync_mode_combo.addItem("WebDAV", "webdav")
        self.sync_mode_combo.setCurrentIndex(
            max(0, self.sync_mode_combo.findData(config.sync_mode))
        )
        self.sync_local_edit = QLineEdit(config.sync_local_dir)
        sync_browse = QPushButton("浏览")
        sync_browse.clicked.connect(self._browse_sync_directory)
        sync_local_row = QHBoxLayout()
        sync_local_row.addWidget(self.sync_local_edit)
        sync_local_row.addWidget(sync_browse)
        self.webdav_url_edit = QLineEdit(config.webdav_url)
        self.webdav_url_edit.setPlaceholderText("https://example.com/dav/reading-notes/")
        self.webdav_username_edit = QLineEdit(config.webdav_username)
        self.webdav_password_edit = QLineEdit(config.webdav_password)
        self.webdav_password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.sync_on_start_check = QCheckBox("启动后自动同步")
        self.sync_on_start_check.setChecked(config.sync_on_start)

        general_form = QFormLayout()
        general_form.addRow("笔记目录", library_row)
        general_form.addRow("剪贴板监听", self.clipboard_check)
        general_form.addRow("最小文本长度", self.min_length)
        general_form.addRow("排除应用", self.excluded_edit)
        general_form.addRow("截图快捷键", self.hotkey_edit)
        general_form.addRow("网页剪藏", self.capture_server_check)
        general_form.addRow("剪藏端口", self.capture_server_port)
        general_tab = QWidget()
        general_tab.setLayout(general_form)

        ai_form = QFormLayout()
        ai_form.addRow("OCR 引擎", self.ocr_combo)
        ai_form.addRow("OCR 模型目录", self.ocr_model_edit)
        ai_form.addRow("AI 服务地址", self.ai_url_edit)
        ai_form.addRow("AI API Key", self.ai_key_edit)
        ai_form.addRow("AI 模型", self.ai_model_edit)
        ai_form.addRow("本地预设", ai_preset_row)
        ai_form.addRow("AI 超时（秒）", self.ai_timeout)
        ai_form.addRow("思考问题", self.ai_questions)
        ai_form.addRow("输入单价", self.ai_input_price)
        ai_form.addRow("输出单价", self.ai_output_price)
        ai_tab = QWidget()
        ai_tab.setLayout(ai_form)

        data_form = QFormLayout()
        data_form.addRow("自动备份", self.backup_check)
        data_form.addRow("备份间隔（小时）", self.backup_interval)
        data_form.addRow("保留备份数量", self.backup_retention)
        data_form.addRow("设备名称", self.device_name_edit)
        data_form.addRow("同步方式", self.sync_mode_combo)
        data_form.addRow("本地同步目录", sync_local_row)
        data_form.addRow("WebDAV 地址", self.webdav_url_edit)
        data_form.addRow("WebDAV 用户名", self.webdav_username_edit)
        data_form.addRow("WebDAV 密码", self.webdav_password_edit)
        data_form.addRow("自动同步", self.sync_on_start_check)
        data_form.addRow("每日复习目标", self.review_goal)
        data_tab = QWidget()
        data_tab.setLayout(data_form)

        tabs = QTabWidget()
        tabs.addTab(general_tab, "常规")
        tabs.addTab(ai_tab, "OCR 与 AI")
        tabs.addTab(data_tab, "备份与同步")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)

    def _browse_library(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "选择笔记目录", self.library_edit.text()
        )
        if directory:
            self.library_edit.setText(directory)

    def _browse_sync_directory(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "选择同步目录", self.sync_local_edit.text()
        )
        if directory:
            self.sync_local_edit.setText(directory)

    def _apply_ai_preset(self, base_url: str, model: str, api_key: str) -> None:
        self.ai_url_edit.setText(base_url)
        self.ai_model_edit.setText(model)
        self.ai_key_edit.setText(api_key)

    def config(self) -> AppConfig:
        return replace(
            self.original,
            library_dir=self.library_edit.text().strip(),
            clipboard_enabled=self.clipboard_check.isChecked(),
            clipboard_min_length=self.min_length.value(),
            excluded_apps=self.excluded_edit.text().strip(),
            capture_hotkey=self.hotkey_edit.text().strip(),
            ocr_provider=str(self.ocr_combo.currentData()),
            ocr_model_dir=self.ocr_model_edit.text().strip(),
            ai_base_url=self.ai_url_edit.text().strip(),
            ai_api_key=self.ai_key_edit.text().strip(),
            ai_model=self.ai_model_edit.text().strip(),
            ai_timeout_seconds=self.ai_timeout.value(),
            ai_generate_questions=self.ai_questions.isChecked(),
            ai_input_price_per_1m=self.ai_input_price.value(),
            ai_output_price_per_1m=self.ai_output_price.value(),
            review_daily_goal=self.review_goal.value(),
            capture_server_enabled=self.capture_server_check.isChecked(),
            capture_server_port=self.capture_server_port.value(),
            backup_enabled=self.backup_check.isChecked(),
            backup_interval_hours=self.backup_interval.value(),
            backup_retention=self.backup_retention.value(),
            sync_mode=str(self.sync_mode_combo.currentData()),
            sync_local_dir=self.sync_local_edit.text().strip(),
            webdav_url=self.webdav_url_edit.text().strip(),
            webdav_username=self.webdav_username_edit.text().strip(),
            webdav_password=self.webdav_password_edit.text(),
            sync_on_start=self.sync_on_start_check.isChecked(),
            device_name=self.device_name_edit.text().strip(),
        )


class OcrReviewDialog(QDialog):
    def __init__(
        self,
        image: QImage,
        text: str,
        error: str = "",
        figure_rect: tuple[int, int, int, int] | None = None,
        parent=None,
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.setWindowTitle("确认 OCR 结果")
        self.resize(760, 620)

        image_label = QLabel()
        image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = QPixmap.fromImage(image)
        image_label.setPixmap(
            pixmap.scaled(
                720,
                280,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        self.text_edit = QTextEdit(text)
        self.text_edit.setPlaceholderText("OCR 未识别到文字，可手动输入摘录内容")
        self.keep_figure_check = QCheckBox("保留检测到的顶部图示，正文不重复录入图中文字")
        self.keep_figure_check.setChecked(figure_rect is not None)
        self.keep_figure_check.setVisible(figure_rect is not None)
        figure_label = QLabel()
        figure_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        figure_label.setVisible(figure_rect is not None)
        if figure_rect:
            figure_image = image.copy(*figure_rect)
            figure_label.setPixmap(
                QPixmap.fromImage(figure_image).scaled(
                    720,
                    130,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        error_label = QLabel(error)
        error_label.setStyleSheet("color: #b42318;")
        error_label.setWordWrap(True)
        error_label.setVisible(bool(error))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(image_label)
        layout.addWidget(self.keep_figure_check)
        layout.addWidget(figure_label)
        layout.addWidget(error_label)
        layout.addWidget(self.text_edit, 1)
        layout.addWidget(buttons)

    def _validate(self) -> None:
        if not self.text_edit.toPlainText().strip():
            self.text_edit.setFocus()
            return
        self.accept()

    def text(self) -> str:
        return self.text_edit.toPlainText().strip()

    def keep_figure(self) -> bool:
        return self.keep_figure_check.isVisible() and self.keep_figure_check.isChecked()
