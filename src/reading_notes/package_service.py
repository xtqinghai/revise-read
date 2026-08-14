from __future__ import annotations

import hashlib
import json
import logging
import shutil
import tempfile
import uuid
import zipfile
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path, PurePosixPath

import yaml

from reading_notes.database import Database
from reading_notes.models import TaskCompletion, TaskItem
from reading_notes.note_service import NoteService, now_iso
from reading_notes.text_utils import content_hash, normalize_text


LOGGER = logging.getLogger(__name__)
PACKAGE_FORMAT = "reading-notes-readerpack"
PACKAGE_VERSION = 1
MANIFEST_NAME = "manifest.json"
MAX_PACKAGE_SIZE = 10 * 1024 * 1024 * 1024


@dataclass(slots=True)
class PackagePreview:
    path: Path
    scope: str
    book_count: int
    excerpt_count: int
    topic_count: int
    task_count: int
    task_completion_count: int
    file_count: int
    total_size: int
    created_at: str
    library_id: str
    valid: bool
    errors: list[str]

    @property
    def size_text(self) -> str:
        value = float(self.total_size)
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                return f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} GB"


@dataclass(slots=True)
class ImportResult:
    imported_books: int = 0
    imported_excerpts: int = 0
    updated_excerpts: int = 0
    skipped_excerpts: int = 0
    conflict_copies: int = 0
    imported_tasks: int = 0
    imported_task_completions: int = 0


class PackageValidationError(ValueError):
    pass


class ReaderPackService:
    def __init__(self, notes: NoteService, database: Database) -> None:
        self.notes = notes
        self.database = database
        self.library_dir = notes.library_dir

    def export_package(
        self,
        destination: Path,
        *,
        book_ids: list[str] | None = None,
        excerpt_ids: list[str] | None = None,
        scope: str = "library",
    ) -> PackagePreview:
        destination = destination.with_suffix(".readerpack")
        selected_books = self._selected_books(book_ids, excerpt_ids)
        selected_excerpt_ids = set(excerpt_ids or [])
        files: dict[str, Path] = {}
        book_entries: list[dict[str, object]] = []
        excerpt_count = 0

        for book in selected_books:
            book_dir = Path(book.directory)
            try:
                directory_name = book_dir.relative_to(self.notes.books_dir).as_posix()
            except ValueError as exc:
                raise ValueError(f"书籍目录不在当前书库中：{book.title}") from exc
            prefix = PurePosixPath("books") / directory_name
            metadata_path = book_dir / "book.yaml"
            if metadata_path.exists():
                files[(prefix / "book.yaml").as_posix()] = metadata_path

            excerpts = self.database.list_excerpts(book.id)
            if selected_excerpt_ids:
                excerpts = [item for item in excerpts if item.id in selected_excerpt_ids]
            for excerpt in excerpts:
                excerpt_count += 1
                self._add_library_file(files, Path(excerpt.markdown_path))
                if excerpt.image_path:
                    self._add_library_file(files, Path(excerpt.image_path))
                if excerpt.figure_path:
                    self._add_library_file(files, Path(excerpt.figure_path))
                if excerpt.source_path:
                    self._add_library_file(files, Path(excerpt.source_path))
            book_entries.append(
                {
                    "id": book.id,
                    "title": book.title,
                    "directory": directory_name,
                    "excerpt_count": len(excerpts),
                }
            )

        topic_count = 0
        topics_dir = self.library_dir / "topics"
        if scope == "library" and topics_dir.exists():
            for topic_path in topics_dir.glob("*.md"):
                self._add_library_file(files, topic_path)
                topic_count += 1

        tasks = self.database.list_tasks() if scope == "library" else []
        task_completions = (
            self.database.list_task_completions(limit=1_000_000)
            if scope == "library"
            else []
        )

        file_entries: dict[str, dict[str, object]] = {}
        for archive_name, source in sorted(files.items()):
            file_entries[archive_name] = {
                "sha256": _file_sha256(source),
                "size": source.stat().st_size,
            }
        manifest = {
            "format": PACKAGE_FORMAT,
            "version": PACKAGE_VERSION,
            "scope": scope,
            "created_at": now_iso(),
            "library_id": self._ensure_library_id(),
            "books": book_entries,
            "excerpt_count": excerpt_count,
            "topic_count": topic_count,
            "tasks": [asdict(item) for item in tasks],
            "task_completions": [asdict(item) for item in task_completions],
            "files": file_entries,
        }

        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(".tmp")
        try:
            with zipfile.ZipFile(
                temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
            ) as archive:
                archive.writestr(
                    MANIFEST_NAME,
                    json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                )
                for archive_name, source in sorted(files.items()):
                    archive.write(source, archive_name)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        return self.preview_package(destination)

    def preview_package(self, path: Path) -> PackagePreview:
        errors: list[str] = []
        manifest: dict[str, object] = {}
        total_size = 0
        file_count = 0
        try:
            with zipfile.ZipFile(path, "r") as archive:
                infos = archive.infolist()
                for info in infos:
                    if not _is_safe_archive_name(info.filename):
                        errors.append(f"包含不安全路径：{info.filename}")
                    if _is_zip_symlink(info):
                        errors.append(f"不允许符号链接：{info.filename}")
                    total_size += info.file_size
                if total_size > MAX_PACKAGE_SIZE:
                    errors.append("解压后文件总量超过 10 GB")
                if MANIFEST_NAME not in archive.namelist():
                    raise PackageValidationError("缺少 manifest.json")
                manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
                if manifest.get("format") != PACKAGE_FORMAT:
                    errors.append("不是受支持的 readerpack 文件")
                if int(manifest.get("version", 0)) > PACKAGE_VERSION:
                    errors.append("数据包版本高于当前软件支持版本")
                entries = manifest.get("files", {})
                if not isinstance(entries, dict):
                    raise PackageValidationError("文件清单格式不正确")
                file_count = len(entries)
                books = manifest.get("books", [])
                if not isinstance(books, list):
                    errors.append("书籍清单格式不正确")
                else:
                    for entry in books:
                        directory = entry.get("directory") if isinstance(entry, dict) else ""
                        if not isinstance(directory, str) or not _is_safe_archive_name(
                            directory
                        ):
                            errors.append(f"书籍目录路径不安全：{directory}")
                if not isinstance(manifest.get("tasks", []), list):
                    errors.append("任务清单格式不正确")
                if not isinstance(manifest.get("task_completions", []), list):
                    errors.append("任务完成记录格式不正确")
                for name, expected in entries.items():
                    if not isinstance(name, str) or not _is_safe_archive_name(name):
                        errors.append(f"文件清单路径不安全：{name}")
                        continue
                    if name not in archive.namelist():
                        errors.append(f"数据包缺少文件：{name}")
                        continue
                    if not isinstance(expected, dict):
                        errors.append(f"文件校验信息无效：{name}")
                        continue
                    actual = hashlib.sha256(archive.read(name)).hexdigest()
                    if actual != expected.get("sha256"):
                        errors.append(f"文件校验失败：{name}")
        except (OSError, zipfile.BadZipFile, UnicodeError, json.JSONDecodeError) as exc:
            errors.append(str(exc))
        except PackageValidationError as exc:
            errors.append(str(exc))

        books = manifest.get("books", [])
        tasks = manifest.get("tasks", [])
        task_completions = manifest.get("task_completions", [])
        return PackagePreview(
            path=path,
            scope=str(manifest.get("scope", "unknown")),
            book_count=len(books) if isinstance(books, list) else 0,
            excerpt_count=int(manifest.get("excerpt_count", 0)),
            topic_count=int(manifest.get("topic_count", 0)),
            task_count=len(tasks) if isinstance(tasks, list) else 0,
            task_completion_count=(
                len(task_completions) if isinstance(task_completions, list) else 0
            ),
            file_count=file_count,
            total_size=total_size,
            created_at=str(manifest.get("created_at", "")),
            library_id=str(manifest.get("library_id", "")),
            valid=not errors,
            errors=errors,
        )

    def import_package(self, path: Path, policy: str = "newer") -> ImportResult:
        preview = self.preview_package(path)
        if not preview.valid:
            raise PackageValidationError("；".join(preview.errors))
        result = ImportResult()
        temp_root = self.library_dir / ".reader" / "tmp"
        temp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="readerpack-", dir=temp_root) as value:
            staging = Path(value)
            with zipfile.ZipFile(path, "r") as archive:
                for info in archive.infolist():
                    if info.filename == MANIFEST_NAME or info.is_dir():
                        continue
                    target = (
                        staging / Path(*PurePosixPath(info.filename).parts)
                    ).resolve()
                    if staging.resolve() not in target.parents:
                        raise PackageValidationError(
                            f"数据包路径超出临时目录：{info.filename}"
                        )
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(info.filename))
                manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
            self._import_tasks(manifest, policy, result)
            for entry in manifest.get("books", []):
                self._import_book(staging, entry, policy, result)
            self._import_topics(staging)
        self.notes.rebuild_index()
        return result

    def migrate_library(self, destination: Path) -> tuple[PackagePreview, ImportResult]:
        destination = destination.expanduser().resolve()
        source = self.library_dir.expanduser().resolve()
        if (
            destination == source
            or source in destination.parents
            or destination in source.parents
        ):
            raise ValueError("迁移目录不能是当前书库或其父、子目录")
        destination.mkdir(parents=True, exist_ok=True)
        books_target = destination / "books"
        if books_target.exists() and any(books_target.iterdir()):
            raise ValueError("目标目录已经包含书籍，请选择空目录")

        with tempfile.TemporaryDirectory(prefix="reading-notes-migrate-") as value:
            package_path = Path(value) / "migration.readerpack"
            preview = self.export_package(package_path, scope="library")
            target_database = Database(destination / ".reader" / "index.db")
            try:
                target_notes = NoteService(destination, target_database)
                target_service = ReaderPackService(target_notes, target_database)
                result = target_service.import_package(package_path, policy="newer")
                target_service._write_library_id(preview.library_id)
            finally:
                target_database.close()
        return preview, result

    def _selected_books(
        self, book_ids: list[str] | None, excerpt_ids: list[str] | None
    ) -> list[object]:
        if excerpt_ids:
            ids = {
                excerpt.book_id
                for excerpt_id in excerpt_ids
                if (excerpt := self.database.get_excerpt(excerpt_id)) is not None
            }
        elif book_ids is not None:
            ids = set(book_ids)
        else:
            ids = {item.id for item in self.database.list_books(include_archived=True)}
        return [
            book
            for book_id in ids
            if (book := self.database.get_book(book_id)) is not None
        ]

    def _add_library_file(self, files: dict[str, Path], source: Path) -> None:
        if not source.exists():
            return
        relative = source.resolve().relative_to(self.library_dir.resolve()).as_posix()
        files[relative] = source

    def _import_book(
        self,
        staging: Path,
        entry: dict[str, object],
        policy: str,
        result: ImportResult,
    ) -> None:
        source_dir = staging / "books" / str(entry["directory"])
        metadata_path = source_dir / "book.yaml"
        metadata = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
        book_id = str(metadata.get("id") or entry.get("id") or uuid.uuid4().hex[:12])
        existing_book = self.database.get_book(book_id)
        if existing_book:
            target_dir = Path(existing_book.directory)
        else:
            target_dir = self.notes.books_dir / source_dir.name
            if target_dir.exists():
                target_dir = self.notes.books_dir / f"{book_id}-{uuid.uuid4().hex[:6]}"
            result.imported_books += 1
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "notes").mkdir(exist_ok=True)
        (target_dir / "assets").mkdir(exist_ok=True)

        for source_asset in (source_dir / "assets").rglob("*"):
            if source_asset.is_file():
                relative = source_asset.relative_to(source_dir)
                target = target_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists() or _file_sha256(source_asset) != _file_sha256(target):
                    shutil.copy2(source_asset, target)

        existing_by_hash = {
            item.content_hash: item for item in self.database.list_excerpts(book_id)
        }
        for source_note in (source_dir / "notes").rglob("*.md"):
            note_metadata, incoming_hash = _read_note_identity(source_note)
            incoming_id = str(note_metadata.get("id") or uuid.uuid4().hex)
            existing = self.database.get_excerpt(incoming_id)
            if incoming_hash in existing_by_hash:
                result.skipped_excerpts += 1
                continue
            relative = source_note.relative_to(source_dir)
            target = target_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if existing:
                if existing.book_id != book_id:
                    new_id = uuid.uuid4().hex
                    note_metadata["id"] = new_id
                    target = target.with_name(
                        f"{target.stem}-imported-{new_id[:8]}.md"
                    )
                    _write_note_with_metadata(source_note, target, note_metadata)
                    result.conflict_copies += 1
                    result.imported_excerpts += 1
                    continue
                if policy == "skip":
                    result.skipped_excerpts += 1
                    continue
                incoming_updated = str(note_metadata.get("updated_at") or "")
                if policy == "newer" and not _timestamp_newer(
                    incoming_updated, existing.updated_at
                ):
                    result.skipped_excerpts += 1
                    continue
                if policy == "keep_both":
                    new_id = uuid.uuid4().hex
                    note_metadata["id"] = new_id
                    note_metadata["title"] = f"{note_metadata.get('title', '导入摘录')}（导入冲突）"
                    target = target.with_name(f"{target.stem}-conflict-{new_id[:8]}.md")
                    _write_note_with_metadata(source_note, target, note_metadata)
                    result.conflict_copies += 1
                    result.imported_excerpts += 1
                    continue
                old_path = Path(existing.markdown_path)
                if old_path != target:
                    old_path.unlink(missing_ok=True)
                result.updated_excerpts += 1
            else:
                result.imported_excerpts += 1
            shutil.copy2(source_note, target)

        if not existing_book or _timestamp_newer(
            str(metadata.get("updated_at", "")), existing_book.updated_at
        ):
            metadata["id"] = book_id
            (target_dir / "book.yaml").write_text(
                yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        elif not (target_dir / "book.yaml").exists():
            shutil.copy2(metadata_path, target_dir / "book.yaml")

    def _import_topics(self, staging: Path) -> None:
        source_dir = staging / "topics"
        if not source_dir.exists():
            return
        target_dir = self.library_dir / "topics"
        target_dir.mkdir(parents=True, exist_ok=True)
        for source in source_dir.glob("*.md"):
            target = target_dir / source.name
            if target.exists() and _file_sha256(target) != _file_sha256(source):
                target = target.with_name(
                    f"{target.stem}-import-conflict-{uuid.uuid4().hex[:8]}.md"
                )
            if not target.exists():
                shutil.copy2(source, target)

    def _import_tasks(
        self,
        manifest: dict[str, object],
        policy: str,
        result: ImportResult,
    ) -> None:
        if "tasks" not in manifest:
            return
        raw_tasks = manifest.get("tasks")
        raw_completions = manifest.get("task_completions", [])
        if not isinstance(raw_tasks, list) or not isinstance(raw_completions, list):
            raise PackageValidationError("任务数据格式不正确")
        task_fields = {item.name for item in fields(TaskItem)}
        completion_fields = {item.name for item in fields(TaskCompletion)}
        try:
            tasks = [
                TaskItem(**{key: value for key, value in raw.items() if key in task_fields})
                for raw in raw_tasks
                if isinstance(raw, dict)
            ]
            completions = [
                TaskCompletion(
                    **{key: value for key, value in raw.items() if key in completion_fields}
                )
                for raw in raw_completions
                if isinstance(raw, dict)
            ]
        except TypeError as exc:
            raise PackageValidationError("任务数据字段不完整") from exc
        if len(tasks) != len(raw_tasks) or len(completions) != len(raw_completions):
            raise PackageValidationError("任务数据条目无效")
        imported_ids: set[str] = set()
        for task in tasks:
            existing = self.database.get_task(task.id)
            should_import = (
                existing is None
                or (policy != "skip" and _timestamp_newer(task.updated_at, existing.updated_at))
            )
            if should_import:
                self.database.upsert_task(task)
                imported_ids.add(task.id)
        existing_completion_ids = {
            item.id for item in self.database.list_task_completions(limit=1_000_000)
        }
        for completion in completions:
            if (
                completion.id not in existing_completion_ids
                and self.database.get_task(completion.task_id)
            ):
                self.database.insert_task_completion(completion)
                result.imported_task_completions += 1
        result.imported_tasks += len(imported_ids)

    def _ensure_library_id(self) -> str:
        path = self.library_dir / ".reader" / "library.json"
        if path.exists():
            try:
                value = json.loads(path.read_text(encoding="utf-8")).get("library_id")
                if value:
                    return str(value)
            except (OSError, json.JSONDecodeError):
                LOGGER.warning("书库标识文件无效，将重新生成：%s", path)
        value = uuid.uuid4().hex
        self._write_library_id(value)
        return value

    def _write_library_id(self, library_id: str) -> None:
        path = self.library_dir / ".reader" / "library.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"library_id": library_id, "format_version": 1},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary.replace(path)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_safe_archive_name(name: str) -> bool:
    path = PurePosixPath(name)
    return (
        bool(name)
        and bool(path.parts)
        and path != PurePosixPath(".")
        and not path.is_absolute()
        and ".." not in path.parts
        and "\\" not in name
        and ":" not in name
        and "\x00" not in name
    )


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def _read_note_identity(path: Path) -> tuple[dict[str, object], str]:
    raw = path.read_text(encoding="utf-8")
    parts = raw.split("---", 2)
    if len(parts) < 3:
        raise PackageValidationError(f"Markdown 缺少 YAML frontmatter：{path.name}")
    metadata = yaml.safe_load(parts[1]) or {}
    body = parts[2]
    marker = "## 摘录"
    content = body.split(marker, 1)[1] if marker in body else body
    content = content.split("\n## ", 1)[0].strip()
    return metadata, content_hash(normalize_text(content))


def _write_note_with_metadata(
    source: Path, target: Path, metadata: dict[str, object]
) -> None:
    raw = source.read_text(encoding="utf-8")
    parts = raw.split("---", 2)
    yaml_text = yaml.safe_dump(
        metadata, allow_unicode=True, sort_keys=False, default_flow_style=False
    ).strip()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"---\n{yaml_text}\n---{parts[2]}", encoding="utf-8")


def _timestamp_newer(candidate: str, current: str) -> bool:
    try:
        return datetime.fromisoformat(candidate) > datetime.fromisoformat(current)
    except ValueError:
        return candidate > current
