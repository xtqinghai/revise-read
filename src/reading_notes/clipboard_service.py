from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QClipboard

from reading_notes.config import AppConfig
from reading_notes.window_source import WindowSource, get_foreground_source


class ClipboardService(QObject):
    text_copied = Signal(str, object)

    def __init__(self, clipboard: QClipboard, config: AppConfig) -> None:
        super().__init__()
        self.clipboard = clipboard
        self.config = config
        self._last_text = ""
        self._source = WindowSource()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._emit_pending)
        self.clipboard.dataChanged.connect(self._on_changed)

    def update_config(self, config: AppConfig) -> None:
        self.config = config

    def _on_changed(self) -> None:
        if not self.config.clipboard_enabled:
            return
        text = self.clipboard.text().strip()
        if not text or text == self._last_text or len(text) < self.config.clipboard_min_length:
            return
        self._source = get_foreground_source()
        if self._source.app.casefold() in self.config.excluded_app_set:
            return
        self._last_text = text
        self._timer.start()

    def _emit_pending(self) -> None:
        text = self.clipboard.text().strip()
        if text and text == self._last_text:
            self.text_copied.emit(text, self._source)

