from __future__ import annotations

import logging
import sys
from dataclasses import dataclass


@dataclass(slots=True)
class WindowSource:
    app: str = ""
    title: str = ""


def get_foreground_source() -> WindowSource:
    if sys.platform == "darwin":
        return _mac_source()
    if sys.platform != "win32":
        return WindowSource()
    import ctypes
    from ctypes import wintypes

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


def _mac_source() -> WindowSource:
    from AppKit import NSWorkspace
    import Quartz

    front = NSWorkspace.sharedWorkspace().frontmostApplication()
    if not front:
        return WindowSource()
    source = WindowSource(app=str(front.localizedName() or front.bundleIdentifier() or ""))
    # 无录屏权限时仍能识别应用名，不因后台复制操作弹出授权请求。
    try:
        if not Quartz.CGPreflightScreenCaptureAccess():
            return source
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        windows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID)
        for info in windows or ():
            if (info.get(Quartz.kCGWindowOwnerPID) == front.processIdentifier()
                    and info.get(Quartz.kCGWindowLayer) == 0):
                source.title = str(info.get(Quartz.kCGWindowName) or "")
                break
    except Exception:
        logging.getLogger(__name__).debug("无法获取前台窗口标题", exc_info=True)
    return source
