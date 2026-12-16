"""Short notice on top of everything, for when the user works in another app and the HUD is hidden."""

from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from macrocorder.ui.themes import ThemePalette

NOTICE_MS = 2500
NOTICE_TEXT_STYLE = "color: #F2F3F5; font-size: 12px; font-weight: 600;"


class NoticePopup(QWidget):
    """HUD-styled pill that never takes focus or mouse input."""

    def __init__(self, theme: ThemePalette) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.label = QLabel("")
        self.label.setTextFormat(Qt.TextFormat.PlainText)  # window titles are not markup
        self.label.setStyleSheet(NOTICE_TEXT_STYLE)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 10, 18, 10)
        layout.addWidget(self.label)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(NOTICE_MS)
        self._timer.timeout.connect(self.hide)
        self.apply_theme(theme)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._bg = QColor(theme.island_bg)
        self._border = QColor(theme.island_border)
        self.update()

    def show_text(self, text: str) -> None:
        """Show `text` at the top of the screen with the cursor for NOTICE_MS."""
        self.label.setText(text)
        self.adjustSize()
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.x() + (geo.width() - self.width()) // 2, geo.y() + 14)
        self.show()
        self._timer.start()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(self._bg)
        p.setPen(QPen(self._border, 1.2))
        p.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)
