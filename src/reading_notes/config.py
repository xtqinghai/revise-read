from __future__ import annotations

import json
import socket
import sys
import tomllib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from platformdirs import user_config_path, user_documents_path


@dataclass(slots=True)
class AppConfig:
    library_dir: str = str(user_documents_path() / "读书笔记")
    library_initialized: bool = False
    current_book_id: str = ""
    clipboard_enabled: bool = True
    clipboard_min_length: int = 8
    excluded_apps: str = (
        "KeePass,KeePassXC,1Password,Bitwarden,Passwords,密码"
        if sys.platform == "darwin" else "KeePass.exe,1Password.exe,Bitwarden.exe"
    )
    capture_hotkey: str = "<ctrl>+<alt>+s"
    ocr_provider: str = "rapidocr"
    ocr_model_dir: str = ""
    ai_base_url: str = ""
    ai_api_key: str = ""
    ai_model: str = ""
    ai_timeout_seconds: int = 60
    ai_generate_questions: bool = True
    ai_input_price_per_1m: float = 0.0
    ai_output_price_per_1m: float = 0.0
    review_daily_goal: int = 20
    capture_server_enabled: bool = True
    capture_server_port: int = 27123
    backup_enabled: bool = True
    backup_interval_hours: int = 24
    backup_retention: int = 10
    sync_mode: str = "none"
    sync_local_dir: str = ""
    webdav_url: str = ""
    webdav_username: str = ""
    webdav_password: str = ""
    sync_on_start: bool = True
    device_name: str = field(default_factory=socket.gethostname)
    log_level: str = "INFO"

    @property
    def excluded_app_set(self) -> set[str]:
        return {item.strip().casefold() for item in self.excluded_apps.split(",") if item.strip()}


class ConfigStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or user_config_path("ReadingNotes", appauthor=False) / "config.toml"

    def load(self) -> AppConfig:
        if not self.path.exists():
            config = AppConfig()
            self.save(config)
            return config

        with self.path.open("rb") as stream:
            raw = tomllib.load(stream).get("app", {})
        allowed = {item.name for item in fields(AppConfig)}
        return AppConfig(**{key: value for key, value in raw.items() if key in allowed})

    def save(self, config: AppConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = ["[app]"]
        for key, value in asdict(config).items():
            if isinstance(value, bool):
                encoded = "true" if value else "false"
            elif isinstance(value, int):
                encoded = str(value)
            else:
                encoded = json.dumps(value, ensure_ascii=False)
            lines.append(f"{key} = {encoded}")
        content = "\n".join(lines) + "\n"
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(self.path)
