"""iOS Dynamic Island style floating mini-HUD pill during recording and playback."""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from macrocorder.ui import icons
from macrocorder.ui.notice_popup import NOTICE_MS, NOTICE_TEXT_STYLE
from macrocorder.ui.themes import ThemePalette
from macrocorder.ui.window_drag import start_system_move


class FloatingHUD(QWidget):
    """Compact always-on-top iOS Dynamic Island pill floating near the top of the screen."""

    stop_requested = Signal()
    expand_requested = Signal()

    PILL_WIDTH = 296

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(self.PILL_WIDTH, 44)

        self._bg = QColor("#111214")
        self._border = QColor("#35373C")
        self._dot_color = QColor("#F23F42")
        self._phase = 0.0
        self._drag_offset: QPoint | None = None

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(45)
        self._pulse_timer.timeout.connect(self._tick)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(32, 6, 8, 6)
        layout.setSpacing(8)

        self.status_lbl = QLabel("REC · 00:00.0")
        self.status_lbl.setStyleSheet(
            "color: #F2F3F5; font-size: 12px; font-weight: 700; font-family: 'Cascadia Mono', 'Consolas', monospace;"
        )

        self.detail_lbl = QLabel("0 ev")
        self.detail_lbl.setStyleSheet("color: #B5BAC1; font-size: 11px; font-weight: 600;")

        self.stop_btn = QPushButton(" Stop")
        self.stop_btn.setFixedHeight(28)
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setIcon(icons.icon_stop("#FFFFFF", 12))
        self.stop_btn.setStyleSheet(
            """
            QPushButton {
                background-color: #DA373C;
                color: #FFFFFF;
                border: none;
                border-radius: 14px;
                padding: 0 12px;
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover {
                background-color: #B92D32;
            }
            """
        )
        self.stop_btn.clicked.connect(self.stop_requested.emit)

        # Replaces both labels for a moment, see show_notice()
        self.notice_lbl = QLabel("")
        self.notice_lbl.setTextFormat(Qt.TextFormat.PlainText)  # window titles are not markup
        self.notice_lbl.setStyleSheet(NOTICE_TEXT_STYLE)
        self.notice_lbl.setVisible(False)
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.setInterval(NOTICE_MS)
        self._notice_timer.timeout.connect(self._end_notice)

        layout.addWidget(self.status_lbl)
        layout.addWidget(self.detail_lbl, 1)
        layout.addWidget(self.notice_lbl, 1)
        layout.addWidget(self.stop_btn)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._bg = QColor(theme.island_bg)
        self._border = QColor(theme.island_border)
        self.update()

    def position_top_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + 14
            self.move(x, y)

    def show_recording(self, elapsed_text: str, count: int) -> None:
        self._dot_color = QColor("#F23F42")
        self.status_lbl.setText(f"REC · {elapsed_text}")
        self.detail_lbl.setText(f"{count} ev")
        if not self.isVisible():
            self.position_top_center()
            self.show()
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()

    def show_playing(self, loop_text: str, speed_text: str) -> None:
        self._dot_color = QColor("#23A55A")
        self.status_lbl.setText(f"PLAY · {loop_text}")
        self.detail_lbl.setText(speed_text)
        if not self.isVisible():
            self.position_top_center()
            self.show()
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()

    def show_notice(self, text: str) -> None:
        """Show `text` instead of the status for NOTICE_MS; the pill grows around its center to fit."""
        self.notice_lbl.setText(text)
        self._set_notice_visible(True)
        self._set_width_centered(max(self.PILL_WIDTH, self.layout().sizeHint().width()))
        self._notice_timer.start()

    def _end_notice(self) -> None:
        self._notice_timer.stop()
        self._set_notice_visible(False)
        self._set_width_centered(self.PILL_WIDTH)

    def _set_notice_visible(self, visible: bool) -> None:
        for label, shown in ((self.status_lbl, not visible), (self.detail_lbl, not visible), (self.notice_lbl, visible)):
            label.setVisible(shown)

    def _set_width_centered(self, width: int) -> None:
        if width != self.width():
            x = self.x() + (self.width() - width) // 2
            self.setFixedWidth(width)
            self.move(x, self.y())

    def dismiss(self) -> None:
        self._end_notice()
        self._pulse_timer.stop()
        self.hide()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.16) % 6.28318
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if start_system_move(self):
                self._drag_offset = None
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self.expand_requested.emit()
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        radius = self.height() / 2.0

        p.setBrush(self._bg)
        p.setPen(QPen(self._border, 1.2))
        p.drawRoundedRect(rect, radius, radius)

        # Pulsing indicator dot on the left
        cx, cy = 18.0, self.height() / 2.0
        pulse = 0.5 + 0.5 * math.sin(self._phase)
        halo = QColor(self._dot_color)
        halo.setAlpha(int(120 * (1.0 - pulse)))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), 4.5 + 4.5 * pulse, 4.5 + 4.5 * pulse)

        p.setBrush(self._dot_color)
        p.drawEllipse(QPointF(cx, cy), 4.2, 4.2)
