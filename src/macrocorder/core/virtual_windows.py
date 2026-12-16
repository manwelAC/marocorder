"""Virtual windows: redirected-profile app copies, Windows Sandbox files and host/follower sync.

Nothing here touches another process: apps are only *started* (normally, with changed
environment variables), and the Windows Sandbox enabler script is written but never run.

What to expect from redirected profiles (spawn_virtual_profile_window):

* It only changes environment variables, so many apps still share data with the real profile.
  On Windows 11, SHGetKnownFolderPath was seen to follow them for Local and Roaming AppData,
  but to return the real Profile, LocalLow (Unity games) and Saved Games, and to fail for
  Documents (no such folder in the slot). Registry settings, hard-coded paths, services and
  system-wide locks always stay shared. This is a convenience, not a security boundary.
* Single-instance apps may refuse to start a second copy or hand over to the running one.
  That is reported to the user, never worked around.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from macrocorder.core.models import EventType, MacroEvent, MacroRecording, PlaybackConfig

SLOT_COUNT = 3

SYNC_FILE_NAME = ".sandbox_sync.json"
SYNC_POLL_MS = 150
# Natural finishes are announced this much later, so that even a macro shorter than one poll
# interval is seen (and started) by followers
SYNC_FINISH_GRACE_MS = 500

WSB_FILE_NAME = "macrocorder_virtual_windows.wsb"
ENABLER_FILE_NAME = "enable_windows_sandbox_win11_home.bat"
SANDBOX_APP_DIR = r"C:\Macrocorder\App"
SANDBOX_MACROS_DIR = r"C:\Macrocorder\Macros"


# ---------------------------------------------------------------------------
# Redirected-profile app copies
# ---------------------------------------------------------------------------
def app_data_root() -> Path:
    """%LOCALAPPDATA%\\Macrocorder, home of the slots and generated files."""
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / "AppData" / "Local") / "Macrocorder"


def prepare_virtual_profile(slot_index: int) -> dict[str, str]:
    """Create the folders of a slot and return the environment overrides pointing at them."""
    slot_index = int(slot_index)
    if slot_index < 1:
        raise ValueError("slot_index starts at 1")
    slot = app_data_root() / "VirtualWindows" / f"Slot_{slot_index}"
    local, roaming, temp = slot / "AppData" / "Local", slot / "AppData" / "Roaming", slot / "Temp"
    for folder in (local, roaming, temp):
        folder.mkdir(parents=True, exist_ok=True)
    return {
        "USERPROFILE": str(slot),
        "LOCALAPPDATA": str(local),
        "APPDATA": str(roaming),
        "TEMP": str(temp),
        "TMP": str(temp),
    }


def spawn_virtual_profile_window(exe_path: Path | str, slot_index: int = 1) -> subprocess.Popen:
    """Start `exe_path` with its profile environment variables redirected to Slot_<slot_index>.

    Returns the started process. Raises FileNotFoundError / ValueError for an unusable path
    and OSError when Windows refuses to start it (e.g. the app requires administrator rights).

    Best effort only: many apps keep (some of) their data where these variables have no effect
    (registry, several SHGetKnownFolderPath folders) and still share the real profile, and single-instance apps may exit or hand over to the copy
    that is already running. Callers detect that (quick exit / no new window) and tell the user.
    """
    exe = Path(exe_path)
    if exe.suffix.lower() != ".exe":
        raise ValueError("Pick an .exe file")
    if not exe.is_file():
        raise FileNotFoundError(f"File not found: {exe}")
    exe = exe.resolve()
    env = os.environ.copy()
    env.update(prepare_virtual_profile(slot_index))
    if getattr(sys, "frozen", False):
        # A packaged Macrocorder starting another one must not share its unpacked files
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return subprocess.Popen(
        [str(exe)],
        cwd=str(exe.parent),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


# ---------------------------------------------------------------------------
# Windows Sandbox
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SandboxResult:
    """Outcome of launch_windows_sandbox_wsb()."""

    launched: bool
    wsb_path: Path
    enabler_path: Path | None = None  # written when Windows Sandbox is not installed
    app_problem: str | None = None  # why Macrocorder itself can't start inside the sandbox


def windows_sandbox_exe() -> Path:
    return Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "WindowsSandbox.exe"


def is_windows_sandbox_available() -> bool:
    return windows_sandbox_exe().is_file()


def resolve_sandbox_app() -> tuple[Path, str]:
    """(folder to map, Macrocorder.exe relative to it).

    The sandbox has no Python, so a source checkout relies on its built dist\\Macrocorder.exe.
    """
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return (exe.parent, exe.name)
    return (Path(__file__).resolve().parents[3], r"dist\Macrocorder.exe")


def sandbox_app_problem(app_dir: Path, exe_relative: str) -> str | None:
    """Why `exe_relative` can't serve as the sandbox follower, or None when it can."""
    exe = app_dir / exe_relative
    if not exe.is_file():
        return "Run build_exe.ps1 first: the sandbox has no Python and needs dist\\Macrocorder.exe."
    sources = list((app_dir / "src").rglob("*.py"))
    if sources and max(p.stat().st_mtime for p in sources) > exe.stat().st_mtime:
        return "dist\\Macrocorder.exe is older than the source code. Run build_exe.ps1 again first."
    return None


def build_wsb_xml(app_dir: Path | str, macros_dir: Path | str, exe_relative: str) -> str:
    """Windows Sandbox configuration that starts Macrocorder as a follower of this host."""
    root = ET.Element("Configuration")
    folders = ET.SubElement(root, "MappedFolders")
    for host, guest, read_only in (
        (app_dir, SANDBOX_APP_DIR, "true"),
        (macros_dir, SANDBOX_MACROS_DIR, "false"),
    ):
        folder = ET.SubElement(folders, "MappedFolder")
        ET.SubElement(folder, "HostFolder").text = str(host)
        ET.SubElement(folder, "SandboxFolder").text = guest
        ET.SubElement(folder, "ReadOnly").text = read_only
    logon = ET.SubElement(root, "LogonCommand")
    # The app folder is read-only in there, so the macros folder has to be passed explicitly
    ET.SubElement(logon, "Command").text = (
        f'cmd.exe /c start "" "{SANDBOX_APP_DIR}\\{exe_relative}" '
        f'--follower-sync --macros-dir "{SANDBOX_MACROS_DIR}"'
    )
    ET.indent(root)
    return ET.tostring(root, encoding="unicode") + "\n"


ENABLER_SCRIPT = r"""@echo off
rem ============================================================================
rem  Enable Windows Sandbox on Windows 11 HOME  --  generated by Macrocorder
rem
rem  UNOFFICIAL METHOD, USE AT YOUR OWN RISK.
rem  Microsoft does not offer or support Windows Sandbox on Home edition. This
rem  script adds the Sandbox packages that already ship with Windows and then
rem  enables the feature. It may fail, and Windows updates may undo or break it.
rem
rem  - Needs administrator rights: right-click this file, "Run as administrator".
rem  - Needs virtualization enabled in the BIOS/UEFI.
rem  - Needs a REBOOT afterwards.
rem
rem  Macrocorder only writes this file. It never runs it.
rem ============================================================================
setlocal EnableExtensions DisableDelayedExpansion
set "DISM=%SystemRoot%\System32\dism.exe"
set "PKG_DIR=%SystemRoot%\servicing\Packages"

"%SystemRoot%\System32\fltmc.exe" >nul 2>&1
if errorlevel 1 goto not_admin

if not exist "%PKG_DIR%\Containers-DisposableClientVM*.mum" goto no_packages

echo This enables Windows Sandbox with an UNOFFICIAL method for Home edition.
echo It changes Windows components, needs a reboot and is at your own risk.
set "ANSWER="
set /p "ANSWER=Type YES to continue: "
if /i not "%ANSWER%"=="YES" goto cancelled

for /f "delims=" %%P in ('dir /b /a-d "%PKG_DIR%\Containers-DisposableClientVM*.mum"') do (
    echo.
    echo Adding %%P
    "%DISM%" /online /norestart /add-package:"%PKG_DIR%\%%P"
)

echo.
echo Enabling Containers-DisposableClientVM
"%DISM%" /online /norestart /enable-feature /featurename:Containers-DisposableClientVM /all
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" goto done
if "%RC%"=="3010" goto done
echo DISM failed with code %RC%. Windows Sandbox was NOT enabled.
pause
exit /b %RC%

:done
echo Done. Restart the PC, then use "Launch Virtual Windows" in Macrocorder.
pause
exit /b 0

:not_admin
echo Administrator rights are required.
echo Right-click this file and choose "Run as administrator".
pause
exit /b 1

:no_packages
echo No Containers-DisposableClientVM packages found in %PKG_DIR%.
echo This Windows installation does not include the Sandbox files. Nothing was changed.
pause
exit /b 1

:cancelled
echo Cancelled. Nothing was changed.
pause
exit /b 1
"""


def launch_windows_sandbox_wsb(
    macros_dir: Path | str,
    app_dir: Path | str | None = None,
    exe_relative: str | None = None,
    output_dir: Path | str | None = None,
) -> SandboxResult:
    """Write the .wsb file and open it, or write the enabler script where Sandbox is missing.

    Nothing is launched while Macrocorder itself couldn't start in there (`app_problem`).
    """
    if app_dir is None or exe_relative is None:
        app_dir, exe_relative = resolve_sandbox_app()
    app_dir, macros_dir = Path(app_dir).resolve(), Path(macros_dir).resolve()
    output = Path(output_dir) if output_dir is not None else app_data_root()
    output.mkdir(parents=True, exist_ok=True)
    macros_dir.mkdir(parents=True, exist_ok=True)  # a missing folder keeps the sandbox from starting

    wsb_path = output / WSB_FILE_NAME
    wsb_path.write_text(build_wsb_xml(app_dir, macros_dir, exe_relative), encoding="utf-8")
    problem = sandbox_app_problem(app_dir, exe_relative)

    if not is_windows_sandbox_available():
        enabler_path = output / ENABLER_FILE_NAME
        enabler_path.write_text(ENABLER_SCRIPT, encoding="ascii", newline="\r\n")
        return SandboxResult(False, wsb_path, enabler_path, problem)
    if problem is not None:
        return SandboxResult(False, wsb_path, None, problem)
    subprocess.Popen([str(windows_sandbox_exe()), str(wsb_path)])
    return SandboxResult(True, wsb_path)


# ---------------------------------------------------------------------------
# Host -> follower sync
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SyncCommand:
    """What a follower has to do. Without a recording it means: stop now."""

    run_id: str
    recording: MacroRecording | None = None
    config: PlaybackConfig | None = None

    @property
    def is_play(self) -> bool:
        return self.recording is not None


class SandboxSyncBridge:
    """Shares the host's play / stop with follower instances through one file in macros/.

    Host side: publish_start() / publish_stop(). Follower side: prime() once, then poll().

    File content: {run_id, playing: true, recording, config} while playing, {run_id, playing:
    false} afterwards. A natural finish adds `completed: true`: followers then play their own
    copy to its end (they start a little later and have their own jitter) instead of losing
    the last clicks. Stop and emergency stop don't have it and end followers at once.
    """

    WRITE_ATTEMPTS = 10
    WRITE_RETRY_SEC = 0.01

    def __init__(self, macros_dir: Path | str) -> None:
        self.path = Path(macros_dir) / SYNC_FILE_NAME
        # Host
        self._own_run_ids: set[str] = set()
        self._host_run_id: str | None = None
        self._host_state = "idle"  # idle / playing / completed / stopped
        self._pending: dict[str, Any] | None = None  # stop that could not be written yet
        # Follower
        self._primed = False
        self._signature: tuple[int, int, int] | None = None
        self._last_run_id: str | None = None

    # --- Host ---------------------------------------------------------------
    @property
    def is_host_playing(self) -> bool:
        return self._host_state == "playing"

    @property
    def has_pending_write(self) -> bool:
        return self._pending is not None

    def publish_start(self, recording: MacroRecording, config: PlaybackConfig) -> str:
        """Announce a playback. Raises OSError when the file can't be written."""
        run_id = uuid.uuid4().hex
        self._own_run_ids.add(run_id)
        self._write(
            {"run_id": run_id, "playing": True, "recording": recording.to_dict(), "config": config.to_dict()}
        )
        self._pending = None
        self._host_run_id, self._host_state = run_id, "playing"
        return run_id

    def publish_stop(self, completed: bool = False) -> None:
        """Announce the end of the last started playback; repeated calls write nothing.

        A plain stop may still follow a natural finish: followers can lag behind the host.
        """
        if self._host_run_id is None or self._host_state == "stopped":
            return
        if completed and self._host_state != "playing":
            return
        payload: dict[str, Any] = {"run_id": self._host_run_id, "playing": False}
        if completed:
            payload["completed"] = True
        self._host_state = "completed" if completed else "stopped"
        self._pending = payload
        self.flush_pending()

    def flush_pending(self) -> None:
        """Try again to write a stop that failed; followers must not miss it."""
        if self._pending is None:
            return
        try:
            self._write(self._pending)
        except OSError:
            return
        self._pending = None

    def _write(self, payload: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".sandbox_sync.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            for attempt in range(self.WRITE_ATTEMPTS):
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    # Windows refuses while a follower has the file open for its short read
                    if attempt == self.WRITE_ATTEMPTS - 1:
                        raise
                    time.sleep(self.WRITE_RETRY_SEC)
        finally:
            tmp.unlink(missing_ok=True)

    # --- Follower -----------------------------------------------------------
    def prime(self) -> None:
        """Start following from now on: whatever the file says already is old."""
        self._primed = False
        self._signature = None
        self.poll()

    def poll(self) -> SyncCommand | None:
        """The host's newest instruction, or None. Unusable files are ignored."""
        try:
            st = self.path.stat()
            signature = (st.st_mtime_ns, st.st_size, st.st_ino)
            if signature == self._signature:
                return None
            raw = self.path.read_bytes()
        except FileNotFoundError:
            self._primed = True
            return None
        except OSError:
            return None  # locked right now: try again at the next poll

        was_primed, self._primed = self._primed, True
        try:
            data = json.loads(raw)
            run_id, playing = data["run_id"], data["playing"]
            if not isinstance(run_id, str) or not run_id or not isinstance(playing, bool):
                return None
            fresh_start = was_primed and playing and run_id != self._last_run_id and run_id not in self._own_run_ids
            command = self._parse_start(run_id, data) if fresh_start else None
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            return None  # signature not remembered, so a partly visible file is read again

        self._signature = signature
        self._last_run_id = run_id
        if playing or not was_primed or run_id in self._own_run_ids or data.get("completed") is True:
            return command
        return SyncCommand(run_id)

    @staticmethod
    def _parse_start(run_id: str, data: dict[str, Any]) -> SyncCommand:
        recording = MacroRecording.from_dict(data["recording"])
        if not recording.events or not all(math.isfinite(ev.timestamp) for ev in recording.events):
            raise ValueError("unplayable recording")
        return SyncCommand(run_id, recording, PlaybackConfig.from_dict(data["config"]))


_POSITIONED = (EventType.MOUSE_MOVE, EventType.MOUSE_DOWN, EventType.MOUSE_UP, EventType.MOUSE_SCROLL)


def to_follower_recording(recording: MacroRecording) -> tuple[MacroRecording, int]:
    """(copy that is safe to play on another window, number of clicks / scrolls left out).

    Screen positions of the host mean nothing here, so only window-relative ones are used.
    Events without them become no-op moves, which keeps the timing; the release of a button
    that was pressed inside the window stays a release at its last position.
    """
    events: list[MacroEvent] = []
    held: set[str] = set()
    skipped = 0
    for ev in recording.events:
        if ev.event_type in _POSITIONED:
            button = ev.button or "left"
            has_rel = ev.rel_x is not None and ev.rel_y is not None
            usable = has_rel or (ev.event_type == EventType.MOUSE_UP and button in held)
            if not usable:
                skipped += ev.event_type in (EventType.MOUSE_DOWN, EventType.MOUSE_SCROLL)
                ev = MacroEvent(ev.timestamp, EventType.MOUSE_MOVE)
            else:
                ev = replace(ev, x=None, y=None)
                if ev.event_type == EventType.MOUSE_DOWN:
                    held.add(button)
                elif ev.event_type == EventType.MOUSE_UP:
                    held.discard(button)
        events.append(ev)
    return (replace(recording, events=events, targets=[]), skipped)
