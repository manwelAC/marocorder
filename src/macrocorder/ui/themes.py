"""Discord-matched color themes styled with iOS visual elevation and typography."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ThemePalette:
    key: str
    label: str
    is_dark: bool
    # Surface hierarchy (Discord palette)
    window_bg: str          # Outer frameless iOS sheet background
    card_bg: str            # iOS inset grouped card surface
    well_bg: str            # Recessed track / segmented control / inputs
    elevated_bg: str        # Hover / active pill / elevated controls
    border: str             # Crisp 1px hairline border
    border_subtle: str      # Inner row divider
    # Typography
    text_primary: str
    text_secondary: str
    text_muted: str
    # Brand & status accents (Discord official colors)
    blurple: str
    blurple_hover: str
    green: str
    green_hover: str
    red: str
    red_hover: str
    amber: str
    # Segmented control thumb & switch track
    segment_thumb: str
    switch_off: str
    island_bg: str
    island_border: str


THEMES: dict[str, ThemePalette] = {
    "dark": ThemePalette(
        key="dark",
        label="Ash",
        is_dark=True,
        window_bg="#1E1F22",
        card_bg="#2B2D31",
        well_bg="#232428",
        elevated_bg="#35373C",
        border="#3F4147",
        border_subtle="#34363C",
        text_primary="#F2F3F5",
        text_secondary="#B5BAC1",
        text_muted="#80848E",
        blurple="#5865F2",
        blurple_hover="#4752C4",
        green="#23A55A",
        green_hover="#1E8E4C",
        red="#DA373C",
        red_hover="#B92D32",
        amber="#F0B232",
        segment_thumb="#383A40",
        switch_off="#4E5058",
        island_bg="#111214",
        island_border="#35373C",
    ),
    "onyx": ThemePalette(
        key="onyx",
        label="Onyx",
        is_dark=True,
        window_bg="#0C0D10",
        card_bg="#15161B",
        well_bg="#1C1D24",
        elevated_bg="#252730",
        border="#2B2D37",
        border_subtle="#21232B",
        text_primary="#F6F7F9",
        text_secondary="#A6ACB8",
        text_muted="#6E7482",
        blurple="#5865F2",
        blurple_hover="#4752C4",
        green="#23A55A",
        green_hover="#1E8E4C",
        red="#F23F42",
        red_hover="#D33336",
        amber="#F0B232",
        segment_thumb="#2A2C36",
        switch_off="#393C47",
        island_bg="#08090B",
        island_border="#2B2D37",
    ),
    "blurple": ThemePalette(
        key="blurple",
        label="Twilight",
        is_dark=True,
        window_bg="#17192B",
        card_bg="#21243D",
        well_bg="#1A1D32",
        elevated_bg="#2C3052",
        border="#363B63",
        border_subtle="#2A2E4D",
        text_primary="#F4F5FF",
        text_secondary="#B8BEE0",
        text_muted="#7E85AD",
        blurple="#6C7BFF",
        blurple_hover="#5865F2",
        green="#2DC770",
        green_hover="#23A55A",
        red="#F24B59",
        red_hover="#D63B48",
        amber="#F5B841",
        segment_thumb="#32375E",
        switch_off="#3D426B",
        island_bg="#101222",
        island_border="#3B416E",
    ),
    "light": ThemePalette(
        key="light",
        label="Light",
        is_dark=False,
        window_bg="#F2F3F5",
        card_bg="#FFFFFF",
        well_bg="#E6E8EC",
        elevated_bg="#DCDEE3",
        border="#D4D7DC",
        border_subtle="#E8EAEE",
        text_primary="#060607",
        text_secondary="#4E5058",
        text_muted="#747780",
        blurple="#5865F2",
        blurple_hover="#4752C4",
        green="#23A55A",
        green_hover="#1E8E4C",
        red="#DA373C",
        red_hover="#BA2C30",
        amber="#D99B1E",
        segment_thumb="#FFFFFF",
        switch_off="#C7CCD3",
        island_bg="#18191C",
        island_border="#34363C",
    ),
}

THEME_ORDER = ["dark", "onyx", "blurple", "light"]


def build_menu_stylesheet(theme: ThemePalette) -> str:
    """QSS for right-click context menus."""
    return f"""
        QMenu {{
            background-color: {theme.card_bg};
            color: {theme.text_primary};
            border: 1px solid {theme.border};
            border-radius: 10px;
            padding: 4px;
            font-size: 12px;
        }}
        QMenu::item {{
            padding: 6px 14px;
            border-radius: 6px;
        }}
        QMenu::item:selected {{
            background-color: {theme.blurple};
            color: #FFFFFF;
        }}
        """


def build_stylesheet(theme: ThemePalette) -> str:
    """Build cohesive iOS x Discord QSS stylesheet for the application."""
    return f"""
    * {{
        font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
        outline: none;
    }}

    QWidget {{
        color: {theme.text_primary};
        background: transparent;
    }}

    QLabel#SectionHeader {{
        color: {theme.text_muted};
        font-size: 11px;
        font-weight: 700;
        letter-spacing: 0.7px;
    }}

    QLabel#TitleText {{
        color: {theme.text_primary};
        font-size: 14px;
        font-weight: 700;
    }}

    QLabel#SubtitleText {{
        color: {theme.text_secondary};
        font-size: 12px;
        font-weight: 500;
    }}

    QLabel#MutedText {{
        color: {theme.text_muted};
        font-size: 11px;
        font-weight: 500;
    }}

    QLabel#TimerLabel {{
        color: {theme.text_primary};
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 25px;
        font-weight: 700;
    }}

    QLabel#MetricValue {{
        color: {theme.text_primary};
        font-size: 13px;
        font-weight: 700;
    }}

    QLabel#RowTitle {{
        color: {theme.text_primary};
        font-size: 13px;
        font-weight: 600;
    }}

    QLabel#RowHint {{
        color: {theme.text_muted};
        font-size: 11px;
    }}

    QLineEdit {{
        background-color: {theme.well_bg};
        color: {theme.text_primary};
        border: 1px solid {theme.border_subtle};
        border-radius: 10px;
        padding: 6px 10px;
        font-size: 13px;
        font-weight: 600;
        selection-background-color: {theme.blurple};
    }}

    QLineEdit:focus {{
        border: 1px solid {theme.blurple};
    }}

    QSpinBox, QDoubleSpinBox {{
        background-color: {theme.well_bg};
        color: {theme.text_primary};
        border: 1px solid {theme.border_subtle};
        border-radius: 10px;
        padding: 4px 8px;
        font-size: 12px;
        font-weight: 600;
    }}

    QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {theme.blurple};
    }}

    QSpinBox::up-button, QSpinBox::down-button,
    QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
        width: 16px;
        border: none;
        background: transparent;
    }}

    QSlider::groove:horizontal {{
        height: 6px;
        border-radius: 3px;
        background: {theme.well_bg};
    }}

    QSlider::sub-page:horizontal {{
        height: 6px;
        border-radius: 3px;
        background: {theme.blurple};
    }}

    QSlider::handle:horizontal {{
        background: #FFFFFF;
        border: 2px solid {theme.blurple};
        width: 16px;
        height: 16px;
        margin: -6px 0;
        border-radius: 9px;
    }}

    QSlider::handle:horizontal:hover {{
        width: 18px;
        height: 18px;
        margin: -7px 0;
        border-radius: 10px;
    }}

    QScrollArea {{
        border: none;
        background: transparent;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 4px 1px;
    }}

    QScrollBar::handle:vertical {{
        background: {theme.border};
        border-radius: 3px;
        min-height: 28px;
    }}

    QScrollBar::handle:vertical:hover {{
        background: {theme.text_muted};
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
        height: 0px;
    }}

    QListWidget {{
        background: transparent;
        border: none;
        outline: none;
    }}

    QListWidget::item {{
        background: transparent;
        border-radius: 10px;
        padding: 7px 8px;
        margin: 0px;
    }}

    QListWidget::item:hover {{
        background-color: {theme.elevated_bg};
    }}

    QListWidget::item:selected {{
        background-color: {theme.well_bg};
        border: 1px solid {theme.blurple};
    }}

    QToolTip {{
        background-color: {theme.island_bg};
        color: #F2F3F5;
        border: 1px solid {theme.island_border};
        border-radius: 8px;
        padding: 5px 9px;
        font-size: 11px;
        font-weight: 500;
    }}

    QProgressBar {{
        background-color: {theme.well_bg};
        border: none;
        border-radius: 3px;
        height: 5px;
        text-align: center;
    }}

    QProgressBar::chunk {{
        background-color: {theme.blurple};
        border-radius: 3px;
    }}
    """
