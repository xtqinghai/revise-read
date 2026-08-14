from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from reading_notes.database import Database
from reading_notes.models import TaskCompletion, TaskItem


class TaskService:
    KINDS = {"task", "reminder"}
    SCOPES = {"today", "week", "long_term", "temporary"}
    RECURRENCES = {"none", "hourly", "daily", "weekly", "monthly"}

    def __init__(self, database: Database) -> None:
        self.database = database

    def create(
        self,
        title: str,
        *,
        kind: str = "task",
        scope: str = "today",
        urgency: int = 2,
        importance: int = 2,
        notes: str = "",
        due_at: str = "",
        recurrence: str = "none",
        recurrence_interval: int = 1,
    ) -> TaskItem:
        now = self._now()
        task = TaskItem(
            id=uuid.uuid4().hex,
            title=title,
            kind=kind,
            scope=scope,
            urgency=urgency,
            importance=importance,
            notes=notes,
            due_at=due_at,
            recurrence=recurrence,
            recurrence_interval=recurrence_interval,
            sort_order=self.database.next_task_order(),
            created_at=now,
            updated_at=now,
        )
        self._normalize(task)
        self.database.upsert_task(task)
        return task

    def update(self, task_id: str, **values: object) -> TaskItem:
        task = self.require(task_id)
        old_schedule = (task.due_at, task.recurrence, task.recurrence_interval)
        editable = {
            "title",
            "kind",
            "scope",
            "urgency",
            "importance",
            "notes",
            "due_at",
            "recurrence",
            "recurrence_interval",
        }
        for key, value in values.items():
            if key in editable:
                setattr(task, key, value)
        self._normalize(task)
        if old_schedule != (task.due_at, task.recurrence, task.recurrence_interval):
            task.notified_at = ""
        task.updated_at = self._now()
        self.database.upsert_task(task)
        return task

    def require(self, task_id: str) -> TaskItem:
        task = self.database.get_task(task_id)
        if not task:
            raise ValueError("指定任务不存在")
        return task

    def list_items(
        self,
        *,
        status: str = "pending",
        kind: str = "all",
        sort_mode: str = "priority",
    ) -> list[TaskItem]:
        items = self.database.list_tasks()
        if status == "pending":
            items = [item for item in items if item.active]
        elif status == "completed":
            items = [item for item in items if not item.active]
        if kind in self.KINDS:
            items = [item for item in items if item.kind == kind]
        if sort_mode == "manual":
            return sorted(items, key=lambda item: (item.sort_order, item.created_at, item.id))
        return sorted(
            items,
            key=lambda item: (
                -item.urgency,
                -item.importance,
                not bool(item.due_at),
                item.due_at,
                item.sort_order,
            ),
        )

    def complete(self, task_id: str, completed_at: datetime | None = None) -> TaskItem:
        task = self.require(task_id)
        if not task.active:
            return task
        completed = completed_at or datetime.now().astimezone()
        completed_text = completed.isoformat(timespec="seconds")
        event = TaskCompletion(
            id=uuid.uuid4().hex,
            task_id=task.id,
            scheduled_for=task.due_at,
            completed_at=completed_text,
        )
        self.database.insert_task_completion(event)
        if task.recurrence == "none":
            task.active = False
            task.completed_at = completed_text
        else:
            task.due_at = self.next_due(task, completed)
            task.completed_at = ""
            task.notified_at = ""
        task.updated_at = completed_text
        self.database.upsert_task(task)
        return task

    def reopen(self, task_id: str) -> TaskItem:
        task = self.require(task_id)
        task.active = True
        task.completed_at = ""
        task.notified_at = ""
        task.updated_at = self._now()
        self.database.upsert_task(task)
        return task

    def delete(self, task_id: str) -> None:
        self.require(task_id)
        self.database.delete_task(task_id)

    def reorder(self, visible_task_ids: list[str]) -> None:
        visible = list(dict.fromkeys(visible_task_ids))
        remaining = [
            item.id for item in self.database.list_tasks() if item.id not in set(visible)
        ]
        self.database.reorder_tasks([*visible, *remaining])

    def due_reminders(self, at: datetime | None = None) -> list[TaskItem]:
        now = at or datetime.now().astimezone()
        due: list[TaskItem] = []
        for task in self.database.list_tasks():
            if not task.active or task.kind != "reminder" or not task.due_at:
                continue
            scheduled = self._parse(task.due_at)
            already_notified = bool(
                task.notified_at and self._parse(task.notified_at) >= scheduled
            )
            if scheduled <= now and not already_notified:
                due.append(task)
        for task in due:
            task.notified_at = now.isoformat(timespec="seconds")
            self.database.upsert_task(task)
        return sorted(due, key=lambda item: (-item.urgency, -item.importance, item.due_at))

    def dashboard(self, at: datetime | None = None) -> "TaskDashboard":
        now = at or datetime.now().astimezone()
        today = now.date().isoformat()
        items = self.database.list_tasks()
        return TaskDashboard(
            pending_count=sum(1 for item in items if item.active),
            overdue_count=sum(
                1
                for item in items
                if item.active and item.due_at and self._parse(item.due_at) < now
            ),
            completed_today=sum(
                1
                for event in self.database.list_task_completions(limit=5000)
                if event.completed_at[:10] == today
            ),
        )

    @classmethod
    def next_due(cls, task: TaskItem, after: datetime) -> str:
        if not task.due_at or task.recurrence == "none":
            return ""
        base = cls._parse(task.due_at)
        after = cls._localize(after)
        interval = max(1, int(task.recurrence_interval))
        if task.recurrence in {"hourly", "daily", "weekly"}:
            seconds = {
                "hourly": 3600,
                "daily": 86400,
                "weekly": 7 * 86400,
            }[task.recurrence] * interval
            elapsed = (after - base).total_seconds()
            jumps = max(1, int(elapsed // seconds) + 1)
            result = base + timedelta(seconds=seconds * jumps)
        elif task.recurrence == "monthly":
            anchor_day = task.recurrence_day or base.day
            result = cls._add_months(base, interval, anchor_day)
            while result <= after:
                result = cls._add_months(result, interval, anchor_day)
        else:
            raise ValueError("不支持的重复规则")
        return result.isoformat(timespec="seconds")

    def _normalize(self, task: TaskItem) -> None:
        task.title = str(task.title).strip()
        task.notes = str(task.notes).strip()
        if not task.title:
            raise ValueError("任务内容不能为空")
        if task.kind not in self.KINDS:
            raise ValueError("任务类型无效")
        if task.scope not in self.SCOPES:
            task.scope = "temporary"
        task.urgency = int(task.urgency)
        task.importance = int(task.importance)
        if task.urgency not in range(1, 5) or task.importance not in range(1, 5):
            raise ValueError("紧急程度和重要级别必须在 1 到 4 之间")
        task.recurrence_interval = max(1, int(task.recurrence_interval))
        if task.kind == "task":
            task.recurrence = "none"
        if task.recurrence not in self.RECURRENCES:
            raise ValueError("重复规则无效")
        if task.kind == "reminder" and not task.due_at:
            raise ValueError("提醒必须设置首次提醒时间")
        if task.due_at:
            due = self._parse(task.due_at)
            task.due_at = due.isoformat(timespec="seconds")
            task.recurrence_day = due.day if task.recurrence == "monthly" else 0
        else:
            task.recurrence = "none"
            task.recurrence_day = 0

    @staticmethod
    def _add_months(value: datetime, months: int, anchor_day: int) -> datetime:
        month_index = value.year * 12 + value.month - 1 + months
        year, month_zero = divmod(month_index, 12)
        month = month_zero + 1
        day = min(anchor_day, calendar.monthrange(year, month)[1])
        return value.replace(year=year, month=month, day=day)

    @staticmethod
    def _localize(value: datetime) -> datetime:
        if value.tzinfo is not None:
            return value
        return value.replace(tzinfo=datetime.now().astimezone().tzinfo)

    @classmethod
    def _parse(cls, value: str) -> datetime:
        return cls._localize(datetime.fromisoformat(value))

    @staticmethod
    def _now() -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(slots=True)
class TaskDashboard:
    pending_count: int
    overdue_count: int
    completed_today: int
