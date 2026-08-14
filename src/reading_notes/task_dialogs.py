from __future__ import annotations

from datetime import datetime

import qtawesome as qta
from PySide6.QtCore import QDateTime, QTime, Qt, Signal
from PySide6.QtGui import QColor, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from reading_notes.models import TaskItem
from reading_notes.task_service import TaskService


KIND_LABELS = {"task": "任务", "reminder": "提醒"}
SCOPE_LABELS = {
    "today": "当日",
    "week": "本周",
    "long_term": "长期",
    "temporary": "临时",
}
RECURRENCE_LABELS = {
    "none": "不重复",
    "hourly": "每小时",
    "daily": "每天",
    "weekly": "每周",
    "monthly": "每月",
}
URGENCY_LABELS = {1: "低", 2: "一般", 3: "高", 4: "紧急"}
IMPORTANCE_LABELS = {1: "较低", 2: "一般", 3: "重要", 4: "非常重要"}


class TaskEditDialog(QDialog):
    def __init__(self, task: TaskItem | None = None, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.task = task
        self.setWindowTitle("编辑任务" if task else "新建任务")
        self.resize(520, 440)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("要做什么")
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("任务", "task")
        self.kind_combo.addItem("提醒 / 打卡", "reminder")
        self.scope_combo = QComboBox()
        for value, label in SCOPE_LABELS.items():
            self.scope_combo.addItem(label, value)
        self.urgency_combo = QComboBox()
        self.importance_combo = QComboBox()
        for value, label in (
            (1, "1 · 低"),
            (2, "2 · 一般"),
            (3, "3 · 高"),
            (4, "4 · 紧急"),
        ):
            self.urgency_combo.addItem(label, value)
        for value, label in (
            (1, "1 · 较低"),
            (2, "2 · 一般"),
            (3, "3 · 重要"),
            (4, "4 · 非常重要"),
        ):
            self.importance_combo.addItem(label, value)

        self.due_check = QCheckBox("设置截止 / 首次提醒时间")
        self.due_edit = QDateTimeEdit()
        self.due_edit.setCalendarPopup(True)
        self.due_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        next_hour = QDateTime.currentDateTime().addSecs(3600)
        next_hour.setTime(QTime(next_hour.time().hour(), 0))
        self.due_edit.setDateTime(next_hour)
        self.recurrence_combo = QComboBox()
        for value, label in RECURRENCE_LABELS.items():
            self.recurrence_combo.addItem(label, value)
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 365)
        self.interval_spin.setSuffix(" 个周期")
        self.notes_edit = QTextEdit()
        self.notes_edit.setAcceptRichText(False)
        self.notes_edit.setPlaceholderText("补充说明（可选）")

        due_row = QHBoxLayout()
        due_row.setContentsMargins(0, 0, 0, 0)
        due_row.addWidget(self.due_check)
        due_row.addWidget(self.due_edit, 1)
        due_widget = QWidget()
        due_widget.setLayout(due_row)
        repeat_row = QHBoxLayout()
        repeat_row.setContentsMargins(0, 0, 0, 0)
        repeat_row.addWidget(self.recurrence_combo, 1)
        repeat_row.addWidget(self.interval_spin)
        repeat_widget = QWidget()
        repeat_widget.setLayout(repeat_row)

        form = QFormLayout()
        form.addRow("内容", self.title_edit)
        form.addRow("类型", self.kind_combo)
        form.addRow("任务范围", self.scope_combo)
        form.addRow("紧急程度", self.urgency_combo)
        form.addRow("重要级别", self.importance_combo)
        form.addRow("时间", due_widget)
        form.addRow("重复", repeat_widget)
        form.addRow("备注", self.notes_edit)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        self.kind_combo.currentIndexChanged.connect(self._update_mode)
        self.due_check.toggled.connect(self.due_edit.setEnabled)
        self.recurrence_combo.currentIndexChanged.connect(self._update_repeat)
        if task:
            self._load(task)
        else:
            self.urgency_combo.setCurrentIndex(1)
            self.importance_combo.setCurrentIndex(1)
        self._update_mode()
        self._update_repeat()

    def values(self) -> dict[str, object]:
        due_at = ""
        if self.due_check.isChecked():
            timestamp = self.due_edit.dateTime().toSecsSinceEpoch()
            due_at = datetime.fromtimestamp(timestamp).astimezone().isoformat(
                timespec="seconds"
            )
        return {
            "title": self.title_edit.text().strip(),
            "kind": str(self.kind_combo.currentData()),
            "scope": str(self.scope_combo.currentData()),
            "urgency": int(self.urgency_combo.currentData()),
            "importance": int(self.importance_combo.currentData()),
            "notes": self.notes_edit.toPlainText().strip(),
            "due_at": due_at,
            "recurrence": str(self.recurrence_combo.currentData()),
            "recurrence_interval": self.interval_spin.value(),
        }

    def _load(self, task: TaskItem) -> None:
        self.title_edit.setText(task.title)
        self._select_data(self.kind_combo, task.kind)
        self._select_data(self.scope_combo, task.scope)
        self._select_data(self.urgency_combo, task.urgency)
        self._select_data(self.importance_combo, task.importance)
        self.notes_edit.setPlainText(task.notes)
        self.due_check.setChecked(bool(task.due_at))
        if task.due_at:
            due = QDateTime.fromString(task.due_at, Qt.DateFormat.ISODate)
            if due.isValid():
                self.due_edit.setDateTime(due)
        self._select_data(self.recurrence_combo, task.recurrence)
        self.interval_spin.setValue(task.recurrence_interval)

    def _update_mode(self) -> None:
        reminder = self.kind_combo.currentData() == "reminder"
        self.scope_combo.setEnabled(not reminder)
        self.recurrence_combo.setEnabled(reminder)
        if reminder:
            self.due_check.setChecked(True)
        else:
            self._select_data(self.recurrence_combo, "none")
        self.due_check.setEnabled(not reminder)
        self.due_edit.setEnabled(self.due_check.isChecked())
        self._update_repeat()

    def _update_repeat(self) -> None:
        repeating = self.recurrence_combo.currentData() != "none"
        self.interval_spin.setVisible(repeating)

    def _validate(self) -> None:
        if not self.title_edit.text().strip():
            self.title_edit.setFocus()
            return
        if self.kind_combo.currentData() == "reminder" and not self.due_check.isChecked():
            self.due_check.setFocus()
            return
        self.accept()

    @staticmethod
    def _select_data(combo: QComboBox, value: object) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)


class TaskListWidget(QListWidget):
    order_changed = Signal()

    def dropEvent(self, event: QDropEvent) -> None:
        super().dropEvent(event)
        self.order_changed.emit()


class TaskManagerDialog(QDialog):
    def __init__(self, service: TaskService, parent=None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(parent)
        self.service = service
        self.tasks: dict[str, TaskItem] = {}
        self.setWindowTitle("任务与打卡")
        self.resize(920, 650)

        self.stats_label = QLabel()
        self.stats_label.setStyleSheet("font-weight:600;color:#344054;padding:4px 0")
        self.status_combo = QComboBox()
        self.status_combo.addItem("待办", "pending")
        self.status_combo.addItem("已完成", "completed")
        self.status_combo.addItem("全部", "all")
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("全部类型", "all")
        self.kind_combo.addItem("任务", "task")
        self.kind_combo.addItem("提醒 / 打卡", "reminder")
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("紧急程度 → 重要级别", "priority")
        self.sort_combo.addItem("手动排序", "manual")
        filters = QHBoxLayout()
        filters.addWidget(self.stats_label, 1)
        filters.addWidget(self.status_combo)
        filters.addWidget(self.kind_combo)
        filters.addWidget(self.sort_combo)

        self.task_list = TaskListWidget()
        self.task_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.task_list.order_changed.connect(self._save_order)
        self.task_list.currentItemChanged.connect(self._selection_changed)
        self.task_list.itemDoubleClicked.connect(lambda _item: self.edit_task())
        self.history_list = QListWidget()
        self.history_list.setAlternatingRowColors(True)
        history_panel = QWidget()
        history_layout = QVBoxLayout(history_panel)
        history_layout.setContentsMargins(8, 0, 0, 0)
        history_layout.addWidget(QLabel("最近完成 / 打卡"))
        history_layout.addWidget(self.history_list, 1)
        splitter = QSplitter()
        splitter.addWidget(self.task_list)
        splitter.addWidget(history_panel)
        splitter.setSizes([600, 300])

        self.add_button = QPushButton(
            qta.icon("fa5s.plus", color="#0b65d8"), "新建"
        )
        self.edit_button = QPushButton(
            qta.icon("fa5s.edit", color="#475467"), "编辑"
        )
        self.complete_button = QPushButton(
            qta.icon("fa5s.check", color="#027a48"), "完成"
        )
        self.delete_button = QPushButton(
            qta.icon("fa5s.trash-alt", color="#c62828"), "删除"
        )
        close_button = QPushButton("关闭")
        self.add_button.clicked.connect(self.add_task)
        self.edit_button.clicked.connect(self.edit_task)
        self.complete_button.clicked.connect(self.complete_task)
        self.delete_button.clicked.connect(self.delete_task)
        close_button.clicked.connect(self.accept)
        actions = QHBoxLayout()
        actions.addWidget(self.add_button)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.complete_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        actions.addWidget(close_button)

        layout = QVBoxLayout(self)
        layout.addLayout(filters)
        layout.addWidget(splitter, 1)
        layout.addLayout(actions)
        self.status_combo.currentIndexChanged.connect(self.refresh)
        self.kind_combo.currentIndexChanged.connect(self.refresh)
        self.sort_combo.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        selected_id = self._selected_id()
        items = self.service.list_items(
            status=str(self.status_combo.currentData()),
            kind=str(self.kind_combo.currentData()),
            sort_mode=str(self.sort_combo.currentData()),
        )
        self.tasks = {task.id: task for task in items}
        self.task_list.blockSignals(True)
        self.task_list.clear()
        selected_item = None
        for task in items:
            item = QListWidgetItem(self._task_text(task))
            item.setData(Qt.ItemDataRole.UserRole, task.id)
            item.setToolTip(task.notes or task.title)
            if not task.active:
                item.setIcon(qta.icon("fa5s.check-circle", color="#667085"))
                item.setForeground(QColor("#667085"))
            else:
                self._style_active_item(item, task)
            self.task_list.addItem(item)
            if task.id == selected_id:
                selected_item = item
        self.task_list.setCurrentItem(selected_item or self.task_list.item(0))
        self.task_list.blockSignals(False)
        manual = self.sort_combo.currentData() == "manual"
        self.task_list.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove
            if manual
            else QAbstractItemView.DragDropMode.NoDragDrop
        )
        self.task_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        summary = self.service.dashboard()
        self.stats_label.setText(
            f"待办 {summary.pending_count}  ·  逾期 {summary.overdue_count}  ·  今日完成 {summary.completed_today}"
        )
        self._refresh_history()
        self._selection_changed()

    def add_task(self) -> None:
        dialog = TaskEditDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            task = self.service.create(**dialog.values())  # type: ignore[arg-type]
        except ValueError as exc:
            QMessageBox.warning(self, "新建失败", str(exc))
            return
        self.refresh()
        self._select_task(task.id)

    def edit_task(self) -> None:
        task = self._selected_task()
        if not task:
            return
        dialog = TaskEditDialog(task, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.service.update(task.id, **dialog.values())
        except ValueError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.refresh()
        self._select_task(task.id)

    def complete_task(self) -> None:
        task = self._selected_task()
        if not task:
            return
        if task.active:
            self.service.complete(task.id)
        else:
            self.service.reopen(task.id)
        self.refresh()

    def delete_task(self) -> None:
        task = self._selected_task()
        if not task:
            return
        answer = QMessageBox.warning(
            self,
            "删除任务",
            f"确定删除“{task.title}”吗？相关完成和打卡记录也会删除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.service.delete(task.id)
        self.refresh()

    def _save_order(self) -> None:
        ids = [
            str(self.task_list.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(self.task_list.count())
        ]
        self.service.reorder(ids)
        self.refresh()

    def _selection_changed(self, *_args) -> None:  # type: ignore[no-untyped-def]
        task = self._selected_task()
        enabled = task is not None
        self.edit_button.setEnabled(enabled)
        self.delete_button.setEnabled(enabled)
        self.complete_button.setEnabled(enabled)
        if task and not task.active:
            self.complete_button.setText("恢复")
            self.complete_button.setIcon(qta.icon("fa5s.undo", color="#0b65d8"))
        else:
            self.complete_button.setText("打卡" if task and task.kind == "reminder" else "完成")
            self.complete_button.setIcon(qta.icon("fa5s.check", color="#027a48"))

    def _refresh_history(self) -> None:
        self.history_list.clear()
        task_names = {task.id: task.title for task in self.service.database.list_tasks()}
        for event in self.service.database.list_task_completions(limit=200):
            completed = event.completed_at.replace("T", " ")[:16]
            title = task_names.get(event.task_id, "已删除任务")
            suffix = ""
            if event.scheduled_for:
                suffix = f"\n计划：{event.scheduled_for.replace('T', ' ')[:16]}"
            self.history_list.addItem(f"{completed}  {title}{suffix}")

    def _selected_id(self) -> str:
        item = self.task_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else ""

    def _selected_task(self) -> TaskItem | None:
        return self.tasks.get(self._selected_id())

    def _select_task(self, task_id: str) -> None:
        for index in range(self.task_list.count()):
            item = self.task_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == task_id:
                self.task_list.setCurrentItem(item)
                return

    @staticmethod
    def _task_text(task: TaskItem) -> str:
        parts = [KIND_LABELS.get(task.kind, task.kind)]
        if task.kind == "task":
            parts.append(SCOPE_LABELS.get(task.scope, task.scope))
        if task.due_at:
            parts.append(task.due_at.replace("T", " ")[:16])
        if task.recurrence != "none":
            repeat = RECURRENCE_LABELS.get(task.recurrence, task.recurrence)
            if task.recurrence_interval > 1:
                unit = {
                    "hourly": "小时",
                    "daily": "天",
                    "weekly": "周",
                    "monthly": "月",
                }.get(task.recurrence, "周期")
                repeat = f"每 {task.recurrence_interval} {unit}"
            parts.append(repeat)
        urgency = URGENCY_LABELS.get(task.urgency, str(task.urgency))
        importance = IMPORTANCE_LABELS.get(task.importance, str(task.importance))
        parts.extend([f"紧急：{urgency}", f"重要：{importance}"])
        return f"{task.title}\n{' · '.join(parts)}"

    @staticmethod
    def _style_active_item(item: QListWidgetItem, task: TaskItem) -> None:
        high_urgency = task.urgency >= 3
        high_importance = task.importance >= 3
        if high_urgency and high_importance:
            item.setIcon(qta.icon("fa5s.exclamation-triangle", color="#b42318"))
            item.setBackground(QColor("#fee4e2"))
            item.setForeground(QColor("#912018"))
        elif high_urgency:
            item.setIcon(qta.icon("fa5s.bolt", color="#b54708"))
            item.setBackground(QColor("#fff1d6"))
            item.setForeground(QColor("#93370d"))
        elif high_importance:
            item.setIcon(qta.icon("fa5s.star", color="#9a6700"))
            item.setBackground(QColor("#fff8c5"))
            item.setForeground(QColor("#7a4d00"))
        elif task.kind == "reminder":
            item.setIcon(qta.icon("fa5s.bell", color="#b54708"))
        else:
            item.setIcon(qta.icon("fa5s.tasks", color="#0b65d8"))
        if high_urgency or high_importance:
            font = item.font()
            font.setBold(True)
            item.setFont(font)
