"""Virtual Windows: redirected profiles, Windows Sandbox files, host/follower sync and UI wiring.

No process is started and no real window is touched: subprocess and user32 are faked.
"""

from __future__ import annotations

import json
import os
import sys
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


# ---------------------------------------------------------------------------
# Redirected profiles
# ---------------------------------------------------------------------------
def test_spawn_redirects_profile_into_slot(local: Path, popen, exe: Path, monkeypatch) -> None:
    monkeypatch.setenv("SOME_OTHER", "kept")
    proc = vw.spawn_virtual_profile_window(exe, 2)
    assert popen == [proc]
    slot = local / "Macrocorder" / "VirtualWindows" / "Slot_2"
    expected = {
        "USERPROFILE": slot,
        "LOCALAPPDATA": slot / "AppData" / "Local",
        "APPDATA": slot / "AppData" / "Roaming",
        "TEMP": slot / "Temp",
        "TMP": slot / "Temp",
    }
    assert proc.args == [str(exe)] and proc.kwargs["cwd"] == str(exe.parent)
    assert not proc.kwargs.get("shell")
    env = proc.kwargs["env"]
    assert {k: env[k] for k in expected} == {k: str(v) for k, v in expected.items()}
    assert env["SOME_OTHER"] == "kept"
    assert all(p.is_dir() for p in expected.values())
    assert os.environ["LOCALAPPDATA"] == str(local)  # our own environment is untouched


def test_spawn_rejects_unusable_paths(local: Path, popen, exe: Path) -> None:
    with pytest.raises(ValueError):
        vw.spawn_virtual_profile_window(exe.with_suffix(".bat"))
    with pytest.raises(FileNotFoundError):
        vw.spawn_virtual_profile_window(exe.with_name("gone.exe"))
    with pytest.raises(ValueError):
        vw.spawn_virtual_profile_window(exe, 0)
    assert popen == [] and not local.exists()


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


def test_find_process_windows_survives_errors(monkeypatch) -> None:
    class User32:
        def EnumWindows(self, callback, _lparam):
            self.results = [callback(h, 0) for h in (A, B, C)]

        def GetWindowLongW(self, _h, _index):
            return 0

        def GetWindow(self, _h, _cmd):
            return None

    def pid_of(hwnd):
        if hwnd == A:
            raise OSError("window just closed")
        return 5

    fake = User32()
    monkeypatch.setattr(w, "_user32", fake)
    monkeypatch.setattr(w, "get_window_process_id", pid_of)
    monkeypatch.setattr(w, "is_window_on_screen", lambda _h: True)
    assert w.find_process_windows(5) == [B, C]
    assert fake.results == [1, 1, 1]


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


def test_virtual_win_button_and_dialog_wiring(app, make_window, popen, exe: Path, monkeypatch) -> None:  # noqa: F811
    win = make_window()
    assert win.virtual_win_btn.text() == "Virtual Win" and win.virtual_win_btn.isVisible()
    win.mode_segment.setCurrentIndex(0, animate=False)
    assert not win.virtual_win_btn.isVisible()
    win.mode_segment.setCurrentIndex(1, animate=False)

    win.virtual_win_btn.click()
    dlg = win._virtual_dialog
    assert dlg.isVisible() and dlg.exe_input.text() == ""
    dlg.exe_input.setText(str(exe))
    dlg.launch_btn.click()
    assert "main window first" in dlg.launch_status.text() and popen == []

    dlg.exe_input.clear()
    _pick(win, A, "Main")
    assert dlg.exe_input.text() == rf"C:\Apps\{A:X}.exe"  # auto-filled
    _pick(win, C, "Other")
    assert dlg.exe_input.text() == rf"C:\Apps\{C:X}.exe"
    dlg.exe_input.setText(f'"{exe}"')
    _pick(win, A, "Main")
    assert dlg.exe_input.text() == f'"{exe}"'  # the user's own choice stays

    found: list[int] = []
    monkeypatch.setattr(vd, "find_process_windows", lambda pid: found if pid == FakeProc.pid else [])
    dlg.slot_segment.setCurrentIndex(2, animate=False)
    dlg.launch_btn.click()
    assert popen[0].args == [str(exe)] and popen[0].kwargs["env"]["USERPROFILE"].endswith("Slot_3")
    assert win._window_watcher.is_active and not dlg.launch_btn.isEnabled()
    win._window_watcher.poll()
    found.append(B)
    for _ in range(win._window_watcher.STABLE_POLLS):
        assert win._follower_hwnds == []
        win._window_watcher.poll()
    assert win._follower_hwnds == [B] and not win._window_watcher.is_active
    assert dlg.launch_btn.isEnabled() and "follows" in dlg.launch_status.text()


@pytest.mark.parametrize("exits", [True, False])
def test_launch_without_window_is_explained_not_retried(make_window, popen, exe, monkeypatch, exits: bool) -> None:
    win = make_window()
    _pick(win, A, "Main")
    win.virtual_win_btn.click()
    monkeypatch.setattr(vd, "find_process_windows", lambda _pid: [])
    win._virtual_dialog.exe_input.setText(str(exe))
    win._virtual_dialog.launch_btn.click()
    if exits:
        popen[0].returncode = 0
    else:
        win._window_watcher._deadline = 0.0
    win._window_watcher.poll()
    assert "only one copy" in win._virtual_dialog.launch_status.text()
    assert len(popen) == 1 and win._follower_hwnds == [] and not win._window_watcher.is_active


def test_launch_errors_are_shown(make_window, exe, monkeypatch) -> None:
    def denied(*_args, **_kwargs):
        raise OSError(22, "elevation", None, 740)

    win = make_window()
    _pick(win, A, "Main")
    win.virtual_win_btn.click()
    monkeypatch.setattr(vw.subprocess, "Popen", denied)
    win._launch_virtual_app(str(exe), 1)
    assert "administrator" in win._virtual_dialog.launch_status.text()
    win._launch_virtual_app(r"C:\gone.exe", 1)
    assert "not found" in win._virtual_dialog.launch_status.text()


def test_virtual_controls_are_locked_during_playback(app, make_window) -> None:  # noqa: F811
    win = make_window()
    _pick(win, A, "Main")
    win.virtual_win_btn.click()
    win._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=2.0))
    win.toggle_play()
    app.processEvents()
    dlg = win._virtual_dialog
    assert not any(b.isEnabled() for b in (win.virtual_win_btn, dlg.launch_btn, dlg.sandbox_btn))
    win._on_virtual_window_found(B)  # opened by a launch from just before
    assert win._follower_hwnds == [] and "during playback" in dlg.launch_status.text()
    win.toggle_play()
    app.processEvents()
    assert all(b.isEnabled() for b in (win.virtual_win_btn, dlg.launch_btn, dlg.sandbox_btn))


def test_sandbox_section_explains_home_edition(make_window, popen, local: Path, monkeypatch) -> None:
    monkeypatch.setattr(vw, "windows_sandbox_exe", lambda: local / "nope.exe")
    win = make_window()
    win.virtual_win_btn.click()
    dlg = win._virtual_dialog
    assert dlg.sandbox_status.text() == vd.SANDBOX_MISSING_TEXT and dlg.folder_btn.isHidden()
    dlg.sandbox_btn.click()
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
    assert win._follow_host and SettingsStore(tmp_path / "switch.json").load().follow_host is True
    assert make_window("switch")._follow_host  # persisted
    win._reset_all_settings()
    assert not win._follow_host and not win._virtual_dialog.sw_follow_host.isChecked()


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
