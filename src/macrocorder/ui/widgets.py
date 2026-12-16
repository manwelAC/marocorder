"""Authentic iOS-style custom painted widgets themed to Discord palettes."""

from __future__ import annotations

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from macrocorder.ui.themes import ThemePalette


class IOSCard(QFrame):
    """iOS-style grouped inset card with 16px corners and crisp Discord hairline border."""

    def __init__(self, parent: QWidget | None = None, radius: int = 16) -> None:
        super().__init__(parent)
        self._radius = radius
        self._bg = QColor("#2B2D31")
        self._border = QColor("#3F4147")

    def apply_theme(self, theme: ThemePalette) -> None:
        self._bg = QColor(theme.card_bg)
        self._border = QColor(theme.border_subtle)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(self._bg)
        p.setPen(QPen(self._border, 1.0))
        p.drawRoundedRect(rect, self._radius, self._radius)


class IOSToggleSwitch(QWidget):
    """Authentic animated iOS toggle switch with Discord Green or Blurple active track."""

    toggled = Signal(bool)

    def __init__(
        self,
        checked: bool = False,
        accent: str = "green",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._checked = checked
        self._accent_kind = accent
        self._thumb_pos = 1.0 if checked else 0.0
        self._track_off = QColor("#4E5058")
        self._track_on = QColor("#23A55A")

        self.setFixedSize(46, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim = QPropertyAnimation(self, b"thumbPos", self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _get_thumb_pos(self) -> float:
        return self._thumb_pos

    def _set_thumb_pos(self, val: float) -> None:
        self._thumb_pos = val
        self.update()

    thumbPos = Property(float, _get_thumb_pos, _set_thumb_pos)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool, animate: bool = True) -> None:
        if self._checked == checked:
            return
        self._checked = checked
        target = 1.0 if checked else 0.0
        if animate:
            self._anim.stop()
            self._anim.setStartValue(self._thumb_pos)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._thumb_pos = target
            self.update()
        self.toggled.emit(self._checked)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._track_off = QColor(theme.switch_off)
        self._track_on = QColor(theme.blurple if self._accent_kind == "blurple" else theme.green)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.setChecked(not self._checked, animate=True)
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Interpolate track color smoothly
        t = self._thumb_pos
        r = int(self._track_off.red() + (self._track_on.red() - self._track_off.red()) * t)
        g = int(self._track_off.green() + (self._track_on.green() - self._track_off.green()) * t)
        b = int(self._track_off.blue() + (self._track_on.blue() - self._track_off.blue()) * t)
        track_color = QColor(r, g, b)

        w, h = self.width(), self.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track_color)
        p.drawRoundedRect(QRectF(0, 0, w, h), h / 2.0, h / 2.0)

        # Thumb knob with subtle shadow
        margin = 3.0
        knob_d = h - 2 * margin
        travel = w - knob_d - 2 * margin
        knob_x = margin + travel * t

        p.setBrush(QColor(0, 0, 0, 45))
        p.drawEllipse(QRectF(knob_x, margin + 1.0, knob_d, knob_d))

        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(knob_x, margin, knob_d, knob_d))


class IOSSegmentedControl(QWidget):
    """Animated iOS UISegmentedControl with sliding pill indicator."""

    currentIndexChanged = Signal(int)

    def __init__(
        self,
        items: list[str],
        selected_index: int = 0,
        height: int = 34,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._items = list(items)
        self._index = max(0, min(selected_index, max(0, len(self._items) - 1)))
        self._slider_index = float(self._index)
        self._hover_index = -1

        self._well_bg = QColor("#232428")
        self._thumb_bg = QColor("#383A40")
        self._border = QColor("#34363C")
        self._text_active = QColor("#F2F3F5")
        self._text_inactive = QColor("#B5BAC1")

        self.setFixedHeight(height)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._anim = QPropertyAnimation(self, b"sliderIndex", self)
        self._anim.setDuration(190)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _get_slider_index(self) -> float:
        return self._slider_index

    def _set_slider_index(self, val: float) -> None:
        self._slider_index = val
        self.update()

    sliderIndex = Property(float, _get_slider_index, _set_slider_index)

    def _width_for(self, label_padding: int) -> int:
        """Width of equal segments that fit the widest label, as painted in its active weight."""
        font = QFont(self.font())
        font.setPointSize(9)
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        widest = max((metrics.horizontalAdvance(label) for label in self._items), default=0)
        return 6 + len(self._items) * (widest + label_padding)

    def sizeHint(self) -> QSize:
        return QSize(self._width_for(16), self.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(self._width_for(4), self.height())

    def currentIndex(self) -> int:
        return self._index

    def setCurrentIndex(self, index: int, animate: bool = True, emit_signal: bool = True) -> None:
        if not self._items:
            return
        clamped = max(0, min(index, len(self._items) - 1))
        changed = clamped != self._index
        self._index = clamped
        if animate:
            self._anim.stop()
            self._anim.setStartValue(self._slider_index)
            self._anim.setEndValue(float(clamped))
            self._anim.start()
        else:
            self._slider_index = float(clamped)
            self.update()
        if changed and emit_signal:
            self.currentIndexChanged.emit(clamped)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._well_bg = QColor(theme.well_bg)
        self._thumb_bg = QColor(theme.segment_thumb)
        self._border = QColor(theme.border_subtle)
        self._text_active = QColor(theme.text_primary)
        self._text_inactive = QColor(theme.text_secondary)
        self.update()

    def _index_at_x(self, x: float) -> int:
        if not self._items:
            return 0
        seg_w = self.width() / len(self._items)
        return max(0, min(len(self._items) - 1, int(x // max(1.0, seg_w))))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._hover_index = self._index_at_x(event.position().x())
        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_index = -1
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at_x(event.position().x())
            self.setCurrentIndex(idx, animate=True, emit_signal=True)
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        if not self._items:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w, h = float(self.width()), float(self.height())
        pad = 3.0
        radius = 10.0

        # Track well
        p.setBrush(self._well_bg)
        p.setPen(QPen(self._border, 1.0))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), radius, radius)

        # Sliding pill thumb
        count = len(self._items)
        seg_w = (w - 2 * pad) / count
        thumb_x = pad + seg_w * self._slider_index
        thumb_rect = QRectF(thumb_x, pad, seg_w, h - 2 * pad)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 32))
        p.drawRoundedRect(thumb_rect.translated(0, 1.0), radius - 2.0, radius - 2.0)

        p.setBrush(self._thumb_bg)
        p.drawRoundedRect(thumb_rect, radius - 2.0, radius - 2.0)

        # Segment labels
        font = QFont(self.font())
        font.setPointSize(9)
        for i, label in enumerate(self._items):
            cell = QRectF(pad + i * seg_w, 0, seg_w, h)
            is_active = i == self._index
            font.setWeight(QFont.Weight.DemiBold if is_active else QFont.Weight.Medium)
            p.setFont(font)
            if is_active:
                p.setPen(self._text_active)
            elif i == self._hover_index:
                p.setPen(self._text_active)
            else:
                p.setPen(self._text_inactive)
            p.drawText(cell, Qt.AlignmentFlag.AlignCenter, label)


class IOSPillButton(QPushButton):
    """Tactile iOS rounded pill button with Discord semantic variants."""

    def __init__(
        self,
        text: str = "",
        variant: str = "neutral",
        height: int = 42,
        radius: int = 13,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._variant = variant
        self._radius = radius
        self._theme: ThemePalette | None = None
        self.setFixedHeight(height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(16, 16))

    def set_variant(self, variant: str) -> None:
        self._variant = variant
        if self._theme is not None:
            self.apply_theme(self._theme)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        v = self._variant
        if v == "blurple":
            bg, hover, fg, border = theme.blurple, theme.blurple_hover, "#FFFFFF", "transparent"
        elif v == "red":
            bg, hover, fg, border = theme.red, theme.red_hover, "#FFFFFF", "transparent"
        elif v == "green":
            bg, hover, fg, border = theme.green, theme.green_hover, "#FFFFFF", "transparent"
        elif v == "ghost":
            bg, hover, fg, border = "transparent", theme.elevated_bg, theme.text_secondary, "transparent"
        else:  # neutral
            bg, hover, fg, border = theme.well_bg, theme.elevated_bg, theme.text_primary, theme.border_subtle

        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {bg};
                color: {fg};
                border: 1px solid {border};
                border-radius: {self._radius}px;
                padding: 0px 14px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {hover};
            }}
            QPushButton:disabled {{
                background-color: {theme.well_bg};
                color: {theme.text_muted};
                border: 1px solid {theme.border_subtle};
            }}
            """
        )


class PulsingStatusBadge(QWidget):
    """iOS-style status pill with an animated pulsing dot (Ready / Recording / Playing)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = "READY"
        self._dot_color = QColor("#80848E")
        self._bg_color = QColor("#232428")
        self._text_color = QColor("#B5BAC1")
        self._pulsing = False
        self._phase = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(24)

    def set_status(
        self,
        text: str,
        dot_color: str,
        bg_color: str,
        text_color: str,
        pulsing: bool = False,
    ) -> None:
        self._text = text
        self._dot_color = QColor(dot_color)
        self._bg_color = QColor(bg_color)
        self._text_color = QColor(text_color)
        self._pulsing = pulsing
        if pulsing and not self._timer.isActive():
            self._timer.start()
        elif not pulsing and self._timer.isActive():
            self._timer.stop()
            self._phase = 0.0
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        w = fm.horizontalAdvance(self._text) + 34
        return QSize(max(78, w), 24)

    def _tick(self) -> None:
        self._phase = (self._phase + 0.14) % 6.28318
        self.update()

    def paintEvent(self, event) -> None:
        import math

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        h = float(self.height())
        w = float(self.width())

        # Pill background
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._bg_color)
        p.drawRoundedRect(QRectF(0, 0, w, h), h / 2.0, h / 2.0)

        # Pulsing halo + dot
        cx, cy = 12.0, h / 2.0
        if self._pulsing:
            pulse = 0.5 + 0.5 * math.sin(self._phase)
            halo = QColor(self._dot_color)
            halo.setAlpha(int(110 * (1.0 - pulse)))
            p.setBrush(halo)
            r = 4.0 + 4.5 * pulse
            p.drawEllipse(QPointF(cx, cy), r, r)

        p.setBrush(self._dot_color)
        p.drawEllipse(QPointF(cx, cy), 3.6, 3.6)

        # Text
        font = QFont(self.font())
        font.setPointSize(8)
        font.setWeight(QFont.Weight.Bold)
        p.setFont(font)
        p.setPen(self._text_color)
        p.drawText(
            QRectF(21, 0, w - 26, h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text,
        )


class TrafficLightDot(QPushButton):
    """iOS/macOS style circular window dot (Close / Minimize / Pin)."""

    def __init__(self, fill_color: str, hover_glyph: str, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fill = QColor(fill_color)
        self._glyph = hover_glyph
        self._hovered = False
        self.setFixedSize(13, 13)
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._fill)
        p.drawEllipse(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0))

        if self._hovered:
            font = QFont(self.font())
            font.setPointSize(7)
            font.setWeight(QFont.Weight.Bold)
            p.setFont(font)
            p.setPen(QColor(0, 0, 0, 175))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._glyph)


class IOSSettingRow(QWidget):
    """Single iOS-style grouped settings row with title, subtitle, and right-aligned control."""

    def __init__(
        self,
        title: str,
        hint: str,
        control: QWidget,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 4, 2, 4)
        layout.setSpacing(10)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        self.title_lbl = QLabel(title)
        self.title_lbl.setObjectName("RowTitle")
        self.title_lbl.setMinimumHeight(18)
        self.hint_lbl = QLabel(hint)
        self.hint_lbl.setObjectName("RowHint")
        self.hint_lbl.setMinimumHeight(16)

        text_col.addWidget(self.title_lbl)
        if hint:
            text_col.addWidget(self.hint_lbl)

        self.setMinimumHeight(42 if hint else 30)

        layout.addLayout(text_col, 1)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
