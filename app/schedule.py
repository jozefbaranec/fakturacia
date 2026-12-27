"""Check for received invoices (app/check.py) started by the scheduler of the system also when the application
is closed: launchd on macOS, Task Scheduler on Windows, a systemd user timer on Linux.

There is one task for the user, not for every copy of the application, just like the icon. A copy left behind
after an update would otherwise keep taking invoices over from the postman into its own old data.
The definition of the task is a file, which also tells which copy it belongs to. Standard library only,
scripts/install_launcher.py uses it too."""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
HOURS = range(1, 24, 4)
MINUTE = 23  # not the full hour, when everybody asks
LABEL = "sk.fakturacia.kontrola"
UNIT = "fakturacia-kontrola"
TASK = "Fakturacia-kontrola"
DESCRIPTION = "Fakturácia: kontrola prijatých faktúr"
TIMEOUT = 30


class ScheduleError(Exception):
    pass


@dataclass(frozen=True)
class Copy:
    """Copy of the application with its data."""
    root: Path
    data: Path


def this_copy(data: Path) -> Copy:
    return Copy(ROOT, data.resolve())


def supported() -> bool:
    return sys.platform in ("darwin", "win32") or shutil.which("systemctl") is not None


def _file() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "Fakturacia" / "kontrola.xml"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / f"{UNIT}.service"


def owner() -> Copy | None:
    """The copy checked in the background, None when there is no task."""
    try:
        content = _file().read_bytes()
        if sys.platform == "darwin":
            return _owner_macos(content)
        return _owner_windows(content) if sys.platform == "win32" else _owner_linux(content)
    except (OSError, ValueError, KeyError, IndexError, TypeError, ElementTree.ParseError, plistlib.InvalidFileException):
        return None


def enable(copy: Copy) -> None:
    """Also takes the task over from another copy."""
    python = _python()
    if not python.is_file():
        raise ScheduleError("Nenašiel sa Python tejto kópie. Spusti znova inštaláciu.")
    path = _file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            _enable_macos(path, python, copy)
        elif sys.platform == "win32":
            _enable_windows(path, python, copy)
        else:
            _enable_linux(path, python, copy)
    except (OSError, ScheduleError) as exc:
        try:
            disable()
        except ScheduleError:
            pass
        raise ScheduleError(f"Kontrolu na pozadí sa nepodarilo zapnúť. ({exc})") from exc


def disable() -> None:
    path = _file()
    if not path.exists():
        return
    try:
        if sys.platform == "darwin":
            _run("launchctl", "bootout", f"{_domain()}/{LABEL}", check=False)  # may be off already
        elif sys.platform == "win32":
            if _run("schtasks", "/Delete", "/TN", TASK, "/F", check=False) and \
                    _run("schtasks", "/Query", "/TN", TASK, check=False) == 0:
                raise ScheduleError("Kontrolu na pozadí sa nepodarilo vypnúť. Odstráň ju v Plánovači úloh.")
        else:
            _run("systemctl", "--user", "disable", "--now", f"{UNIT}.timer", check=False)
            path.with_suffix(".timer").unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        if sys.platform not in ("darwin", "win32"):
            _run("systemctl", "--user", "daemon-reload", check=False)
    except OSError as exc:
        raise ScheduleError(f"Kontrolu na pozadí sa nepodarilo vypnúť. ({exc})") from exc


def _python() -> Path:
    """Not `uv run`: it could change the libraries while an update does the same."""
    return Path(sys.prefix) / (Path("Scripts") / "pythonw.exe" if sys.platform == "win32" else Path("bin") / "python")


def _arguments(copy: Copy) -> list[str]:
    return ["-m", "app.check", "--data", str(copy.data)]


def _run(*command: str, check: bool = True) -> int:
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                                timeout=TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise ScheduleError(f"{command[0]} neodpovedá") from exc
    if check and result.returncode:
        output = (result.stderr or result.stdout).strip().splitlines()
        raise ScheduleError(output[-1] if output else f"{command[0]} skončil s kódom {result.returncode}")
    return result.returncode


# ---------- macOS ----------

def _domain() -> str:
    return f"gui/{os.getuid()}"


def macos_agent(python: Path, copy: Copy) -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(python), *_arguments(copy)],
        "WorkingDirectory": str(copy.root),
        "RunAtLoad": True,  # after logging in
        # unlike StartInterval it catches up after sleep
        "StartCalendarInterval": [{"Hour": hour, "Minute": MINUTE} for hour in HOURS],
        "ProcessType": "Background",
    })


def _owner_macos(content: bytes) -> Copy:
    agent = plistlib.loads(content)
    return Copy(Path(agent["WorkingDirectory"]), Path(agent["ProgramArguments"][-1]))


def _enable_macos(path: Path, python: Path, copy: Copy) -> None:
    _run("launchctl", "bootout", f"{_domain()}/{LABEL}", check=False)
    path.write_bytes(macos_agent(python, copy))
    for attempt in range(10):  # the previous one may still be ending
        if _run("launchctl", "bootstrap", _domain(), str(path), check=attempt == 9) == 0:
            return
        time.sleep(0.5)


# ---------- Windows ----------

def windows_task(python: Path, copy: Copy, user: str) -> str:
    """No trigger at logon, that one needs an administrator. A missed run is started when the computer is on again."""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(DESCRIPTION)}</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <Repetition><Interval>PT4H</Interval><Duration>P1D</Duration><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>2026-01-01T{HOURS[0]:02}:{MINUTE}:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT30M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(python))}</Command>
      <Arguments>{escape(subprocess.list2cmdline(_arguments(copy)))}</Arguments>
      <WorkingDirectory>{escape(str(copy.root))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _owner_windows(content: bytes) -> Copy:
    task = ElementTree.fromstring(content)
    space = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    data = task.findtext(".//t:Arguments", "", space).split("--data ", 1)[1].strip('"')
    return Copy(Path(task.findtext(".//t:WorkingDirectory", "", space)), Path(data))


def _enable_windows(path: Path, python: Path, copy: Copy) -> None:
    user = f"{os.environ['USERDOMAIN']}\\{os.environ['USERNAME']}"
    path.write_text(windows_task(python, copy, user), encoding="utf-16")
    _run("schtasks", "/Create", "/TN", TASK, "/XML", str(path), "/F")


# ---------- Linux ----------

def _systemd_quote(text: str) -> str:
    return '"' + re.sub(r'([\\"])', r"\\\1", text).replace("%", "%%").replace("$", "$$") + '"'


def linux_service(python: Path, copy: Copy) -> str:
    command = " ".join(map(_systemd_quote, [str(python), *_arguments(copy)]))
    root = str(copy.root).replace("%", "%%")
    return (f"[Unit]\nDescription={DESCRIPTION}\n\n"
            f"[Service]\nType=oneshot\nWorkingDirectory={root}\nExecStart={command}\n")


def linux_timer() -> str:
    return (f"[Unit]\nDescription={DESCRIPTION}\n\n"
            f"[Timer]\nOnCalendar=*-*-* {','.join(f'{h:02}' for h in HOURS)}:{MINUTE}:00\nPersistent=true\n\n"
            "[Install]\nWantedBy=timers.target\n")


def _owner_linux(content: bytes) -> Copy:
    text = content.decode()
    root = re.search(r"^WorkingDirectory=(.*)$", text, re.M)[1].replace("%%", "%")
    data = re.search(r'"--data" "(.*)"$', text, re.M)[1].replace("$$", "$").replace("%%", "%")
    return Copy(Path(root), Path(re.sub(r"\\(.)", r"\1", data)))


def _enable_linux(path: Path, python: Path, copy: Copy) -> None:
    path.write_text(linux_service(python, copy), encoding="utf-8")
    path.with_suffix(".timer").write_text(linux_timer(), encoding="utf-8")
    _run("systemctl", "--user", "daemon-reload")
    _run("systemctl", "--user", "enable", "--now", f"{UNIT}.timer")
