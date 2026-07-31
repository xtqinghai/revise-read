from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass


@dataclass(slots=True)
class WindowSource:
    app: str = ""
    title: str = ""


def get_foreground_source() -> WindowSource:
    if not hasattr(ctypes, "windll"):
        return WindowSource()
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.GetForegroundWindow.restype = wintypes.HWND
        kernel32.OpenProcess.restype = wintypes.HANDLE
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return WindowSource()

        length = user32.GetWindowTextLengthW(hwnd)
        title_buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buffer, length + 1)

        process_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        process = kernel32.OpenProcess(0x1000, False, process_id.value)
        app = ""
        if process:
            try:
                size = wintypes.DWORD(32768)
                path_buffer = ctypes.create_unicode_buffer(size.value)
                if kernel32.QueryFullProcessImageNameW(process, 0, path_buffer, ctypes.byref(size)):
                    app = path_buffer.value.rsplit("\\", 1)[-1]
            finally:
                kernel32.CloseHandle(process)
        return WindowSource(app=app, title=title_buffer.value)
    except Exception:
        return WindowSource()
