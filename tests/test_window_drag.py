"""Dragging and sizing of the frameless windows on monitors with different scaling (offscreen Qt)."""

from __future__ import annotations

import math
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt  # noqa: E402
from PySide6.QtGui import QImage, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from macrocorder.core import win32_input as w  # noqa: E402
from macrocorder.core.models import ClickTarget  # noqa: E402
from macrocorder.ui import main_window as mw  # noqa: E402
from macrocorder.ui import target_overlay as to  # noqa: E402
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


# ---------------------------------------------------------------------------
# Target toolbar and pins
# ---------------------------------------------------------------------------
class FakeScreen:
    def __init__(self, geometry: QRect, dpr: float) -> None:
        self._geometry, self._dpr = geometry, dpr

    def geometry(self) -> QRect:
        return self._geometry

    def devicePixelRatio(self) -> float:
        return self._dpr


class FakeUser32:
    """One window that Windows rescales around its top-left corner at the x = 0 screen boundary."""

    def __init__(self) -> None:
        self.left, self.top, self.size = 500, 300, 52
        self.moves = 0

    def GetWindowRect(self, _hwnd, ref) -> bool:
        r = ref._obj
        r.left, r.top, r.right, r.bottom = self.left, self.top, self.left + self.size, self.top + self.size
        return True

    def SetWindowPos(self, _hwnd, _after, x, y, _cx, _cy, flags) -> bool:
        assert flags & w.SWP_NOSIZE and flags & w.SWP_NOACTIVATE
        self.moves += 1
        self.left, self.top = x, y
        self.size = 65 if x + self.size // 2 < 0 else 52
        return True


@pytest.fixture
def desktop(monkeypatch) -> FakeUser32:
    """Primary at 100%, secondary at 125% on its left, and a cursor that the test moves."""
    fake = FakeUser32()
    fake.cursor = (520, 320)
    monkeypatch.setattr(w, "_user32", fake)
    monkeypatch.setattr(to, "_has_native_windows", lambda: True)
    monkeypatch.setattr(to, "get_cursor_pos", lambda: fake.cursor)
    screens = [FakeScreen(QRect(0, 0, 1920, 1080), 1.0), FakeScreen(SECONDARY, 1.25)]
    monkeypatch.setattr(to.QGuiApplication, "screens", lambda: screens)
    return fake


@pytest.fixture
def pin(app: QApplication):
    widget = to.TargetPinWidget(0, ClickTarget(x=500, y=500), THEMES["dark"])
    yield widget
    widget.close()
    widget.deleteLater()


def test_toolbar_uses_system_move_with_manual_fallback(app: QApplication, monkeypatch) -> None:
    bar = to.TargetFloatingBar(THEMES["dark"])
    bar.show()
    app.processEvents()
    handle = FakeHandle(True)
    monkeypatch.setattr(bar, "windowHandle", lambda: handle)
    before = bar.pos()
    send(bar, QEvent.Type.MouseButtonPress, QPoint(4, 4))
    send(bar, QEvent.Type.MouseMove, QPoint(44, 14))
    assert handle.calls == 1 and bar.pos() == before

    handle.result = False
    send(bar, QEvent.Type.MouseButtonPress, QPoint(4, 4))
    send(bar, QEvent.Type.MouseMove, QPoint(44, 14))
    assert bar.pos() - before == QPoint(40, 10)
    bar.close()
    bar.deleteLater()


def test_toolbar_size_is_fixed_to_its_content(app: QApplication) -> None:
    bar = to.TargetFloatingBar(THEMES["dark"])
    bar.show()
    app.processEvents()
    size = bar.size()
    assert size == bar.sizeHint() and size.height() == 46
    bar.resize(2595, 46)
    assert bar.size() == size
    bar.set_count(100)
    app.processEvents()
    assert bar.size() == bar.sizeHint() and bar.width() > size.width()
    bar.close()
    bar.deleteLater()


@pytest.mark.skipif(not w.IS_WINDOWS, reason="Windows only")
def test_pin_center_follows_the_cursor_over_the_scaling_boundary(pin, desktop: FakeUser32) -> None:
    moved = []
    pin.moved.connect(moved.append)
    pin.target.rel_x = pin.target.rel_y = 0.5
    send(pin, QEvent.Type.MouseButtonPress, QPoint(20, 20))
    offset = (526 - 520, 326 - 320)
    path = [(100, 320), (-30, 320), (-900, 400), (-1918, 1), (-5, 300), (5, 300), (900, 1)]
    for desktop.cursor in path:
        send(pin, QEvent.Type.MouseMove, QPoint(20, 20))
        expected = (desktop.cursor[0] + offset[0], desktop.cursor[1] + offset[1])
        assert w.get_window_center_physical(1) == expected
    assert desktop.size == 52 and len(moved) == len(path)
    assert pin.target.rel_x is None
    send(pin, QEvent.Type.MouseButtonRelease, QPoint(20, 20))
    assert pin._drag_offset is None and pin._drag_center is None


@pytest.mark.skipif(not w.IS_WINDOWS, reason="Windows only")
@pytest.mark.parametrize("point, logical", [((-1000, 500), (-1184, 400)), ((900, 400), (900, 400))])
def test_restored_pin_is_drawn_on_its_target(pin, desktop: FakeUser32, point, logical) -> None:
    pin.move_center_to_physical(*point)
    assert w.get_window_center_physical(1) == point == (pin.target.x, pin.target.y)
    assert pin.logical_center().toTuple() == logical

    # Showing a window can give it a default position, so the first show places it again
    desktop.left, desktop.top = 10, 10
    pin.show()
    assert w.get_window_center_physical(1) == point
    moves = desktop.moves
    pin.hide()
    pin.show()
    assert desktop.moves == moves


# ---------------------------------------------------------------------------
# Lines between the pins
# ---------------------------------------------------------------------------
def paint_screen(window: to.PathLineWindow, screen: FakeScreen) -> QImage:
    """What the window shows, in the physical pixels of its screen."""
    dpr = screen.devicePixelRatio()
    image = QImage(screen.geometry().size() * dpr, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.GlobalColor.transparent)
    window.render(image, QPoint(), renderFlags=QWidget.RenderFlag.DrawChildren)
    return image


@pytest.mark.parametrize(
    "first, second",
    [
        ((400, 300), (1300, 800)),
        ((-1500, 200), (-500, 850)),
        ((-1880, 40), (-60, 1040)),
        ((-1200, 300), (900, 700)),
        ((1500, 200), (-300, 900)),
        ((-60, 500), (60, 560)),
    ],
)
def test_lines_end_at_the_pins_on_every_screen(app: QApplication, desktop: FakeUser32, first, second) -> None:
    overlay = to.TargetPathOverlay(THEMES["dark"])
    overlay.set_points([QPoint(*first), QPoint(*second)])
    screens = to.QGuiApplication.screens()
    assert [win.geometry() for win in overlay._windows] == [s.geometry() for s in screens]
    images = [paint_screen(win, s) for win, s in zip(overlay._windows, screens)]

    def alpha(x: float, y: float) -> int:
        index = 1 if x < 0 else 0
        origin = screens[index].geometry().topLeft()
        return images[index].pixelColor(math.floor(x - origin.x()), math.floor(y - origin.y())).alpha()

    length = math.dist(first, second)
    for here, there in ((first, second), (second, first)):
        ux, uy = (there[0] - here[0]) / length, (there[1] - here[1]) / length
        scale = 1.25 if here[0] < 0 else 1.0
        assert alpha(here[0] + ux * 24 * scale, here[1] + uy * 24 * scale) > 100
        assert alpha(here[0] + ux * 17 * scale, here[1] + uy * 17 * scale) == 0
    overlay.hide()
    assert not any(win.isVisible() for win in overlay._windows)


def test_lines_follow_screens_being_removed_and_added(app: QApplication, desktop: FakeUser32, monkeypatch) -> None:
    both = to.QGuiApplication.screens()
    overlay = to.TargetPathOverlay(THEMES["dark"])
    points = [QPoint(100, 100), QPoint(600, 100)]
    for screens in (both, both[:1], both):
        monkeypatch.setattr(to.QGuiApplication, "screens", lambda screens=screens: screens)
        overlay.set_points(points)
        assert [win.geometry() for win in overlay._windows] == [s.geometry() for s in screens]
        assert all(win.isVisible() for win in overlay._windows)
    overlay.set_points(points[:1])
    assert not any(win.isVisible() for win in overlay._windows)


def test_controller_draws_lines_between_physical_centers(app: QApplication, desktop: FakeUser32, monkeypatch) -> None:
    centers: dict[int, tuple[int, int]] = {}

    def move(hwnd: int, x: int, y: int) -> bool:
        centers[hwnd] = (x, y)
        return True

    monkeypatch.setattr(to, "move_window_center_physical", move)
    monkeypatch.setattr(to, "get_window_center_physical", centers.get)
    controller = to.TargetOverlayController(THEMES["dark"])
    wanted = [(-1500, 300), (-770, 501), (900, 700)]
    controller.load_targets([ClickTarget(x=x, y=y) for x, y in wanted])
    assert [p.toTuple() for p in controller._path_overlay._points] == wanted
    controller.dismiss_all()
