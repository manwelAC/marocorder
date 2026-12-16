"""Near-invisible overlays that keep stray user clicks off Ghost BG target windows."""

from __future__ import annotations

from typing import Iterable

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from macrocorder.core.win32_input import is_window_valid, make_input_shield, place_window_over_client


class _ShieldWidget(QWidget):
    """Frameless, non-activating layer that swallows mouse input over one target window."""

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        make_input_shield(int(self.winId()))

    def paintEvent(self, event) -> None:
        # Invisible to the eye, but non-zero alpha so the layered window receives the clicks
        QPainter(self).fillRect(self.rect(), QColor(0, 0, 0, 2))


class GhostShieldController(QObject):
    """Shows one shield per active Ghost BG target and keeps it glued to that window.

    Shields are separate top-level windows of this process, never children of the target, so
    posted macro input (resolve_child_at_point) is unaffected. They do cover the target for
    WindowFromPoint: suspend them while the user picks a window.
    """

    SYNC_INTERVAL_MS = 100

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._shields: dict[int, _ShieldWidget] = {}  # target hwnd -> shield
        self._suspended = False
        self._timer = QTimer(self)
        self._timer.setInterval(self.SYNC_INTERVAL_MS)
        self._timer.timeout.connect(self.sync)

    @property
    def is_active(self) -> bool:
        return self._timer.isActive()

    def shielded_hwnds(self) -> tuple[int, ...]:
        """Targets whose shield is currently on screen."""
        return tuple(hwnd for hwnd, shield in self._shields.items() if shield.isVisible())

    def start(self, hwnds: Iterable[int]) -> None:
        self.stop()
        self._shields = {int(hwnd): _ShieldWidget() for hwnd in hwnds if hwnd}
        if self._shields:
            self._timer.start()
            self.sync()

    def stop(self) -> None:
        self._timer.stop()
        for shield in self._shields.values():
            self._discard(shield)
        self._shields.clear()

    def set_suspended(self, suspended: bool) -> None:
        """Temporarily hide every shield (e.g. while Pick Window hit-tests the desktop)."""
        self._suspended = suspended
        self.sync()

    def sync(self) -> None:
        for hwnd in list(self._shields):
            shield = self._shields[hwnd]
            if not is_window_valid(hwnd):
                self._discard(self._shields.pop(hwnd))  # closed for good; HWNDs can be reused
            elif self._suspended or not place_window_over_client(int(shield.winId()), hwnd):
                shield.hide()
            elif not shield.isVisible():
                shield.show()
                # Showing raises the shield; put it back right above its target
                place_window_over_client(int(shield.winId()), hwnd)

    @staticmethod
    def _discard(shield: _ShieldWidget) -> None:
        shield.hide()
        shield.deleteLater()
