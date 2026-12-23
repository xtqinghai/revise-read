from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QObject, Signal


LOGGER = logging.getLogger(__name__)


class HotkeyService(QObject):
    capture_requested = Signal()
    registration_failed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._listener = None

    def start(self, hotkey: str) -> None:
        self.stop()
        try:
            if sys.platform == "darwin":
                from reading_notes.mac_hotkey import MacHotkey

                self._listener = MacHotkey(hotkey, self.capture_requested.emit)
                return
            from pynput import keyboard

            self._listener = keyboard.GlobalHotKeys({hotkey: self.capture_requested.emit})
            self._listener.start()
        except Exception as exc:
            LOGGER.exception("注册全局快捷键失败")
            self.registration_failed.emit(str(exc))

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()
            self._listener = None

