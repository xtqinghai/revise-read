from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile
from PySide6.QtGui import QFont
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


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("ReadingNotes")
    app.setApplicationDisplayName("读书笔记")
    app.setOrganizationName("ReadingNotes")
    app.setQuitOnLastWindowClosed(False)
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

