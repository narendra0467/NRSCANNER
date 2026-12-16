"""The desktop shortcut and `nrscan open / stop / shortcut`: made for whatever folder the repository is in.

Nothing here touches the real Desktop, Applications folder or a running scanner: every path is a scratch
folder and every process is a stand-in.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nrscanner import api, cli, desktop

ROOT = Path(__file__).resolve().parents[1]


class FakeProcess:
    def __init__(self, exit_code=None):
        self.exit_code = exit_code

    def poll(self):
        return self.exit_code


@pytest.fixture
def quiet(monkeypatch):
    """No dialogs, no notices, no browser, no waiting; returns what would have been shown or opened."""
    seen = {"told": [], "opened": [], "started": 0}
    monkeypatch.setattr(desktop, "tell", lambda message: seen["told"].append(message))
    monkeypatch.setattr(desktop, "notify", lambda message: None)
    monkeypatch.setattr(desktop.webbrowser, "open", lambda url: seen["opened"].append(url))
    monkeypatch.setattr(desktop, "wait_until", lambda condition, seconds, step=0.5: condition())
    monkeypatch.delenv("NRSCAN_NO_BROWSER", raising=False)
    return seen


# ------------------------------------------------------------------------------------------ the folder
def test_the_shortcut_points_at_the_folder_this_copy_was_cloned_to(tmp_path):
    assert desktop.project_root() == ROOT
    clone = tmp_path / "Somewhere Else" / "scanner"
    assert desktop.launcher_command(clone, "/opt/uv") == ["/opt/uv", "run", "--project", str(clone), "nrscan", "open"]
    with pytest.raises(desktop.ShortcutError, match="uv sync"):
        desktop.launcher_command(clone, None)                  # no uv and nothing installed in that folder yet
    python = desktop.venv_python(clone)
    python.parent.mkdir(parents=True)
    python.write_text("")
    assert desktop.launcher_command(clone, None) == [str(python), "-m", "nrscanner", "open"]


def test_python_dash_m_runs_the_same_commands():
    out = subprocess.run([sys.executable, "-m", "nrscanner", "--version"], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and out.stdout.startswith("nrscan ")


# ------------------------------------------------------------------------------------------ open / stop
def test_open_only_opens_the_page_when_the_scanner_is_running(monkeypatch, quiet):
    monkeypatch.setattr(desktop, "running", lambda port=8000: True)
    monkeypatch.setattr(desktop, "start_server", lambda port=8000: pytest.fail("must not start a second copy"))
    assert desktop.open_scanner() == 0 and quiet["opened"] == ["http://localhost:8000/"]


def test_open_starts_the_scanner_and_then_opens_the_page(monkeypatch, quiet):
    state = {"up": False}

    def start(port=8000):
        state["up"] = True
        return FakeProcess()

    monkeypatch.setattr(desktop, "running", lambda port=8000: state["up"])
    monkeypatch.setattr(desktop, "port_taken", lambda port=8000: False)
    monkeypatch.setattr(desktop, "start_server", start)
    assert desktop.open_scanner() == 0 and state["up"] and quiet["opened"] == ["http://localhost:8000/"]
    monkeypatch.setenv("NRSCAN_NO_BROWSER", "1")                    # how the shortcut is tested without a browser
    assert desktop.open_scanner() == 0 and len(quiet["opened"]) == 1


def test_open_says_so_when_the_scanner_fails_to_start(monkeypatch, quiet, tmp_path):
    monkeypatch.setenv("NRSCANNER_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "running", lambda port=8000: False)
    monkeypatch.setattr(desktop, "port_taken", lambda port=8000: False)
    monkeypatch.setattr(desktop, "start_server", lambda port=8000: FakeProcess(exit_code=1))
    assert desktop.open_scanner() == 1 and not quiet["opened"]
    assert "did not start" in quiet["told"][0] and str(tmp_path / "server.log") in quiet["told"][0]


def test_open_does_not_fight_another_program_for_the_port(monkeypatch, quiet):
    monkeypatch.setattr(desktop, "running", lambda port=8000: False)
    monkeypatch.setattr(desktop, "port_taken", lambda port=8000: True)
    monkeypatch.setattr(desktop, "start_server", lambda port=8000: pytest.fail("the port is taken"))
    assert desktop.open_scanner() == 1 and "Another program is using port 8000" in quiet["told"][0]


def test_stop_ends_the_process_the_scanner_names_and_nothing_else(monkeypatch, quiet):
    answers = [{"status": "ok", "pid": 4242}]
    killed = []
    monkeypatch.setattr(desktop, "health", lambda port=8000, timeout=2.0: answers[0] if answers else None)
    monkeypatch.setattr(desktop, "running", lambda port=8000: bool(answers))
    monkeypatch.setattr(desktop, "_looks_like_scanner", lambda pid: pid == 4242)
    monkeypatch.setattr(desktop.os, "kill", lambda pid, sig: (killed.append(pid), answers.clear()))
    assert desktop.stop_scanner() == 0 and killed == [4242]
    assert desktop.stop_scanner() == 0 and killed == [4242]          # not running: nothing to do
    answers[:] = [{"status": "ok"}]                                  # an older copy that does not say its pid
    assert desktop.stop_scanner() == 1 and killed == [4242]


def test_start_runs_the_scanner_detached_and_logs_to_the_data_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("NRSCANNER_HOME", str(tmp_path))
    monkeypatch.setenv("NRSCANNER_PASSCODE", "would-make-it-a-hosted-copy")
    seen = {}

    def popen(command, **options):
        seen.update(command=command, **options)
        return FakeProcess()

    monkeypatch.setattr(desktop.subprocess, "Popen", popen)
    desktop.start_server(8123)
    assert seen["command"][1:] == ["-m", "nrscanner", "serve", "--port", "8123"]
    assert "NRSCANNER_PASSCODE" not in seen["env"] and seen["env"]["NRSCANNER_HOME"] == str(tmp_path)
    assert seen.get("start_new_session") or seen.get("creationflags")
    assert "started by `nrscan open`" in (tmp_path / "server.log").read_text()


def test_health_tells_only_this_computer_the_process_id(tmp_path):
    from nrscanner.portfolio import PortfolioStore
    from nrscanner.timing.calls import TimingLedger
    from nrscanner.watchlist import WatchStore
    app = api.create_app(provider=object(), timing_ledger=TimingLedger(tmp_path / "t.db"),
                         watch=WatchStore(tmp_path / "w.json"), portfolio=PortfolioStore(tmp_path / "p.json"))
    assert "pid" not in TestClient(app).get("/api/health").json()
    local = TestClient(app, client=("127.0.0.1", 50000)).get("/api/health").json()
    assert local["pid"] == os.getpid()


# ------------------------------------------------------------------------------------------ shortcuts
def test_linux_shortcut_is_a_launcher_entry_and_a_desktop_icon(tmp_path):
    clone = tmp_path / "My Repo"
    apps, home_desktop = tmp_path / "applications", tmp_path / "Desktop"
    home_desktop.mkdir()
    made = desktop.linux_shortcut(clone, applications=apps, desktop=home_desktop, uv="/usr/bin/uv")
    assert made == [apps / desktop.LINUX_FILE, home_desktop / desktop.LINUX_FILE]
    entry = made[0].read_text()
    assert f'Exec=/usr/bin/uv run --project "{clone}" nrscan open' in entry
    assert "Name=NR Stock Scanner" in entry and "Terminal=false" in entry
    icon = Path(next(line for line in entry.splitlines() if line.startswith("Icon="))[5:])
    assert icon.is_file() and os.access(made[1], os.X_OK)


def test_windows_shortcut_script_quotes_every_path():
    script = desktop.windows_script(Path(r"C:\Users\O'Neil\scanner\.venv\Scripts\pythonw.exe"), "-m nrscanner open",
                                    Path(r"C:\Users\O'Neil\scanner"), Path(r"C:\icons\app-icon.ico"))
    assert r"$link.TargetPath = 'C:\Users\O''Neil\scanner\.venv\Scripts\pythonw.exe'" in script
    assert "GetFolderPath('Desktop')" in script and "GetFolderPath('Programs')" in script
    assert (desktop.ASSETS / "app-icon.ico").is_file()


@pytest.mark.skipif(sys.platform != "darwin" or shutil.which("osacompile") is None, reason="macOS only")
def test_mac_shortcut_is_an_app_with_the_scanners_icon_and_a_desktop_link(tmp_path):
    apps, home_desktop, clone = tmp_path / "Applications", tmp_path / "Desktop", tmp_path / "My Clone"
    home_desktop.mkdir()
    made = desktop.mac_shortcut(clone, apps=apps, desktop=home_desktop, uv="/opt/uv", register=False)
    app = apps / "NR Stock Scanner.app"
    assert made == [app, home_desktop / "NR Stock Scanner.app"] and made[1].resolve() == app.resolve()
    with open(app / "Contents" / "Info.plist", "rb") as handle:
        info = plistlib.load(handle)
    assert info["CFBundleIdentifier"] == desktop.BUNDLE_ID and info["LSUIElement"] is True
    assert "CFBundleIconName" not in info and not (app / "Contents/Resources/Assets.car").exists()
    assert (app / "Contents/Resources/applet.icns").read_bytes() == (desktop.ASSETS / "app-icon.icns").read_bytes()
    script = subprocess.run(["osadecompile", str(app / "Contents/Resources/Scripts/main.scpt")], capture_output=True,
                            text=True).stdout
    assert f"/opt/uv run --project '{clone}' nrscan open" in script
    desktop.mac_shortcut(clone, apps=apps, desktop=home_desktop, uv="/opt/uv", register=False)   # made again: fine
    shutil.rmtree(app)
    (app / "Contents").mkdir(parents=True)                                                     # someone else's app
    with pytest.raises(desktop.ShortcutError, match="not this scanner's"):
        desktop.mac_shortcut(clone, apps=apps, desktop=home_desktop, uv="/opt/uv", register=False)


def test_the_commands_are_wired(monkeypatch, capsys, tmp_path):
    calls = []
    monkeypatch.setattr(desktop, "make_shortcut", lambda root=None: [tmp_path / "NR Stock Scanner.app"])
    monkeypatch.setattr(desktop, "open_scanner", lambda **kw: calls.append(("open", kw)) or 0)
    monkeypatch.setattr(desktop, "stop_scanner", lambda **kw: calls.append(("stop", kw)) or 0)
    assert cli.main(["shortcut"]) == 0 and "NR Stock Scanner.app" in capsys.readouterr().out
    assert cli.main(["open", "--no-browser", "--restart"]) == 0 and cli.main(["stop"]) == 0
    assert calls == [("open", {"port": 8000, "browser": False, "restart": True}), ("stop", {"port": 8000})]

    def refuse(root=None):
        raise desktop.ShortcutError("move it away first")

    monkeypatch.setattr(desktop, "make_shortcut", refuse)
    assert cli.main(["shortcut"]) == 1 and "move it away first" in capsys.readouterr().err
