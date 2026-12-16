"""Moving frameless windows between monitors with different display scaling."""

from __future__ import annotations

from PySide6.QtCore import QObject, QSize, QTimer
from PySide6.QtWidgets import QWidget


def start_system_move(widget: QWidget) -> bool:
    """Hand a title-area drag to the window manager. False means the caller has to move the window itself.

    Following the cursor with move() is not safe across monitors with different scaling: near the
    boundary Qt (seen with 6.12) applies the scale factor again on every step, so the window grows
    without limit until its bitmap can't be allocated and the process aborts.
    """
    handle = widget.windowHandle()
    return handle is not None and bool(handle.startSystemMove())


class ScreenChangeSizeGuard(QObject):
    """Brings a window back within its own minimum/maximum size after it changed screens."""

    def __init__(self, widget: QWidget) -> None:
        super().__init__(widget)
        self._widget = widget
        self._handle = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.apply)

    def attach(self) -> None:
        """Call from showEvent; connects once per native window handle."""
        handle = self._widget.windowHandle()
        if handle is None or handle is self._handle:
            return
        self._handle = handle
        # Deferred: resizing while Qt is still handling the DPI change would interfere with it
        handle.screenChanged.connect(lambda _screen: self._timer.start(0))

    def apply(self) -> None:
        widget = self._widget
        bounded: QSize = widget.size().expandedTo(widget.minimumSize()).boundedTo(widget.maximumSize())
        if bounded != widget.size():
            widget.resize(bounded)
