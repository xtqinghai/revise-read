from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from reading_notes import clipboard_service, hotkey_service, mac_hotkey, window_source
from reading_notes.config import AppConfig
from reading_notes.sync_service import LocalDirectoryBackend, SyncService
from reading_notes.window_source import WindowSource


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(["test", "-platform", "offscreen"])


def test_global_shortcut_registration_and_cleanup(monkeypatch, app):
    assert mac_hotkey.parse_hotkey("<ctrl>+<alt>+s") == (1, 6144)
    assert mac_hotkey.parse_hotkey("Command+Shift+A") == (0, 768)
    assert mac_hotkey.parse_hotkey("<f8>") == (100, 0)
    with pytest.raises(ValueError):
        mac_hotkey.parse_hotkey("s")
    carbon = Mock()

    def install(*args):
        args[-1]._obj.value = 123
        return 0

    carbon.InstallEventHandler.side_effect = install
    carbon.RegisterEventHotKey.side_effect = install
    monkeypatch.setattr(mac_hotkey.c, "CDLL", Mock(return_value=carbon))
    monkeypatch.setattr(hotkey_service, "sys", SimpleNamespace(platform="darwin"))
    service = hotkey_service.HotkeyService()
    activated = Mock()
    service.capture_requested.connect(activated)
    service.start("<ctrl>+<alt>+s")
    assert carbon.RegisterEventHotKey.call_args.args[:2] == (1, 6144)
    registered = carbon.RegisterEventHotKey.call_args.args[2]

    def get_parameter(*args):
        ctypes.memmove(args[-1], ctypes.byref(registered), ctypes.sizeof(registered))
        return 0

    carbon.GetEventParameter.side_effect = get_parameter
    callback = carbon.InstallEventHandler.call_args.args[1]
    assert callback(None, 123, None) == 0
    app.processEvents()
    activated.assert_called_once()
    service.stop()
    carbon.UnregisterEventHotKey.assert_called_once()
    carbon.RemoveEventHandler.assert_called_once()


def test_mac_source_falls_back_to_app_name_without_screen_access(monkeypatch):
    kit = Mock()
    front = kit.NSWorkspace.sharedWorkspace.return_value.frontmostApplication.return_value
    front.localizedName.return_value = "浏览器"
    front.processIdentifier.return_value = 42
    quartz = SimpleNamespace(
        CGPreflightScreenCaptureAccess=Mock(return_value=False),
        kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16,
        kCGNullWindowID=0, kCGWindowOwnerPID="pid", kCGWindowLayer="layer",
        kCGWindowName="name", CGWindowListCopyWindowInfo=Mock(return_value=[
            {"pid": 1, "layer": 0, "name": "无关窗口"},
            {"pid": 42, "layer": 0, "name": "文章"},
        ]),
    )
    monkeypatch.setitem(sys.modules, "AppKit", kit)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    monkeypatch.setattr(window_source, "sys", SimpleNamespace(platform="darwin"))
    assert window_source.get_foreground_source() == WindowSource("浏览器", "")
    quartz.CGWindowListCopyWindowInfo.assert_not_called()
    quartz.CGPreflightScreenCaptureAccess.return_value = True
    assert window_source.get_foreground_source() == WindowSource("浏览器", "文章")


def test_background_clipboard_respects_pause_sensitive_types_and_exclusions(app, monkeypatch):
    kit = Mock()
    kit.NSPasteboardTypeString = "public.utf8-plain-text"
    kit.NSApplication.sharedApplication.return_value.isActive.return_value = False
    board = kit.NSPasteboard.generalPasteboard.return_value
    board.changeCount.return_value = 1
    board.types.return_value = [kit.NSPasteboardTypeString]
    board.stringForType_.return_value = "一段可收藏的文章正文"
    monkeypatch.setitem(sys.modules, "AppKit", kit)
    monkeypatch.setattr(clipboard_service, "sys", SimpleNamespace(platform="darwin"))
    source = Mock(return_value=WindowSource("1Password"))
    monkeypatch.setattr(clipboard_service, "get_foreground_source", source)
    config = AppConfig(excluded_apps="1Password.exe")
    service = clipboard_service.ClipboardService(app.clipboard(), config)
    service._poll.stop()
    received = Mock()
    service.text_copied.connect(received)
    service._poll_mac()
    board.changeCount.return_value = 2
    service._poll_mac()
    board.changeCount.return_value = 3
    source.return_value = WindowSource("Safari", "文章")
    board.types.return_value.append("org.nspasteboard.ConcealedType")
    service._poll_mac()
    board.types.return_value.pop()
    config.clipboard_enabled = False
    board.changeCount.return_value = 4
    service._poll_mac()
    config.clipboard_enabled = True
    service.update_config(config)
    service._poll_mac()
    board.stringForType_.assert_not_called()
    board.changeCount.return_value = 5
    service._poll_mac()
    assert service._timer.isActive()
    service._timer.stop()
    service._emit_pending()
    received.assert_called_once_with("一段可收藏的文章正文", WindowSource("Safari", "文章"))


def test_finder_metadata_is_not_uploaded(tmp_path):
    library = tmp_path / "library"
    remote = tmp_path / "remote"
    books = library / "books"
    books.mkdir(parents=True)
    (books / ".DS_Store").write_bytes(b"metadata")
    (books / "正文.md").write_text("正文", encoding="utf-8")
    result = SyncService(library, LocalDirectoryBackend(remote), "mac").synchronize()
    assert result.uploaded == 1
    assert not list(remote.rglob(".DS_Store"))


@pytest.mark.skipif(sys.platform != "darwin", reason="需要真实的 macOS 框架")
def test_mac_system_frameworks(app):
    import AppKit
    import Quartz

    assert AppKit.NSPasteboard.generalPasteboard().changeCount() >= 0
    assert callable(Quartz.CGPreflightScreenCaptureAccess)
    assert callable(Quartz.CGRequestScreenCaptureAccess)
    shortcut = mac_hotkey.MacHotkey("<ctrl>+<cmd>+<shift>+<f19>", lambda: None)
    shortcut.stop()
