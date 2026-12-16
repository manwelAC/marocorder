"""Virtual Windows: Windows Sandbox files, host/follower sync and UI wiring.

No app is started and no real window is touched: subprocess and user32 are faked. Only the boot
script really runs in cmd.exe, with temporary folders and without its start commands.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from test_multi_window import A, B, C, _click, _ev, _pick, app, desk, placed  # noqa: F401  (fixtures)

from macrocorder import main as main_mod
from macrocorder.core import virtual_windows as vw
from macrocorder.core import win32_input as w
from macrocorder.core.models import EventType, LoopMode, MacroRecording, PlaybackConfig
from macrocorder.core.settings import AppSettings, SettingsStore
from macrocorder.core.storage import MacroStorage
from macrocorder.ui import main_window as mw
from macrocorder.ui import virtual_window_dialog as vd

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


class FakeProc:
    pid = 4242

    def __init__(self, args=(), **kwargs) -> None:
        self.args, self.kwargs, self.returncode = args, kwargs, None

    def poll(self):
        return self.returncode


@pytest.fixture
def local(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "Lo & cal"
    monkeypatch.setenv("LOCALAPPDATA", str(path))
    return path


@pytest.fixture
def popen(monkeypatch) -> list[FakeProc]:
    started: list[FakeProc] = []

    def fake(args, **kwargs):
        started.append(FakeProc(args, **kwargs))
        return started[-1]

    monkeypatch.setattr(vw.subprocess, "Popen", fake)
    return started


@pytest.fixture
def exe(tmp_path: Path) -> Path:
    path = tmp_path / "my app" / "Game.exe"
    path.parent.mkdir()
    path.write_bytes(b"")
    return path


def test_get_window_exe_path_uses_limited_access_and_closes_handle(monkeypatch) -> None:
    calls = []

    class Kernel:
        ok = True

        def OpenProcess(self, access, inherit, pid):
            calls.append(("open", access, inherit, pid))
            return 77 if pid == 5 else None

        def QueryFullProcessImageNameW(self, handle, _flags, buf, _size):
            calls.append(("query", handle))
            buf.value = r"C:\Games\Game.exe"
            return self.ok

        def CloseHandle(self, handle):
            calls.append(("close", handle))

    kernel = Kernel()
    monkeypatch.setattr(w, "_kernel32", kernel)
    monkeypatch.setattr(w, "get_window_process_id", lambda h: {A: 5, B: 6}.get(h))
    assert w.get_window_exe_path(A) == r"C:\Games\Game.exe"
    assert calls == [("open", 0x1000, False, 5), ("query", 77), ("close", 77)]
    kernel.ok = False
    assert w.get_window_exe_path(A) is None and calls[-1] == ("close", 77)
    assert w.get_window_exe_path(B) is None  # access denied
    assert w.get_window_exe_path(None) is None
    assert calls[-1] == ("open", 0x1000, False, 6)


# ---------------------------------------------------------------------------
# Windows Sandbox
# ---------------------------------------------------------------------------
@pytest.fixture
def checkout_exe(tmp_path: Path) -> Path:
    """dist\\Macrocorder.exe of a source checkout that also holds private files."""
    root = tmp_path / "R&D 'app' é"
    (root / "dist").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / ".env").write_text("SECRET=1")
    exe = root / "dist" / "Macrocorder.exe"
    exe.write_bytes(b"v1")
    (root / "dist" / "macros").mkdir()  # created by running the exe from dist
    (root / "dist" / "macros" / "private.json").write_text("{}")
    return exe


def test_wsb_maps_only_exe_and_sync_folder_read_only(
    local: Path, popen, checkout_exe: Path, tmp_path: Path, monkeypatch
) -> None:
    sync = tmp_path / "macros & more" / ".sync"
    sandbox_exe = tmp_path / "WindowsSandbox.exe"
    sandbox_exe.write_bytes(b"")
    monkeypatch.setattr(vw, "windows_sandbox_exe", lambda: sandbox_exe)
    result = vw.launch_windows_sandbox_wsb(sync, checkout_exe)

    assert result == vw.SandboxResult(True, local / "Macrocorder" / "macrocorder_virtual_windows.wsb")
    assert [p.args for p in popen] == [[str(sandbox_exe), str(result.wsb_path)]]
    raw = result.wsb_path.read_text(encoding="utf-8")
    assert "macros &amp; more" in raw and "R&amp;D" not in raw
    root = ET.fromstring(raw)
    assert root.tag == "Configuration"
    folders = [{c.tag: c.text for c in f} for f in root.findall("MappedFolders/MappedFolder")]
    staged = local / "Macrocorder" / "SandboxApp"
    assert folders == [  # neither the repository, dist nor the macros library
        {"HostFolder": str(staged), "SandboxFolder": vw.SANDBOX_APP_DIR, "ReadOnly": "true"},
        {"HostFolder": str(sync), "SandboxFolder": vw.SANDBOX_SYNC_DIR, "ReadOnly": "true"},
    ]
    assert [p.name for p in staged.iterdir()] == ["Macrocorder.exe"]
    assert (staged / "Macrocorder.exe").read_bytes() == b"v1"
    assert sync.is_dir()
    command = root.findtext("LogonCommand/Command")
    assert rf'"{vw.SANDBOX_APP_DIR}\Macrocorder.exe" --follower-sync' in command
    assert f'--sync-dir "{vw.SANDBOX_SYNC_DIR}"' in command
    # The follower creates and saves in its macros folder, so that one must not be a mapped folder
    macros = command.split('--macros-dir "')[1].rstrip('"')
    assert macros == vw.SANDBOX_MACROS_DIR
    assert not macros.startswith((vw.SANDBOX_APP_DIR, vw.SANDBOX_SYNC_DIR))


def test_missing_sandbox_writes_enabler_but_never_runs_it(
    local: Path, popen, checkout_exe: Path, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(vw, "windows_sandbox_exe", lambda: tmp_path / "nope.exe")
    result = vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe)
    assert popen == [] and not result.launched
    assert result.wsb_path.is_file() and result.app_problem is None
    assert result.enabler_path.name == "enable_windows_sandbox_win11_home.bat"
    raw = result.enabler_path.read_bytes()
    assert raw.count(b"\n") == raw.count(b"\r\n")  # cmd.exe needs CRLF
    text = raw.decode("ascii")
    header = text[: text.index("setlocal")]
    assert all(t in header for t in ("UNOFFICIAL", "AT YOUR OWN RISK", "REBOOT", "administrator"))
    admin_check, loop = text.index("if errorlevel 1 goto not_admin"), text.index("for /f")
    consent, enable = text.index('"=="YES" goto cancelled'), text.index("/enable-feature")
    assert admin_check < consent < loop < enable
    assert r"Containers-DisposableClientVM*.mum" in text[loop:]
    assert '/online /norestart /add-package:"%PKG_DIR%\\%%P"' in text
    assert "/online /norestart /enable-feature /featurename:Containers-DisposableClientVM /all" in text
    for label in ("done", "not_admin", "no_packages", "cancelled"):
        assert f"\r\n:{label}\r\n" in text


def test_sandbox_needs_a_current_exe(local: Path, popen, checkout_exe: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(vw, "is_windows_sandbox_available", lambda: False)
    wsb = vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe).wsb_path
    assert wsb.is_file()
    monkeypatch.setattr(vw, "is_windows_sandbox_available", lambda: True)
    os.utime(checkout_exe, (1, 1))
    result = vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe)
    assert "before the current virtual_windows.py" in result.app_problem and not result.launched
    assert result.wsb_path is None and not wsb.exists()  # no unusable file left to double-click
    checkout_exe.unlink()
    result = vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe)
    assert "build_exe.ps1 first" in result.app_problem and result == vw.SandboxResult(False, None, None, result.app_problem)
    assert popen == []
    assert vw.resolve_sandbox_exe() == Path(vw.__file__).resolve().parents[3] / "dist" / "Macrocorder.exe"


def test_staged_exe_is_refreshed_only_when_the_build_changed(checkout_exe: Path, tmp_path: Path, monkeypatch) -> None:
    copies = []
    copy2 = vw.shutil.copy2
    monkeypatch.setattr(vw.shutil, "copy2", lambda src, dst: copies.append(src) or copy2(src, dst))
    out = tmp_path / "out"
    out.mkdir()
    staged = vw.stage_sandbox_exe(checkout_exe, out)
    assert vw.stage_sandbox_exe(checkout_exe, out) == staged and len(copies) == 1

    checkout_exe.write_bytes(b"v2")  # same size, newer
    newer = staged.stat().st_mtime + 10
    os.utime(checkout_exe, (newer, newer))
    vw.stage_sandbox_exe(checkout_exe, out)
    assert staged.read_bytes() == b"v2" and len(copies) == 2

    # In use by a running sandbox: reported as an error, the old copy stays intact
    os.utime(checkout_exe, (newer + 10, newer + 10))
    with staged.open("rb"), pytest.raises(OSError):
        vw.stage_sandbox_exe(checkout_exe, out)
    assert staged.read_bytes() == b"v2"
    assert [p.name for p in out.iterdir()] == ["SandboxApp"]  # no temp files


def test_exe_in_use_is_explained_instead_of_raised(
    local: Path, popen, checkout_exe: Path, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(vw, "is_windows_sandbox_available", lambda: True)
    launch = lambda: vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe)  # noqa: E731
    assert launch().launched
    newer = checkout_exe.stat().st_mtime + 10
    os.utime(checkout_exe, (newer, newer))
    with (local / "Macrocorder" / "SandboxApp" / "Macrocorder.exe").open("rb"):  # a real sharing violation
        result = launch()
    assert result == vw.SandboxResult(False, None, None, vw.SANDBOX_IN_USE_TEXT)
    assert len(popen) == 1
    assert launch().launched  # fine again once it is closed

    def disk_full(_src, _dst):
        raise OSError(28, "No space left")

    os.utime(checkout_exe, (newer + 10, newer + 10))
    monkeypatch.setattr(vw.shutil, "copy2", disk_full)
    assert "No space left" in launch().app_problem and len(popen) == 2


def test_list_app_windows_survives_errors(monkeypatch) -> None:
    class User32:
        def EnumWindows(self, callback, _lparam):
            self.results = [callback(h, 0) for h in (A, B, C)]

        def GetWindowLongW(self, _h, _index):
            return 0

        def GetWindow(self, _h, _cmd):
            return None

    def on_screen(hwnd):
        if hwnd == A:
            raise OSError("window just closed")
        return True

    fake = User32()
    monkeypatch.setattr(w, "_user32", fake)
    monkeypatch.setattr(w, "is_window_on_screen", on_screen)
    assert w.list_app_windows() == [B, C]
    assert fake.results == [1, 1, 1]


# ---------------------------------------------------------------------------
# App to preload
# ---------------------------------------------------------------------------
@pytest.fixture
def game(tmp_path: Path) -> Path:
    """An installed game with account and log files, also in subfolders."""
    folder = tmp_path / "apps & more" / "Growtopia"
    (folder / "data").mkdir(parents=True)
    for name in ("Growtopia.exe", "save.dat", "SAVE.DAT.txt", "log.txt", "GT_CrashReport.txt", "x.lock"):
        (folder / name).write_text(name)
    for name in ("save.dat", "level.dat"):
        (folder / "data" / name).write_text(name)
    (folder / "data" / "level.dat").chmod(0o444)
    return folder / "Growtopia.exe"


def test_default_preload_exe(local: Path) -> None:
    assert vw.default_preload_exe() is None
    exe = local / "Growtopia" / "Growtopia.exe"
    exe.parent.mkdir(parents=True)
    assert vw.default_preload_exe() is None
    exe.write_bytes(b"")
    assert vw.default_preload_exe() == exe
    assert vw.validate_preload_exe(exe) == (exe.resolve(), None)


def test_validate_preload_accepts_nothing_and_app_folders(game: Path) -> None:
    for empty in (None, "", "  "):
        assert vw.validate_preload_exe(empty) == (None, None)
    assert vw.validate_preload_exe(game) == (game.resolve(), None)
    assert vw.validate_preload_exe(f" {game} ") == (game.resolve(), None)
    assert vw.validate_preload_exe(game.parent / "data" / ".." / "Growtopia.exe") == (game.resolve(), None)


def test_validate_preload_rejects_files(local: Path, game: Path, monkeypatch) -> None:
    def error(path) -> str:
        exe, problem = vw.validate_preload_exe(path)
        assert exe is None
        return problem

    assert "not found" in error(game.with_name("gone.exe")) and "not found" in error(game.parent)
    assert error("C:\\a\0b.exe")
    assert ".exe file" in error(game.with_name("save.dat"))
    own = game.with_name("Renamed.exe")
    own.write_bytes(b"")
    assert vw.validate_preload_exe(own) == (own.resolve(), None)
    monkeypatch.setattr(vw, "resolve_sandbox_exe", lambda: own.resolve())
    assert "Macrocorder already runs" in error(own)
    staged = local / "Macrocorder" / "SandboxApp" / "Macrocorder.exe"
    other_build = game.parent.parent / "dist" / "Macrocorder.exe"
    for path in (staged, other_build):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")
        assert "Macrocorder already runs" in error(path)
    mirrored = local / "Macrocorder" / "SandboxTarget" / "Growtopia" / "Growtopia.exe"
    mirrored.parent.mkdir(parents=True)
    mirrored.write_bytes(b"")
    assert "own copy" in error(mirrored)


def test_validate_preload_rejects_shared_folders(local: Path, tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "disk"
    home, windows, moved = root / "Users" / "me", root / "Windows", root / "Cloud" / "Documents"
    temp = home / "AppData" / "Local" / "Temp"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("SystemRoot", str(windows))
    for name in ("TEMP", "TMP"):
        monkeypatch.setenv(name, str(temp))
    monkeypatch.setattr(vw.tempfile, "gettempdir", lambda: str(temp))
    monkeypatch.setattr(vw, "_moved_user_folders", lambda: [moved])

    def check(folder: Path) -> str | None:
        folder.mkdir(parents=True, exist_ok=True)
        exe = folder / "App.exe"
        exe.write_bytes(b"")
        return vw.validate_preload_exe(exe)[1]

    rejected = [windows, windows / "System32", home, temp, moved, moved.parent, local]
    rejected += [home / name for name in ("Desktop", "Downloads", "Documents")]
    rejected += [home.parent, temp.parent, root]  # ancestors
    for folder in rejected:
        assert "not a dedicated app folder" in (check(folder) or ""), folder
    for folder in (home / "Desktop" / "Game", home / "Downloads" / "Game", temp / "Game", temp.parent / "Game"):
        assert check(folder) is None, folder


def test_validate_preload_rejects_drive_root(monkeypatch) -> None:
    monkeypatch.setattr(vw.Path, "is_file", lambda _self: True)
    assert "not a dedicated app folder" in vw.validate_preload_exe("Q:\\App.exe")[1]


@pytest.mark.parametrize("char", ["&", "^", "%", "é", ";", "="])
def test_validate_preload_rejects_unsafe_names(game: Path, char: str) -> None:
    bad_exe = game.with_name(f"a{char}b.exe")
    bad_folder = game.parent.parent / f"a{char}b" / "App.exe"
    bad_folder.parent.mkdir()
    for path in (bad_exe, bad_folder):
        path.write_bytes(b"")
        exe, problem = vw.validate_preload_exe(path)
        assert exe is None and f"a{char}b" in problem


def test_safe_names_exclude_what_batch_files_or_windows_give_a_meaning() -> None:
    # Most of these can't even be in a Windows file name
    for char in "\"&|<>^%/\\\n\r:*?\0":
        assert not vw._SAFE_NAME.fullmatch(f"a{char}b.exe") and not vw._SAFE_NAME.fullmatch(f"ab.exe{char}")
    assert not vw._SAFE_NAME.fullmatch("-x.exe")  # would look like an option
    assert vw._SAFE_NAME.fullmatch("My Game (x64) v1.2 [it's]_#1.exe")


def test_preload_maps_app_and_stages_boot_script(
    local: Path, popen, checkout_exe: Path, game: Path, tmp_path: Path, monkeypatch
) -> None:
    sandbox_exe = tmp_path / "WindowsSandbox.exe"
    sandbox_exe.write_bytes(b"")
    monkeypatch.setattr(vw, "windows_sandbox_exe", lambda: sandbox_exe)
    result = vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe, preload_exe=str(game))
    assert result.launched and len(popen) == 1

    root = ET.fromstring(result.wsb_path.read_text(encoding="utf-8"))
    folders = [{c.tag: c.text for c in f} for f in root.findall("MappedFolders/MappedFolder")]
    staged = local / "Macrocorder" / "SandboxApp"
    assert [(f["HostFolder"], f["SandboxFolder"]) for f in folders] == [
        (str(staged), vw.SANDBOX_APP_DIR),
        (str(tmp_path / "sync"), vw.SANDBOX_SYNC_DIR),
        (str(local / "Macrocorder" / "SandboxTarget" / "Growtopia"), r"C:\Macrocorder\TargetApp"),
    ]
    assert all(f["ReadOnly"] == "true" for f in folders)
    visible = [p.name.lower() for f in folders for p in Path(f["HostFolder"]).rglob("*")]
    assert "growtopia.exe" in visible and "save.dat" not in visible  # nowhere in what the sandbox sees
    assert str(game.parent) not in result.wsb_path.read_text(encoding="utf-8")
    assert root.findtext("LogonCommand/Command") == r"cmd.exe /c C:\Macrocorder\App\sandbox_boot.cmd"
    assert sorted(p.name for p in staged.iterdir()) == ["Macrocorder.exe", "sandbox_boot.cmd"]
    assert sorted(p.name for p in staged.parent.iterdir()) == ["SandboxApp", "SandboxTarget", vw.WSB_FILE_NAME]  # no temp files

    raw = (staged / "sandbox_boot.cmd").read_bytes()
    assert raw.count(b"\n") == raw.count(b"\r\n")  # cmd.exe needs CRLF
    text = raw.decode("ascii")
    assert "@FOLDER@" not in text and "@EXE@" not in text
    follower = (
        r'start "" "C:\Macrocorder\App\Macrocorder.exe" --follower-sync --sync-dir "C:\Macrocorder\Sync" '
        r'--macros-dir "%LOCALAPPDATA%\Macrocorder\Macros" --auto-target-exe "Growtopia.exe"'
    )
    copy = r'robocopy.exe" "C:\Macrocorder\TargetApp" "%APP_DIR%" /E /XF save.dat *.lock *.log log.txt GT_CrashReport.txt /A-:R'
    start = r'start "" /D "%APP_DIR%" "%APP_DIR%\Growtopia.exe"'
    order = [copy, "if %RC% GEQ 8 goto copy_failed", 'echo start ""', follower, "\r\n" + start, "\r\n:copy_failed"]
    positions = [text.index(part) for part in order]
    assert positions == sorted(positions)

    # Without an app: exactly the follower-only sandbox again, and no stale script
    result = vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe, preload_exe="")
    raw = result.wsb_path.read_text(encoding="utf-8")
    assert "TargetApp" not in raw and "sandbox_boot" not in raw and "cmd.exe /c start" in raw
    assert [p.name for p in staged.iterdir()] == ["Macrocorder.exe"]


@pytest.mark.parametrize("available", [True, False])
def test_invalid_preload_writes_and_launches_nothing(
    local: Path, popen, checkout_exe: Path, tmp_path: Path, monkeypatch, available: bool
) -> None:
    monkeypatch.setattr(vw, "is_windows_sandbox_available", lambda: available)
    result = vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe, preload_exe=tmp_path / "gone.exe")
    assert not result.launched and result.wsb_path is None and "not found" in result.app_problem
    assert (result.enabler_path is None) == available
    assert popen == [] and not list(local.rglob("*.wsb")) and not list(local.rglob("sandbox_boot*"))


def test_boot_script_in_use_is_explained(
    local: Path, popen, checkout_exe: Path, game: Path, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(vw, "is_windows_sandbox_available", lambda: True)
    launch = lambda app: vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe, preload_exe=app)  # noqa: E731
    assert launch(game).launched
    script = local / "Macrocorder" / "SandboxApp" / "sandbox_boot.cmd"
    before = script.read_bytes()
    with script.open("rb"):  # a real sharing violation
        for app_path in (game, None):  # replacing and removing it
            assert launch(app_path) == vw.SandboxResult(False, None, None, vw.SANDBOX_IN_USE_TEXT)
    assert script.read_bytes() == before and len(popen) == 1
    assert sorted(p.name for p in script.parent.parent.iterdir()) == ["SandboxApp", "SandboxTarget"]


# ---------------------------------------------------------------------------
# Mirroring the app on the host
# ---------------------------------------------------------------------------
def _snapshot(folder: Path) -> dict[str, tuple]:
    return {
        str(p.relative_to(folder)): (p.stat().st_mtime_ns, p.stat().st_mode, p.read_bytes() if p.is_file() else None)
        for p in folder.rglob("*")
    }


@pytest.fixture
def copies(monkeypatch) -> list[str]:
    """Names of the files that were really copied."""
    names: list[str] = []
    copy2 = vw.shutil.copy2
    monkeypatch.setattr(vw.shutil, "copy2", lambda src, dst: names.append(Path(src).name) or copy2(src, dst))
    return names


def test_mirror_is_incremental_and_leaves_the_source_alone(game: Path, tmp_path: Path, copies) -> None:
    out, source = tmp_path / "out", game.parent
    before = _snapshot(source)
    progress = []
    staged = vw.stage_preload_app(game, out, lambda done, total: progress.append((done, total)))
    target = out / "SandboxTarget" / "Growtopia"
    assert staged == target / "Growtopia.exe" and _snapshot(source) == before
    files = {"Growtopia.exe", "SAVE.DAT.txt", "data", str(Path("data", "level.dat"))}
    assert set(_snapshot(target)) == files
    assert sorted(copies) == ["Growtopia.exe", "SAVE.DAT.txt", "level.dat"]
    total = sum((target / f).stat().st_size for f in files if f != "data")
    assert progress[0] == (0, total) and len(progress) == 3 and progress[-1][0] < total

    copies.clear()
    vw.stage_preload_app(game, out)
    assert copies == []  # nothing changed

    level = source / "data" / "level.dat"  # read-only in the source
    level.chmod(0o666)
    level.write_text("new level")
    level.chmod(0o444)
    (source / "SAVE.DAT.txt").unlink()
    (source / "SAVE.DAT.txt").mkdir()  # a file that became a folder
    (target / "save.dat").write_text("secret")  # must never survive in there
    (target / "data" / "old").mkdir()
    (target / "data" / "old" / "x").write_text("x")
    before = _snapshot(source)
    vw.stage_preload_app(game, out)
    assert copies == ["level.dat"] and (target / "data" / "level.dat").read_text() == "new level"
    assert set(_snapshot(target)) == files and (target / "SAVE.DAT.txt").is_dir()
    assert _snapshot(source) == before
    assert [p.name for p in (out / "SandboxTarget").iterdir()] == ["Growtopia"]  # no temp files


def test_mirror_never_follows_links(game: Path, tmp_path: Path) -> None:
    import _winapi

    private = tmp_path / "private"
    private.mkdir()
    (private / "keep.txt").write_text("keep")
    _winapi.CreateJunction(str(private), str(game.parent / "link"))
    target = vw.stage_preload_app(game, tmp_path / "out").parent
    assert not (target / "link").exists()
    _winapi.CreateJunction(str(private), str(target / "planted"))
    vw.stage_preload_app(game, tmp_path / "out")
    assert not (target / "planted").exists() and (private / "keep.txt").exists()

    vw.shutil.rmtree(target)
    _winapi.CreateJunction(str(private), str(target))  # the mirror itself replaced by a link
    vw.stage_preload_app(game, tmp_path / "out")
    assert not vw._is_link(os.lstat(target)) and [p.name for p in private.iterdir()] == ["keep.txt"]


def test_mirror_link_that_cannot_be_removed_gets_its_own_message(game: Path, tmp_path: Path, monkeypatch) -> None:
    import _winapi

    private = tmp_path / "private"
    private.mkdir()
    (private / "keep.txt").write_text("keep")
    target = tmp_path / "out" / "SandboxTarget" / "Growtopia"
    target.parent.mkdir(parents=True)
    _winapi.CreateJunction(str(private), str(target))

    def denied(_path):
        raise PermissionError(13, "denied")

    with monkeypatch.context() as m:
        m.setattr(vw.os, "rmdir", denied)
        with pytest.raises(vw.StagingError) as info:
            vw.stage_preload_app(game, tmp_path / "out")
    assert "is a link and could not be removed" in str(info.value) and str(target) in str(info.value)
    assert [p.name for p in private.iterdir()] == ["keep.txt"]


def test_app_profiles(game: Path, tmp_path: Path) -> None:
    growtopia = ("save.dat", "*.lock", "*.log", "log.txt", "GT_CrashReport.txt")
    for profile in (vw.DEFAULT_APP_PROFILE, *vw.APP_PROFILES.values(), vw.AppProfile(extra_excluded=("x",))):
        assert {"save.dat", "*.lock", "log.txt"} <= set(vw.DEFAULT_EXCLUDED) <= set(profile.excluded)
    assert vw.app_profile(Path("C:/x/GROWTOPIA.exe")).excluded == growtopia
    renamed = game.with_name("Second.exe")  # started by another name: the account is still protected
    renamed.write_bytes(b"")
    assert vw.app_profile(renamed).excluded == growtopia

    other = tmp_path / "Other" / "Other.exe"
    other.parent.mkdir()
    for name in ("Other.exe", "save.dat", "GT_CrashReport.txt", "a.LOG", "log.txt", "b.lock", "catalog.txt"):
        (other.parent / name).write_text(name)
    assert vw.app_profile(other) is vw.DEFAULT_APP_PROFILE
    target = vw.stage_preload_app(other, tmp_path / "out").parent
    assert sorted(p.name for p in target.iterdir()) == ["GT_CrashReport.txt", "Other.exe", "catalog.txt"]
    assert " /XF save.dat *.lock *.log log.txt /A-:R " in vw.build_sandbox_boot_script(other)


def test_mirror_failures_are_explained_and_launch_nothing(
    local: Path, popen, checkout_exe: Path, game: Path, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(vw, "is_windows_sandbox_available", lambda: True)
    wsb = local / "Macrocorder" / vw.WSB_FILE_NAME

    def launch(**kwargs) -> vw.SandboxResult:
        return vw.launch_windows_sandbox_wsb(tmp_path / "sync", checkout_exe, preload_exe=game, **kwargs)

    def problem(**kwargs) -> str:
        result = launch(**kwargs)
        assert result == vw.SandboxResult(False, None, None, result.app_problem) and not wsb.exists()
        assert not list((local / "Macrocorder" / "SandboxTarget").glob("*.tmp"))
        return result.app_problem

    assert launch().launched and wsb.is_file()
    game.write_text("updated game")
    with (local / "Macrocorder" / "SandboxTarget" / "Growtopia" / "Growtopia.exe").open("rb"):
        assert problem() == vw.SANDBOX_IN_USE_TEXT  # a real sharing violation

    real_copy = vw.shutil.copy2

    def failing(exc):
        def copy2(src, dst):
            real_copy(src, dst)  # leaves a partial file
            raise exc

        return copy2

    with monkeypatch.context() as m:
        m.setattr(vw.shutil, "copy2", failing(OSError(28, "No space left", None, 112)))
        assert "Not enough free disk space" in problem()
        m.setattr(vw.shutil, "copy2", failing(PermissionError(13, "locked")))
        assert "Close Growtopia on this PC" in problem()
        m.setattr(vw.shutil, "copy2", failing(OSError(5, "I/O error")))
        assert "I/O error" in problem()

    cancel = threading.Event()
    assert problem(on_progress=lambda _done, _total: cancel.set(), cancel=cancel) == "Cancelled."
    assert len(popen) == 1
    assert launch().launched


def _run_boot_script(game: Path, tmp_path: Path, source: Path) -> tuple[subprocess.CompletedProcess, Path]:
    """Run the real script with real folders; the start commands are printed instead of executed."""
    profile = tmp_path / "vm user"
    (profile / "Desktop").mkdir(parents=True)
    text = vw.build_sandbox_boot_script(game).replace(vw.SANDBOX_TARGET_APP_DIR, str(source))
    text, count = re.subn(r"(?m)^start ", "echo STARTED ", text)
    assert count == 3  # Macrocorder and the app, or only Macrocorder after a failed copy
    script = tmp_path / "boot.cmd"
    script.write_text(text, encoding="ascii", newline="\r\n")
    env = {**os.environ, "USERPROFILE": str(profile), "LOCALAPPDATA": str(profile / "Local")}
    done = subprocess.run(
        ["cmd.exe", "/d", "/c", str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return done, profile


def test_boot_script_really_copies_without_account_files(game: Path, tmp_path: Path) -> None:
    done, profile = _run_boot_script(game, tmp_path, game.parent)
    target = profile / "Local" / "Growtopia"
    assert done.returncode == 0, done.stdout
    assert sorted(p.name for p in target.rglob("*") if p.is_file()) == ["Growtopia.exe", "SAVE.DAT.txt", "level.dat"]
    (target / "data" / "level.dat").write_text("writable")
    started = [line for line in done.stdout.splitlines() if line.startswith("STARTED")]
    assert len(started) == 2 and started[0].endswith('--auto-target-exe "Growtopia.exe"')
    assert started[1] == f'STARTED "" /D "{target}" "{target}\\Growtopia.exe"'
    assert [p.name for p in (profile / "Desktop").iterdir()] == ["Launch Growtopia.cmd"]
    assert (profile / "Desktop" / "Launch Growtopia.cmd").read_text().splitlines() == [
        "@echo off",
        r'start "" /D "%LOCALAPPDATA%\Growtopia" "%LOCALAPPDATA%\Growtopia\Growtopia.exe"',
    ]


def test_boot_script_reports_a_failed_copy(game: Path, tmp_path: Path) -> None:
    done, profile = _run_boot_script(game, tmp_path, tmp_path / "missing")
    assert done.returncode == 1
    assert done.stdout.count("STARTED") == 1 and "auto-target" not in done.stdout  # only Macrocorder
    notes = list((profile / "Desktop").iterdir())
    assert [p.name for p in notes] == ["Growtopia was not started.txt"]
    assert "robocopy exit code: 16" in notes[0].read_text()


# ---------------------------------------------------------------------------
# Sync bridge
# ---------------------------------------------------------------------------
@pytest.fixture
def bridges(tmp_path: Path) -> tuple[vw.SandboxSyncBridge, vw.SandboxSyncBridge]:
    host, follower = vw.SandboxSyncBridge(tmp_path), vw.SandboxSyncBridge(tmp_path)
    follower.prime()
    return host, follower


SYNC_FILES = [".sandbox_sync.json", "heartbeat.json"]
REC = MacroRecording(name="Sync", events=_click(0.0, 0.25, 0.5))


def test_sync_round_trip(bridges, tmp_path: Path) -> None:
    host, follower = bridges
    cfg = PlaybackConfig(speed=2.0, loop_mode=LoopMode.COUNT, loop_count=4, target_hwnd=A, follower_hwnds=(B,))
    run_id = host.publish_start(REC, cfg)
    raw = json.loads((tmp_path / ".sandbox_sync.json").read_text(encoding="utf-8"))
    assert set(raw) == {"run_id", "playing", "recording", "config"}
    beat = json.loads((tmp_path / "heartbeat.json").read_text(encoding="utf-8"))
    assert beat["run_id"] == run_id and abs(beat["host_ts"] - time.time()) < 5
    assert raw["run_id"] == run_id and raw["playing"] is True

    command = follower.poll()
    assert command.is_play and command.run_id == run_id
    assert command.recording.events == REC.events
    assert (command.config.speed, command.config.loop_count, command.config.all_target_hwnds()) == (2.0, 4, ())
    assert follower.poll() is None  # reported once

    host.publish_stop()
    raw = json.loads((tmp_path / ".sandbox_sync.json").read_text(encoding="utf-8"))
    assert raw == {"run_id": run_id, "playing": False}  # no recorded keystrokes left behind
    command = follower.poll()
    assert command == vw.SyncCommand(run_id) and not command.is_play
    assert follower.poll() is None
    assert sorted(p.name for p in tmp_path.iterdir()) == SYNC_FILES  # no temp files


def test_natural_finish_lets_followers_complete_but_can_still_be_stopped(bridges) -> None:
    host, follower = bridges
    host.publish_stop()
    assert not host.path.exists()  # nothing was played yet
    host.publish_start(REC, PlaybackConfig())
    assert follower.poll().is_play
    host.publish_stop(completed=True)
    assert json.loads(host.path.read_text())["playing"] is False
    assert follower.poll() is None
    host.publish_stop()  # emergency stop right after
    assert not follower.poll().is_play
    host.path.unlink()
    host.publish_stop()
    host.publish_stop(completed=True)
    assert not host.path.exists()


def test_own_writes_are_never_followed(bridges) -> None:
    host, _ = bridges
    host.prime()
    host.publish_start(REC, PlaybackConfig())
    assert host.poll() is None
    host.publish_stop()
    assert host.poll() is None


def test_stale_run_is_not_replayed_at_startup(bridges, tmp_path: Path) -> None:
    host, _ = bridges
    host.publish_start(REC, PlaybackConfig())
    late = vw.SandboxSyncBridge(tmp_path)
    late.prime()
    assert late.poll() is None
    # The same run written again is still old; only a new one counts
    host.path.write_text(host.path.read_text() + " ")
    assert late.poll() is None
    host.publish_start(REC, PlaybackConfig())
    assert late.poll().is_play


def test_malformed_files_are_ignored(bridges) -> None:
    host, follower = bridges
    run_id = host.publish_start(REC, PlaybackConfig())
    good = host.path.read_text(encoding="utf-8")
    base = json.loads(good)
    bad_recording = {"events": [{"t": 0.0, "type": "nonsense"}]}
    for bad in (
        "",
        good[: len(good) // 2],
        "[]",
        "null",
        "{}",
        "[" * 100_000,
        json.dumps({**base, "run_id": 5}),
        json.dumps({**base, "playing": "yes"}),
        json.dumps({**base, "recording": None}),
        json.dumps({**base, "recording": {"events": []}}),
        json.dumps({**base, "recording": bad_recording}),
        json.dumps({**base, "recording": {"events": [{"t": float("inf"), "type": "key_down"}]}}),
        json.dumps({**base, "config": {"speed": "fast"}}),
    ):
        host.path.write_text(bad, encoding="utf-8")
        assert follower.poll() is None, bad[:60]
    host.path.write_bytes(b"\xff\xfe\x00junk")
    assert follower.poll() is None
    host.path.write_text(good, encoding="utf-8")  # complete at last: still a new run
    assert follower.poll().run_id == run_id


def test_second_start_with_same_size_and_time_is_noticed(bridges) -> None:
    host, follower = bridges
    ids = []
    for run_id in ("a" * 32, "b" * 32):
        data = {"run_id": run_id, "playing": True, "recording": REC.to_dict(), "config": {}}
        with host.path.open("w", encoding="utf-8") as fh:  # in place: same file, same size
            json.dump(data, fh)
        os.utime(host.path, ns=(10**18, 10**18))  # ... and same time
        st = host.path.stat()
        ids.append((follower.poll().run_id, st.st_size, st.st_mtime_ns, st.st_ino))
        assert follower.poll() is None
    assert [i[0] for i in ids] == ["a" * 32, "b" * 32] and ids[0][1:] == ids[1][1:]


@pytest.fixture
def clock(monkeypatch):
    """Follower clock under test control; the host's wall clock is far off, as it may be in a sandbox."""

    class Clock:
        now = 1000.0

        @classmethod
        def monotonic(cls) -> float:
            return cls.now

        @classmethod
        def time(cls) -> float:
            return cls.now - 900.0

        @staticmethod
        def sleep(_seconds: float) -> None:
            pass

    monkeypatch.setattr(vw, "time", Clock)
    return Clock


def test_follower_stops_when_the_heartbeat_ends(bridges, clock) -> None:
    host, follower = bridges
    run_id = host.publish_start(REC, PlaybackConfig())
    assert follower.poll().is_play
    main_file = (host.path.read_bytes(), host.path.stat().st_mtime_ns, host.path.stat().st_ino)
    for _ in range(10):  # 15 s of a healthy host
        clock.now += vw.SYNC_HEARTBEAT_MS / 1000
        host.heartbeat()
        assert follower.poll() is None
    # Heartbeats only touch their own tiny file, never the one with the recording
    assert (host.path.read_bytes(), host.path.stat().st_mtime_ns, host.path.stat().st_ino) == main_file
    assert json.loads(host.heartbeat_path.read_text()) == {"run_id": run_id, "host_ts": clock.time()}

    clock.now += vw.SYNC_HOST_TIMEOUT_SEC - 0.1  # killed: no more heartbeats
    assert follower.poll() is None
    clock.now += 0.2
    assert follower.poll() == vw.SyncCommand(run_id, host_lost=True)
    assert follower.poll() is None
    host.heartbeat()  # back again: the run was given up and is not started halfway
    assert follower.poll() is None


@pytest.mark.parametrize("content", [None, "", "[]", "5", '{"run_id": "another", "host_ts": 1}'])
def test_unusable_heartbeat_also_ends_the_run(bridges, clock, content: str | None) -> None:
    host, follower = bridges
    host.publish_start(REC, PlaybackConfig())
    assert follower.poll().is_play
    if content is None:
        host.heartbeat_path.unlink()
    else:
        host.heartbeat_path.write_text(content)
    assert follower.poll() is None
    clock.now += vw.SYNC_HOST_TIMEOUT_SEC + 0.1
    assert follower.poll().host_lost


def test_stale_playing_file_never_starts_a_follower(bridges, tmp_path: Path, clock) -> None:
    host, _ = bridges
    host.publish_start(REC, PlaybackConfig())  # then the host crashed
    late = vw.SandboxSyncBridge(tmp_path)
    late.prime()
    for _ in range(5):
        clock.now += 3.0
        assert late.poll() is None
    host.heartbeat()  # alive after all, but this run began before following did
    assert late.poll() is None


def test_no_heartbeat_after_the_end(bridges, clock) -> None:
    host, follower = bridges
    host.heartbeat()
    assert not host.path.exists()
    host.publish_start(REC, PlaybackConfig())
    follower.poll()
    host.publish_stop(completed=True)
    before = host.heartbeat_path.read_bytes()
    clock.now += 1.0
    host.heartbeat()
    assert host.heartbeat_path.read_bytes() == before
    follower.poll()
    clock.now += 60.0  # a follower finishing its own copy needs no host anymore
    assert follower.poll() is None


def test_stop_is_retried_while_the_file_is_locked(bridges, monkeypatch) -> None:
    host, follower = bridges
    host.publish_start(REC, PlaybackConfig())
    follower.poll()
    monkeypatch.setattr(host, "WRITE_RETRY_SEC", 0)
    with host.path.open("rb"):  # a real Windows sharing violation
        host.publish_stop()
        assert host.has_pending_write
    host.flush_pending()
    assert not host.has_pending_write and not follower.poll().is_play
    assert sorted(p.name for p in host.path.parent.iterdir()) == SYNC_FILES


def test_follower_recording_keeps_only_relative_positions() -> None:
    inside_down, inside_up = _click(0.0, 0.5, 0.5)
    events = [
        _ev(EventType.MOUSE_DOWN, 0.0, x=5, y=5, button="left"),
        _ev(EventType.MOUSE_UP, 0.1, x=5, y=5, button="left"),
        inside_down,
        _ev(EventType.MOUSE_UP, 0.3, x=5, y=5, button="left"),  # drag that ended outside
        _ev(EventType.MOUSE_SCROLL, 0.4, x=5, y=5, dy=1),
        _ev(EventType.KEY_DOWN, 0.5, vk=0x41),
        inside_up,
    ]
    rec, skipped = vw.to_follower_recording(MacroRecording(events=events))
    assert skipped == 2
    move, down, up, key = EventType.MOUSE_MOVE, EventType.MOUSE_DOWN, EventType.MOUSE_UP, EventType.KEY_DOWN
    assert [e.event_type for e in rec.events] == [move, move, down, up, move, key, up]
    assert [e.timestamp for e in rec.events] == [e.timestamp for e in events]
    assert all(e.x is None and e.y is None for e in rec.events)
    assert events[0].x == 5  # the original is untouched


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
@pytest.fixture
def make_window(app, placed, desk, local, tmp_path: Path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mw, "get_window_title", lambda h: f"Win{h:X}")
    monkeypatch.setattr(mw, "get_root_window_at_point", lambda _x, _y: A)
    monkeypatch.setattr(mw, "get_window_exe_path", lambda h: rf"C:\Apps\{h:X}.exe")
    windows = []

    def make(name: str = "s", **kwargs):
        win = mw.MacrocorderWindow(
            tmp_path / "macros", enable_global_hotkeys=False, settings_path=tmp_path / f"{name}.json", **kwargs
        )
        win.sw_dynamic_island.setChecked(False, animate=False)
        win.show()
        win.mode_segment.setCurrentIndex(1, animate=False)
        windows.append(win)
        return win

    yield make
    for win in windows:
        win.close()
        win.deleteLater()
    app.processEvents()


def _wait(app, condition, timeout: float = 3.0) -> None:  # noqa: F811
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        app.processEvents()
        time.sleep(0.005)


def test_virtual_win_button_and_dialog_prefill(app, make_window, exe: Path, local: Path) -> None:  # noqa: F811
    win = make_window()
    assert win.virtual_win_btn.text() == "Virtual Win" and win.virtual_win_btn.isVisible()
    win.mode_segment.setCurrentIndex(0, animate=False)
    assert not win.virtual_win_btn.isVisible()
    win.mode_segment.setCurrentIndex(1, animate=False)

    win.virtual_win_btn.click()
    dlg = win._virtual_dialog
    assert dlg.isVisible() and dlg.exe_input.text() == ""
    assert dlg.findChildren(vd.IOSCard) == [dlg.sandbox_card, dlg.follow_card]
    assert "only sees a copy of its folder" in vd.SANDBOX_HINT and "without save.dat" in vd.SANDBOX_HINT

    default = local / "Growtopia" / "Growtopia.exe"
    default.parent.mkdir(parents=True)
    default.write_bytes(b"")
    win.virtual_win_btn.click()
    assert dlg.exe_input.text() == str(default)
    _pick(win, A, "Main")
    assert dlg.exe_input.text() == rf"C:\Apps\{A:X}.exe"  # the picked window replaces the default
    _pick(win, C, "Other")
    win.virtual_win_btn.click()
    assert dlg.exe_input.text() == rf"C:\Apps\{C:X}.exe"
    dlg.exe_input.setText(f'"{exe}"')
    _pick(win, A, "Main")
    assert dlg.exe_input.text() == f'"{exe}"'  # the user's own choice stays
    dlg.exe_input.selectAll()
    dlg.exe_input.del_()  # typed: no app wanted
    win.virtual_win_btn.click()
    assert dlg.exe_input.text() == ""


def test_browse_fills_in_the_path(make_window, exe: Path, monkeypatch) -> None:
    win = make_window()
    win.virtual_win_btn.click()
    dlg = win._virtual_dialog
    answers = [exe.as_posix(), ""]
    monkeypatch.setattr(vd.QFileDialog, "getOpenFileName", lambda *_args: (answers.pop(0), ""))
    for _ in range(2):  # the second time cancelled
        dlg.browse_btn.click()
        assert dlg.exe_input.text() == str(exe)


def test_sandbox_request_carries_the_app(app, make_window, exe: Path, monkeypatch) -> None:
    calls = []
    results = [
        vw.SandboxResult(True, exe),
        vw.SandboxResult(True, exe),
        vw.SandboxResult(False, None, None, "That app can't be used."),
    ]
    monkeypatch.setattr(
        mw, "launch_windows_sandbox_wsb", lambda sync, preload_exe, **_kw: calls.append((sync, preload_exe)) or results.pop(0)
    )
    win = make_window()
    win.virtual_win_btn.click()
    dlg = win._virtual_dialog
    emitted = []
    dlg.sandbox_requested.connect(emitted.append)

    def click() -> None:
        dlg.sandbox_btn.click()
        _wait(app, dlg.sandbox_btn.isEnabled)

    dlg.exe_input.setText(f'  "{exe}" ')
    click()
    assert "copies Game.exe" in dlg.sandbox_status.text()
    dlg.exe_input.clear()
    click()
    assert "Pick Window" in dlg.sandbox_status.text()
    click()
    assert dlg.sandbox_status.text().startswith("That app can't be used.")
    assert emitted == [str(exe), "", ""]
    assert calls == [(win._sync_bridge.path.parent, path) for path in emitted]


def test_sandbox_is_prepared_off_the_ui_thread(app, make_window, exe: Path, monkeypatch) -> None:  # noqa: F811
    threads, release = [], threading.Event()

    def launch(_sync, preload_exe, on_progress, cancel):
        threads.append(threading.current_thread())
        on_progress(50 * 2**20, 349 * 2**20)
        release.wait(5)
        raise RuntimeError("broken")

    monkeypatch.setattr(mw, "launch_windows_sandbox_wsb", launch)
    win = make_window()
    win.virtual_win_btn.click()
    dlg = win._virtual_dialog
    dlg.exe_input.setText(str(exe))
    dlg.sandbox_btn.click()
    assert not dlg.sandbox_btn.isEnabled() and "Game.exe" in dlg.sandbox_status.text()
    _wait(app, lambda: dlg.sandbox_status.text() == "Copying Game.exe for the sandbox: 50 of 349 MB…")
    dlg.set_locked(True)
    dlg.set_locked(False)  # a playback in between
    assert not dlg.sandbox_btn.isEnabled()
    win._launch_sandbox(str(exe))  # ignored: one at a time
    release.set()
    _wait(app, dlg.sandbox_btn.isEnabled)
    assert "broken" in dlg.sandbox_status.text()
    assert len(threads) == 1 and threads[0] is not threading.main_thread()


def test_closing_cancels_a_prepared_sandbox(
    app, make_window, local: Path, popen, checkout_exe: Path, game: Path, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(vw, "is_windows_sandbox_available", lambda: True)
    monkeypatch.setattr(vw, "resolve_sandbox_exe", lambda: checkout_exe)
    copying, copy2 = threading.Event(), vw.shutil.copy2
    win = make_window()

    def slow(src, dst):
        if Path(src).parent == game.parent:
            copying.set()
            win._sandbox_cancel.wait(5)
        return copy2(src, dst)

    monkeypatch.setattr(vw.shutil, "copy2", slow)
    win.virtual_win_btn.click()
    win._virtual_dialog.exe_input.setText(str(game))
    win._virtual_dialog.sandbox_btn.click()
    thread = win._sandbox_thread
    assert copying.wait(5)
    win.close()
    assert not thread.is_alive() and popen == []
    assert not list(local.rglob("*.wsb")) and not list(local.rglob("*.tmp"))


# ---------------------------------------------------------------------------
# --auto-target-exe
# ---------------------------------------------------------------------------
@pytest.fixture
def auto_window(make_window, desk, monkeypatch):  # noqa: F811
    """A window waiting for game.exe: A is another app, B and C belong to the game."""
    paths = {A: r"C:\Apps\Other.exe", B: r"C:\Apps\GAME.exe", C: r"C:\Apps\Game.exe"}
    shown: list[int] = [A]
    monkeypatch.setattr(mw, "get_window_exe_path", lambda h: paths.get(h))
    monkeypatch.setattr(mw, "get_window_process_id", lambda h: 1)
    monkeypatch.setattr(mw, "list_app_windows", lambda: list(shown))
    win = make_window(auto_target_exe="game.exe")
    win._auto_target_timer.setInterval(10**6)  # polled by the tests
    return win, shown


def test_auto_target_flag() -> None:
    assert main_mod.parse_args([]).auto_target_exe is None
    assert main_mod.parse_args(["--follower-sync", "--auto-target-exe", "My Game.exe"]).auto_target_exe == "My Game.exe"
    assert (mw.AUTO_TARGET_POLL_MS, mw.AUTO_TARGET_TIMEOUT_SEC) == (500, 60.0)


def test_no_auto_target_without_the_flag(make_window) -> None:
    assert not make_window()._auto_target_timer.isActive()


def test_auto_target_picks_a_stable_window(auto_window, desk, monkeypatch) -> None:  # noqa: F811
    win, shown = auto_window
    aligned = []
    monkeypatch.setattr(win._target_overlay, "align_to_window", aligned.append)
    poll = win._poll_auto_target
    poll()
    poll()
    shown.insert(0, B)
    poll()
    shown.remove(B)  # a splash screen
    poll()
    shown.append(C)
    desk.rects[C] = (0, 0, 0, 0)
    poll()
    poll()
    desk.rects[C] = (0, 0, 800, 600)
    desk.minimized.add(C)
    poll()
    poll()
    desk.minimized.clear()
    poll()
    assert win._target_hwnd is None and win._auto_target_timer.isActive()
    poll()
    assert win._target_hwnd == C
    assert win.toast_label.text() == f"Ghost target: Win{C:X}" and win.target_window_lbl.text() == f"Win{C:X}"
    assert aligned == [C]


def test_auto_target_skips_small_and_untitled_windows(auto_window, desk, monkeypatch) -> None:  # noqa: F811
    win, shown = auto_window
    shown.append(C)
    titles = {C: "Game"}
    monkeypatch.setattr(mw, "get_window_title", lambda h: titles.get(h, ""))
    for size, title in (((199, 600), "Game"), ((800, 149), "Game"), ((800, 600), "  ")):
        desk.rects[C], titles[C] = (0, 0, *size), title
        win._poll_auto_target()
        win._poll_auto_target()
        assert win._target_hwnd is None
    desk.rects[C], titles[C] = (0, 0, 200, 150), "Game"
    win._poll_auto_target()
    win._poll_auto_target()
    assert win._target_hwnd == C


@pytest.fixture
def after_launcher(auto_window, desk, monkeypatch):  # noqa: F811
    """The small launcher window B was picked; the larger C of the same exe is next."""

    class Clock:
        now = 1000.0
        monotonic = classmethod(lambda cls: cls.now)

    win, shown = auto_window
    monkeypatch.setattr(mw, "time", Clock)
    pids = {A: 1, B: 1, C: 1}
    monkeypatch.setattr(mw, "get_window_process_id", pids.get)
    win._auto_target_deadline = Clock.now + mw.AUTO_TARGET_TIMEOUT_SEC
    shown.append(B)
    win._poll_auto_target()
    win._poll_auto_target()
    assert win._target_hwnd == B and win._auto_target_timer.isActive()
    return win, shown, pids, Clock


def test_auto_target_switches_to_a_larger_window(after_launcher) -> None:
    win, shown, _pids, clock = after_launcher
    shown.insert(0, C)
    win._poll_auto_target()
    assert win._target_hwnd == B  # not stable yet
    win._poll_auto_target()
    assert win._target_hwnd == C
    win._poll_auto_target()
    assert win._target_hwnd == C  # never back to the smaller one
    clock.now += mw.AUTO_TARGET_SETTLE_SEC
    win._poll_auto_target()
    assert win._target_hwnd == C and not win._auto_target_timer.isActive()


def test_auto_target_stays_with_its_process_and_time(after_launcher) -> None:
    win, shown, pids, clock = after_launcher
    pids[C] = 2
    shown.append(C)
    win._poll_auto_target()
    win._poll_auto_target()
    assert win._target_hwnd == B  # another copy of the program
    pids[C] = 1
    clock.now += mw.AUTO_TARGET_SETTLE_SEC
    win._poll_auto_target()
    assert win._target_hwnd == B and not win._auto_target_timer.isActive()


def test_auto_target_searches_again_when_the_launcher_closes(after_launcher, desk) -> None:  # noqa: F811
    win, shown, pids, clock = after_launcher
    pids[C] = 2  # the updater started the program anew
    shown.remove(B)
    desk.close(B)
    clock.now += mw.AUTO_TARGET_SETTLE_SEC + 1
    win._poll_auto_target()
    assert win._auto_target_timer.isActive()
    shown.append(C)
    win._poll_auto_target()
    win._poll_auto_target()
    assert win._target_hwnd == C


@pytest.mark.parametrize("follower", [False, True])
def test_manual_pick_ends_the_watch_for_larger_windows(after_launcher, follower: bool) -> None:
    win, shown, _pids, _clock = after_launcher
    _pick(win, A, "Mine", follower=follower)
    shown.append(C)
    assert not win._auto_target_timer.isActive()
    assert (win._target_hwnd, win._follower_hwnds) == ((B, [A]) if follower else (A, []))


def test_auto_target_ignores_own_windows(auto_window, monkeypatch) -> None:
    win, shown = auto_window
    monkeypatch.setattr(mw, "get_window_process_id", lambda h: os.getpid() if h == B else 1)
    shown[:] = [B]
    win._poll_auto_target()
    win._poll_auto_target()
    assert win._target_hwnd is None


def test_manual_pick_wins_over_auto_target(auto_window) -> None:
    win, shown = auto_window
    shown.append(C)
    win._poll_auto_target()
    _pick(win, A, "Mine")
    assert not win._auto_target_timer.isActive() and win._target_hwnd == A


def test_auto_target_times_out_and_stops_on_close(auto_window) -> None:
    win, _shown = auto_window
    win._poll_auto_target()
    assert win._auto_target_timer.isActive()
    win._auto_target_deadline = 0.0
    win._poll_auto_target()
    assert not win._auto_target_timer.isActive() and "use Pick Window" in win.toast_label.text()
    win._auto_target_timer.start()
    win.close()
    assert not win._auto_target_timer.isActive()


def test_auto_target_waits_for_the_end_of_playback(auto_window) -> None:
    win, shown = auto_window
    shown.append(C)
    _pick(win, A, "Main")
    win._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=2.0))
    win.toggle_play()
    win._poll_auto_target()
    win._poll_auto_target()
    assert win._target_hwnd == A
    win.toggle_play()


def test_virtual_controls_are_locked_during_playback(app, make_window) -> None:  # noqa: F811
    win = make_window()
    _pick(win, A, "Main")
    win.virtual_win_btn.click()
    win._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=2.0))
    win.toggle_play()
    app.processEvents()
    dlg = win._virtual_dialog
    assert not any(b.isEnabled() for b in (win.virtual_win_btn, dlg.sandbox_btn))
    win.toggle_play()
    app.processEvents()
    assert all(b.isEnabled() for b in (win.virtual_win_btn, dlg.sandbox_btn))


def test_sandbox_section_explains_home_edition(app, make_window, popen, local: Path, monkeypatch) -> None:
    monkeypatch.setattr(vw, "windows_sandbox_exe", lambda: local / "nope.exe")
    win = make_window()
    win.virtual_win_btn.click()
    dlg = win._virtual_dialog
    assert dlg.sandbox_status.text() == vd.SANDBOX_MISSING_TEXT and dlg.folder_btn.isHidden()
    dlg.sandbox_btn.click()
    _wait(app, dlg.sandbox_btn.isEnabled)
    text = dlg.sandbox_status.text()
    assert vw.ENABLER_FILE_NAME in text and "Run as administrator" in text and "unofficial" in text
    assert not dlg.folder_btn.isHidden() and popen == []
    # pytest temp paths vary in length and can wrap to extra lines, so measure with a real profile path
    dlg.show_sandbox_text(text.replace(str(local), r"C:\Users\username\AppData\Local"))
    assert dlg.height() <= 700
    fitted = dlg.height()
    dlg.show_sandbox_text(text * 2)
    assert dlg.height() > fitted
    dlg.show_sandbox_text("Short")  # shrinks again after a long message
    assert dlg.height() < fitted


def test_follow_host_setting_and_flag(make_window, tmp_path: Path) -> None:
    assert AppSettings.from_dict({}).follow_host is False
    assert AppSettings.from_dict({"follow_host": "true"}).follow_host is True
    args = main_mod.parse_args(["--follower-sync", "--macros-dir", r"C:\m", "--sync-dir", r"C:\s", "-platform", "offscreen"])
    assert args.follower_sync and (args.macros_dir, args.sync_dir) == (Path(r"C:\m"), Path(r"C:\s"))
    args = main_mod.parse_args([])
    assert not args.follower_sync and args.macros_dir is None and args.sync_dir is None

    store = SettingsStore(tmp_path / "flag.json")
    win = make_window("flag", follower_sync=True)
    win.virtual_win_btn.click()
    assert win._follow_host and win._sync_timer.isActive() and win._sync_timer.interval() == 150
    assert win._virtual_dialog.sw_follow_host.isChecked()
    win._persist_settings()
    assert store.load().follow_host is False  # the flag is for this session only

    win = make_window("switch")
    assert not win._follow_host and not win._sync_timer.isActive()
    win.virtual_win_btn.click()
    win._virtual_dialog.sw_follow_host.setChecked(True)
    assert win._follow_host
    win._persist_settings()
    assert SettingsStore(tmp_path / "switch.json").load().follow_host is False
    assert not make_window("switch")._follow_host  # for one session only
    win._reset_all_settings()
    assert not win._follow_host and not win._virtual_dialog.sw_follow_host.isChecked()


def test_saved_follow_host_does_not_block_hotkeys(make_window, tmp_path: Path) -> None:
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"follow_host": True, "playback_mode": "background", "hotkey_play": "`"}))
    win = make_window("old")
    assert SettingsStore(path).load().hotkey_play == "`" and not win._follow_host
    _pick(win, A, "Main")
    win._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=5.0))
    win._on_hotkey_play()
    assert win._player.is_playing
    win._on_hotkey_play()
    assert not win._player.is_playing
    win._persist_settings()
    assert json.loads(path.read_text())["follow_host"] is False


def test_hotkeys_blocked_by_follow_host_say_so(make_window, monkeypatch) -> None:
    win = make_window()
    _pick(win, A, "Main")
    win._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=5.0))
    win._set_follow_host(True)
    clock = [100.0]
    monkeypatch.setattr(mw.time, "monotonic", lambda: clock[0])
    shown: list[str] = []
    monkeypatch.setattr(win, "_show_toast", shown.append)
    beeps: list[int] = []
    monkeypatch.setattr(mw, "warning_beep", lambda: beeps.append(1))
    for _ in range(5):  # a held key repeats
        win._on_hotkey_play()
        win._on_hotkey_record()
    assert beeps == [1]
    assert shown == ["Hotkeys are off while Follow Host is on — turn it off in Virtual Win"]
    assert not win._player.is_playing and not win._recorder.is_recording
    clock[0] += mw.HOTKEYS_OFF_TOAST_SEC
    win._on_hotkey_play()
    assert len(shown) == 2
    win._set_follow_host(False)
    win._on_hotkey_play()
    assert win._player.is_playing and len(shown) == 3  # "Stopped following the host"
    win._on_emergency_stop()


def _host_and_follower(make_window):
    host, follower = make_window("host"), make_window("follower", follower_sync=True)
    _pick(host, A, "Host target")
    _pick(follower, B, "Follower target")
    return host, follower


def test_follower_mirrors_host_play_and_stop(app, make_window, desk) -> None:  # noqa: F811
    host, follower = _host_and_follower(make_window)
    # Recorded with screen positions only: (300, 350) is (0.25, 0.5) of the host's target
    host._current_recording = MacroRecording(
        events=[
            _ev(EventType.MOUSE_DOWN, 0.0, x=300, y=350, button="left"),
            _ev(EventType.MOUSE_UP, 5.0, x=300, y=350, button="left"),
        ]
    )
    host.toggle_play()
    _wait(app, lambda: desk.to(B, w.WM_LBUTTONDOWN))
    assert desk.to(B, w.WM_LBUTTONDOWN) == [(w.WM_LBUTTONDOWN, w.make_lparam(100, 150))]
    assert follower._following_run and follower._player.is_playing
    content = follower._sync_bridge.path.read_bytes()
    follower._on_hotkey_play()  # the host's global F7 also reaches this instance
    assert follower._player.is_playing

    host.toggle_play()
    _wait(app, lambda: not follower._player.is_playing)
    assert len(desk.to(B, w.WM_LBUTTONUP)) == 1  # released at once
    _wait(app, lambda: not follower._following_run)
    assert json.loads(content)["run_id"] == json.loads(follower._sync_bridge.path.read_bytes())["run_id"]


def test_host_emergency_stop_and_close_stop_followers(app, make_window) -> None:  # noqa: F811
    host, follower = _host_and_follower(make_window)
    host._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=5.0))
    for stop in (host._on_emergency_stop, host.close):
        host.toggle_play()
        _wait(app, lambda: follower._player.is_playing)
        stop()
        _wait(app, lambda: not follower._player.is_playing)


def test_killed_host_ends_follower_playback(app, make_window, monkeypatch) -> None:  # noqa: F811
    host, follower = _host_and_follower(make_window)
    host._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=30.0))
    host.toggle_play()
    assert host._sync_heartbeat_timer.isActive() and host._sync_heartbeat_timer.interval() == 1500
    _wait(app, lambda: follower._player.is_playing)
    host._sync_heartbeat_timer.stop()  # what a killed process does
    monkeypatch.setattr(vw, "SYNC_HOST_TIMEOUT_SEC", 0.2)
    _wait(app, lambda: not follower._player.is_playing)
    assert follower.toast_label.text() == "Host stopped responding"
    host.toggle_play()
    assert not host._sync_heartbeat_timer.isActive()


def test_follower_keeps_its_data_out_of_the_sync_folder(app, make_window, tmp_path: Path) -> None:  # noqa: F811
    sync, own = tmp_path / "shared", tmp_path / "own" / "macros"
    follower = mw.MacrocorderWindow(
        own, enable_global_hotkeys=False, settings_path=tmp_path / "f.json", follower_sync=True, sync_dir=sync
    )
    try:
        assert own.is_dir() and not sync.exists()
        _pick(follower, B, "Follower target")
        host = vw.SandboxSyncBridge(sync)
        host.publish_start(MacroRecording(events=_click(0.0, 0.5, 0.5, hold=5.0)), PlaybackConfig())
        before = host.path.read_bytes()
        follower._on_sync_tick()
        assert follower._player.is_playing
        follower._save_current_macro("x")
        follower._on_emergency_stop()
        assert sorted(p.name for p in sync.iterdir()) == SYNC_FILES and host.path.read_bytes() == before
    finally:
        follower.close()
        follower.deleteLater()


def test_macro_shorter_than_a_poll_still_reaches_followers(app, make_window, desk) -> None:  # noqa: F811
    host, follower = _host_and_follower(make_window)
    follower._sync_timer.setInterval(300)
    host._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5))
    host.toggle_play()
    _wait(app, lambda: desk.to(B, w.WM_LBUTTONUP))
    assert len(desk.to(B, w.WM_LBUTTONDOWN)) == 1
    _wait(app, lambda: json.loads(host._sync_bridge.path.read_text())["playing"] is False)


def test_follower_playback_is_not_published(app, make_window) -> None:  # noqa: F811
    win = make_window(follower_sync=True)
    _pick(win, A, "Main")
    win._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5))
    win.toggle_play()
    _wait(app, lambda: not win._player.is_playing)
    app.processEvents()
    assert not win._sync_bridge.path.exists()


def test_follower_needs_target_and_relative_positions(app, make_window, desk, tmp_path: Path) -> None:  # noqa: F811
    win = make_window(follower_sync=True)
    host = vw.SandboxSyncBridge(tmp_path / "macros" / ".sync")
    host.publish_start(REC, PlaybackConfig())
    win._on_sync_tick()
    assert not win._player.is_playing and "Pick Window" in win.toast_label.text()
    _pick(win, B, "Follower target")
    host.publish_start(MacroRecording(events=[_ev(EventType.MOUSE_DOWN, x=1, y=1, button="left")]), PlaybackConfig())
    win._on_sync_tick()
    assert not win._player.is_playing and "no clicks inside" in win.toast_label.text()
    assert desk.posts == []
    assert host.path.parent.name == ".sync" and MacroStorage(tmp_path / "macros").list_macros() == []
