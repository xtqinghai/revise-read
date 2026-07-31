from __future__ import annotations

import json
import shutil
import urllib.error
import zipfile
from pathlib import Path

from reading_notes.backup_service import BackupService
from reading_notes.database import Database
from reading_notes.note_service import NoteService
from reading_notes.package_service import ReaderPackService
from reading_notes.sync_service import (
    LocalDirectoryBackend,
    SyncService,
    WebDavBackend,
)


def test_readerpack_roundtrip_with_images(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source_database = Database(source / ".reader" / "index.db")
    try:
        source_notes = NoteService(source, source_database)
        book = source_notes.create_book("可迁移书籍", author="作者")
        image = tmp_path / "capture.png"
        image.write_bytes(b"image-content")
        excerpt = source_notes.add_excerpt(
            book.id, "需要完整迁移的摘录", image_source=image, tags=["迁移"]
        )
        package = tmp_path / "library.readerpack"
        preview = ReaderPackService(source_notes, source_database).export_package(
            package
        )
        assert preview.valid
        assert (preview.book_count, preview.excerpt_count) == (1, 1)

        target = tmp_path / "target"
        target_database = Database(target / ".reader" / "index.db")
        try:
            target_notes = NoteService(target, target_database)
            result = ReaderPackService(target_notes, target_database).import_package(
                package
            )
            restored = target_database.get_excerpt(excerpt.id)
            assert result.imported_books == 1
            assert restored is not None
            assert restored.content == excerpt.content
            assert Path(restored.image_path).read_bytes() == b"image-content"
        finally:
            target_database.close()
    finally:
        source_database.close()


def test_readerpack_supports_excerpt_and_multiple_book_scopes(tmp_path: Path) -> None:
    database = Database(tmp_path / "library" / ".reader" / "index.db")
    try:
        notes = NoteService(tmp_path / "library", database)
        first = notes.create_book("第一本")
        second = notes.create_book("第二本")
        excerpt = notes.add_excerpt(first.id, "只导出这一条")
        notes.add_excerpt(second.id, "另一本书的摘录")
        service = ReaderPackService(notes, database)

        one = service.export_package(
            tmp_path / "one.readerpack",
            excerpt_ids=[excerpt.id],
            scope="excerpt",
        )
        multiple = service.export_package(
            tmp_path / "multiple.readerpack",
            book_ids=[first.id, second.id],
            scope="books",
        )

        assert (one.book_count, one.excerpt_count) == (1, 1)
        assert (multiple.book_count, multiple.excerpt_count) == (2, 2)
    finally:
        database.close()


def test_readerpack_updates_newer_and_can_keep_conflict_copy(tmp_path: Path) -> None:
    source = tmp_path / "merge-source"
    source_database = Database(source / ".reader" / "index.db")
    target_database = None
    try:
        source_notes = NoteService(source, source_database)
        book = source_notes.create_book("合并策略")
        excerpt = source_notes.add_excerpt(book.id, "初始版本")
        service = ReaderPackService(source_notes, source_database)
        package = tmp_path / "merge.readerpack"
        service.export_package(package)

        target = tmp_path / "merge-target"
        target_database = Database(target / ".reader" / "index.db")
        target_notes = NoteService(target, target_database)
        target_service = ReaderPackService(target_notes, target_database)
        target_service.import_package(package)

        excerpt.content = "来自导入包的较新版本"
        source_notes.update_excerpt(excerpt)
        excerpt.updated_at = "2099-01-01T00:00:00+08:00"
        source_notes.write_excerpt_markdown(excerpt)
        source_database.update_excerpt(excerpt)
        service.export_package(package)
        updated = target_service.import_package(package, policy="newer")
        assert updated.updated_excerpts == 1
        assert target_database.get_excerpt(excerpt.id).content == excerpt.content  # type: ignore[union-attr]

        excerpt.content = "需要作为冲突副本保留的版本"
        source_notes.update_excerpt(excerpt)
        excerpt.updated_at = "2100-01-01T00:00:00+08:00"
        source_notes.write_excerpt_markdown(excerpt)
        source_database.update_excerpt(excerpt)
        service.export_package(package)
        conflicted = target_service.import_package(package, policy="keep_both")
        assert conflicted.conflict_copies == 1
        assert len(target_database.list_excerpts(book.id)) == 2
    finally:
        if target_database is not None:
            target_database.close()
        source_database.close()


def test_readerpack_detects_tampered_file(tmp_path: Path) -> None:
    database = Database(tmp_path / "library" / ".reader" / "index.db")
    try:
        notes = NoteService(tmp_path / "library", database)
        book = notes.create_book("校验测试")
        notes.add_excerpt(book.id, "不可被静默篡改")
        service = ReaderPackService(notes, database)
        package = tmp_path / "tampered.readerpack"
        service.export_package(package)
        with zipfile.ZipFile(package, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        target_name = next(iter(manifest["files"]))
        with zipfile.ZipFile(package, "r") as archive:
            contents = {
                info.filename: archive.read(info.filename)
                for info in archive.infolist()
            }
        contents[target_name] = b"tampered"
        with zipfile.ZipFile(package, "w") as archive:
            for name, content in contents.items():
                archive.writestr(name, content)

        preview = service.preview_package(package)

        assert not preview.valid
        assert any("校验失败" in item for item in preview.errors)
    finally:
        database.close()


def test_backup_restore_and_library_migration(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    library = tmp_path / "library"
    database = Database(library / ".reader" / "index.db")
    try:
        notes = NoteService(library, database)
        book = notes.create_book("备份书籍")
        original = notes.add_excerpt(book.id, "备份中的原始摘录")
        backups = BackupService(notes, database)
        preview = backups.create_backup()
        notes.add_excerpt(book.id, "备份后新增的摘录")
        monkeypatch.setattr(
            "reading_notes.backup_service.send2trash",
            lambda value: shutil.rmtree(Path(value)),
        )

        backups.restore(preview.path, replace=True)

        assert database.get_excerpt(original.id) is not None
        assert len(database.list_excerpts(book.id)) == 1

        destination = tmp_path / "migrated"
        migrated, _result = ReaderPackService(notes, database).migrate_library(
            destination
        )
        assert migrated.valid
        migrated_database = Database(destination / ".reader" / "index.db")
        try:
            assert len(migrated_database.list_books(include_archived=True)) == 1
            assert len(migrated_database.list_excerpts()) == 1
        finally:
            migrated_database.close()
    finally:
        database.close()


def test_local_sync_download_and_conflict_copy(tmp_path: Path) -> None:
    first_library = tmp_path / "first"
    first_database = Database(first_library / ".reader" / "index.db")
    try:
        first_notes = NoteService(first_library, first_database)
        book = first_notes.create_book("同步书籍")
        excerpt = first_notes.add_excerpt(book.id, "同步前的内容")
        remote = tmp_path / "remote"
        first_sync = SyncService(
            first_library, LocalDirectoryBackend(remote), "电脑一"
        )
        uploaded = first_sync.synchronize()
        assert uploaded.uploaded >= 2

        second_library = tmp_path / "second"
        second_database = Database(second_library / ".reader" / "index.db")
        try:
            second_notes = NoteService(second_library, second_database)
            second_sync = SyncService(
                second_library, LocalDirectoryBackend(remote), "电脑二"
            )
            downloaded = second_sync.synchronize()
            second_notes.rebuild_index()
            second_excerpt = second_database.get_excerpt(excerpt.id)
            assert downloaded.downloaded >= 2
            assert second_excerpt is not None

            first_excerpt = first_database.get_excerpt(excerpt.id)
            assert first_excerpt is not None
            first_excerpt.content = "电脑一修改的内容"
            first_notes.update_excerpt(first_excerpt)
            second_excerpt.content = "电脑二修改的内容"
            second_notes.update_excerpt(second_excerpt)
            first_sync.synchronize()

            conflicted = second_sync.synchronize()
            second_notes.rebuild_index()

            assert conflicted.conflicts
            assert len(second_database.list_excerpts(book.id)) == 2
            assert any("冲突" in Path(item).name for item in conflicted.conflicts)
        finally:
            second_database.close()
    finally:
        first_database.close()


def test_local_sync_propagates_deletion_to_recoverable_trash(tmp_path: Path) -> None:
    remote = tmp_path / "remote-delete"
    first_library = tmp_path / "delete-first"
    second_library = tmp_path / "delete-second"
    relative = Path("books") / "demo" / "notes" / "excerpt.md"
    first_file = first_library / relative
    first_file.parent.mkdir(parents=True)
    first_file.write_text("sync deletion", encoding="utf-8")
    first_sync = SyncService(
        first_library, LocalDirectoryBackend(remote), "删除设备一"
    )
    second_sync = SyncService(
        second_library, LocalDirectoryBackend(remote), "删除设备二"
    )
    first_sync.synchronize()
    second_sync.synchronize()
    second_file = second_library / relative
    assert second_file.exists()

    first_file.unlink()
    first_result = first_sync.synchronize()
    second_result = second_sync.synchronize()

    assert first_result.deleted == 1
    assert second_result.deleted == 1
    assert not second_file.exists()
    assert list((second_library / ".reader" / "sync-trash").rglob("excerpt.md"))


def test_webdav_backend_uses_basic_auth_and_creates_directories(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    requests: list[object] = []

    class Response:
        def __enter__(self):  # type: ignore[no-untyped-def]
            return self

        def __exit__(self, *_args):  # type: ignore[no-untyped-def]
            return False

        def read(self) -> bytes:
            return b""

    def fake_urlopen(request, timeout):  # type: ignore[no-untyped-def]
        requests.append((request, timeout))
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    backend = WebDavBackend(
        "https://dav.example.test/notes/", "reader", "secret", timeout=12
    )

    backend.write_bytes("books/demo/book.yaml", b"title: demo")

    methods = [request.get_method() for request, _timeout in requests]
    assert methods == ["MKCOL", "MKCOL", "PUT"]
    final_request, timeout = requests[-1]
    assert timeout == 12
    assert final_request.get_header("Authorization", "").startswith("Basic ")
