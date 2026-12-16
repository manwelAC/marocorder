# Macrocorder

An **iOS-styled, Discord-themed** Windows desktop macro recorder and auto-clicker built with **Python**, **PySide6 (Qt 6)**, **pynput**, and native **Windows Win32 `SendInput`** APIs.

## Features

- **Record & Replay Flow**:
  - Click **Record** (or press `F6`) → captures smooth 60Hz mouse movement, left/right/middle/extra mouse clicks, scroll wheel, and keyboard taps with exact Windows virtual-key codes.
  - Click **Stop** (or press `F6` / `Esc`) → normalizes timestamps and populates the live Action Timeline.
  - Click **Play** (or press `F7`) → executes your recorded macro via native Win32 `SendInput` with Per-Monitor V2 DPI awareness (no coordinate drift on 125%/150% Windows scaling).
- **Speed Control**: Quick iOS presets (`0.5×`, `1×`, `1.5×`, `2×`, `4×`) plus a fine-tuning slider from `0.2×` up to `10.0×`.
- **Looping**: Choose **Once**, **Repeat (N times)**, or **∞ Infinite**, with configurable millisecond delay between loops.
- **Ghost BG Followers**: In **Ghost BG** mode pick a main window, then **+ Follower** to mirror the macro onto more windows at the same relative positions (right-click **+ Follower** to remove them). While playing, an invisible **Ghost Shield** keeps your own mouse clicks off the target windows; it does not block the keyboard, so keys you type while a target is in the foreground still reach it (set `"ghost_shield": false` in `settings.json` to turn it off).
- **Ghost BG Auto-Target**: with target pins placed and no window picked, **Play** targets the window under pin #1. It starts right away only when that window belongs to the program that was targeted before (also saved in the macro as `target_exe`); otherwise it shows the window's name and starts on the next press. **Pick Window** always overrides it. A follower never picks by itself.
- **Virtual Windows** (**Virtual Win** button in Ghost BG):
  - *Windows Sandbox*: writes a `.wsb` file that starts Macrocorder inside the sandbox as a follower. Optionally it also preloads an app: the app's folder is mirrored to `%LOCALAPPDATA%\Macrocorder\SandboxTarget` without `save.dat`, logs and lock files (`APP_PROFILES` in `virtual_windows.py` can add more per app; a login that an app keeps in other files of its folder is copied; later launches only copy changes), that copy is shared read-only, and inside the sandbox it is copied to `%LOCALAPPDATA%` and started, and Macrocorder targets its window by itself (`--auto-target-exe <name>`). The app must have a folder of its own, because all of it is copied. The sandbox never sees the original folder: only these copies and the sync folder, all read-only. `SandboxTarget` can be deleted at any time to free the space. Needs an up-to-date `dist\Macrocorder.exe` (`build_exe.ps1`). Windows 11 Home does not officially include the sandbox; there an unofficial enabler script is written that you can choose to run as administrator.
  - *Follow Host*: mirrors play / stop of another Macrocorder sharing the same `macros/` folder (`--follower-sync` turns it on at start, otherwise it is off at every start; while it is on, the record / play hotkeys are off; `--macros-dir` and `--sync-dir` pick other folders). The host needs a Ghost BG target so clicks have window-relative positions. While playing, the macro is also in `macros/.sync/.sandbox_sync.json`. If the host crashes, followers stop after about 5 seconds.
- **Auto-Clicker Mode**: One-click **Strip Moves** removes intermediate cursor-move events so clicks/keys fire rapidly at exact target coordinates.
- **iOS × Discord Desktop UI**:
  - Frameless rounded iOS window with traffic-light window dots (Close, Minimize, Always-on-Top Pin).
  - Live **Discord Theme Switcher**: **Ash** (Classic Dark), **Onyx** (AMOLED), **Twilight** (Blurple), and **Light**.
  - Animated iOS toggle switches, sliding segmented controls, and a collapsible **Dynamic Island floating mini-HUD** while recording or playing.
- **Macro Library**: Save, load, and delete `.json` macros in the `macros/` folder.
- **Safety**: Global `Esc` emergency kill switch immediately halts playback and releases any held mouse buttons or keyboard keys.

## Global Hotkeys

| Hotkey | Action |
| --- | --- |
| `F6` | Start / Stop Recording |
| `F7` | Start / Stop Playback |
| `Esc` | Emergency Kill Switch (Stop immediately) |

A digit hotkey also fires from the numpad. Shifted punctuation is saved by its key, for example ``Shift+` ``: a hotkey that an older version saved as `Shift+~` never fired and must be captured again.

When a hotkey is refused, or an auto-picked window needs confirmation, Macrocorder beeps and shows why in the HUD or in a small popup. Neither can be drawn over a game in exclusive fullscreen; borderless or windowed mode works.

## Quick Start

Double-click **`launch.bat`**, or run via PowerShell:

```powershell
.\run.ps1
```

## Build Standalone Windows `.exe`

```powershell
.\build_exe.ps1
```

Outputs `dist\Macrocorder.exe`.

## Run Tests

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\pytest.exe -v
```
