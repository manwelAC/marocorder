"""iOS x Discord Multi-Target sequential clicker management panel."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from macrocorder.core.models import ClickTarget
from macrocorder.ui import icons
from macrocorder.ui.themes import ThemePalette
from macrocorder.ui.widgets import IOSCard, IOSPillButton, IOSSegmentedControl, IOSToggleSwitch


class TargetsPanel(IOSCard):
    """Manage sequential numbered click targets (1 -> 2 -> 3 ...) right inside the iOS pane."""

    add_target_requested = Signal()
    remove_last_requested = Signal()
    clear_targets_requested = Signal()
    remove_index_requested = Signal(int)
    reorder_requested = Signal(int, int)   # (index, delta)
    select_requested = Signal(int)
    show_pins_toggled = Signal(bool)
    show_lines_toggled = Signal(bool)
    floating_bar_requested = Signal()
    defaults_changed = Signal(int, str, int)  # (delay_ms, button, clicks)
    apply_delay_all_requested = Signal(int)
    save_layout_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme: ThemePalette | None = None
        self._targets: list[ClickTarget] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # Layout name + Save + Clear
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.name_input = QLineEdit("Multi-Target Sequence")
        self.name_input.setPlaceholderText("Combination name...")
        self.name_input.setFixedHeight(34)

        self.save_btn = IOSPillButton("Save", variant="blurple", height=34, radius=10)
        self.save_btn.setToolTip("Save target combination to Library")
        self.save_btn.clicked.connect(
            lambda: self.save_layout_requested.emit(self.name_input.text().strip() or "Multi-Target Sequence")
        )

        self.clear_btn = IOSPillButton("", variant="neutral", height=34, radius=10)
        self.clear_btn.setFixedWidth(36)
        self.clear_btn.setToolTip("Clear all numbered targets")
        self.clear_btn.clicked.connect(self.clear_targets_requested.emit)

        top_row.addWidget(self.name_input, 1)
        top_row.addWidget(self.save_btn)
        top_row.addWidget(self.clear_btn)
        root.addLayout(top_row)

        # Primary add/remove/floating bar controls
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        self.add_btn = IOSPillButton("+ Add Target", variant="blurple", height=34, radius=10)
        self.add_btn.setToolTip("Add next auto-incremented target pin on screen (1, 2, 3...)")
        self.add_btn.clicked.connect(self.add_target_requested.emit)

        self.rem_last_btn = IOSPillButton("−", variant="neutral", height=34, radius=10)
        self.rem_last_btn.setFixedWidth(38)
        self.rem_last_btn.setToolTip("Remove last target")
        self.rem_last_btn.clicked.connect(self.remove_last_requested.emit)

        self.mini_bar_btn = IOSPillButton("Mini Bar", variant="neutral", height=34, radius=10)
        self.mini_bar_btn.setToolTip("Open floating on-screen + / − / Play toolbar")
        self.mini_bar_btn.clicked.connect(self.floating_bar_requested.emit)

        act_row.addWidget(self.add_btn, 1)
        act_row.addWidget(self.rem_last_btn)
        act_row.addWidget(self.mini_bar_btn)
        root.addLayout(act_row)

        # Default interval & click type for new targets
        cfg_row = QHBoxLayout()
        cfg_row.setSpacing(6)

        gap_lbl = QLabel("Step")
        gap_lbl.setObjectName("MutedText")
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(10, 30000)
        self.delay_spin.setSingleStep(50)
        self.delay_spin.setValue(200)
        self.delay_spin.setSuffix(" ms")
        self.delay_spin.setFixedSize(90, 30)
        self.delay_spin.valueChanged.connect(self._emit_defaults)

        self.click_type_seg = IOSSegmentedControl(["Left", "Right", "2×"], selected_index=0, height=30)
        self.click_type_seg.setFixedWidth(132)
        self.click_type_seg.currentIndexChanged.connect(self._emit_defaults)

        self.apply_all_btn = IOSPillButton("All", variant="ghost", height=28, radius=8)
        self.apply_all_btn.setToolTip("Apply this step delay to all existing targets")
        self.apply_all_btn.clicked.connect(lambda: self.apply_delay_all_requested.emit(self.delay_spin.value()))

        cfg_row.addWidget(gap_lbl)
        cfg_row.addWidget(self.delay_spin)
        cfg_row.addWidget(self.click_type_seg)
        cfg_row.addWidget(self.apply_all_btn)
        root.addLayout(cfg_row)

        # Visibility toggles (Pins + Path lines)
        vis_row = QHBoxLayout()
        vis_row.setSpacing(8)

        pins_lbl = QLabel("Show Pins")
        pins_lbl.setObjectName("MutedText")
        self.sw_pins = IOSToggleSwitch(checked=True, accent="green")
        self.sw_pins.setFixedSize(38, 22)
        self.sw_pins.toggled.connect(self.show_pins_toggled.emit)

        lines_lbl = QLabel("Path Lines")
        lines_lbl.setObjectName("MutedText")
        self.sw_lines = IOSToggleSwitch(checked=True, accent="blurple")
        self.sw_lines.setFixedSize(38, 22)
        self.sw_lines.toggled.connect(self.show_lines_toggled.emit)

        vis_row.addWidget(pins_lbl)
        vis_row.addWidget(self.sw_pins)
        vis_row.addSpacing(10)
        vis_row.addWidget(lines_lbl)
        vis_row.addWidget(self.sw_lines)
        vis_row.addStretch(1)
        root.addLayout(vis_row)

        # Ordered targets list
        self.list_widget = QListWidget()
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setSpacing(2)
        self.list_widget.currentRowChanged.connect(self._on_row_selected)
        root.addWidget(self.list_widget, 1)

        self.empty_label = QLabel(
            "No click targets placed yet\n\nClick '+ Add Target' to spawn draggable\nnumbered pins (1 → 2 → 3 ...) on screen.\nRight-click any pin to edit delay or click type."
        )
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setObjectName("MutedText")
        self.empty_label.setWordWrap(True)
        root.addWidget(self.empty_label, 1)

        # Reorder / Remove selected row
        foot_row = QHBoxLayout()
        foot_row.setSpacing(6)
        self.summary_lbl = QLabel("0 targets")
        self.summary_lbl.setObjectName("MutedText")

        self.up_btn = IOSPillButton("Up", variant="neutral", height=26, radius=8)
        self.up_btn.setToolTip("Move selected target earlier in sequence")
        self.up_btn.clicked.connect(lambda: self._reorder_selected(-1))

        self.down_btn = IOSPillButton("Down", variant="neutral", height=26, radius=8)
        self.down_btn.setToolTip("Move selected target later in sequence")
        self.down_btn.clicked.connect(lambda: self._reorder_selected(1))

        self.del_btn = IOSPillButton("Remove", variant="ghost", height=26, radius=8)
        self.del_btn.clicked.connect(self._remove_selected)

        foot_row.addWidget(self.summary_lbl)
        foot_row.addStretch(1)
        foot_row.addWidget(self.up_btn)
        foot_row.addWidget(self.down_btn)
        foot_row.addWidget(self.del_btn)
        root.addLayout(foot_row)

        self._update_empty_visibility()

    def apply_theme(self, theme: ThemePalette) -> None:
        super().apply_theme(theme)
        self._theme = theme
        self.save_btn.apply_theme(theme)
        self.save_btn.setIcon(icons.icon_save("#FFFFFF", 14))
        self.clear_btn.apply_theme(theme)
        self.clear_btn.setIcon(icons.icon_trash(theme.text_secondary, 15))
        self.add_btn.apply_theme(theme)
        self.rem_last_btn.apply_theme(theme)
        self.mini_bar_btn.apply_theme(theme)
        self.apply_all_btn.apply_theme(theme)
        self.up_btn.apply_theme(theme)
        self.down_btn.apply_theme(theme)
        self.del_btn.apply_theme(theme)
        self.click_type_seg.apply_theme(theme)
        self.sw_pins.apply_theme(theme)
        self.sw_lines.apply_theme(theme)
        self.set_targets(self._targets)

    def set_targets(self, targets: list[ClickTarget], selected_index: int = -1) -> None:
        self._targets = list(targets)
        prev_row = selected_index if selected_index >= 0 else self.list_widget.currentRow()

        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for idx, t in enumerate(self._targets):
            kind = "2× Left" if t.clicks == 2 else f"{t.button.capitalize()}"
            text = f"  #{idx + 1}    ({t.x}, {t.y})   ·   {kind}   ·   {t.delay_ms}ms"
            item = QListWidgetItem(text)
            item.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
            if self._theme is not None:
                color = self._theme.amber if t.button == "right" else self._theme.blurple
                item.setForeground(QColor(color))
            self.list_widget.addItem(item)

        if 0 <= prev_row < len(self._targets):
            self.list_widget.setCurrentRow(prev_row)
        self.list_widget.blockSignals(False)

        count = len(self._targets)
        total_ms = sum(t.delay_ms for t in self._targets[:-1]) if count > 1 else 0
        self.summary_lbl.setText(
            f"{count} target{'s' if count != 1 else ''} · {total_ms / 1000.0:.2f}s cycle"
        )
        self._update_empty_visibility()

    def select_row(self, index: int) -> None:
        if 0 <= index < self.list_widget.count():
            self.list_widget.blockSignals(True)
            self.list_widget.setCurrentRow(index)
            self.list_widget.blockSignals(False)

    def _emit_defaults(self, *_args) -> None:
        seg_idx = self.click_type_seg.currentIndex()
        button = "right" if seg_idx == 1 else "left"
        clicks = 2 if seg_idx == 2 else 1
        self.defaults_changed.emit(self.delay_spin.value(), button, clicks)

    def _on_row_selected(self, row: int) -> None:
        if 0 <= row < len(self._targets):
            self.select_requested.emit(row)

    def _reorder_selected(self, delta: int) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._targets):
            self.reorder_requested.emit(row, delta)

    def _remove_selected(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._targets):
            self.remove_index_requested.emit(row)

    def _update_empty_visibility(self) -> None:
        has_any = len(self._targets) > 0
        self.list_widget.setVisible(has_any)
        self.empty_label.setVisible(not has_any)
        self.rem_last_btn.setEnabled(has_any)
        self.up_btn.setEnabled(has_any)
        self.down_btn.setEnabled(has_any)
        self.del_btn.setEnabled(has_any)
