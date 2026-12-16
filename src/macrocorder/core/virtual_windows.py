"""Virtual windows: redirected-profile app copies, Windows Sandbox files and host/follower sync.

Nothing here touches another process: apps are only *started* (normally, with changed
environment variables), and the Windows Sandbox enabler script is written but never run.

What to expect from redirected profiles (spawn_virtual_profile_window):

* It only changes environment variables, so many apps still share data with the real profile.
  On Windows 11, SHGetKnownFolderPath was seen to follow them for Local and Roaming AppData,
  but to return the real Profile, LocalLow (Unity games) and Saved Games, and to fail for
  Documents (no such folder in the slot). Registry settings, hard-coded paths and services
  stay shared. This is a convenience, not a security boundary.
* A side effect of separate folders: an app that detects a running copy through files in those
  folders (lock files, for example) will not see the copy running with the normal profile.
* Checks based on mutexes or windows are not touched. Such apps may refuse to start a second
  copy or hand over to the running one; that is only reported to the user.
"""

from __future__ import annotations

import json
import math
import os
import shutil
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

SYNC_DIR_NAME = ".sync"  # inside the host's macros folder; holds nothing but these two files
SYNC_FILE_NAME = ".sandbox_sync.json"
HEARTBEAT_FILE_NAME = "heartbeat.json"
SYNC_POLL_MS = 150
SYNC_HEARTBEAT_MS = 1500  # how often a playing host renews its heartbeat
SYNC_HOST_TIMEOUT_SEC = 5.0  # followers stop when it was not renewed for this long
# Natural finishes are announced this much later, so that even a macro shorter than one poll
# interval is seen (and started) by followers
SYNC_FINISH_GRACE_MS = 500

SANDBOX_STAGE_DIR_NAME = "SandboxApp"  # host folder that holds only the copied exe
SANDBOX_IN_USE_TEXT = "Close the running Virtual Windows sandbox first, then launch again."
WSB_FILE_NAME = "macrocorder_virtual_windows.wsb"
ENABLER_FILE_NAME = "enable_windows_sandbox_win11_home.bat"
SANDBOX_APP_DIR = r"C:\Macrocorder\App"
SANDBOX_SYNC_DIR = r"C:\Macrocorder\Sync"
# The follower's own, unmapped macros folder: it creates and saves there, so it must be writable
SANDBOX_MACROS_DIR = r"%LOCALAPPDATA%\Macrocorder\Macros"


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
    (registry, several SHGetKnownFolderPath folders) and still share the real profile.

    Because the folders are separate, an app that looks for a running copy through files in
    them will not see the other one. Mutex- and window-based checks are not touched: such an
    app may exit or hand over to the running copy, which callers notice (quick exit / no new
    window) and report to the user.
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
    wsb_path: Path | None  # None: not written because of app_problem
    enabler_path: Path | None = None  # written when Windows Sandbox is not installed
    app_problem: str | None = None  # why Macrocorder itself can't start inside the sandbox


def windows_sandbox_exe() -> Path:
    return Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "WindowsSandbox.exe"


def is_windows_sandbox_available() -> bool:
    return windows_sandbox_exe().is_file()


def resolve_sandbox_exe() -> Path:
    """The Macrocorder.exe to run in the sandbox.

    The sandbox has no Python, so a source checkout relies on its built dist\\Macrocorder.exe.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return Path(__file__).resolve().parents[3] / "dist" / "Macrocorder.exe"


def sandbox_exe_problem(exe: Path) -> str | None:
    """Why `exe` can't serve as the sandbox follower, or None when it can."""
    if not exe.is_file():
        return "Run build_exe.ps1 first: the sandbox has no Python and needs dist\\Macrocorder.exe."
    if not getattr(sys, "frozen", False) and Path(__file__).stat().st_mtime > exe.stat().st_mtime:
        # Not a full staleness check: it only catches builds from before this feature (or an
        # older version of it), which would not follow the host
        return "dist\\Macrocorder.exe was built before the current virtual_windows.py. Run build_exe.ps1 again first."
    return None


def stage_sandbox_exe(exe: Path, output_dir: Path) -> Path:
    """Copy `exe` into a folder of its own, unless the copy there is current, and return it.

    Mapping dist\\ itself would also show the sandbox everything next to the exe, such as the
    macros folder that the exe creates when it runs there. The build is one-file, so the exe is
    all it needs.
    """
    staged = output_dir / SANDBOX_STAGE_DIR_NAME / "Macrocorder.exe"
    source = exe.stat()
    if staged.is_file():
        copy = staged.stat()
        if (copy.st_size, copy.st_mtime_ns) == (source.st_size, source.st_mtime_ns):
            return staged
    staged.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_dir / f"{SANDBOX_STAGE_DIR_NAME}.{os.getpid()}.tmp"
    try:
        shutil.copy2(exe, tmp)  # keeps the modification time, which marks the copy as current
        os.replace(tmp, staged)
    finally:
        tmp.unlink(missing_ok=True)
    return staged


def build_wsb_xml(exe: Path | str, sync_dir: Path | str) -> str:
    """Windows Sandbox configuration that starts Macrocorder as a follower of this host.

    The folder of `exe` and the sync folder are visible in there, both read-only.
    """
    exe = Path(exe)
    root = ET.Element("Configuration")
    folders = ET.SubElement(root, "MappedFolders")
    for host, guest in ((exe.parent, SANDBOX_APP_DIR), (sync_dir, SANDBOX_SYNC_DIR)):
        folder = ET.SubElement(folders, "MappedFolder")
        ET.SubElement(folder, "HostFolder").text = str(host)
        ET.SubElement(folder, "SandboxFolder").text = guest
        ET.SubElement(folder, "ReadOnly").text = "true"
    logon = ET.SubElement(root, "LogonCommand")
    ET.SubElement(logon, "Command").text = (
        f'cmd.exe /c start "" "{SANDBOX_APP_DIR}\\{exe.name}" --follower-sync '
        f'--sync-dir "{SANDBOX_SYNC_DIR}" --macros-dir "{SANDBOX_MACROS_DIR}"'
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
    sync_dir: Path | str, exe: Path | str | None = None, output_dir: Path | str | None = None
) -> SandboxResult:
    """Write the .wsb file and open it, or write the enabler script where Sandbox is missing.

    Without a usable Macrocorder.exe there is no .wsb at all (see `app_problem`).
    """
    exe = Path(exe).resolve() if exe is not None else resolve_sandbox_exe()
    sync_dir = Path(sync_dir).resolve()
    output = Path(output_dir) if output_dir is not None else app_data_root()
    output.mkdir(parents=True, exist_ok=True)

    wsb_path: Path | None = output / WSB_FILE_NAME
    problem = sandbox_exe_problem(exe)
    if problem is None:
        try:
            staged = stage_sandbox_exe(exe, output)
        except OSError as exc:
            if isinstance(exc, PermissionError) and (output / SANDBOX_STAGE_DIR_NAME / "Macrocorder.exe").exists():
                problem = SANDBOX_IN_USE_TEXT
            else:
                problem = f"Could not copy Macrocorder.exe for the sandbox: {exc}"
    if problem is None:
        sync_dir.mkdir(parents=True, exist_ok=True)  # a missing folder keeps the sandbox from starting
        wsb_path.write_text(build_wsb_xml(staged, sync_dir), encoding="utf-8")
    else:
        wsb_path.unlink(missing_ok=True)  # an older file would start an unusable sandbox
        wsb_path = None

    if not is_windows_sandbox_available():
        enabler_path = output / ENABLER_FILE_NAME
        enabler_path.write_text(ENABLER_SCRIPT, encoding="ascii", newline="\r\n")
        return SandboxResult(False, wsb_path, enabler_path, problem)
    if wsb_path is None:
        return SandboxResult(False, None, None, problem)
    subprocess.Popen([str(windows_sandbox_exe()), str(wsb_path)])
    return SandboxResult(True, wsb_path)


# ---------------------------------------------------------------------------
# Host -> follower sync
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SyncCommand:
    """What a follower has to do. Without a recording it means: stop now.

    `host_lost` marks a stop because the host went silent, not because it asked for it.
    """

    run_id: str
    recording: MacroRecording | None = None
    config: PlaybackConfig | None = None
    host_lost: bool = False

    @property
    def is_play(self) -> bool:
        return self.recording is not None


class SandboxSyncBridge:
    """Shares the host's play / stop with follower instances through small files in the sync folder.

    Host side: publish_start() / heartbeat() / publish_stop(). Follower side: prime() once, then
    poll(); it only ever reads, so the folder may be read-only there.

    The sync file says {run_id, playing: true, recording, config} while playing, {run_id,
    playing: false} afterwards. Meanwhile the host keeps renewing {run_id, host_ts} in the separate
    heartbeat file; when that stops changing, the host crashed or was killed and followers stop by
    themselves. They measure that with their own clock, since a sandbox clock can differ from the
    host's. A natural finish adds `completed: true`: followers then play their own
    copy to its end (they start a little later and have their own jitter) instead of losing
    the last clicks. Stop and emergency stop don't have it and end followers at once.
    """

    WRITE_ATTEMPTS = 10
    WRITE_RETRY_SEC = 0.01

    def __init__(self, sync_dir: Path | str) -> None:
        self.path = Path(sync_dir) / SYNC_FILE_NAME
        self.heartbeat_path = Path(sync_dir) / HEARTBEAT_FILE_NAME
        # Host
        self._own_run_ids: set[str] = set()
        self._host_run_id: str | None = None
        self._host_state = "idle"  # idle / playing / completed / stopped
        self._pending: str | None = None  # stop that could not be written yet
        # Follower
        self._primed = False
        self._last_raw: bytes | None = None
        self._last_run_id: str | None = None
        self._watched_run_id: str | None = None  # run started here whose host must stay alive
        self._watched_heartbeat: bytes | None = None
        self._watched_since = 0.0  # own monotonic time at which _watched_heartbeat was first seen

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
        payload = {"run_id": run_id, "playing": True, "recording": recording.to_dict(), "config": config.to_dict()}
        self._write(self.path, json.dumps(payload))
        self._pending = None
        self._host_run_id, self._host_state = run_id, "playing"
        self.heartbeat()
        return run_id

    def heartbeat(self) -> None:
        """Tell followers that this host is still alive; call every SYNC_HEARTBEAT_MS."""
        if self._host_state != "playing":
            return
        try:
            self._write(self.heartbeat_path, json.dumps({"run_id": self._host_run_id, "host_ts": time.time()}))
        except OSError:
            pass  # followers tolerate a few missed ones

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
        self._pending = json.dumps(payload)
        self.flush_pending()

    def flush_pending(self) -> None:
        """Try again to write a stop that failed; followers must not miss it."""
        if self._pending is None:
            return
        try:
            self._write(self.path, self._pending)
        except OSError:
            return
        self._pending = None

    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".sandbox_sync.{os.getpid()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            for attempt in range(self.WRITE_ATTEMPTS):
                try:
                    os.replace(tmp, path)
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
        self._last_raw = None
        self._watched_run_id = None
        self.poll()

    def poll(self) -> SyncCommand | None:
        """The host's newest instruction, or None. Unusable files are ignored."""
        command = self._read_command()
        if command is None and self._watched_run_id is not None:
            self._check_heartbeat()
            if time.monotonic() - self._watched_since > SYNC_HOST_TIMEOUT_SEC:
                command = SyncCommand(self._watched_run_id, host_lost=True)
                self._watched_run_id = None
        return command

    def _check_heartbeat(self) -> None:
        try:
            raw = self.heartbeat_path.read_bytes()
            if raw != self._watched_heartbeat and json.loads(raw)["run_id"] == self._watched_run_id:
                self._watched_heartbeat, self._watched_since = raw, time.monotonic()
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            pass  # counts as no heartbeat

    def _read_command(self) -> SyncCommand | None:
        # Compares the content, not the file times: those are unreliable on sandbox mapped folders
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            self._primed = True
            return None
        except OSError:
            return None  # locked right now: try again at the next poll
        if raw == self._last_raw:
            return None
        self._last_raw = raw

        was_primed, self._primed = self._primed, True
        try:
            data = json.loads(raw)
            run_id, playing = data["run_id"], data["playing"]
            if not isinstance(run_id, str) or not run_id or not isinstance(playing, bool):
                return None
            is_own = run_id in self._own_run_ids
            fresh_start = was_primed and playing and run_id != self._last_run_id and not is_own
            command = self._parse_start(run_id, data) if fresh_start else None
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            return None
        self._last_run_id = run_id

        if command is not None:
            self._watched_run_id, self._watched_heartbeat = run_id, None
            self._watched_since = time.monotonic()
        elif not playing:
            self._watched_run_id = None
            if was_primed and not is_own and data.get("completed") is not True:
                return SyncCommand(run_id)
        return command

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
