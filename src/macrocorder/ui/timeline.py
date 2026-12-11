"""Action timeline list and macro library views for the right-hand iOS pane."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from macrocorder.core.models import EventType, MacroEvent, MacroRecording
from macrocorder.core.storage import SavedMacroInfo
from macrocorder.ui import icons
from macrocorder.ui.themes import ThemePalette
from macrocorder.ui.widgets import IOSCard, IOSPillButton, IOSToggleSwitch


def _event_badge_color(event_type: EventType, theme: ThemePalette) -> str:
    match event_type:
        case EventType.MOUSE_DOWN | EventType.MOUSE_UP:
            return theme.blurple
        case EventType.KEY_DOWN | EventType.KEY_UP:
            return theme.green
        case EventType.MOUSE_SCROLL:
            return theme.amber
        case _:
            return theme.text_muted


def _event_short_tag(event_type: EventType) -> str:
    match event_type:
        case EventType.MOUSE_MOVE:
            return "MOVE"
        case EventType.MOUSE_DOWN:
            return "DOWN"
        case EventType.MOUSE_UP:
            return "UP"
        case EventType.MOUSE_SCROLL:
            return "SCRL"
        case EventType.KEY_DOWN:
            return "KEY↓"
        case EventType.KEY_UP:
            return "KEY↑"
    return "EVT"


class TimelinePanel(IOSCard):
    """Displays recorded macro events with filter, trim, save, delete, and live playback highlight."""

    save_requested = Signal(str)
    clear_requested = Signal()
    trim_moves_requested = Signal()
    delete_event_requested = Signal(int)

    MAX_VISIBLE_ROWS = 400

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme: ThemePalette | None = None
        self._recording = MacroRecording()
        self._show_moves = False
        self._row_to_event_index: list[int] = []
        self._record_hotkey = "F6"

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # Macro name + Save / Clear bar
        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        self.name_input = QLineEdit("Untitled Macro")
        self.name_input.setPlaceholderText("Macro name...")
        self.name_input.setFixedHeight(34)

        self.save_btn = IOSPillButton("Save", variant="blurple", height=34, radius=10)
        self.save_btn.setToolTip("Save macro to library")
        self.save_btn.clicked.connect(lambda: self.save_requested.emit(self.name_input.text().strip() or "Untitled Macro"))

        self.clear_btn = IOSPillButton("", variant="neutral", height=34, radius=10)
        self.clear_btn.setFixedWidth(36)
        self.clear_btn.setToolTip("Clear current recording")
        self.clear_btn.clicked.connect(self.clear_requested.emit)

        top_row.addWidget(self.name_input, 1)
        top_row.addWidget(self.save_btn)
        top_row.addWidget(self.clear_btn)
        root.addLayout(top_row)

        # Filter & trim toolbar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)

        show_lbl = QLabel("Show Moves")
        show_lbl.setObjectName("MutedText")
        self.show_moves_switch = IOSToggleSwitch(checked=False, accent="blurple")
        self.show_moves_switch.setFixedSize(38, 22)
        self.show_moves_switch.toggled.connect(self._on_show_moves_toggled)

        self.trim_btn = IOSPillButton("Strip Moves", variant="neutral", height=26, radius=8)
        self.trim_btn.setToolTip("Remove mouse move events for instant teleport auto-clicking")
        self.trim_btn.clicked.connect(self.trim_moves_requested.emit)

        self.delete_sel_btn = IOSPillButton("Remove", variant="ghost", height=26, radius=8)
        self.delete_sel_btn.setToolTip("Delete selected action from timeline")
        self.delete_sel_btn.clicked.connect(self._delete_selected)

        filter_row.addWidget(show_lbl)
        filter_row.addWidget(self.show_moves_switch)
        filter_row.addStretch(1)
        filter_row.addWidget(self.trim_btn)
        filter_row.addWidget(self.delete_sel_btn)
        root.addLayout(filter_row)

        # Event list + Empty state overlay
        self.list_widget = QListWidget()
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setSpacing(2)
        root.addWidget(self.list_widget, 1)

        self.empty_label = QLabel(
            "No actions recorded yet\n\nPress Record (F6) to capture mouse\nmovements, clicks, scrolls, and key taps."
        )
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setObjectName("MutedText")
        self.empty_label.setWordWrap(True)
        root.addWidget(self.empty_label, 1)

        self.footer_label = QLabel("0 events · 0.00s")
        self.footer_label.setObjectName("MutedText")
        root.addWidget(self.footer_label)

        self._update_empty_visibility()

    def apply_theme(self, theme: ThemePalette) -> None:
        super().apply_theme(theme)
        self._theme = theme
        self.save_btn.apply_theme(theme)
        self.save_btn.setIcon(icons.icon_save("#FFFFFF", 14))
        self.clear_btn.apply_theme(theme)
        self.clear_btn.setIcon(icons.icon_trash(theme.text_secondary, 15))
        self.trim_btn.apply_theme(theme)
        self.delete_sel_btn.apply_theme(theme)
        self.show_moves_switch.apply_theme(theme)
        self._rebuild_rows()

    def set_recording(self, recording: MacroRecording) -> None:
        self._recording = recording
        self.name_input.setText(recording.name)
        self._rebuild_rows()

    def set_record_hotkey(self, hotkey: str) -> None:
        self._record_hotkey = hotkey
        self._update_empty_visibility()

    def append_live_event(self, event: MacroEvent, event_index: int) -> None:
        if not self._show_moves and event.event_type == EventType.MOUSE_MOVE:
            self.footer_label.setText(f"{event_index + 1} events captured (moves hidden)")
            return
        if self.list_widget.count() >= self.MAX_VISIBLE_ROWS:
            self.list_widget.takeItem(0)
            if self._row_to_event_index:
                self._row_to_event_index.pop(0)
        self._add_event_item(event, event_index)
        self.list_widget.scrollToBottom()
        self.footer_label.setText(f"{event_index + 1} events · {event.timestamp:.2f}s")
        self._update_empty_visibility()

    def highlight_event_index(self, event_index: int) -> None:
        """Select and scroll to the currently executing event during playback."""
        try:
            row = self._row_to_event_index.index(event_index)
        except ValueError:
            return
        self.list_widget.setCurrentRow(row)

    def _on_show_moves_toggled(self, checked: bool) -> None:
        self._show_moves = checked
        self._rebuild_rows()

    def _delete_selected(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._row_to_event_index):
            ev_idx = self._row_to_event_index[row]
            self.delete_event_requested.emit(ev_idx)

    def _add_event_item(self, ev: MacroEvent, ev_idx: int) -> None:
        tag = _event_short_tag(ev.event_type)
        detail = ev.display_detail()
        text = f"  [{tag}]   {ev.display_title()}"
        if detail:
            text += f"   {detail}"
        text += f"   ·  {ev.timestamp:.2f}s"

        item = QListWidgetItem(text)
        item.setFont(QFont("Segoe UI", 9))
        if self._theme is not None:
            color = _event_badge_color(ev.event_type, self._theme)
            item.setForeground(QColor(color if ev.event_type != EventType.MOUSE_MOVE else self._theme.text_secondary))
        self.list_widget.addItem(item)
        self._row_to_event_index.append(ev_idx)

    def _rebuild_rows(self) -> None:
        self.list_widget.clear()
        self._row_to_event_index.clear()

        events = self._recording.events
        filtered = [
            (idx, ev)
            for idx, ev in enumerate(events)
            if self._show_moves or ev.event_type != EventType.MOUSE_MOVE
        ]
        # Keep UI buttery smooth even on huge recordings
        truncated = len(filtered) > self.MAX_VISIBLE_ROWS
        visible = filtered[-self.MAX_VISIBLE_ROWS :] if truncated else filtered
        for idx, ev in visible:
            self._add_event_item(ev, idx)

        total = len(events)
        dur = self._recording.duration
        hidden_moves = sum(1 for e in events if e.event_type == EventType.MOUSE_MOVE) if not self._show_moves else 0
        suffix = f" ({hidden_moves} moves hidden)" if hidden_moves else ""
        if truncated:
            suffix += f" · showing latest {self.MAX_VISIBLE_ROWS}"
        self.footer_label.setText(f"{total} events · {dur:.2f}s{suffix}")
        self._update_empty_visibility()

    def _update_empty_visibility(self) -> None:
        has_rows = self.list_widget.count() > 0
        has_any_events = len(self._recording.events) > 0
        self.list_widget.setVisible(has_rows)
        self.empty_label.setVisible(not has_rows)
        if not has_rows and has_any_events:
            self.empty_label.setText(
                f"{len(self._recording.events)} mouse-move events recorded.\n\nToggle 'Show Moves' above to inspect them."
            )
        elif not has_any_events:
            self.empty_label.setText(
                f"No actions recorded yet\n\nPress Record ({self._record_hotkey}) to capture mouse\nmovements, clicks, scrolls, and key taps."
            )


class LibraryPanel(IOSCard):
    """Saved macros list stored in the project macros/ directory."""

    load_requested = Signal(Path)
    delete_requested = Signal(Path)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[SavedMacroInfo] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("SAVED MACROS")
        title.setObjectName("SectionHeader")
        self.count_lbl = QLabel("0 files")
        self.count_lbl.setObjectName("MutedText")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.count_lbl)
        root.addLayout(header)

        self.list_widget = QListWidget()
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.itemDoubleClicked.connect(self._load_selected)
        root.addWidget(self.list_widget, 1)

        self.empty_label = QLabel(
            "Your saved macros will appear here.\n\nRecord an action sequence, give it a name,\nand click Save."
        )
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setObjectName("MutedText")
        self.empty_label.setWordWrap(True)
        root.addWidget(self.empty_label, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.load_btn = IOSPillButton("Load Macro", variant="blurple", height=34, radius=10)
        self.load_btn.clicked.connect(self._load_selected)

        self.del_btn = IOSPillButton("Delete", variant="neutral", height=34, radius=10)
        self.del_btn.clicked.connect(self._delete_selected)

        btn_row.addWidget(self.load_btn, 1)
        btn_row.addWidget(self.del_btn)
        root.addLayout(btn_row)

        self._update_visibility()

    def apply_theme(self, theme: ThemePalette) -> None:
        super().apply_theme(theme)
        self.load_btn.apply_theme(theme)
        self.load_btn.setIcon(icons.icon_folder("#FFFFFF", 14))
        self.del_btn.apply_theme(theme)
        self.del_btn.setIcon(icons.icon_trash(theme.text_secondary, 14))

    def set_macros(self, macros: list[SavedMacroInfo]) -> None:
        self._items = list(macros)
        self.list_widget.clear()
        for info in self._items:
            tag = f"{info.target_count} targets" if info.target_count > 0 else f"{info.event_count} events"
            text = f"  {info.name}   ·   {tag}   ·   {info.duration:.2f}s"
            item = QListWidgetItem(text)
            item.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
            self.list_widget.addItem(item)
        self.count_lbl.setText(f"{len(self._items)} saved")
        self._update_visibility()

    def _load_selected(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._items):
            self.load_requested.emit(self._items[row].path)

    def _delete_selected(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._items):
            self.delete_requested.emit(self._items[row].path)

    def _update_visibility(self) -> None:
        has_items = len(self._items) > 0
        self.list_widget.setVisible(has_items)
        self.empty_label.setVisible(not has_items)
        self.load_btn.setEnabled(has_items)
        self.del_btn.setEnabled(has_items)
