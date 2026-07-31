from __future__ import annotations

import json
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from send2trash import send2trash


@dataclass(slots=True)
class HistoryEntry:
    excerpt_id: str
    path: Path
    created_at: str


@dataclass(slots=True)
class TrashEntry:
    id: str
    kind: str
    item_id: str
    title: str
    deleted_at: str
    directory: Path
    files: list[dict[str, str]]


class HistoryService:
    def __init__(self, library_dir: Path, retention: int = 50) -> None:
        self.library_dir = library_dir
        self.root = library_dir / ".reader" / "history" / "excerpts"
        self.retention = retention

    def capture(self, excerpt_id: str, markdown_path: Path) -> Path | None:
        if not markdown_path.exists():
            return None
        directory = self.root / excerpt_id
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        target = directory / f"{timestamp}.md"
        shutil.copy2(markdown_path, target)
        for old in self.list_versions(excerpt_id)[self.retention :]:
            old.path.unlink(missing_ok=True)
        return target

    def list_versions(self, excerpt_id: str) -> list[HistoryEntry]:
        directory = self.root / excerpt_id
        if not directory.exists():
            return []
        return [
            HistoryEntry(
                excerpt_id=excerpt_id,
                path=path,
                created_at=datetime.fromtimestamp(path.stat().st_mtime)
                .astimezone()
                .isoformat(timespec="seconds"),
            )
            for path in sorted(
                directory.glob("*.md"),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
        ]

    def restore(self, excerpt_id: str, version_path: Path, target: Path) -> None:
        if version_path.parent != self.root / excerpt_id or not version_path.exists():
            raise ValueError("历史版本路径无效")
        self.capture(excerpt_id, target)
        temporary = target.with_suffix(".restore.tmp")
        shutil.copy2(version_path, temporary)
        temporary.replace(target)


class TrashService:
    def __init__(self, library_dir: Path) -> None:
        self.library_dir = library_dir.resolve()
        self.root = self.library_dir / ".reader" / "trash"
        self.root.mkdir(parents=True, exist_ok=True)

    def put(
        self,
        kind: str,
        item_id: str,
        title: str,
        paths: list[Path],
    ) -> TrashEntry:
        timestamp = datetime.now().astimezone()
        entry_id = f"{timestamp:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
        directory = self.root / entry_id
        payload_dir = directory / "files"
        records: list[dict[str, str]] = []
        for source in paths:
            if not source.exists():
                continue
            resolved = source.resolve()
            if self.library_dir not in resolved.parents:
                raise ValueError(f"不能回收书库外的文件：{source}")
            relative = resolved.relative_to(self.library_dir)
            target = payload_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(resolved), str(target))
            records.append({"original": relative.as_posix(), "stored": relative.as_posix()})
        manifest = {
            "id": entry_id,
            "kind": kind,
            "item_id": item_id,
            "title": title,
            "deleted_at": timestamp.isoformat(timespec="seconds"),
            "files": records,
        }
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return self._load_entry(directory)

    def list_entries(self) -> list[TrashEntry]:
        entries: list[TrashEntry] = []
        for directory in sorted(self.root.iterdir(), reverse=True):
            if directory.is_dir() and (directory / "manifest.json").exists():
                try:
                    entries.append(self._load_entry(directory))
                except (OSError, json.JSONDecodeError, KeyError, TypeError):
                    continue
        return entries

    def restore(self, entry_id: str) -> TrashEntry:
        entry = self._load_entry(self._entry_directory(entry_id))
        for record in entry.files:
            source = entry.directory / "files" / Path(record["stored"])
            target = self.library_dir / Path(record["original"])
            if target.exists():
                raise FileExistsError(f"恢复目标已存在：{target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
        shutil.rmtree(entry.directory)
        return entry

    def permanently_delete(self, entry_id: str) -> None:
        directory = self._entry_directory(entry_id)
        send2trash(str(directory))

    def empty(self) -> int:
        entries = self.list_entries()
        for entry in entries:
            send2trash(str(entry.directory))
        return len(entries)

    def _entry_directory(self, entry_id: str) -> Path:
        if not entry_id or any(char not in "0123456789abcdef-" for char in entry_id):
            raise ValueError("回收站条目标识无效")
        directory = (self.root / entry_id).resolve()
        if directory.parent != self.root.resolve() or not directory.exists():
            raise ValueError("回收站条目不存在")
        return directory

    @staticmethod
    def _load_entry(directory: Path) -> TrashEntry:
        value = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        return TrashEntry(
            id=str(value["id"]),
            kind=str(value["kind"]),
            item_id=str(value["item_id"]),
            title=str(value["title"]),
            deleted_at=str(value["deleted_at"]),
            directory=directory,
            files=[dict(item) for item in value.get("files", [])],
        )
