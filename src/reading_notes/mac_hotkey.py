"""Register a single system shortcut on the main macOS event loop."""

from __future__ import annotations

import ctypes as c
from collections.abc import Callable

from PySide6.QtCore import QTimer


# Carbon virtual key codes, independent of the active input method.
_KEYS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
    "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
    "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49,
    "`": 50, "backspace": 51, "esc": 53, "home": 115, "page_up": 116,
    "delete": 117, "end": 119, "page_down": 121, "left": 123, "right": 124,
    "down": 125, "up": 126,
}
_FUNCTION_KEYS = (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90)
_KEYS.update({f"f{i}": code for i, code in enumerate(_FUNCTION_KEYS, 1)})
_MODIFIERS = {
    "cmd": 256, "command": 256, "shift": 512, "alt": 2048, "option": 2048,
    "ctrl": 4096, "control": 4096,
}


def parse_hotkey(value: str) -> tuple[int, int]:
    modifiers = 0
    key = None
    for part in value.casefold().split("+"):
        name = part.strip().strip("<>")
        if name in _MODIFIERS:
            modifiers |= _MODIFIERS[name]
        elif name in _KEYS and key is None:
            key = _KEYS[name]
        else:
            raise ValueError("快捷键格式无效，例如 <ctrl>+<alt>+s")
    if key is None or (not modifiers and key not in _FUNCTION_KEYS):
        raise ValueError("请选择组合键或功能键")
    return key, modifiers


class _HotKeyID(c.Structure):
    _fields_ = [("signature", c.c_uint32), ("id", c.c_uint32)]


class _EventType(c.Structure):
    _fields_ = [("eventClass", c.c_uint32), ("eventKind", c.c_uint32)]


_Callback = c.CFUNCTYPE(c.c_int32, c.c_void_p, c.c_void_p, c.c_void_p)
_SIGNATURE = int.from_bytes(b"RdNt", "big")


class MacHotkey:
    """Carbon 只接收已注册的组合键，无需监听全键盘或申请辅助功能权限。"""

    def __init__(self, hotkey: str, on_press: Callable[[], None]) -> None:
        key, modifiers = parse_hotkey(hotkey)
        carbon = c.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        ptr, uint, out = c.c_void_p, c.c_uint32, c.POINTER(c.c_void_p)
        carbon.GetApplicationEventTarget.restype = ptr
        carbon.GetApplicationEventTarget.argtypes = []
        carbon.InstallEventHandler.argtypes = [ptr, _Callback, uint, c.POINTER(_EventType), ptr, out]
        carbon.RegisterEventHotKey.argtypes = [uint, uint, _HotKeyID, ptr, uint, out]
        carbon.GetEventParameter.argtypes = [ptr, uint, uint, ptr, uint, ptr, ptr]
        carbon.RemoveEventHandler.argtypes = [ptr]
        carbon.UnregisterEventHotKey.argtypes = [ptr]
        self._carbon = carbon
        self._handler = ptr()
        self._hotkey = ptr()
        self._on_press = on_press
        self._callback = _Callback(self._pressed)
        target = carbon.GetApplicationEventTarget()
        event_type = _EventType(int.from_bytes(b"keyb", "big"), 5)  # kEventHotKeyPressed
        status = carbon.InstallEventHandler(
            target, self._callback, 1, c.byref(event_type), None, c.byref(self._handler)
        )
        if status:
            raise RuntimeError(f"无法安装快捷键处理器（{status}）")
        status = carbon.RegisterEventHotKey(
            key, modifiers, _HotKeyID(_SIGNATURE, 1), target, 0, c.byref(self._hotkey)
        )
        if status:
            self.stop()
            raise RuntimeError(f"无法注册 {hotkey}（{status}），请在设置中更换快捷键")

    def _pressed(self, _call, event, _data) -> int:
        hotkey = _HotKeyID()
        status = self._carbon.GetEventParameter(
            event, int.from_bytes(b"----", "big"), int.from_bytes(b"hkid", "big"),
            None, c.sizeof(hotkey), None, c.byref(hotkey),
        )
        if status or hotkey.signature != _SIGNATURE or hotkey.id != 1:
            return -9874  # eventNotHandledErr
        QTimer.singleShot(0, self._on_press)
        return 0

    def stop(self) -> None:
        if self._hotkey.value:
            self._carbon.UnregisterEventHotKey(self._hotkey)
            self._hotkey.value = None
        if self._handler.value:
            self._carbon.RemoveEventHandler(self._handler)
            self._handler.value = None
