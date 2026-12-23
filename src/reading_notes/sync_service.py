from __future__ import annotations

import base64
import hashlib
import json
import logging
import shutil
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath


LOGGER = logging.getLogger(__name__)
REMOTE_MANIFEST = ".reading-notes-sync.json"


@dataclass(slots=True)
class SyncResult:
    uploaded: int = 0
    downloaded: int = 0
    deleted: int = 0
    conflicts: list[str] = field(default_factory=list)


class LocalDirectoryBackend:
    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @property
    def identity(self) -> str:
        return f"local:{self.root}".casefold()

    def read_optional(self, relative: str) -> bytes | None:
        path = self._path(relative)
        return path.read_bytes() if path.exists() else None

    def write_bytes(self, relative: str, content: bytes) -> None:
        path = self._path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(content)
        temporary.replace(path)

    def delete(self, relative: str) -> None:
        self._path(relative).unlink(missing_ok=True)

    def _path(self, relative: str) -> Path:
        safe = _safe_relative(relative)
        path = (self.root / Path(safe)).resolve()
        if self.root != path and self.root not in path.parents:
            raise ValueError("同步路径超出目标目录")
        return path


class WebDavBackend:
    def __init__(
        self,
        base_url: str,
        username: str = "",
        password: str = "",
        timeout: int = 30,
    ) -> None:
        if not base_url.strip():
            raise ValueError("WebDAV 地址不能为空")
        self.base_url = base_url.rstrip("/") + "/"
        self.username = username
        self.password = password
        self.timeout = timeout

    @property
    def identity(self) -> str:
        return f"webdav:{self.base_url}:{self.username}".casefold()

    def read_optional(self, relative: str) -> bytes | None:
        try:
            return self._request("GET", relative)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def write_bytes(self, relative: str, content: bytes) -> None:
        safe = _safe_relative(relative)
        parents = PurePosixPath(safe).parents
        for parent in reversed(parents[:-1]):
            if str(parent) != ".":
                try:
                    self._request("MKCOL", parent.as_posix())
                except urllib.error.HTTPError as exc:
                    if exc.code not in (301, 405):
                        raise
        self._request("PUT", safe, content, "application/octet-stream")

    def delete(self, relative: str) -> None:
        try:
            self._request("DELETE", relative)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise

    def _request(
        self,
        method: str,
        relative: str,
        data: bytes | None = None,
        content_type: str = "application/json; charset=utf-8",
    ) -> bytes:
        safe = _safe_relative(relative)
        encoded = "/".join(urllib.parse.quote(part) for part in PurePosixPath(safe).parts)
        request = urllib.request.Request(
            urllib.parse.urljoin(self.base_url, encoded), data=data, method=method
        )
        request.add_header("Content-Type", content_type)
        if self.username:
            token = base64.b64encode(
                f"{self.username}:{self.password}".encode("utf-8")
            ).decode("ascii")
            request.add_header("Authorization", f"Basic {token}")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return response.read()


class SyncService:
    def __init__(self, library_dir: Path, backend: object, device_name: str = "") -> None:
        self.library_dir = library_dir.expanduser().resolve()
        self.books_dir = self.library_dir / "books"
        self.backend = backend
        self.device_name = _safe_device_name(device_name or socket.gethostname())
        identity = hashlib.sha256(str(backend.identity).encode("utf-8")).hexdigest()[:12]
        self.state_path = self.library_dir / ".reader" / "sync" / f"{identity}.json"

    def synchronize(self) -> SyncResult:
        result = SyncResult()
        state = self._read_json(self.state_path) or {"files": {}}
        base_files = _string_map(state.get("files"))
        remote_manifest = self._read_remote_manifest()
        remote_files = _string_map(remote_manifest.get("files"))
        tombstones = _string_map(remote_manifest.get("tombstones"))
        local_files = self._scan_local()
        # 忽略 Finder 新增的元数据，已存在的同步记录仍按原规则处理。
        for relative in local_files.keys() - base_files.keys() - remote_files.keys():
            if PurePosixPath(relative).name == ".DS_Store":
                del local_files[relative]
        library_id = self._resolve_library_id(
            remote_manifest, local_files, remote_files
        )
        final_files: dict[str, str] = {}
        all_paths = sorted(set(base_files) | set(local_files) | set(remote_files))

        for relative in all_paths:
            base_hash = base_files.get(relative)
            local_hash = local_files.get(relative)
            remote_hash = remote_files.get(relative)
            if local_hash == remote_hash:
                if local_hash:
                    final_files[relative] = local_hash
                    tombstones.pop(relative, None)
                continue

            local_changed = local_hash != base_hash
            remote_changed = remote_hash != base_hash
            if local_changed and not remote_changed:
                if local_hash:
                    self._upload(relative)
                    final_files[relative] = local_hash
                    tombstones.pop(relative, None)
                    result.uploaded += 1
                else:
                    self.backend.delete(relative)
                    tombstones[relative] = _now_iso()
                    result.deleted += 1
                continue
            if remote_changed and not local_changed:
                if remote_hash:
                    self._download(relative)
                    final_files[relative] = remote_hash
                    tombstones.pop(relative, None)
                    result.downloaded += 1
                else:
                    self._delete_local(relative)
                    tombstones[relative] = tombstones.get(relative, _now_iso())
                    result.deleted += 1
                continue

            if local_hash and remote_hash:
                remote_content = self.backend.read_optional(relative)
                if remote_content is None:
                    self._upload(relative)
                    final_files[relative] = local_hash
                    result.uploaded += 1
                    continue
                conflict_path = self._conflict_path(relative)
                remote_content = self._prepare_conflict_content(
                    relative, remote_content
                )
                self._write_local(conflict_path, remote_content)
                self.backend.write_bytes(conflict_path, remote_content)
                final_files[conflict_path] = _bytes_sha256(remote_content)
                self._upload(relative)
                final_files[relative] = local_hash
                result.uploaded += 2
                result.conflicts.append(conflict_path)
            elif remote_hash:
                self._download(relative)
                final_files[relative] = remote_hash
                result.downloaded += 1
                result.conflicts.append(relative)
            elif local_hash:
                self._upload(relative)
                final_files[relative] = local_hash
                result.uploaded += 1
                result.conflicts.append(relative)
            else:
                tombstones[relative] = tombstones.get(relative, _now_iso())

        manifest = {
            "version": 1,
            "library_id": library_id,
            "updated_at": _now_iso(),
            "device": self.device_name,
            "files": final_files,
            "tombstones": tombstones,
        }
        self.backend.write_bytes(
            REMOTE_MANIFEST,
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        self._write_json(self.state_path, manifest)
        return result

    def _resolve_library_id(
        self,
        remote_manifest: dict[str, object],
        local_files: dict[str, str],
        remote_files: dict[str, str],
    ) -> str:
        path = self.library_dir / ".reader" / "library.json"
        local_id = ""
        if path.exists():
            value = self._read_json(path) or {}
            local_id = str(value.get("library_id") or "")
        remote_id = str(remote_manifest.get("library_id") or "")
        if local_id and remote_id and local_id != remote_id:
            raise ValueError(
                "同步目标属于另一个书库。请更换同步目录或 WebDAV 目录。"
            )
        if not local_id and remote_id and local_files and remote_files:
            shared = set(local_files) & set(remote_files)
            if not shared or any(
                local_files[path] != remote_files[path] for path in shared
            ):
                raise ValueError(
                    "当前书库没有同步标识，且内容与同步目标不一致。"
                    "请先导出备份，再选择新的同步目录。"
                )
        library_id = local_id or remote_id or uuid.uuid4().hex
        if not local_id:
            self._write_json(
                path, {"library_id": library_id, "format_version": 1}
            )
        return library_id

    def _scan_local(self) -> dict[str, str]:
        files: dict[str, str] = {}
        for data_dir in (self.books_dir, self.library_dir / "topics"):
            if not data_dir.exists():
                continue
            for path in data_dir.rglob("*"):
                if path.is_file() and not path.name.endswith(".tmp"):
                    relative = path.relative_to(self.library_dir).as_posix()
                    files[relative] = _file_sha256(path)
        return files

    def _read_remote_manifest(self) -> dict[str, object]:
        content = self.backend.read_optional(REMOTE_MANIFEST)
        if not content:
            return {"files": {}, "tombstones": {}}
        value = json.loads(content.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("远端同步清单格式不正确")
        return value

    def _upload(self, relative: str) -> None:
        self.backend.write_bytes(relative, self._local_path(relative).read_bytes())

    def _download(self, relative: str) -> None:
        content = self.backend.read_optional(relative)
        if content is None:
            raise FileNotFoundError(f"远端文件不存在：{relative}")
        self._write_local(relative, content)

    def _write_local(self, relative: str, content: bytes) -> None:
        path = self._local_path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(content)
        temporary.replace(path)

    def _delete_local(self, relative: str) -> None:
        source = self._local_path(relative)
        if not source.exists():
            return
        timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        target = self.library_dir / ".reader" / "sync-trash" / timestamp / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))

    def _local_path(self, relative: str) -> Path:
        safe = _safe_relative(relative)
        path = (self.library_dir / Path(safe)).resolve()
        if self.library_dir != path and self.library_dir not in path.parents:
            raise ValueError("同步路径超出书库目录")
        return path

    def _conflict_path(self, relative: str) -> str:
        path = PurePosixPath(relative)
        timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        return str(
            path.with_name(
                f"{path.stem}-冲突-{self.device_name}-{timestamp}{path.suffix}"
            )
        )

    def _prepare_conflict_content(self, relative: str, content: bytes) -> bytes:
        if not relative.casefold().endswith(".md"):
            return content
        try:
            raw = content.decode("utf-8")
            parts = raw.split("---", 2)
            if len(parts) < 3:
                return content
            import yaml

            metadata = yaml.safe_load(parts[1]) or {}
            metadata["id"] = uuid.uuid4().hex
            metadata["title"] = f"{metadata.get('title', '摘录')}（同步冲突）"
            metadata["updated_at"] = _now_iso()
            marker = f"\n\n> 同步冲突副本：来自远端，保留于 {self.device_name}"
            body = parts[2]
            next_section = body.find("\n## ", body.find("## 摘录") + len("## 摘录"))
            if next_section >= 0:
                body = body[:next_section].rstrip() + marker + "\n" + body[next_section:]
            else:
                body = body.rstrip() + marker + "\n"
            yaml_text = yaml.safe_dump(
                metadata,
                allow_unicode=True,
                sort_keys=False,
                default_flow_style=False,
            ).strip()
            return f"---\n{yaml_text}\n---{body}".encode("utf-8")
        except (UnicodeError, ValueError, TypeError):
            LOGGER.exception("无法为 Markdown 冲突副本更新标识：%s", relative)
            return content

    @staticmethod
    def _read_json(path: Path) -> dict[str, object] | None:
        if not path.exists():
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None

    @staticmethod
    def _write_json(path: Path, value: dict[str, object]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(path)


def _safe_relative(relative: str) -> str:
    path = PurePosixPath(relative.replace("\\", "/"))
    if not relative or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"不安全的同步路径：{relative}")
    return path.as_posix()


def _safe_device_name(value: str) -> str:
    clean = "".join(char if char.isalnum() or char in "-_" else "-" for char in value)
    return clean.strip("-")[:32] or "device"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bytes_sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _string_map(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items() if item}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
