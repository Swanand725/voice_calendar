"""Start the scheduler and widget automatically when you log in to Windows.

    python -m app.startup install    add shortcuts to your Startup folder
    python -m app.startup start      start them now, without waiting for a restart
    python -m app.startup status     show whether they are installed and running
    python -m app.startup remove     take the shortcuts out again

Both run hidden (pythonw), so check data/scheduler.log and data/widget.log for details.
"""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import scheduler, singleton

ROOT = Path(__file__).resolve().parent.parent
SHORTCUT_NAME = "ATLAS scheduler.lnk"
WIDGET_SHORTCUT_NAME = "ATLAS widget.lnk"
NO_WINDOW = 0x08000000 | 0x00000008          # CREATE_NO_WINDOW | DETACHED_PROCESS

APPS = (
    ("scheduler", SHORTCUT_NAME, "-m app.scheduler", singleton.SCHEDULER_PORT,
     "A.T.L.A.S. reminder scheduler"),
    ("widget", WIDGET_SHORTCUT_NAME, "-m app.widget", singleton.WIDGET_PORT,
     "A.T.L.A.S. corner widget"),
)


def startup_folder() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def pythonw() -> Path:
    """The windowless Python next to the one running this, so no console window appears."""
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return windowless if windowless.exists() else exe


def shortcut_script(link, target, args, workdir,
                    description: str = "A.T.L.A.S. reminder scheduler") -> str:
    q = lambda s: "'" + str(s).replace("'", "''") + "'"
    return ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut(" + q(link) + "); "
            "$s.TargetPath = " + q(target) + "; $s.Arguments = " + q(args) + "; "
            "$s.WorkingDirectory = " + q(workdir) + "; $s.WindowStyle = 7; "
            "$s.Description = " + q(description) + "; $s.Save()")


def _windows_only():
    if os.name != "nt":
        raise SystemExit("This helper is for Windows. On other systems, start 'python -m app.scheduler' yourself.")


def _is_running(port: int) -> bool:
    probe = singleton.acquire(port)
    if probe is None:
        return True
    probe.close()
    return False


def install() -> None:
    _windows_only()
    for name, shortcut_name, args, _port, description in APPS:
        link = startup_folder() / shortcut_name
        script = shortcut_script(link, pythonw(), args, ROOT, description)
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
        print(f"Installed ({name}): {link}")
    print("Both will start the next time you log in. Run 'python -m app.startup start' to start them now.")


def start() -> None:
    _windows_only()
    for name, _shortcut_name, args, port, _description in APPS:
        if _is_running(port):
            print(f"The {name} is already running.")
            continue
        subprocess.Popen([str(pythonw()), *args.split()], cwd=ROOT, creationflags=NO_WINDOW,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"Started the {name} in the background.")


def status() -> None:
    for name, shortcut_name, _args, port, _description in APPS:
        running = _is_running(port)
        installed = os.name == "nt" and (startup_folder() / shortcut_name).exists()
        print(f"[{name}]")
        print(f"  Starts at login: {'yes' if installed else 'no'}")
        print(f"  Running now:     {'yes' if running else 'no'}")
        if name == "scheduler":
            last = scheduler._load_last_seen()
            if last:
                minutes = (datetime.now() - last).total_seconds() / 60
                print(f"  Last check:      {last:%H:%M:%S} ({minutes:.0f} minute(s) ago)")
                if running and minutes > 3:
                    print("  WARNING: it is running but has not checked for a while. It may be stuck; "
                          "see data/scheduler.log, then restart it.")


def remove() -> None:
    _windows_only()
    for name, shortcut_name, _args, _port, _description in APPS:
        link = startup_folder() / shortcut_name
        if link.exists():
            link.unlink()
            print(f"Removed the {name} startup shortcut.")
        else:
            print(f"There was no {name} startup shortcut.")


if __name__ == "__main__":
    commands = {"install": install, "start": start, "status": status, "remove": remove}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        raise SystemExit(__doc__)
    commands[sys.argv[1]]()