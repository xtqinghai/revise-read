from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path

import qtawesome as qta
from PySide6.QtCore import QLibraryInfo, QLockFile, QTranslator
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from reading_notes.config import ConfigStore
from reading_notes.database import Database
from reading_notes.logging_setup import configure_logging
from reading_notes.main_window import MainWindow
from reading_notes.note_service import NoteService


LOGGER = logging.getLogger(__name__)


def _exception_hook(exc_type, exc_value, traceback) -> None:  # type: ignore[no-untyped-def]
    LOGGER.critical("未处理异常", exc_info=(exc_type, exc_value, traceback))
    QMessageBox.critical(None, "程序异常", f"发生未处理异常：\n{exc_value}\n\n详细信息已写入日志。")


def install_chinese_translation(app: QApplication) -> None:
    translator = QTranslator(app)
    translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load("qtbase_zh_CN", translations):
        app.installTranslator(translator)
    else:
        LOGGER.warning("未找到 Qt 简体中文翻译文件")


def set_taskbar_identity() -> None:
    if sys.platform != "win32":
        return
    # 在 Qt 创建任何窗口前，给读书笔记独立的任务栏分组，避免沿用 pythonw 的图标。
    try:
        set_id = ctypes.OleDLL("shell32").SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [ctypes.c_wchar_p]
        set_id("ReadingNotes.Desktop")
    except OSError:
        LOGGER.warning("无法设置 Windows 任务栏应用标识", exc_info=True)


def application_icon() -> QIcon:
    reader = qta.icon("fa5s.book-reader", color="#0b65d8")
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(reader.pixmap(size, size))
    return icon


def main() -> int:
    set_taskbar_identity()
    app = QApplication(sys.argv)
    install_chinese_translation(app)
    app.setWindowIcon(application_icon())
    app.setApplicationName("读书笔记" if sys.platform == "darwin" else "ReadingNotes")
    app.setApplicationDisplayName("读书笔记")
    app.setOrganizationName("ReadingNotes")
    app.setQuitOnLastWindowClosed(False)
    if sys.platform == "win32":
        app.setFont(QFont("Microsoft YaHei UI", 10))

    config_store = ConfigStore()
    config = config_store.load()
    library_dir = Path(config.library_dir).expanduser().resolve()
    internal_dir = library_dir / ".reader"
    configure_logging(internal_dir / "logs", config.log_level)
    sys.excepthook = _exception_hook

    lock = QLockFile(str(config_store.path.with_suffix(".lock")))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, "读书笔记", "程序已经在运行。")
        return 0

    try:
        database = Database(internal_dir / "index.db")
        notes = NoteService(library_dir, database)
        window = MainWindow(config_store, config, database, notes)
        if sys.platform == "darwin":
            app.applicationStateChanged.connect(window.on_mac_activation)
            app.aboutToQuit.connect(window.stop_services)
        window.show()
        result = app.exec()
        database.close()
        return result
    except Exception:
        LOGGER.exception("应用启动失败")
        raise
    finally:
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())

