from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Callable

import qtawesome as qta
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QInputDialog,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from reading_notes.database import Database
from reading_notes.export_service import DEFAULT_MARKDOWN_TEMPLATE
from reading_notes.models import AiAnswer, AiAnswerVersion, AiConversation, Book, CaptureItem
from reading_notes.ocr_service import OcrService
from reading_notes.reader_service import ReaderService
from reading_notes.review_service import ReviewService


class ReaderDialog(QDialog):
    def __init__(
        self,
        path: Path,
        reader: ReaderService,
        ocr: OcrService,
        save_excerpt: Callable[[str, int, str, Path | None], None],
        parent=None,
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.path = path
        self.reader = reader
        self.ocr = ocr
        self.save_excerpt = save_excerpt
        self.fragments: list[tuple[str, int, str]] = []
        self.document, self.state = reader.open(path)
        self.setWindowTitle(f"阅读器 · {self.document.title}")
        self.resize(1180, 780)

        self.location_label = QLabel()
        self.previous_button = QPushButton(qta.icon("fa5s.chevron-left"), "上一页")
        self.next_button = QPushButton(qta.icon("fa5s.chevron-right"), "下一页")
        self.bookmark_button = QPushButton(qta.icon("fa5s.bookmark"), "书签")
        self.ocr_button = QPushButton(qta.icon("fa5s.eye"), "OCR 当前页")
        self.export_annotations_button = QPushButton(
            qta.icon("fa5s.file-export"), "导出批注"
        )
        self.save_button = QPushButton(qta.icon("fa5s.highlighter"), "保存选中文字")
        self.fragment_button = QPushButton(qta.icon("fa5s.plus"), "加入跨页摘录")
        self.save_fragments_button = QPushButton(
            qta.icon("fa5s.layer-group"), "保存跨页摘录"
        )
        self.annotate_button = QPushButton(qta.icon("fa5s.comment"), "高亮批注")
        self.previous_button.clicked.connect(lambda: self._move(-1))
        self.next_button.clicked.connect(lambda: self._move(1))
        self.bookmark_button.clicked.connect(self._toggle_bookmark)
        self.ocr_button.clicked.connect(self._ocr_page)
        self.export_annotations_button.clicked.connect(self._export_annotations)
        self.save_button.clicked.connect(self._save_selection)
        self.fragment_button.clicked.connect(self._add_fragment)
        self.save_fragments_button.clicked.connect(self._save_fragments)
        self.annotate_button.clicked.connect(self._annotate)

        self.outline_combo = QComboBox()
        self.outline_combo.setMinimumWidth(180)
        outline = reader.outline(path)
        if not outline:
            outline = [(unit.label, index) for index, unit in enumerate(self.document.units)]
        self.outline_combo.addItem("目录 / 章节", -1)
        for title, page in outline:
            self.outline_combo.addItem(title, page)
        self.outline_combo.currentIndexChanged.connect(self._outline_selected)
        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, len(self.document.units))
        self.page_spin.valueChanged.connect(self._jump_to)
        self.zoom_out_button = QPushButton(qta.icon("fa5s.search-minus"), "")
        self.zoom_out_button.setToolTip("缩小页面")
        self.zoom_in_button = QPushButton(qta.icon("fa5s.search-plus"), "")
        self.zoom_in_button.setToolTip("放大页面")
        self.zoom_label = QLabel()
        self.zoom_out_button.clicked.connect(lambda: self._zoom(-0.2))
        self.zoom_in_button.clicked.connect(lambda: self._zoom(0.2))

        toolbar = QHBoxLayout()
        toolbar.addWidget(self.previous_button)
        toolbar.addWidget(self.next_button)
        toolbar.addWidget(self.page_spin)
        toolbar.addWidget(self.location_label)
        toolbar.addWidget(self.outline_combo)
        toolbar.addStretch(1)
        toolbar.addWidget(self.zoom_out_button)
        toolbar.addWidget(self.zoom_label)
        toolbar.addWidget(self.zoom_in_button)
        toolbar.addWidget(self.bookmark_button)
        toolbar.addWidget(self.ocr_button)
        toolbar.addWidget(self.export_annotations_button)

        excerpt_toolbar = QHBoxLayout()
        excerpt_toolbar.addWidget(self.save_button)
        excerpt_toolbar.addWidget(self.fragment_button)
        excerpt_toolbar.addWidget(self.save_fragments_button)
        excerpt_toolbar.addWidget(self.annotate_button)
        excerpt_toolbar.addStretch(1)
        self.fragment_label = QLabel("跨页摘录：0 段")
        excerpt_toolbar.addWidget(self.fragment_label)

        self.page_image = QLabel()
        self.page_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_scroll = QScrollArea()
        self.image_scroll.setWidgetResizable(True)
        self.image_scroll.setWidget(self.page_image)
        self.text_edit = QTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setPlaceholderText("当前页没有可提取文本，可使用 OCR 当前页")
        self.annotation_list = QListWidget()
        self.annotation_list.setMaximumHeight(100)
        self.annotation_list.itemDoubleClicked.connect(self._open_annotation)
        delete_annotation = QPushButton(qta.icon("fa5s.trash-alt"), "删除批注")
        delete_annotation.clicked.connect(self._delete_annotation)
        text_panel = QWidget()
        text_layout = QVBoxLayout(text_panel)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.addWidget(self.text_edit, 1)
        text_layout.addWidget(QLabel("本页批注"))
        text_layout.addWidget(self.annotation_list)
        text_layout.addWidget(delete_annotation)
        splitter = QSplitter()
        splitter.addWidget(self.image_scroll)
        splitter.addWidget(text_panel)
        splitter.setSizes([630, 520])

        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_box.rejected.connect(self.accept)
        layout = QVBoxLayout(self)
        layout.addLayout(toolbar)
        layout.addLayout(excerpt_toolbar)
        layout.addWidget(splitter, 1)
        layout.addWidget(close_box)
        self._load_location()

    def _move(self, offset: int) -> None:
        target = self.state.location + offset
        if 0 <= target < len(self.document.units):
            self.state.location = target
            self._load_location()

    def _load_location(self) -> None:
        unit = self.document.units[self.state.location]
        self.text_edit.setPlainText(unit.text)
        is_pdf = self.path.suffix.casefold() == ".pdf"
        self.ocr_button.setVisible(is_pdf)
        self.image_scroll.setVisible(is_pdf)
        if is_pdf:
            data = self.reader.render_pdf_page(
                self.path, self.state.location, zoom=self.state.zoom
            )
            pixmap = QPixmap()
            pixmap.loadFromData(data, "PNG")
            self.page_image.setPixmap(pixmap)
            self.page_image.resize(pixmap.size())
        else:
            self.page_image.setText("EPUB 章节文本")
        self.location_label.setText(
            f"{unit.label}  ({self.state.location + 1}/{len(self.document.units)})"
        )
        self.page_spin.blockSignals(True)
        self.page_spin.setValue(self.state.location + 1)
        self.page_spin.blockSignals(False)
        self.zoom_label.setText(f"{round(self.state.zoom / 1.45 * 100)}%")
        bookmarked = self.state.location in self.state.bookmarks
        self.bookmark_button.setText("取消书签" if bookmarked else "添加书签")
        self.previous_button.setEnabled(self.state.location > 0)
        self.next_button.setEnabled(self.state.location < len(self.document.units) - 1)
        self.reader.save_state(self.state, unit.label)
        self._load_annotations()

    def _outline_selected(self, index: int) -> None:
        value = self.outline_combo.itemData(index)
        page = int(value) if value is not None else -1
        if 0 <= page < len(self.document.units):
            self.state.location = page
            self._load_location()

    def _jump_to(self, page: int) -> None:
        self.state.location = page - 1
        self._load_location()

    def _zoom(self, offset: float) -> None:
        self.state.zoom = min(3.2, max(0.65, self.state.zoom + offset))
        self._load_location()

    def _toggle_bookmark(self) -> None:
        if self.state.location in self.state.bookmarks:
            self.state.bookmarks.remove(self.state.location)
        else:
            self.state.bookmarks.append(self.state.location)
        self._load_location()

    def _save_selection(self) -> None:
        selected = self._selected_text()
        if not selected:
            QMessageBox.information(self, "保存摘录", "请先在右侧文本中选择内容。")
            return
        unit = self.document.units[self.state.location]
        self.save_excerpt(selected, unit.page, unit.chapter, None)

    def _add_fragment(self) -> None:
        selected = self._selected_text()
        if not selected:
            QMessageBox.information(self, "跨页摘录", "请先选择当前页中的一段文字。")
            return
        unit = self.document.units[self.state.location]
        self.fragments.append((selected, unit.page, unit.chapter))
        self.fragment_label.setText(f"跨页摘录：{len(self.fragments)} 段")

    def _save_fragments(self) -> None:
        if not self.fragments:
            QMessageBox.information(self, "跨页摘录", "请先将选中文字加入跨页摘录。")
            return
        parts = []
        for text, page, chapter in self.fragments:
            label = f"第 {page} 页" if page else chapter
            parts.append(f"【{label}】\n{text}" if label else text)
        first = self.fragments[0]
        self.save_excerpt("\n\n".join(parts), first[1], first[2], None)
        self.fragments.clear()
        self.fragment_label.setText("跨页摘录：0 段")

    def _annotate(self) -> None:
        selected = self._selected_text()
        if not selected:
            QMessageBox.information(self, "高亮批注", "请先选择需要批注的文字。")
            return
        note, accepted = QInputDialog.getMultiLineText(
            self, "高亮批注", "批注内容"
        )
        if not accepted:
            return
        self.reader.add_annotation(self.state, self.state.location, selected, note)
        self._load_annotations()

    def _load_annotations(self) -> None:
        self.annotation_list.clear()
        selections: list[QTextEdit.ExtraSelection] = []
        for index, annotation in enumerate(self.state.annotations):
            if int(annotation.get("page", -1)) != self.state.location:
                continue
            text = str(annotation.get("text", ""))
            item = QListWidgetItem(
                f"{text[:36]}  ·  {str(annotation.get('note', ''))[:36]}"
            )
            item.setData(Qt.ItemDataRole.UserRole, index)
            self.annotation_list.addItem(item)
            cursor = self.text_edit.document().find(text)
            if not cursor.isNull():
                selection = QTextEdit.ExtraSelection()
                selection.cursor = cursor
                selection.format.setBackground(QColor("#fff1a8"))
                selections.append(selection)
        self.text_edit.setExtraSelections(selections)

    def _open_annotation(self, item: QListWidgetItem) -> None:
        index = int(item.data(Qt.ItemDataRole.UserRole))
        annotation = self.state.annotations[index]
        QMessageBox.information(
            self,
            "阅读批注",
            f"原文：\n{annotation.get('text', '')}\n\n批注：\n{annotation.get('note', '')}",
        )

    def _delete_annotation(self) -> None:
        item = self.annotation_list.currentItem()
        if not item:
            return
        self.reader.delete_annotation(
            self.state, int(item.data(Qt.ItemDataRole.UserRole))
        )
        self._load_annotations()

    def _export_annotations(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "导出阅读批注",
            str(Path.home() / f"{self.document.title}-批注.md"),
            "Markdown (*.md)",
        )
        if not filename:
            return
        try:
            self.reader.export_annotations(self.state, Path(filename))
            QMessageBox.information(self, "导出完成", f"已导出到：{filename}")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _selected_text(self) -> str:
        return self.text_edit.textCursor().selectedText().replace("\u2029", "\n").strip()

    def _ocr_page(self) -> None:
        if self.path.suffix.casefold() != ".pdf":
            return
        try:
            data = self.reader.render_pdf_page(self.path, self.state.location, zoom=2.0)
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as stream:
                stream.write(data)
                image_path = Path(stream.name)
            result = self.ocr.recognize(image_path)
            if not result.text:
                QMessageBox.information(self, "OCR", "当前页没有识别到文字。")
                image_path.unlink(missing_ok=True)
                return
            self.text_edit.setPlainText(result.text)
            unit = self.document.units[self.state.location]
            answer = QMessageBox.question(
                self,
                "OCR 完成",
                "已识别当前页。是否立即保存为摘录并保留页面原图？",
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.save_excerpt(result.text, unit.page, unit.chapter, image_path)
            image_path.unlink(missing_ok=True)
        except Exception as exc:
            QMessageBox.warning(self, "OCR 失败", str(exc))


class ReviewDialog(QDialog):
    def __init__(
        self,
        service: ReviewService,
        database: Database,
        book_id: str | None,
        daily_goal: int = 20,
        parent=None,
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.service = service
        self.database = database
        self.book_id = book_id
        self.daily_goal = daily_goal
        self.service.ensure_cards(book_id)
        self.queue = self.service.due_excerpts(book_id)
        self.current_index = 0
        self.answer_visible = False
        self.setWindowTitle("今日复习")
        self.resize(760, 560)
        self.progress_label = QLabel()
        self.stats_label = QLabel()
        self.stats_label.setStyleSheet(
            "padding:8px;background:#f3f6fa;border:1px solid #d0d5dd;border-radius:4px"
        )
        self.heatmap_label = QLabel()
        self.heatmap_label.setStyleSheet(
            "font-family:Consolas,monospace;color:#344054;padding:4px 0"
        )
        self.deck_combo = QComboBox()
        self.deck_combo.addItem("全部牌组", "")
        for deck in self.service.decks(book_id):
            self.deck_combo.addItem(deck, deck)
        self.deck_combo.currentIndexChanged.connect(self._deck_changed)
        new_deck_button = QPushButton(qta.icon("fa5s.folder-plus"), "设置当前牌组")
        new_deck_button.clicked.connect(self._set_current_deck)
        suspend_button = QPushButton(qta.icon("fa5s.pause-circle"), "暂停当前卡")
        suspend_button.clicked.connect(self._suspend_current)
        resume_button = QPushButton(qta.icon("fa5s.play-circle"), "恢复暂停卡")
        resume_button.clicked.connect(self._resume_suspended)
        reset_button = QPushButton(qta.icon("fa5s.undo"), "重置当前卡")
        reset_button.clicked.connect(self._reset_current)
        self.title_label = QLabel()
        self.title_label.setStyleSheet("font-size: 18px; font-weight: 600;")
        self.content = QTextBrowser()
        self.content.setOpenExternalLinks(False)
        self.reveal_button = QPushButton(qta.icon("fa5s.eye"), "显示答案")
        self.reveal_button.clicked.connect(self._reveal_answer)
        button_row = QHBoxLayout()
        for rating, text, color in (
            (1, "忘记 · 1天", "#b42318"),
            (2, "模糊 · 稍后", "#b54708"),
            (3, "熟悉 · 延长", "#027a48"),
        ):
            button = QPushButton(text)
            button.setStyleSheet(f"color:{color};font-weight:600;padding:8px")
            button.clicked.connect(lambda _checked=False, value=rating: self._rate(value))
            button_row.addWidget(button)
        export_button = QPushButton(qta.icon("fa5s.file-export"), "导出当前范围到 Anki")
        export_button.clicked.connect(self._export_anki)
        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_box.rejected.connect(self.accept)
        layout = QVBoxLayout(self)
        deck_row = QHBoxLayout()
        deck_row.addWidget(QLabel("牌组"))
        deck_row.addWidget(self.deck_combo, 1)
        deck_row.addWidget(new_deck_button)
        deck_row.addWidget(suspend_button)
        deck_row.addWidget(resume_button)
        deck_row.addWidget(reset_button)
        layout.addLayout(deck_row)
        layout.addWidget(self.stats_label)
        layout.addWidget(self.heatmap_label)
        layout.addWidget(self.progress_label)
        layout.addWidget(self.title_label)
        layout.addWidget(self.content, 1)
        layout.addWidget(self.reveal_button)
        layout.addLayout(button_row)
        layout.addWidget(export_button)
        layout.addWidget(close_box)
        self._show_card()
        self._refresh_statistics()

    def _show_card(self) -> None:
        if self.current_index >= len(self.queue):
            self.progress_label.setText(f"今日已完成 {len(self.queue)} 条")
            self.title_label.setText("本轮复习完成")
            self.content.setPlainText("没有更多到期摘录。")
            self.reveal_button.setVisible(False)
            return
        _card, excerpt = self.queue[self.current_index]
        book = self.database.get_book(excerpt.book_id)
        self.progress_label.setText(f"{self.current_index + 1} / {len(self.queue)}")
        self.title_label.setText(excerpt.title)
        front, back = self._review_sides(excerpt, book.title if book else "")
        self.answer_visible = False
        self.reveal_button.setVisible(bool(back))
        self.reveal_button.setText("显示答案")
        self.content.setPlainText(front if back else f"{front}\n\n我的思考：\n{excerpt.thoughts}")

    def _rate(self, rating: int) -> None:
        if self.current_index >= len(self.queue):
            return
        self.service.rate(self.queue[self.current_index][1].id, rating)
        self.current_index += 1
        self._show_card()
        self._refresh_statistics()

    def _reveal_answer(self) -> None:
        if self.current_index >= len(self.queue):
            return
        _card, excerpt = self.queue[self.current_index]
        book = self.database.get_book(excerpt.book_id)
        front, back = self._review_sides(excerpt, book.title if book else "")
        self.answer_visible = not self.answer_visible
        self.reveal_button.setText("隐藏答案" if self.answer_visible else "显示答案")
        self.content.setPlainText(
            f"{front}\n\n---\n\n{back}\n\n我的思考：\n{excerpt.thoughts}"
            if self.answer_visible
            else front
        )

    def _deck_changed(self) -> None:
        deck = str(self.deck_combo.currentData() or "") or None
        self.queue = self.service.due_excerpts(self.book_id, deck=deck)
        self.current_index = 0
        self._show_card()
        self._refresh_statistics()

    def _set_current_deck(self) -> None:
        if self.current_index >= len(self.queue):
            QMessageBox.information(self, "自定义牌组", "当前没有可设置的复习卡。")
            return
        deck, accepted = QInputDialog.getText(self, "自定义牌组", "牌组名称")
        if not accepted or not deck.strip():
            return
        excerpt_id = self.queue[self.current_index][1].id
        self.service.set_deck([excerpt_id], deck)
        if self.deck_combo.findData(deck.strip()) < 0:
            self.deck_combo.addItem(deck.strip(), deck.strip())
        self._deck_changed()

    def _suspend_current(self) -> None:
        if self.current_index >= len(self.queue):
            QMessageBox.information(self, "暂停复习卡", "当前没有可暂停的复习卡。")
            return
        excerpt = self.queue[self.current_index][1]
        self.service.suspend_cards([excerpt.id])
        self.queue.pop(self.current_index)
        self._show_card()
        self._refresh_statistics()

    def _resume_suspended(self) -> None:
        deck = str(self.deck_combo.currentData() or "") or None
        count = self.service.resume_all(self.book_id, deck=deck)
        self.queue = self.service.due_excerpts(self.book_id, deck=deck)
        self.current_index = 0
        self._show_card()
        self._refresh_statistics()
        QMessageBox.information(self, "恢复暂停卡", f"已恢复 {count} 张复习卡。")

    def _reset_current(self) -> None:
        if self.current_index >= len(self.queue):
            QMessageBox.information(self, "重置复习卡", "当前没有可重置的复习卡。")
            return
        excerpt = self.queue[self.current_index][1]
        self.service.reset_card(excerpt.id)
        self._deck_changed()

    def _refresh_statistics(self) -> None:
        stats = self.service.statistics(self.book_id)
        difficult = "、".join(stats.difficult_titles) or "暂无"
        remaining_goal = max(0, self.daily_goal - stats.reviewed_today)
        self.stats_label.setText(
            f"今日 {stats.reviewed_today}/{self.daily_goal}  ·  还差 {remaining_goal}  ·  "
            f"到期 {stats.due_count}  ·  暂停 {stats.suspended_count}\n"
            f"连续 {stats.streak_days} 天  ·  历史保持率 {stats.retention:.0%}  ·  难点：{difficult}"
        )
        levels = "·░▒▓█"
        max_count = max([count for _day, count in stats.heatmap] or [0])
        blocks = []
        for _day, count in stats.heatmap:
            index = 0 if max_count == 0 else min(4, round(count / max_count * 4))
            blocks.append(levels[index])
        self.heatmap_label.setText("最近 42 天：" + "".join(blocks))

    @staticmethod
    def _review_sides(excerpt, book_title: str) -> tuple[str, str]:  # type: ignore[no-untyped-def]
        content = excerpt.content.strip()
        if excerpt.source_type == "ai_review_card":
            marker = "\n\n答案："
            if content.startswith("问题：") and marker in content:
                question, answer = content.split(marker, 1)
                front = f"{question.removeprefix('问题：').strip()}\n\n—— {book_title}"
                return front, answer.strip()
        if excerpt.questions:
            front = "\n".join(excerpt.questions)
            back = f"{excerpt.summary or excerpt.content}\n\n—— {book_title}"
            return front, back
        return f"{content}\n\n—— {book_title}", ""

    def _export_anki(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self, "导出 Anki", str(Path.home() / "读书笔记.apkg"), "Anki (*.apkg)"
        )
        if not filename:
            return
        deck = str(self.deck_combo.currentData() or "")
        cards = self.database.list_review_cards(self.book_id)
        allowed_ids = {
            card.excerpt_id for card in cards if not deck or card.deck == deck
        }
        excerpts = [
            item
            for item in self.database.list_excerpts(self.book_id, limit=10000)
            if item.id in allowed_ids
        ]
        try:
            self.service.export_anki(excerpts, Path(filename))
            QMessageBox.information(self, "导出完成", f"已导出 {len(excerpts)} 张卡片。")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))


class BookAiDialog(QDialog):
    run_requested = Signal(str, list, bool, str)
    save_requested = Signal(object)
    citation_activated = Signal(str)

    def __init__(self, books: list[Book], current_book_id: str, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.result: AiAnswer | None = None
        self.parent_answer_id = ""
        self.setWindowTitle("书籍 AI 总结与问答")
        self.resize(980, 760)
        self.books = QListWidget()
        self.books.setMaximumHeight(150)
        for book in books:
            item = QListWidgetItem(book.title)
            item.setData(Qt.ItemDataRole.UserRole, book.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if book.id == current_book_id else Qt.CheckState.Unchecked
            )
            self.books.addItem(item)
        self.question = QLineEdit()
        self.question.setPlaceholderText("输入问题，或直接生成书籍综合总结")
        self.context_label = QLabel("上下文尚未生成")
        self.context_label.setStyleSheet("color:#667085")
        self.followup_check = QCheckBox("带上当前回答追问")
        self.followup_check.setEnabled(False)
        ask_button = QPushButton(qta.icon("fa5s.comment-dots"), "提问")
        summary_button = QPushButton(qta.icon("fa5s.magic"), "生成综合总结")
        ask_button.clicked.connect(lambda: self._run(False))
        summary_button.clicked.connect(lambda: self._run(True))
        self.answer = QTextBrowser()
        self.citations = QListWidget()
        self.citations.setMaximumHeight(120)
        self.citations.itemDoubleClicked.connect(
            lambda item: self.citation_activated.emit(
                str(item.data(Qt.ItemDataRole.UserRole))
            )
        )
        self.history = QListWidget()
        self.history.setMaximumHeight(150)
        self.history.itemDoubleClicked.connect(self._load_history_answer)
        self.usage_label = QLabel("用量尚未生成")
        self.usage_label.setStyleSheet("color:#667085")
        self.save_button = QPushButton(qta.icon("fa5s.project-diagram"), "保存为专题")
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(lambda: self.save_requested.emit(self.result))
        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_box.rejected.connect(self.accept)
        form = QFormLayout()
        form.addRow("选择书籍", self.books)
        form.addRow("问题", self.question)
        form.addRow("追问", self.followup_check)
        action_row = QHBoxLayout()
        action_row.addWidget(ask_button)
        action_row.addWidget(summary_button)
        action_row.addStretch(1)
        action_row.addWidget(self.save_button)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.context_label)
        layout.addLayout(action_row)
        layout.addWidget(QLabel("回答"))
        layout.addWidget(self.answer, 1)
        layout.addWidget(self.usage_label)
        layout.addWidget(QLabel("引用摘录（双击跳转）"))
        layout.addWidget(self.citations)
        layout.addWidget(QLabel("AI 历史（双击回看）"))
        layout.addWidget(self.history)
        layout.addWidget(close_box)

    def selected_book_ids(self) -> list[str]:
        return [
            str(self.books.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(self.books.count())
            if self.books.item(index).checkState() == Qt.CheckState.Checked
        ]

    def _run(self, summary: bool) -> None:
        book_ids = self.selected_book_ids()
        if not book_ids:
            QMessageBox.information(self, "AI 问答", "请至少选择一本书。")
            return
        if not summary and not self.question.text().strip():
            QMessageBox.information(self, "AI 问答", "请输入问题。")
            return
        self.answer.setPlainText("AI 正在分析摘录，请稍候……")
        parent_id = self.parent_answer_id if self.followup_check.isChecked() else ""
        self.run_requested.emit(self.question.text().strip(), book_ids, summary, parent_id)

    def set_result(self, result: AiAnswer, database: Database) -> None:
        self.result = result
        self.answer.setPlainText(result.answer)
        self.usage_label.setText(
            f"输入约 {result.prompt_tokens} token · 输出约 {result.completion_tokens} token · "
            f"估算费用 {result.estimated_cost:.6f}"
        )
        self.citations.clear()
        for excerpt_id in result.citations:
            excerpt = database.get_excerpt(excerpt_id)
            item = QListWidgetItem(excerpt.title if excerpt else excerpt_id)
            item.setData(Qt.ItemDataRole.UserRole, excerpt_id)
            self.citations.addItem(item)
        self.save_button.setEnabled(bool(result.citations))
        self.followup_check.setEnabled(True)

    def set_stream_text(self, text: str) -> None:
        self.answer.setPlainText(text)

    def set_context_info(self, selected: int, total: int, characters: int) -> None:
        self.context_label.setText(
            f"本地重排后使用 {selected}/{total} 条摘录，约 {characters:,} 字符"
        )

    def set_error(self, error: str) -> None:
        self.answer.setPlainText(f"AI 请求失败：{error}")

    def set_history(
        self,
        conversations: list[AiConversation],
        versions: list[AiAnswerVersion],
    ) -> None:
        del conversations
        current_id = self.parent_answer_id
        self.history.clear()
        for version in versions:
            item = QListWidgetItem(
                f"v{version.version} · {version.created_at[:16]} · {version.question[:36]}"
            )
            item.setData(Qt.ItemDataRole.UserRole, version)
            self.history.addItem(item)
            if version.id == current_id:
                self.history.setCurrentItem(item)

    def _load_history_answer(self, item: QListWidgetItem) -> None:
        version = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(version, AiAnswerVersion):
            return
        self.parent_answer_id = version.id
        self.question.setText(version.question)
        self.answer.setPlainText(version.answer)
        self.usage_label.setText(
            f"v{version.version} · 模型 {version.model or '未记录'} · "
            f"输入约 {version.prompt_tokens} token · 输出约 {version.completion_tokens} token · "
            f"估算费用 {version.estimated_cost:.6f}"
        )
        self.citations.clear()
        for excerpt_id in version.citations:
            citation = QListWidgetItem(excerpt_id)
            citation.setData(Qt.ItemDataRole.UserRole, excerpt_id)
            self.citations.addItem(citation)
        self.followup_check.setEnabled(True)


class CaptureInboxDialog(QDialog):
    action_requested = Signal(str)

    def __init__(self, captures: list[CaptureItem], books: list[Book], parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.setWindowTitle("网页剪藏收件箱")
        self.resize(900, 600)
        self.items = QListWidget()
        for capture in captures:
            item = QListWidgetItem(f"{capture.title}\n{capture.url or capture.created_at}")
            item.setData(Qt.ItemDataRole.UserRole, capture.id)
            self.items.addItem(item)
        self.items.currentItemChanged.connect(self._select)
        self.preview = QTextBrowser()
        self.preview.setPlaceholderText("收件箱为空")
        self._captures = {item.id: item for item in captures}
        self.book_combo = QComboBox()
        for book in books:
            self.book_combo.addItem(book.title, book.id)
        import_button = QPushButton(qta.icon("fa5s.inbox"), "转为摘录")
        snapshot_button = QPushButton(qta.icon("fa5s.archive"), "查看网页快照")
        delete_button = QPushButton(qta.icon("fa5s.trash-alt"), "删除")
        self.action_buttons = (import_button, snapshot_button, delete_button)
        import_button.clicked.connect(lambda: self.action_requested.emit("import"))
        snapshot_button.clicked.connect(lambda: self.action_requested.emit("snapshot"))
        delete_button.clicked.connect(lambda: self.action_requested.emit("delete"))
        splitter = QSplitter()
        splitter.addWidget(self.items)
        splitter.addWidget(self.preview)
        splitter.setSizes([330, 570])
        row = QHBoxLayout()
        row.addWidget(QLabel("保存到"))
        row.addWidget(self.book_combo, 1)
        row.addWidget(import_button)
        row.addWidget(snapshot_button)
        row.addWidget(delete_button)
        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_box.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addLayout(row)
        layout.addWidget(close_box)
        if self.items.count():
            self.items.setCurrentRow(0)
        else:
            self._select(None)

    def _select(self, current: QListWidgetItem | None, _previous=None) -> None:  # type: ignore[no-untyped-def]
        item = self.selected_capture()
        for button in self.action_buttons:
            button.setEnabled(item is not None)
        self.book_combo.setEnabled(item is not None)
        self.preview.setPlainText(
            f"{item.title}\n\n{item.content}\n\n来源：{item.url}" if item else ""
        )

    def selected_capture(self) -> CaptureItem | None:
        current = self.items.currentItem()
        return self._captures.get(str(current.data(Qt.ItemDataRole.UserRole))) if current else None

    def selected_book_id(self) -> str:
        return str(self.book_combo.currentData() or "")

    def remove_selected(self) -> None:
        capture = self.selected_capture()
        if not capture:
            return
        row = self.items.currentRow()
        self._captures.pop(capture.id)
        self.items.takeItem(row)
        self.items.setCurrentRow(min(row, self.items.count() - 1))


class MultiFormatExportDialog(QDialog):
    def __init__(
        self, books: list[Book], current_book_id: str, parent=None
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.setWindowTitle("多格式导出")
        self.resize(620, 520)
        self.books = QListWidget()
        for book in books:
            item = QListWidgetItem(book.title)
            item.setData(Qt.ItemDataRole.UserRole, book.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if book.id == current_book_id
                else Qt.CheckState.Unchecked
            )
            self.books.addItem(item)
        self.format_combo = QComboBox()
        self.format_combo.addItem("Word 文档 (.docx)", "docx")
        self.format_combo.addItem("PDF 文档 (.pdf)", "pdf")
        self.format_combo.addItem("HTML 网页 (.html)", "html")
        self.format_combo.addItem("Obsidian Vault 目录", "obsidian")
        self.template_combo = QComboBox()
        self.template_combo.addItem("完整笔记", "full")
        self.template_combo.addItem("仅摘录正文", "excerpt")
        self.template_combo.addItem("复习提纲", "review")
        self.incremental_check = QCheckBox("Obsidian 增量发布（内容未变时不重写）")
        self.path_edit = QLineEdit()
        browse = QPushButton(qta.icon("fa5s.folder-open"), "选择")
        browse.clicked.connect(self._browse)
        path_row = QHBoxLayout()
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse)
        form = QFormLayout()
        form.addRow("书籍", self.books)
        form.addRow("格式", self.format_combo)
        form.addRow("模板", self.template_combo)
        form.addRow("发布方式", self.incremental_check)
        form.addRow("保存位置", path_row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def format_name(self) -> str:
        return str(self.format_combo.currentData())

    def target(self) -> Path:
        return Path(self.path_edit.text())

    def template_name(self) -> str:
        return str(self.template_combo.currentData())

    def incremental(self) -> bool:
        return self.incremental_check.isChecked()

    def selected_book_ids(self) -> list[str]:
        return [
            str(self.books.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(self.books.count())
            if self.books.item(index).checkState() == Qt.CheckState.Checked
        ]

    def _browse(self) -> None:
        value = QFileDialog.getExistingDirectory(self, "选择导出目录", str(Path.home()))
        if value:
            self.path_edit.setText(value)

    def _accept(self) -> None:
        if not self.path_edit.text().strip():
            QMessageBox.information(self, "导出", "请选择保存位置。")
            return
        if not self.selected_book_ids():
            QMessageBox.information(self, "导出", "请至少选择一本书。")
            return
        self.accept()


class TemplateExportDialog(QDialog):
    def __init__(
        self,
        books: list[Book],
        current_book_id: str,
        initial_template: str = "",
        parent=None,
    ) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.setWindowTitle("模板导出")
        self.resize(820, 680)
        self.book_combo = QComboBox()
        for book in books:
            self.book_combo.addItem(book.title, book.id)
        self.book_combo.setCurrentIndex(max(0, self.book_combo.findData(current_book_id)))
        self.path_edit = QLineEdit()
        browse = QPushButton(qta.icon("fa5s.folder-open"), "选择")
        browse.clicked.connect(self._browse)
        path_row = QHBoxLayout()
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse)
        self.template_edit = QTextEdit(initial_template or DEFAULT_MARKDOWN_TEMPLATE)
        self.template_edit.setAcceptRichText(False)
        self.template_edit.setPlaceholderText("使用 {{book.title}}、{{#excerpts}}...{{/excerpts}} 等占位符")
        form = QFormLayout()
        form.addRow("书籍", self.book_combo)
        form.addRow("保存位置", path_row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(QLabel("模板"))
        layout.addWidget(self.template_edit, 1)
        layout.addWidget(buttons)

    def selected_book_id(self) -> str:
        return str(self.book_combo.currentData() or "")

    def target(self) -> Path:
        return Path(self.path_edit.text())

    def template_text(self) -> str:
        return self.template_edit.toPlainText()

    def _browse(self) -> None:
        value, _ = QFileDialog.getSaveFileName(
            self, "模板导出", str(Path.home() / "读书笔记.md"), "Markdown (*.md)"
        )
        if value:
            self.path_edit.setText(value)

    def _accept(self) -> None:
        if not self.selected_book_id():
            QMessageBox.information(self, "模板导出", "请选择书籍。")
            return
        if not self.path_edit.text().strip():
            QMessageBox.information(self, "模板导出", "请选择保存位置。")
            return
        if not self.template_text().strip():
            QMessageBox.information(self, "模板导出", "模板不能为空。")
            return
        self.accept()


class SyncConflictDialog(QDialog):
    def __init__(self, library_dir: Path, conflicts: list[str], parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.library_dir = library_dir
        self.action = ""
        self.setWindowTitle("同步冲突中心")
        self.resize(860, 560)
        self.items = QListWidget()
        for conflict in conflicts:
            item = QListWidgetItem(conflict)
            item.setData(Qt.ItemDataRole.UserRole, conflict)
            self.items.addItem(item)
        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.items.currentItemChanged.connect(self._load_preview)
        open_button = QPushButton(qta.icon("fa5s.external-link-alt"), "打开文件")
        rebuild_button = QPushButton(qta.icon("fa5s.sync-alt"), "重建索引")
        close_button = QPushButton("关闭")
        open_button.clicked.connect(lambda: self._finish("open"))
        rebuild_button.clicked.connect(lambda: self._finish("rebuild"))
        close_button.clicked.connect(self.reject)
        splitter = QSplitter()
        splitter.addWidget(self.items)
        splitter.addWidget(self.preview)
        splitter.setSizes([320, 540])
        row = QHBoxLayout()
        row.addWidget(open_button)
        row.addWidget(rebuild_button)
        row.addStretch(1)
        row.addWidget(close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addLayout(row)
        if self.items.count():
            self.items.setCurrentRow(0)

    def selected_relative(self) -> str:
        item = self.items.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else ""

    def selected_path(self) -> Path:
        return self.library_dir / Path(self.selected_relative())

    def _load_preview(self, current: QListWidgetItem | None, _previous=None) -> None:  # type: ignore[no-untyped-def]
        if not current:
            self.preview.clear()
            return
        path = self.library_dir / Path(str(current.data(Qt.ItemDataRole.UserRole)))
        if not path.exists():
            self.preview.setPlainText("文件不存在。")
            return
        try:
            self.preview.setPlainText(path.read_text(encoding="utf-8")[:12000])
        except UnicodeDecodeError:
            self.preview.setPlainText(f"二进制或非文本文件：{path.name}")

    def _finish(self, action: str) -> None:
        if not self.selected_relative():
            self.items.setFocus()
            return
        self.action = action
        self.accept()
