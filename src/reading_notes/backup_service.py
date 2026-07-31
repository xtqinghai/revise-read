from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from send2trash import send2trash

from reading_notes.database import Database
from reading_notes.package_service import ImportResult, PackagePreview, ReaderPackService
from reading_notes.note_service import NoteService


@dataclass(slots=True)
class RestoreResult:
    preview: PackagePreview
    imported: ImportResult


class BackupService:
    def __init__(self, notes: NoteService, database: Database) -> None:
        self.notes = notes
        self.database = database
        self.packages = ReaderPackService(notes, database)
        self.backup_dir = notes.library_dir / ".reader" / "backups"
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def create_backup(self, *, automatic: bool = False) -> PackagePreview:
        timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        kind = "auto" if automatic else "manual"
        path = self.backup_dir / f"reading-notes-{kind}-{timestamp}.readerpack"
        return self.packages.export_package(path, scope="library")

    def create_if_due(
        self, interval_hours: int = 24, retention: int = 10
    ) -> PackagePreview | None:
        backups = self.list_backups()
        if backups:
            newest = datetime.fromtimestamp(backups[0].stat().st_mtime).astimezone()
            if datetime.now().astimezone() - newest < timedelta(hours=interval_hours):
                return None
        preview = self.create_backup(automatic=True)
        self.prune(retention)
        return preview

    def list_backups(self) -> list[Path]:
        return sorted(
            self.backup_dir.glob("*.readerpack"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )

    def prune(self, retention: int) -> None:
        for path in self.list_backups()[max(1, retention) :]:
            path.unlink(missing_ok=True)

    def restore(self, package_path: Path, *, replace: bool = True) -> RestoreResult:
        preview = self.packages.preview_package(package_path)
        if not preview.valid:
            raise ValueError("；".join(preview.errors))
        if not replace:
            return RestoreResult(
                preview=preview,
                imported=self.packages.import_package(package_path, policy="newer"),
            )

        books_dir = self.notes.books_dir
        rollback = (
            self.notes.library_dir
            / ".reader"
            / f"restore-rollback-{uuid.uuid4().hex[:12]}"
        )
        if books_dir.exists():
            books_dir.replace(rollback)
        books_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.database.reset_index()
            imported = self.packages.import_package(package_path, policy="newer")
        except Exception:
            shutil.rmtree(books_dir, ignore_errors=True)
            if rollback.exists():
                rollback.replace(books_dir)
            self.notes.rebuild_index()
            raise
        if rollback.exists():
            send2trash(str(rollback))
        return RestoreResult(preview=preview, imported=imported)
