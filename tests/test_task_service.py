from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from reading_notes.database import Database
from reading_notes.note_service import NoteService
from reading_notes.package_service import ReaderPackService
from reading_notes.models import TaskItem
from reading_notes.task_dialogs import TaskManagerDialog
from reading_notes.task_service import TaskService


LOCAL = timezone(timedelta(hours=8))


def test_task_priority_labels_are_human_readable() -> None:
    text = TaskManagerDialog._task_text(
        TaskItem(id="priority", title="优先处理", urgency=4, importance=3)
    )

    assert "紧急：紧急" in text
    assert "重要：重要" in text


def test_tasks_support_priority_sort_manual_order_and_completion(tmp_path: Path) -> None:
    database = Database(tmp_path / ".reader" / "index.db")
    try:
        service = TaskService(database)
        normal = service.create("整理桌面", urgency=2, importance=2)
        important = service.create("提交材料", urgency=3, importance=4)
        urgent = service.create("处理临时故障", urgency=4, importance=1)

        assert [item.id for item in service.list_items()] == [urgent.id, important.id, normal.id]

        service.reorder([normal.id, urgent.id, important.id])
        assert [item.id for item in service.list_items(sort_mode="manual")] == [
            normal.id,
            urgent.id,
            important.id,
        ]

        completed_at = datetime(2026, 8, 14, 12, 0, tzinfo=LOCAL)
        completed = service.complete(normal.id, completed_at)
        assert not completed.active
        assert completed.completed_at == completed_at.isoformat(timespec="seconds")
        assert len(database.list_task_completions(normal.id)) == 1
        assert [item.id for item in service.list_items(status="completed")] == [normal.id]

        assert service.reopen(normal.id).active
    finally:
        database.close()


def test_recurring_reminder_records_checkin_and_moves_to_next_occurrence(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / ".reader" / "index.db")
    try:
        service = TaskService(database)
        reminder = service.create(
            "每日读书",
            kind="reminder",
            due_at="2026-08-13T09:00:00+08:00",
            recurrence="daily",
        )

        due_at = datetime(2026, 8, 14, 10, 0, tzinfo=LOCAL)
        assert [item.id for item in service.due_reminders(due_at)] == [reminder.id]
        assert service.due_reminders(due_at) == []

        updated = service.complete(reminder.id, due_at)
        assert updated.active
        assert updated.completed_at == ""
        assert updated.due_at == "2026-08-15T09:00:00+08:00"
        completion = database.list_task_completions(reminder.id)[0]
        assert completion.scheduled_for == "2026-08-13T09:00:00+08:00"
        assert completion.completed_at == due_at.isoformat(timespec="seconds")
    finally:
        database.close()


def test_hourly_and_monthly_recurrence_skip_missed_times_without_losing_month_day(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / ".reader" / "index.db")
    try:
        service = TaskService(database)
        hourly = service.create(
            "喝水和活动",
            kind="reminder",
            due_at="2026-08-14T08:00:00+08:00",
            recurrence="hourly",
        )
        monthly = service.create(
            "去图书馆",
            kind="reminder",
            due_at="2026-01-31T09:00:00+08:00",
            recurrence="monthly",
        )

        hourly = service.complete(
            hourly.id, datetime(2026, 8, 14, 10, 30, tzinfo=LOCAL)
        )
        monthly = service.complete(
            monthly.id, datetime(2026, 2, 1, 10, 0, tzinfo=LOCAL)
        )
        assert hourly.due_at == "2026-08-14T11:00:00+08:00"
        assert monthly.due_at == "2026-02-28T09:00:00+08:00"

        monthly = service.complete(
            monthly.id, datetime(2026, 2, 28, 10, 0, tzinfo=LOCAL)
        )
        assert monthly.due_at == "2026-03-31T09:00:00+08:00"
    finally:
        database.close()


def test_library_readerpack_migrates_tasks_and_checkins(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source_database = Database(source / ".reader" / "index.db")
    try:
        source_notes = NoteService(source, source_database)
        source_tasks = TaskService(source_database)
        task = source_tasks.create(
            "每周户外",
            kind="reminder",
            due_at="2026-08-16T09:00:00+08:00",
            recurrence="weekly",
            urgency=3,
            importance=4,
        )
        source_tasks.complete(task.id, datetime(2026, 8, 16, 11, 0, tzinfo=LOCAL))
        package = tmp_path / "tasks.readerpack"
        preview = ReaderPackService(source_notes, source_database).export_package(package)
        assert preview.task_count == 1
        assert preview.task_completion_count == 1

        target = tmp_path / "target"
        target_database = Database(target / ".reader" / "index.db")
        try:
            target_notes = NoteService(target, target_database)
            result = ReaderPackService(target_notes, target_database).import_package(package)
            restored = target_database.get_task(task.id)
            assert restored is not None
            assert restored.title == "每周户外"
            assert restored.due_at == "2026-08-23T09:00:00+08:00"
            assert result.imported_tasks == 1
            assert result.imported_task_completions == 1
        finally:
            target_database.close()
    finally:
        source_database.close()
