"""Dragging and sizing of the frameless windows on monitors with different scaling (offscreen Qt)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from macrocorder.ui import main_window as mw  # noqa: E402
from macrocorder.ui.floating_hud import FloatingHUD  # noqa: E402
from macrocorder.ui.themes import THEMES  # noqa: E402
from macrocorder.ui.virtual_window_dialog import VirtualWindowDialog  # noqa: E402
from macrocorder.ui.widgets import IOSSegmentedControl  # noqa: E402

SECONDARY = QRect(-1920, 0, 1536, 864)  # 1920x1080 at 125%, left of the primary


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def main(app: QApplication, tmp_path: Path):
    win = mw.MacrocorderWindow(tmp_path / "macros", enable_global_hotkeys=False, settings_path=tmp_path / "settings.json")
    win.show()
    app.processEvents()
    yield win
    win.close()
    win.deleteLater()
    app.processEvents()


@pytest.fixture(params=["main", "dialog", "hud"])
def draggable(request, app: QApplication):
    """(window, y inside its drag area, y outside of it or None)."""
    if request.param == "main":
        yield request.getfixturevalue("main"), 54, 55
        return
    win = VirtualWindowDialog(THEMES["dark"]) if request.param == "dialog" else FloatingHUD()
    win.show()
    app.processEvents()
    yield (win, 40, 41) if request.param == "dialog" else (win, 20, None)
    win.close()
    win.deleteLater()


class FakeHandle:
    def __init__(self, result: bool) -> None:
        self.result = result
        self.calls = 0

    def startSystemMove(self) -> bool:
        self.calls += 1
        return self.result


def send(win, kind: QEvent.Type, local: QPoint, button=Qt.MouseButton.LeftButton) -> QMouseEvent:
    """Deliver straight to the window, with the position relative to where it was pressed."""
    buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else button
    event = QMouseEvent(
        kind, QPointF(local), QPointF(win.mapToGlobal(local)), button, buttons, Qt.KeyboardModifier.NoModifier
    )
    {
        QEvent.Type.MouseButtonPress: win.mousePressEvent,
        QEvent.Type.MouseMove: win.mouseMoveEvent,
        QEvent.Type.MouseButtonRelease: win.mouseReleaseEvent,
    }[kind](event)
    return event


def test_press_in_drag_area_starts_system_move(draggable, monkeypatch) -> None:
    win, inside, outside = draggable
    handle = FakeHandle(True)
    monkeypatch.setattr(win, "windowHandle", lambda: handle)
    before = win.pos()
    win._drag_offset = QPoint(1, 1)  # left over from an earlier manual drag

    assert send(win, QEvent.Type.MouseButtonPress, QPoint(100, inside)).isAccepted()
    assert handle.calls == 1
    assert win._drag_offset is None
    send(win, QEvent.Type.MouseMove, QPoint(140, inside))
    assert win.pos() == before  # the window manager moves it, not move()

    send(win, QEvent.Type.MouseButtonPress, QPoint(100, inside), Qt.MouseButton.RightButton)
    if outside is not None:
        send(win, QEvent.Type.MouseButtonPress, QPoint(100, outside))
    assert handle.calls == 1


@pytest.mark.parametrize("handle", [None, FakeHandle(False)], ids=["no-handle", "refused"])
def test_manual_drag_is_the_fallback(draggable, monkeypatch, handle) -> None:
    win, inside, _ = draggable
    monkeypatch.setattr(win, "windowHandle", lambda: handle)
    before = win.pos()
    send(win, QEvent.Type.MouseButtonPress, QPoint(100, inside))
    send(win, QEvent.Type.MouseMove, QPoint(140, inside + 10))
    assert win.pos() - before == QPoint(40, 10)
    send(win, QEvent.Type.MouseButtonRelease, QPoint(100, inside))
    assert win._drag_offset is None


def test_hud_stop_button_and_double_click(app: QApplication, monkeypatch) -> None:
    hud = FloatingHUD()
    hud.show()
    handle = FakeHandle(True)
    monkeypatch.setattr(hud, "windowHandle", lambda: handle)
    stops, expands = [], []
    hud.stop_requested.connect(lambda: stops.append(1))
    hud.expand_requested.connect(lambda: expands.append(1))

    QTest.mouseClick(hud.stop_btn, Qt.MouseButton.LeftButton)
    assert (stops, handle.calls) == ([1], 0)
    QTest.mouseDClick(hud, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert expands == [1]
    hud.close()
    hud.deleteLater()


def assert_in_bounds(win) -> None:
    assert 870 <= win.width() <= 960
    assert 730 <= win.height() <= 820


def test_main_window_size_is_bounded(app: QApplication, main) -> None:
    assert main.size().toTuple() == (900, 750)  # fits the 1536x816 work area of a 1080p screen at 125%
    assert main.maximumWidth() <= 960 and main.maximumHeight() <= 820
    main.resize(20000, 17000)
    assert_in_bounds(main)

    for target in (SECONDARY.topLeft() + QPoint(100, 20), QPoint(300, 20)):
        main.move(target)
        main.windowHandle().screenChanged.emit(main.screen())
        app.processEvents()
        assert main.pos() == target
        assert_in_bounds(main)


def test_screen_change_restores_bounds_and_connects_once(app: QApplication, main, monkeypatch) -> None:
    main.hide()
    main.show()  # a second showEvent must not connect again
    resized = []
    monkeypatch.setattr(main, "size", lambda: QSize(1125, 938))  # as left behind by a DPI change
    monkeypatch.setattr(main, "resize", resized.append)
    main.windowHandle().screenChanged.emit(main.screen())
    app.processEvents()
    assert [size.toTuple() for size in resized] == [(960, 820)]


def test_segmented_control_hints_are_valid_and_bounded(app: QApplication, main) -> None:
    for segment in main.findChildren(IOSSegmentedControl):
        hint, minimum = segment.sizeHint(), segment.minimumSizeHint()
        assert 0 < minimum.width() <= hint.width() <= 480
        assert minimum.height() == hint.height() == segment.height()
    assert IOSSegmentedControl(["A", "B", "C"]).sizeHint().width() > IOSSegmentedControl(["A", "B"]).sizeHint().width()
    assert IOSSegmentedControl([]).sizeHint().isValid()
