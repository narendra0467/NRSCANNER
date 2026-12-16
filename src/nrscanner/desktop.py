"""Open the scanner like an app, from wherever this repository was cloned.

    nrscan shortcut         make (or refresh) a desktop shortcut for this copy of the scanner
    nrscan open             start the scanner in the background if it is not running, then open it in the browser
    nrscan open --restart   stop the running scanner first (after updating the code)
    nrscan stop             stop the scanner started on this computer

The shortcut runs ``nrscan open`` from the folder it was made in. Clicking it while the scanner is running only
opens the page. The scanner keeps running after the browser is closed, until ``nrscan stop`` or a restart of
the computer. Where the shortcut goes:

    macOS    ~/Applications/NR Stock Scanner.app (Spotlight and Launchpad find it) and a link on the Desktop
    Windows  "NR Stock Scanner" on the Desktop and in the Start menu (Windows search finds it)
    Linux    ~/.local/share/applications/nr-stock-scanner.desktop (the app launcher finds it) and the Desktop

The shortcut points at the folder it was made from: after moving or cloning the folder again, run
``nrscan shortcut`` there once more.
"""

from __future__ import annotations

import json
import os
import plistlib
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable, Optional

APP_NAME = "NR Stock Scanner"
BUNDLE_ID = "local.nrscanner.launcher"
LINUX_FILE = "nr-stock-scanner.desktop"
HOST, PORT = "127.0.0.1", 8000
START_SECONDS = 90.0                # a first start after an update can install packages first
LOG_LIMIT = 5_000_000               # bytes; the log is moved to server.log.old past this
ASSETS = Path(__file__).resolve().parent / "assets"
LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework"
              "/Support/lsregister")
HOSTED_SETTINGS = ("NRSCANNER_PASSCODE", "NRSCANNER_BACKUP_REPO", "NRSCANNER_BACKUP_TOKEN", "PORT")
MOVED_HELP = ("If the scanner's folder was moved or deleted, open the folder in a terminal and run: "
              "uv run nrscan shortcut")


class ShortcutError(RuntimeError):
    """The shortcut could not be made; the message says what to do."""


# ============================================================================================ the folder
def project_root() -> Path:
    """The folder this copy of the scanner lives in (the one holding pyproject.toml)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file() and (parent / "src" / "nrscanner").is_dir():
            return parent
    raise ShortcutError("This copy of the scanner was installed without its folder. Clone the repository and "
                        "run `uv sync` and `uv run nrscan shortcut` inside it.")


def find_uv() -> Optional[str]:
    """The uv program, also where an app started from the desktop would not look for it."""
    found = shutil.which("uv")
    if found:
        return str(Path(found).resolve())
    home = Path.home()
    for candidate in (home / ".local/bin/uv", home / ".cargo/bin/uv", Path("/opt/homebrew/bin/uv"),
                      Path("/usr/local/bin/uv"), home / ".local/bin/uv.exe", home / ".cargo/bin/uv.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


def venv_python(root: Path, windowless: bool = False) -> Path:
    """The project's own Python (made by ``uv sync``)."""
    if os.name == "nt":
        scripts = root / ".venv" / "Scripts"
        pythonw = scripts / "pythonw.exe"
        return pythonw if windowless and pythonw.is_file() else scripts / "python.exe"
    return root / ".venv" / "bin" / "python"


def launcher_command(root: Path, uv: Optional[str] = None) -> list[str]:
    """What the shortcut runs. Through uv when it is installed, so that the scanner's packages are brought up to
    date after the code is updated; otherwise the project's Python directly."""
    if uv:
        return [uv, "run", "--project", str(root), "nrscan", "open"]
    python = venv_python(root)
    if not python.is_file():
        raise ShortcutError(f"The scanner is not installed in {root} yet. Run `uv sync` in that folder first.")
    return [str(python), "-m", "nrscanner", "open"]


# ============================================================================================ open / stop
def health(port: int = PORT, timeout: float = 2.0) -> Optional[dict]:
    """The running scanner's health answer, or None when nothing answers like the scanner on ``port``."""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/health", timeout=timeout) as response:
            body = json.loads(response.read() or b"{}")
    except Exception:  # noqa: BLE001 - anything but a scanner's answer means "not running"
        return None
    return body if isinstance(body, dict) and body.get("status") == "ok" else None


def running(port: int = PORT) -> bool:
    return health(port) is not None


def port_taken(port: int = PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        return probe.connect_ex((HOST, port)) == 0


def wait_until(condition: Callable[[], bool], seconds: float, step: float = 0.5) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(step)
    return condition()


def data_home() -> Path:
    from nrscanner.trust.ledger import default_home
    return default_home()


def log_path() -> Path:
    return data_home() / "server.log"


def start_server(port: int = PORT) -> subprocess.Popen:
    """Start ``nrscan serve`` in the background, detached from this process, writing to the log."""
    home = data_home()
    home.mkdir(parents=True, exist_ok=True)
    log = log_path()
    if log.is_file() and log.stat().st_size > LOG_LIMIT:
        log.replace(log.with_name(log.name + ".old"))
    env = {k: v for k, v in os.environ.items() if k not in HOSTED_SETTINGS}   # this is the copy on your computer
    env["PYTHONUNBUFFERED"] = "1"
    python = Path(sys.executable)
    if os.name == "nt" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")                              # no console window
    options: dict = {"stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT, "cwd": str(home), "env": env,
                     "close_fds": True}
    if os.name == "nt":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True                                   # outlives the shortcut and the terminal
    with open(log, "ab") as out:
        out.write(f"---- started by `nrscan open`, {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())
        out.flush()
        return subprocess.Popen([str(python), "-m", "nrscanner", "serve", "--port", str(port)], stdout=out, **options)


def open_scanner(*, port: int = PORT, browser: bool = True, restart: bool = False,
                 start_seconds: float = START_SECONDS) -> int:
    """Make sure the scanner is running on this computer, then open it. Returns an exit code."""
    url = f"http://localhost:{port}/"
    if restart and running(port) and stop_scanner(port=port, quiet=True) != 0:
        return 1
    if not running(port):
        if port_taken(port):                           # something holds the port: perhaps the scanner, still starting
            if not wait_until(lambda: running(port), 20.0):
                tell(f"Another program is using port {port}, so the scanner cannot start. Quit that program and "
                     "try again.")
                return 1
        else:
            notify("Starting the scanner. The page opens in a few seconds.")
            process = start_server(port)
            wait_until(lambda: running(port) or process.poll() is not None, start_seconds)
            if not running(port):
                tell(f"The scanner did not start. What it printed is in {log_path()}.")
                return 1
    if browser and not os.environ.get("NRSCAN_NO_BROWSER"):
        webbrowser.open(url)
    print(f"{APP_NAME} is running at {url}")
    return 0


def _looks_like_scanner(pid: int) -> bool:
    """Whether process ``pid`` is a Python running this scanner (a guard before stopping it)."""
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                 text=True, timeout=10).stdout.lower()
        except (OSError, subprocess.SubprocessError):
            return False
        return "python" in out
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "nrscan" in out


def stop_scanner(*, port: int = PORT, quiet: bool = False) -> int:
    """Stop the scanner running on this computer. Returns an exit code."""
    answer = health(port)
    if answer is None:
        if not quiet:
            print("The scanner is not running.")
        return 0
    pid = answer.get("pid")
    if not isinstance(pid, int) or not _looks_like_scanner(pid):
        print(f"The scanner on port {port} did not say which process it is, so it was left running. If it was "
              "started in a terminal, press Ctrl+C there.", file=sys.stderr)
        return 1
    os.kill(pid, signal.SIGTERM)
    if not wait_until(lambda: not running(port), 15.0):
        print(f"The scanner (process {pid}) did not stop within 15 seconds.", file=sys.stderr)
        return 1
    if not quiet:
        print("The scanner has stopped.")
    return 0


# ============================================================================================ messages
def _applescript_text(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def tell(message: str) -> None:
    """A message the person sees even when the scanner was started from the desktop (no terminal)."""
    print(message, file=sys.stderr)
    try:
        if sys.platform == "darwin":
            subprocess.run(["osascript", "-e", f"display dialog {_applescript_text(message)} with title "
                            f"{_applescript_text(APP_NAME)} buttons {{\"OK\"}} default button 1 with icon caution"],
                           capture_output=True, timeout=600)
        elif os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, 0x30)       # type: ignore[attr-defined]
        elif shutil.which("zenity"):
            subprocess.run(["zenity", "--warning", f"--title={APP_NAME}", f"--text={message}"], capture_output=True,
                           timeout=600)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", APP_NAME, message], capture_output=True, timeout=10)
    except Exception:  # noqa: BLE001 - the message was printed; a missing dialog must not hide the real problem
        pass


def notify(message: str) -> None:
    """A small notice that goes away by itself (macOS and Linux)."""
    try:
        if sys.platform == "darwin":
            subprocess.run(["osascript", "-e", f"display notification {_applescript_text(message)} with title "
                            f"{_applescript_text(APP_NAME)}"], capture_output=True, timeout=10)
        elif os.name != "nt" and shutil.which("notify-send"):
            subprocess.run(["notify-send", APP_NAME, message], capture_output=True, timeout=10)
    except Exception:  # noqa: BLE001
        pass


# ============================================================================================ shortcuts
def make_shortcut(root: Optional[Path] = None) -> list[Path]:
    """Make the shortcut for this computer's system. Returns what was made."""
    root = root or project_root()
    if sys.platform == "darwin":
        return mac_shortcut(root)
    if os.name == "nt":
        return windows_shortcut(root)
    return linux_shortcut(root)


# ---- macOS
def mac_applescript(command: list[str]) -> str:
    """The app's script: run ``nrscan open``; if even that cannot run (the folder moved), say what to do.
    ``nrscan open`` shows its own message and exits 1 when the scanner itself fails to start."""
    return "\n".join([
        "on run",
        "\ttry",
        f"\t\tdo shell script {_applescript_text(shlex.join(command))}",
        "\ton error errText number errNum",
        "\t\tif errNum is not 1 then",
        f"\t\t\tdisplay dialog {_applescript_text(APP_NAME + ' could not start.')} & return & return & errText & "
        f"return & return & {_applescript_text(MOVED_HELP)} with title {_applescript_text(APP_NAME)} "
        "buttons {\"OK\"} default button 1 with icon caution",
        "\t\tend if",
        "\tend try",
        "end run",
    ])


def _bundle_id(app: Path) -> Optional[str]:
    try:
        with open(app / "Contents" / "Info.plist", "rb") as handle:
            return plistlib.load(handle).get("CFBundleIdentifier")
    except (OSError, plistlib.InvalidFileException):
        return None


def mac_shortcut(root: Path, *, apps: Optional[Path] = None, desktop: Optional[Path] = None,
                 uv: Optional[str] = "find", register: bool = True) -> list[Path]:
    """~/Applications/NR Stock Scanner.app (an AppleScript app, so macOS runs it like any other) and a link to
    it on the Desktop. A hand-made app with a shell script inside is refused by recent macOS versions."""
    if shutil.which("osacompile") is None:
        raise ShortcutError("osacompile, part of every Mac, was not found.")
    apps = apps or Path.home() / "Applications"
    desktop = desktop or Path.home() / "Desktop"
    app = apps / f"{APP_NAME}.app"
    if app.exists() or app.is_symlink():
        if app.is_symlink() or _bundle_id(app) != BUNDLE_ID:
            raise ShortcutError(f"{app} already exists and is not this scanner's shortcut. Move it away first.")
        shutil.rmtree(app)
    apps.mkdir(parents=True, exist_ok=True)
    command = launcher_command(root, find_uv() if uv == "find" else uv)
    with tempfile.TemporaryDirectory() as scratch:
        script = Path(scratch) / "launch.applescript"
        script.write_text(mac_applescript(command), encoding="utf-8")
        built = subprocess.run(["osacompile", "-o", str(app), str(script)], capture_output=True, text=True)
    if built.returncode != 0:
        raise ShortcutError(f"macOS could not build the app: {built.stderr.strip()}")
    resources = app / "Contents" / "Resources"
    shutil.copyfile(ASSETS / "app-icon.icns", resources / "applet.icns")
    (resources / "Assets.car").unlink(missing_ok=True)              # it would take the place of the icon above
    info = app / "Contents" / "Info.plist"
    with open(info, "rb") as handle:
        plist = plistlib.load(handle)
    plist.pop("CFBundleIconName", None)
    plist.update(CFBundleIdentifier=BUNDLE_ID, CFBundleName=APP_NAME, CFBundleDisplayName=APP_NAME,
                 CFBundleIconFile="applet", LSUIElement=True)          # no Dock icon: it opens the browser and ends
    with open(info, "wb") as handle:
        plistlib.dump(plist, handle)
    if shutil.which("codesign"):                                       # changed after osacompile signed it
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], capture_output=True)
    if register and Path(LSREGISTER).is_file():
        subprocess.run([LSREGISTER, "-f", str(app)], capture_output=True)
    made = [app]
    link = desktop / f"{APP_NAME}.app"
    if desktop.is_dir():
        if link.is_symlink():
            link.unlink()
        if not link.exists():
            link.symlink_to(app)
            made.append(link)
    return made


# ---- Linux
def _desktop_quote(arg: str) -> str:
    """One argument of an Exec= line. Freedesktop rules: an argument with spaces or special characters goes in
    double quotes with \\ " ` $ escaped; every backslash is then doubled again (the file's own string rule);
    a literal % is written %%."""
    if arg and all(c.isalnum() or c in "-_./:=+@," for c in arg):
        return arg
    escaped = "".join("\\" + c if c in '\\"`$' else c for c in arg)
    return f'"{escaped}"'.replace("\\", "\\\\").replace("%", "%%")


def linux_entry(command: list[str], icon: Path) -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        f"Name={APP_NAME}",
        "Comment=Start the stock scanner and open it in the browser",
        "Exec=" + " ".join(_desktop_quote(arg) for arg in command),
        f"Icon={icon}",
        "Terminal=false",
        "Categories=Office;Finance;",
        "",
    ])


def _linux_desktop_dir() -> Path:
    try:
        found = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=10).stdout.strip()
        if found:
            return Path(found)
    except (OSError, subprocess.SubprocessError):
        pass
    return Path.home() / "Desktop"


def linux_shortcut(root: Path, *, applications: Optional[Path] = None, desktop: Optional[Path] = None,
                   uv: Optional[str] = "find") -> list[Path]:
    applications = applications or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications"
    desktop = desktop or _linux_desktop_dir()
    entry = linux_entry(launcher_command(root, find_uv() if uv == "find" else uv), ASSETS / "app-icon.png")
    made = []
    applications.mkdir(parents=True, exist_ok=True)
    for folder in (applications, desktop):
        if folder is desktop and not folder.is_dir():
            continue
        target = folder / LINUX_FILE
        target.write_text(entry, encoding="utf-8")
        target.chmod(0o755)
        made.append(target)
    if desktop.is_dir() and shutil.which("gio"):                       # GNOME: allow launching without asking
        subprocess.run(["gio", "set", str(desktop / LINUX_FILE), "metadata::trusted", "true"], capture_output=True)
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(applications)], capture_output=True)
    return made


# ---- Windows
def _ps(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def windows_script(target: Path, arguments: str, working_dir: Path, icon: Path) -> str:
    """PowerShell that puts the shortcut on the Desktop and in the Start menu and prints where."""
    return "\n".join([
        "$shell = New-Object -ComObject WScript.Shell",
        "foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {",
        f"  $link = $shell.CreateShortcut((Join-Path $dir {_ps(APP_NAME + '.lnk')}))",
        f"  $link.TargetPath = {_ps(str(target))}",
        f"  $link.Arguments = {_ps(arguments)}",
        f"  $link.WorkingDirectory = {_ps(str(working_dir))}",
        f"  $link.IconLocation = {_ps(str(icon))}",
        "  $link.Description = 'Start the stock scanner and open it in the browser'",
        "  $link.Save()",
        "  Write-Output $link.FullName",
        "}",
    ])


def windows_shortcut(root: Path) -> list[Path]:
    """The project's windowless Python runs ``nrscanner open``, so no console window flashes up. After updating
    the code, run ``uv sync`` (the shortcut does not)."""
    python = venv_python(root, windowless=True)
    if not python.is_file():
        raise ShortcutError(f"The scanner is not installed in {root} yet. Run `uv sync` in that folder first.")
    script = windows_script(python, "-m nrscanner open", root, ASSETS / "app-icon.ico")
    done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                          capture_output=True, text=True)
    if done.returncode != 0:
        raise ShortcutError(f"Windows could not make the shortcut: {done.stderr.strip()}")
    return [Path(line.strip()) for line in done.stdout.splitlines() if line.strip()]


def describe(made: list[Path]) -> str:
    """What was made and how to use it, for the terminal."""
    lines = ["Made:"] + [f"  {path}" for path in made]
    if sys.platform == "darwin":
        lines.append(f"Open it: double-click '{APP_NAME}' on your Desktop, or press Cmd+Space and type 'NR Stock'.")
    elif os.name == "nt":
        lines.append(f"Open it: double-click '{APP_NAME}' on your Desktop, or search for it in the Start menu.")
    else:
        lines.append(f"Open it: double-click '{APP_NAME}' on your Desktop, or search for it in your app launcher.")
    lines.append("It starts the scanner if it is not running and opens it in your browser.")
    return "\n".join(lines)
