from __future__ import annotations

import sys

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QImage, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QApplication, QWidget


class CaptureOverlay(QWidget):
    captured = Signal(QImage)
    cancelled = Signal()

    def __init__(self) -> None:
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        super().__init__(None)
        self.screen = screen
        self.background = screen.grabWindow(0)
        self.origin = QPoint()
        self.selection = QRect()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(screen.geometry())
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def start(self) -> None:
        if sys.platform == "darwin":
            # 从其他应用按下快捷键时，macOS 默认会隐藏非活动应用的工具窗口。
            from AppKit import NSApplication

            self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self.background)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 110))
        if not self.selection.isNull():
            source = self.selection
            ratio = self.background.devicePixelRatio()
            physical = QRect(
                round(source.x() * ratio),
                round(source.y() * ratio),
                round(source.width() * ratio),
                round(source.height() * ratio),
            )
            selected = self.background.copy(physical)
            selected.setDevicePixelRatio(ratio)
            painter.drawPixmap(source, selected)
            painter.setPen(QPen(QColor("#2f80ed"), 2))
            painter.drawRect(source.adjusted(0, 0, -1, -1))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.position().toPoint()
            self.selection = QRect(self.origin, self.origin)
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.selection = QRect(self.origin, event.position().toPoint()).normalized()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.selection = QRect(self.origin, event.position().toPoint()).normalized()
        if self.selection.width() < 8 or self.selection.height() < 8:
            return
        ratio = self.background.devicePixelRatio()
        physical = QRect(
            round(self.selection.x() * ratio),
            round(self.selection.y() * ratio),
            round(self.selection.width() * ratio),
            round(self.selection.height() * ratio),
        )
        image = self.background.copy(physical).toImage()
        self.hide()
        self.captured.emit(image)
        self.deleteLater()

    def keyPressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            self.cancelled.emit()
            self.deleteLater()
            return
        super().keyPressEvent(event)

