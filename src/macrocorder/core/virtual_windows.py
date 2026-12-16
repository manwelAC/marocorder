"""Virtual windows: Windows Sandbox files and host/follower sync.

Nothing here touches another process, and the Windows Sandbox enabler script is written but
never run. The optional app to preload is started inside the sandbox only. The sandbox never sees
the app's real folder: the host mirrors it without the files its AppProfile excludes
and shares that copy, read-only.
"""

from __future__ import annotations

import errno
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, replace
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from macrocorder.core.models import EventType, MacroEvent, MacroRecording, PlaybackConfig

SYNC_DIR_NAME = ".sync"  # inside the host's macros folder; holds nothing but these two files
SYNC_FILE_NAME = ".sandbox_sync.json"
HEARTBEAT_FILE_NAME = "heartbeat.json"
SYNC_POLL_MS = 150
SYNC_HEARTBEAT_MS = 1500  # how often a playing host renews its heartbeat
SYNC_HOST_TIMEOUT_SEC = 5.0  # followers stop when it was not renewed for this long
# Natural finishes are announced this much later, so that even a macro shorter than one poll
# interval is seen (and started) by followers
SYNC_FINISH_GRACE_MS = 500

SANDBOX_STAGE_DIR_NAME = "SandboxApp"  # host folder that holds only the copied exe and the boot script
SANDBOX_BOOT_NAME = "sandbox_boot.cmd"
SANDBOX_TARGET_STAGE_DIR_NAME = "SandboxTarget"  # host folder with the copies of apps to preload
SANDBOX_IN_USE_TEXT = "Close the running Virtual Windows sandbox first, then launch again."
WSB_FILE_NAME = "macrocorder_virtual_windows.wsb"
ENABLER_FILE_NAME = "enable_windows_sandbox_win11_home.bat"
SANDBOX_APP_DIR = r"C:\Macrocorder\App"
SANDBOX_SYNC_DIR = r"C:\Macrocorder\Sync"
SANDBOX_TARGET_APP_DIR = r"C:\Macrocorder\TargetApp"  # read-only copy of the app to preload
# The follower's own, unmapped macros folder: it creates and saves there, so it must be writable
SANDBOX_MACROS_DIR = r"%LOCALAPPDATA%\Macrocorder\Macros"


def app_data_root() -> Path:
    """%LOCALAPPDATA%\\Macrocorder, home of the generated files."""
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / "AppData" / "Local") / "Macrocorder"


# ---------------------------------------------------------------------------
# App to preload in the sandbox
# ---------------------------------------------------------------------------
# These names end up in a batch file and in command lines. ASCII only: cmd.exe reads batch files in
# the code page of the sandbox, which is not known here.
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+,@#()\[\]'-]*")


# File names that never get into the sandbox, whatever the app. Games often keep the account in save.dat
DEFAULT_EXCLUDED = ("save.dat", "*.lock", "*.log", "log.txt")


@dataclass(frozen=True, slots=True)
class AppProfile:
    """What is special about an app to preload."""

    extra_excluded: tuple[str, ...] = ()  # on top of DEFAULT_EXCLUDED, which always applies
    install_path: str | None = None  # below %LOCALAPPDATA%; offered when no window is picked

    @property
    def excluded(self) -> tuple[str, ...]:
        return DEFAULT_EXCLUDED + self.extra_excluded


DEFAULT_APP_PROFILE = AppProfile()
APP_PROFILES = {  # by exe name in lower case
    "growtopia.exe": AppProfile(
        extra_excluded=("GT_CrashReport.txt",),
        install_path=r"Growtopia\Growtopia.exe",
    ),
}


def app_profile(exe: Path) -> AppProfile:
    """Profile of `exe`, or of a known app in the same folder: its files need the same care."""
    for name, profile in APP_PROFILES.items():
        if exe.name.lower() == name or (exe.parent / name).is_file():
            return profile
    return DEFAULT_APP_PROFILE


def default_preload_exe() -> Path | None:
    """The first app with a profile that is installed in its usual place, or None."""
    for profile in APP_PROFILES.values():
        if profile.install_path is not None:
            exe = app_data_root().parent / profile.install_path
            if exe.is_file():
                return exe
    return None


def _moved_user_folders() -> list[Path]:
    """Where Desktop, Documents and Downloads really are: OneDrive or the user may have moved them."""
    import winreg

    found = []
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        ) as key:
            for name in ("Desktop", "Personal", "{374DE290-123F-4565-9164-39C4925E467B}"):
                try:
                    found.append(Path(os.path.expandvars(winreg.QueryValueEx(key, name)[0])))
                except (OSError, TypeError):
                    pass
    except OSError:
        pass
    return found


def _shared_folders() -> list[Path]:
    """Folders that hold much more than one app, so they must never be mapped as a whole."""
    home = Path.home()
    folders = [home, Path(tempfile.gettempdir()), *_moved_user_folders()]
    folders += [home / name for name in ("Desktop", "Downloads", "Documents")]
    for name in ("TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "ProgramData", "ProgramFiles", "ProgramFiles(x86)"):
        if value := os.environ.get(name):
            folders.append(Path(value))
    return [folder.resolve() for folder in folders]


def validate_preload_exe(exe_path: Path | str | None) -> tuple[Path | None, str | None]:
    """(resolved exe, None), (None, what is wrong with it) or (None, None) when nothing was chosen.

    The whole folder of the exe is copied for the sandbox, so it has to be the app's own one.
    """
    text = str(exe_path or "").strip()
    if not text:
        return None, None
    try:
        exe = Path(text).resolve()
        if not exe.is_file():
            return None, f"App to preload not found: {text}"
        own = {resolve_sandbox_exe(), (app_data_root() / SANDBOX_STAGE_DIR_NAME / "Macrocorder.exe").resolve()}
        windows = Path(os.environ.get("SystemRoot") or r"C:\Windows").resolve()
        shared = _shared_folders()
        own_data = app_data_root().resolve()
    except (OSError, ValueError) as exc:  # ValueError: a null character, for example
        return None, f"Can't use this app to preload: {exc}"
    if exe.suffix.lower() != ".exe":
        return None, "The app to preload must be an .exe file."
    if exe in own or exe.name.lower() == "macrocorder.exe":
        return None, "Macrocorder already runs in the sandbox. Pick the app it should control."
    folder = exe.parent
    if folder.is_relative_to(own_data):
        return None, "This is Macrocorder's own copy for the sandbox. Pick the original app."
    if folder == folder.parent or folder.is_relative_to(windows) or any(s.is_relative_to(folder) for s in shared):
        return None, (
            f"{folder} is not a dedicated app folder, and all of it would be copied. "
            "Pick an app that has a folder of its own, or leave the field empty."
        )
    for name in (folder.name, exe.name):
        if not _SAFE_NAME.fullmatch(name):
            return None, (
                f"Can't preload “{name}”: the app's file and folder names may only contain "
                "English letters, digits, spaces and . _ - + , @ # ' ( ) [ ]"
            )
    return exe, None


# ---------------------------------------------------------------------------
# Windows Sandbox
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SandboxResult:
    """Outcome of launch_windows_sandbox_wsb()."""

    launched: bool
    wsb_path: Path | None  # None: not written because of app_problem
    enabler_path: Path | None = None  # written when Windows Sandbox is not installed
    app_problem: str | None = None  # why Macrocorder or the app to preload can't start in there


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


def _follower_command(exe_name: str) -> str:
    return (
        f'start "" "{SANDBOX_APP_DIR}\\{exe_name}" --follower-sync '
        f'--sync-dir "{SANDBOX_SYNC_DIR}" --macros-dir "{SANDBOX_MACROS_DIR}"'
    )


# @...@ are filled in by build_sandbox_boot_script()
BOOT_SCRIPT = r"""@echo off
rem Runs inside Windows Sandbox at logon. Generated by Macrocorder; changes are overwritten.
setlocal EnableExtensions DisableDelayedExpansion
set "APP_DIR=%LOCALAPPDATA%\@FOLDER@"
set "LAUNCHER=%USERPROFILE%\Desktop\Launch @FOLDER@.cmd"
set "ERROR_NOTE=%USERPROFILE%\Desktop\@FOLDER@ was not started.txt"

rem The app gets a writable copy of its folder. The host left out these files already;
rem /XF is a second guard.
rem /R and /W: the default is to retry an unreadable file for a year
"%SystemRoot%\System32\robocopy.exe" "@SOURCE@" "%APP_DIR%" /E /XF @EXCLUDED@ /A-:R /R:2 /W:1 /NFL /NDL /NJH /NJS /NC /NS
set "RC=%ERRORLEVEL%"
rem 0 to 7 mean success, 8 and up that something could not be copied
if %RC% GEQ 8 goto copy_failed
if %RC% LSS 0 goto copy_failed

>"%LAUNCHER%" echo @echo off
>>"%LAUNCHER%" echo start "" /D "%%LOCALAPPDATA%%\@FOLDER@" "%%LOCALAPPDATA%%\@FOLDER@\@EXE@"

rem Only now: Macrocorder waits a limited time for the window, which a slow copy must not use up
@FOLLOWER@ --auto-target-exe "@EXE@"
start "" /D "%APP_DIR%" "%APP_DIR%\@EXE@"
exit /b 0

:copy_failed
>"%ERROR_NOTE%" echo Macrocorder could not copy "@FOLDER@" into this sandbox, so @EXE@ was not started.
>>"%ERROR_NOTE%" echo robocopy exit code: %RC%
>>"%ERROR_NOTE%" echo Close this sandbox and launch it again from Macrocorder on your PC.
@FOLLOWER@
exit /b 1
"""


def build_sandbox_boot_script(preload_exe: Path) -> str:
    """Batch file that copies the (validated) app, then starts the follower and the app."""
    values = {
        "@FOLDER@": preload_exe.parent.name,
        "@EXE@": preload_exe.name,
        "@SOURCE@": SANDBOX_TARGET_APP_DIR,
        "@EXCLUDED@": " ".join(app_profile(preload_exe).excluded),
        "@FOLLOWER@": _follower_command("Macrocorder.exe"),
    }
    # In one pass, so that a name containing a placeholder stays as it is
    return re.sub("|".join(values), lambda match: values[match.group()], BOOT_SCRIPT)


def stage_boot_script(preload_exe: Path | None, output_dir: Path) -> None:
    """Write the boot script next to the staged exe, or remove an old one when there is no app."""
    staged = output_dir / SANDBOX_STAGE_DIR_NAME / SANDBOX_BOOT_NAME
    if preload_exe is None:
        staged.unlink(missing_ok=True)
        return
    staged.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_dir / f"{SANDBOX_BOOT_NAME}.{os.getpid()}.tmp"
    try:
        tmp.write_text(build_sandbox_boot_script(preload_exe), encoding="ascii", newline="\r\n")
        os.replace(tmp, staged)
    finally:
        tmp.unlink(missing_ok=True)


class StagingError(Exception):
    """The app could not be copied for the sandbox; the text is meant for the user."""


class StagingCancelled(Exception):
    """Macrocorder is closing."""


def _is_link(info: os.stat_result) -> bool:
    """Symbolic link or junction, from an lstat() result."""
    return stat.S_ISLNK(info.st_mode) or info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT


def _remove_link(path: Path) -> None:
    """Remove the link itself, never anything in the folder it points to."""
    try:
        if os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
            os.rmdir(path)
        else:
            os.unlink(path)
    except OSError as exc:
        raise StagingError(f"{path} is a link and could not be removed. Delete it, then launch again.") from exc


def _scan_tree(root: Path, keep_links: bool) -> dict[str, tuple[int, int] | str]:
    """{relative path: (size, mtime) of a file, "dir" or "link"}; links are never followed."""
    found: dict[str, tuple[int, int] | str] = {}
    folders = [""]
    while folders:
        parent = folders.pop()
        with os.scandir(root / parent) as entries:
            for entry in entries:
                rel = os.path.join(parent, entry.name)
                if _is_link(entry.stat(follow_symlinks=False)):
                    if keep_links:
                        found[rel] = "link"
                elif entry.is_dir():
                    found[rel] = "dir"
                    folders.append(rel)
                else:
                    try:
                        info = os.stat(entry.path)  # entry.stat() can be outdated for a file in use
                    except FileNotFoundError:
                        continue  # deleted just now
                    found[rel] = (info.st_size, info.st_mtime_ns)
    return found


def stage_preload_app(
    exe: Path,
    output_dir: Path,
    on_progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Mirror the folder of the (validated) `exe` without its excluded files; returns the copied exe.

    Only new and changed files are copied, and whatever else is in the mirror is deleted there.
    The original folder is only read. `on_progress` gets (copied bytes, bytes to copy).
    Raises StagingError or StagingCancelled.
    """
    source, app = exe.parent, exe.parent.name
    target = output_dir / SANDBOX_TARGET_STAGE_DIR_NAME / app
    tmp = target.with_name(f"{app}.{os.getpid()}.tmp")

    def check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise StagingCancelled

    try:
        found = _scan_tree(source, keep_links=False)
    except OSError as exc:
        raise StagingError(f"Could not read the folder of {app}: {exc}") from exc
    excluded = app_profile(exe).excluded  # fnmatch ignores case on Windows
    wanted = {
        rel: kind
        for rel, kind in found.items()
        if kind == "dir" or not any(fnmatch(os.path.basename(rel), pattern) for pattern in excluded)
    }
    try:
        check_cancel()
        if os.path.lexists(target) and _is_link(os.lstat(target)):
            _remove_link(target)  # its destination is not ours to change
        target.mkdir(parents=True, exist_ok=True)
        staged = _scan_tree(target, keep_links=True)
        # Children first. Deleting before copying also frees the space
        for rel in sorted(staged, reverse=True):
            if rel not in wanted or (staged[rel] != wanted[rel] and "dir" in (staged[rel], wanted[rel])):
                if staged[rel] == "dir":
                    (target / rel).rmdir()
                elif staged[rel] == "link":
                    _remove_link(target / rel)
                else:
                    (target / rel).unlink()
                del staged[rel]
        changed = [rel for rel, kind in wanted.items() if kind != "dir" and staged.get(rel) != kind]
        total, done = sum(wanted[rel][0] for rel in changed), 0
        for rel, kind in wanted.items():
            if kind == "dir":
                (target / rel).mkdir(parents=True, exist_ok=True)
        for rel in changed:
            check_cancel()
            if on_progress is not None:
                on_progress(done, total)
            try:
                shutil.copy2(source / rel, tmp)  # keeps the modification time, which marks it as current
            except FileNotFoundError:
                continue  # deleted just now; a leftover in the mirror goes next time
            except PermissionError as exc:
                raise StagingError(f"Could not read {rel} of {app}. Close {app} on this PC, then launch again.") from exc
            os.chmod(tmp, 0o666)  # a read-only copy could not be replaced later
            os.replace(tmp, target / rel)
            done += wanted[rel][0]
        check_cancel()
    except PermissionError as exc:
        raise StagingError(SANDBOX_IN_USE_TEXT) from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise StagingError(f"Not enough free disk space to copy {app} for the sandbox.") from exc
        raise StagingError(f"Could not copy {app} for the sandbox: {exc}") from exc
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return target / exe.name


def build_wsb_xml(exe: Path | str, sync_dir: Path | str, preload_exe: Path | None = None) -> str:
    """Windows Sandbox configuration that starts Macrocorder as a follower of this host.

    The folder of `exe` and the sync folder are visible in there, both read-only. With a
    `preload_exe` (the copy from stage_preload_app) so is the folder of that app, and the boot script next to `exe`
    takes over the start.
    """
    exe = Path(exe)
    mapped = [(exe.parent, SANDBOX_APP_DIR), (sync_dir, SANDBOX_SYNC_DIR)]
    if preload_exe is not None:
        mapped.append((preload_exe.parent, SANDBOX_TARGET_APP_DIR))
        command = f"cmd.exe /c {SANDBOX_APP_DIR}\\{SANDBOX_BOOT_NAME}"
    else:
        command = f"cmd.exe /c {_follower_command(exe.name)}"
    root = ET.Element("Configuration")
    folders = ET.SubElement(root, "MappedFolders")
    for host, guest in mapped:
        folder = ET.SubElement(folders, "MappedFolder")
        ET.SubElement(folder, "HostFolder").text = str(host)
        ET.SubElement(folder, "SandboxFolder").text = guest
        ET.SubElement(folder, "ReadOnly").text = "true"
    logon = ET.SubElement(root, "LogonCommand")
    ET.SubElement(logon, "Command").text = command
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


def _staging_problem(exc: OSError, staged: Path) -> str:
    if isinstance(exc, PermissionError) and staged.exists():
        return SANDBOX_IN_USE_TEXT
    return f"Could not copy {staged.name} for the sandbox: {exc}"


def launch_windows_sandbox_wsb(
    sync_dir: Path | str,
    exe: Path | str | None = None,
    output_dir: Path | str | None = None,
    preload_exe: Path | str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> SandboxResult:
    """Write the .wsb file and open it, or write the enabler script where Sandbox is missing.

    `preload_exe` is an app to copy into the sandbox and start there. Without a usable
    Macrocorder.exe, or with an unusable app, there is no .wsb at all (see `app_problem`).
    Copying a large app takes a while: see stage_preload_app() for `on_progress` and `cancel`.
    """
    exe = Path(exe).resolve() if exe is not None else resolve_sandbox_exe()
    sync_dir = Path(sync_dir).resolve()
    output = Path(output_dir) if output_dir is not None else app_data_root()
    output.mkdir(parents=True, exist_ok=True)

    wsb_path: Path | None = output / WSB_FILE_NAME
    wsb_path.unlink(missing_ok=True)  # an older file may not fit what is prepared below
    preload, problem = validate_preload_exe(preload_exe)
    problem = problem or sandbox_exe_problem(exe)
    stage_dir = output / SANDBOX_STAGE_DIR_NAME
    if problem is None:
        try:
            staged = stage_sandbox_exe(exe, output)
        except OSError as exc:
            problem = _staging_problem(exc, stage_dir / "Macrocorder.exe")
    if problem is None and preload is not None:
        try:
            preload = stage_preload_app(preload, output, on_progress, cancel)
        except StagingError as exc:
            problem = str(exc)
        except StagingCancelled:
            problem = "Cancelled."
    if problem is None:
        try:
            stage_boot_script(preload, output)
        except OSError as exc:
            problem = _staging_problem(exc, stage_dir / SANDBOX_BOOT_NAME)
    if problem is None:
        sync_dir.mkdir(parents=True, exist_ok=True)  # a missing folder keeps the sandbox from starting
        wsb_path.write_text(build_wsb_xml(staged, sync_dir, preload), encoding="utf-8")
    else:
        wsb_path = None

    if not is_windows_sandbox_available():
        enabler_path = output / ENABLER_FILE_NAME
        enabler_path.write_text(ENABLER_SCRIPT, encoding="ascii", newline="\r\n")
        return SandboxResult(False, wsb_path, enabler_path, problem)
    if wsb_path is None:
        return SandboxResult(False, None, None, problem)
    if cancel is not None and cancel.is_set():
        return SandboxResult(False, wsb_path, None, "Cancelled.")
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
