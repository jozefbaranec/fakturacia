"""Vytvorí ikonu, ktorá spustí túto kópiu aplikácie bez terminálu.

    uv run python scripts/install_launcher.py
    uv run python scripts/install_launcher.py --port 9000
    uv run python scripts/install_launcher.py --uninstall

macOS:   ~/Applications/Fakturácia.app
Windows: odkaz v ponuke Štart a na ploche
Linux:   položka v menu aplikácií a na ploche

Port sa zapamätá v data/launcher-port.txt, ďalšie spustenie bez --port ho zachová.
Po presunutí priečinka s aplikáciou spusti skript znova.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image

NAME = "Fakturácia"
COMMENT = "Vystavovanie faktúr"
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from app import schedule  # noqa: E402
ICON = REPO / "app" / "static" / "icon.png"
LOG = REPO / "data" / "fakturacia.log"
PORT_FILE = REPO / "data" / "launcher-port.txt"
DEFAULT_PORT = 8765
APP_ARGS = ["-m", "app", "--auto-exit", "--log-file", str(LOG)]


def parse_port(text: str) -> int:
    text = text.strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 5 and 1 <= int(text) <= 65535):
        raise argparse.ArgumentTypeError(f"neplatný port „{text}“, zadaj číslo od 1 do 65535")
    return int(text)


def saved_port() -> int:
    """Port chosen by an earlier installation."""
    try:
        return parse_port(PORT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, argparse.ArgumentTypeError):
        return DEFAULT_PORT


def app_args(port: int) -> list[str]:
    return [*APP_ARGS, "--port", str(port)]


def find_uv(name: str = "uv") -> str:
    """Absolute path: desktop environments do not read the PATH of the shell."""
    found = shutil.which(name)
    if not found and os.environ.get("UV"):  # set by `uv run`
        candidate = Path(os.environ["UV"]).with_stem(name)
        found = str(candidate) if candidate.exists() else None
    if not found:
        sys.exit(f"Program {name} sa nenašiel. Nainštaluj uv podľa README a skús to znova.")
    return os.path.abspath(found)


def _belongs_here(launcher: Path, marker: str) -> bool:
    """Leave alone the icon of another copy of the app."""
    if not launcher.is_file():
        return False
    if marker in launcher.read_text(encoding="utf-8"):
        return True
    print(f"Ikona patrí inej kópii aplikácie, nechávam ju: {launcher}")
    return False


# ---------- macOS ----------

# A stay-open applet: the Dock shows it as running while the server runs. %d is the port.
_APPLET = """
property serverPid : ""

on startServer()
    set starter to POSIX path of (path to me) & "Contents/Resources/start.sh"
    set serverPid to do shell script "/bin/sh " & quoted form of starter
end startServer

on isRunning()
    if serverPid is "" then return false
    try
        do shell script "kill -0 " & serverPid
        return true
    on error
        return false
    end try
end isRunning

on run
    startServer()
end run

on reopen
    if isRunning() then
        open location "http://127.0.0.1:%d"
    else
        startServer()
    end if
end reopen

on idle
    if not isRunning() then quit
    return 2
end idle

on quit
    if isRunning() then
        try
            do shell script "pkill -TERM -P " & serverPid
        end try
    end if
    set serverPid to ""
    continue quit
end quit
"""


def macos_script(uv: str, port: int) -> str:
    """Starts the server in the background and prints the process id to watch."""
    command = shlex.join([uv, "run", "--no-dev", "--directory", str(REPO), "python", *app_args(port)])
    log = shlex.quote(str(LOG))
    alert = shlex.quote(
        'on run argv\n'
        f'display alert "{NAME} sa neočakávane ukončila" message "Podrobnosti sú v súbore " & item 1 of argv\n'
        'end run'
    )
    return f"""#!/bin/sh
# Vytvorené cez scripts/install_launcher.py
mkdir -p {shlex.quote(str(LOG.parent))}
(
  {command}
  case $? in
    0|130|143) ;;  # ended by itself or by the user
    *) osascript -e {alert} {log} ;;
  esac
) </dev/null >>{log} 2>&1 &
echo $!
"""


def install_macos(uv: str, folder: Path, port: int) -> list[Path]:
    bundle = folder / f"{NAME}.app"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(bundle, ignore_errors=True)
    subprocess.run(["osacompile", "-s", "-o", str(bundle), "-e", _APPLET % port],
                   check=True, capture_output=True)

    resources = bundle / "Contents" / "Resources"
    (resources / "start.sh").write_text(macos_script(uv, port), encoding="utf-8")
    with Image.open(ICON) as icon:
        icon.save(resources / "icon.icns")
    plist = bundle / "Contents" / "Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info.pop("CFBundleIconName", None)  # the default applet icon would win over the file
    info.update({
        "CFBundleName": NAME,
        "CFBundleIdentifier": "sk.fakturacia.launcher",
        "CFBundleIconFile": "icon",
        "CFBundleShortVersionString": "1.1",
    })
    plist.write_bytes(plistlib.dumps(info))
    # the changes above break the signature made by osacompile
    subprocess.run(["codesign", "--force", "--sign", "-", str(bundle)], check=True, stderr=subprocess.DEVNULL)
    return [bundle]


def uninstall_macos(folder: Path) -> list[Path]:
    bundle = folder / f"{NAME}.app"
    script = bundle / "Contents" / "Resources" / "start.sh"
    if not script.exists():
        script = bundle / "Contents" / "MacOS" / "fakturacia"  # icons created by version 1.0
    if not _belongs_here(script, f"--directory {shlex.quote(str(REPO))} python"):
        return []
    shutil.rmtree(bundle)
    return [bundle]


# ---------- Linux ----------

def _exec_quote(arg: str) -> str:
    """Quoting of the Exec key, including the general escaping of string values."""
    for char in '\\"`$':
        arg = arg.replace(char, "\\" + char)
    return '"' + arg.replace("\\", "\\\\").replace("%", "%%") + '"'


def desktop_entry(uv: str, port: int) -> str:
    command = [uv, "run", "--no-dev", "--directory", str(REPO), "python", *app_args(port), "--window"]
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        f"Name={NAME}",
        f"Comment={COMMENT}",
        "Exec=" + " ".join(_exec_quote(arg) for arg in command),
        "Icon=" + str(ICON).replace("\\", "\\\\"),
        "Terminal=false",
        "StartupWMClass=Fakturacia",  # app/window.py
        "Categories=Office;Finance;",
        "",
    ])


def install_linux(uv: str, folder: Path, port: int) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "fakturacia.desktop"
    path.write_text(desktop_entry(uv, port), encoding="utf-8")
    return [path]


def desktop_folder() -> Path | None:
    """The name depends on the language. None when there is no desktop."""
    try:
        found = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True).stdout.strip()
    except OSError:
        found = ""
    folder = Path(found or Path.home() / "Desktop")
    # a disabled desktop is set to the home folder
    return folder if folder.is_dir() and folder != Path.home() else None


def desktop_linux(uv: str, desktop: Path, port: int) -> list[Path]:
    path = desktop / "fakturacia.desktop"
    if os.path.lexists(path) and not (
            path.is_file() and "StartupWMClass=Fakturacia" in path.read_text(encoding="utf-8", errors="replace")):
        print(f"Na ploche už je iný súbor s týmto názvom, nechávam ho: {path}")
        return []
    install_linux(uv, desktop, port)
    path.chmod(0o755)  # desktops do not start other files
    try:  # GNOME also wants the file marked as trusted
        subprocess.run(["gio", "set", str(path), "metadata::trusted", "true"], capture_output=True)
    except OSError:
        pass
    return [path]


def uninstall_linux(folder: Path) -> list[Path]:
    path = folder / "fakturacia.desktop"
    if not _belongs_here(path, f'"--directory" {_exec_quote(str(REPO))} "python"'):
        return []
    path.unlink()
    return [path]


# ---------- Windows ----------

# Values come through the environment, so no path has to be quoted for PowerShell.
_SHORTCUTS = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
foreach ($folder in 'Programs', 'Desktop') {
    try {
        $path = Join-Path ([Environment]::GetFolderPath($folder)) 'Fakturacia.lnk'
        $link = $shell.CreateShortcut($path)
        $link.TargetPath = $env:LAUNCHER_TARGET
        $link.Arguments = $env:LAUNCHER_ARGUMENTS
        $link.WorkingDirectory = $env:LAUNCHER_REPO
        $link.IconLocation = $env:LAUNCHER_ICON
        $link.Save()
        Write-Output $path
    } catch {
        if ($folder -eq 'Programs') { throw }  # the desktop is optional
    }
}
"""

_REMOVE_SHORTCUTS = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
foreach ($folder in 'Programs', 'Desktop') {
    $path = Join-Path ([Environment]::GetFolderPath($folder)) 'Fakturacia.lnk'
    if ((Test-Path -LiteralPath $path) -and $shell.CreateShortcut($path).WorkingDirectory -eq $env:LAUNCHER_REPO) {
        Remove-Item -LiteralPath $path
        Write-Output $path
    }
}
"""


def _powershell(script: str, **env: str) -> list[Path]:
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "LAUNCHER_REPO": str(REPO), **env},
        check=True, stdout=subprocess.PIPE, text=True,
    )
    return [Path(line) for line in result.stdout.splitlines() if line.strip()]


def windows_arguments(port: int) -> str:
    return subprocess.list2cmdline(
        ["run", "--no-dev", "--directory", str(REPO), "pythonw", *app_args(port), "--window"])


def install_windows(uvw: str, port: int) -> list[Path]:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    ico = LOG.parent / "fakturacia.ico"
    with Image.open(ICON) as icon:
        icon.save(ico, sizes=[(s, s) for s in (16, 32, 48, 256)])
    return _powershell(_SHORTCUTS, LAUNCHER_TARGET=uvw, LAUNCHER_ARGUMENTS=windows_arguments(port),
                       LAUNCHER_ICON=str(ico))


def uninstall_windows() -> list[Path]:
    return _powershell(_REMOVE_SHORTCUTS)


def add_to_desktop(uv: str, port: int) -> list[Path]:
    """The icon on the desktop is optional, the installation goes on without it."""
    try:
        desktop = desktop_folder()
        return desktop_linux(uv, desktop, port) if desktop else []
    except OSError as exc:
        print(f"Skratku na ploche sa nepodarilo vytvoriť: {exc}")
        return []


def remove_from_desktop() -> list[Path]:
    try:
        desktop = desktop_folder()
        return uninstall_linux(desktop) if desktop else []
    except OSError as exc:
        print(f"Skratku na ploche sa nepodarilo odstrániť, zmaž ju ručne: {exc}")
        return []


def move_background_check() -> None:
    """The check for received invoices follows the icon, otherwise the old copy would keep taking them over."""
    owner = schedule.owner()
    if not owner:
        return
    try:
        schedule.enable(owner if owner.root == REPO else schedule.Copy(REPO, REPO / "data"))
        print("Kontrola prijatých faktúr na pozadí používa túto kópiu.")
    except schedule.ScheduleError as exc:
        print(f"{exc} Zapni ju znova v Nastaveniach.")


def remove_background_check() -> None:
    owner = schedule.owner()
    if not owner or owner.root != REPO:
        return
    try:
        schedule.disable()
        print("Kontrola prijatých faktúr na pozadí je vypnutá.")
    except schedule.ScheduleError as exc:
        print(exc)


def instructions(system: str, port: int, on_desktop: bool) -> str:
    """The last thing the installation prints."""
    name = "Fakturacia" if system == "win32" else NAME
    place = {"darwin": "vo Finderi v priečinku Applications v domovskom priečinku",
             "win32": "v ponuke Štart"}.get(system, "v menu aplikácií")
    if on_desktop:
        start = f"dvakrát klikni na ikonu {name} na ploche. Nájdeš ju aj {place}."
    else:
        start = f"otvor aplikáciu {name}, nájdeš ju {place}."
    stop = "v Docku zvoľ Ukončiť" if system == "darwin" else f"v okne {NAME} na paneli úloh klikni na Ukončiť"
    return f"""
==> Hotovo
Spustenie:  {start}
            Aplikácia sa otvorí v prehliadači.
Adresa:     http://127.0.0.1:{port} (funguje, iba kým aplikácia beží)
Ukončenie:  zavri všetky jej stránky a do pol minúty sa ukončí sama. Hneď: {stop}.

Tento priečinok nepresúvaj ani nemaž, sú v ňom aj tvoje faktúry: {REPO}"""


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Vytvorí alebo odstráni ikonu aplikácie.")
    parser.add_argument("--uninstall", action="store_true", help="odstrániť ikonu, dáta ostanú")
    parser.add_argument("--port", type=parse_port,
                        help=f"port aplikácie, inak naposledy zvolený alebo {DEFAULT_PORT}")
    args = parser.parse_args(argv)
    applications = Path.home() / "Applications"
    if sys.platform not in ("darwin", "win32"):
        applications = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications"

    if args.uninstall:
        if sys.platform == "darwin":
            removed = uninstall_macos(applications)
        elif sys.platform == "win32":
            removed = uninstall_windows()
        else:
            removed = uninstall_linux(applications) + remove_from_desktop()
        for path in removed:
            print("Odstránené:", path)
        if not removed:
            print("Žiadna ikona tejto kópie aplikácie sa nenašla.")
        elif sys.platform == "darwin":
            print("Ak je ikona aj v Docku, potiahni ju von.")
        remove_background_check()
        print(f"Faktúry a nastavenia ostali v priečinku {REPO}. Ak ho zmažeš, prídeš aj o ne.")
        return

    port = args.port or saved_port()
    if sys.platform == "darwin":
        created = install_macos(find_uv(), applications, port)
    elif sys.platform == "win32":
        created = install_windows(find_uv("uvw"), port)  # uv without a console window
    else:
        uv = find_uv()
        created = install_linux(uv, applications, port)
        created += add_to_desktop(uv, port)
    PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
    PORT_FILE.write_text(f"{port}\n", encoding="utf-8")
    for path in created:
        print("OK →", path)
    move_background_check()
    print(instructions(sys.platform, port, on_desktop=len(created) > 1))


if __name__ == "__main__":
    main()
