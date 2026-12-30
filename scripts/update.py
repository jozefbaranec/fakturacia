"""Aktualizuje aplikáciu na vydanú verziu. Pred zmenou uloží zálohu a pri chybe všetko vráti.

    scripts/update.sh             # posledné vydanie (Windows: scripts\\update.cmd)
    scripts/update.sh v1.2.0      # zadané vydanie

Kópia cez Git si vydanie stiahne z repozitára, kópia zo ZIP ako fakturacia.zip.
Rovnaký postup spúšťa aj tlačidlo Aktualizovať v aplikácii (app/updates.py). Skript používa iba
štandardnú knižnicu a beží mimo .venv, lebo knižnice v .venv počas aktualizácie vymieňa.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
import zipfile
import zlib
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("FAKTURACIA_DATA") or REPO / "data").resolve()
BACKUPS = REPO / "zalohy"
SOURCE = "https://github.com/jozefbaranec/fakturacia.git"  # never the remote of this copy
FILE_LIST = "SUBORY.sha256"  # added to the ZIP by scripts/make_zip.py
DOWNLOADED = REPO / ".aktualizacia"  # next to the app, so that its files can be moved into place
KEPT = {"data", ".env", "zalohy", ".venv", ".pango", ".git", DOWNLOADED.name}  # never part of a release
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
RULES = Path("app") / "rules" / "peppol"
RULES_SCRIPT = "scripts/update_rules.py"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Run by the new version: it must start and open (and so migrate) the database of every company.
CHECK = """
import app.main
from app import profiles
profiles.list_all()
profiles.list_all(archived=True)
"""


class UpdateError(Exception):
    pass


def _say(text: str) -> None:
    print(f"\n==> {text}", flush=True)


def _env() -> dict[str, str]:
    # Variables like GIT_DIR would point git to another repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "VIRTUAL_ENV"}
    env |= {"GIT_TERMINAL_PROMPT": "0", "FAKTURACIA_DATA": str(DATA), "PYTHONIOENCODING": "utf-8",
            "NO_COLOR": "1", "PYTHON_COLORS": "0"}  # the output is shown on a page
    env.pop("FORCE_COLOR", None)
    pinned = REPO / ".python-version"
    if sys.platform == "win32" and pinned.exists():  # the same choice as in install.ps1
        env.setdefault("UV_PYTHON", f"cpython-{pinned.read_text().strip()}-windows-x86_64-none")
    return env


def _run(problem: str, *command: str) -> str:
    """Output of the command; a failure raises `problem` with the last line of the output."""
    try:
        result = subprocess.run(command, cwd=REPO, env=_env(), stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    except OSError as exc:
        raise UpdateError(f"{problem} ({exc})") from exc
    if result.returncode:
        output = (result.stdout + result.stderr).strip()
        print(output, flush=True)
        raise UpdateError(f"{problem} ({output.splitlines()[-1].strip() if output else result.returncode})")
    return result.stdout.strip()


def _git(problem: str, *args: str) -> str:
    return _run(problem, "git", "--git-dir", str(REPO / ".git"), "--work-tree", str(REPO), *args)


def find_uv() -> str:
    """A launcher icon does not have the PATH of the shell, but `uv run` sets UV."""
    folders = [Path.home() / ".local" / "bin", "/opt/homebrew/bin", "/usr/local/bin"]
    path = os.pathsep.join([os.environ.get("PATH", ""), *map(str, folders)])
    found = os.environ.get("UV") or shutil.which("uv", path=path)
    if not found:
        raise UpdateError("Program uv sa nenašiel.")
    return found


def running() -> str | None:
    """Address of a server using the same data (app/__main__.py records it)."""
    for marker in DATA.glob("server-*.txt"):
        host, _, port = marker.read_text(encoding="utf-8").strip().rpartition(" ")
        try:
            with socket.create_connection((host, int(port)), timeout=1):
                return f"{host}:{port}"
        except (OSError, ValueError):
            continue  # left behind by a server that crashed
    return None


def _wait_until_stopped(seconds: float) -> str | None:
    deadline = time.monotonic() + seconds
    while (address := running()) and time.monotonic() < deadline:
        time.sleep(0.5)
    return address


@contextmanager
def no_background_check(seconds: float = 90):
    """The check started by the system (app/check.py) must not use the libraries and data that are being changed.
    The same lock as in app/locks.py, which this script cannot import while the files change."""
    if not DATA.is_dir():
        yield
        return
    deadline = time.monotonic() + seconds
    with (DATA / "kontrola.lock").open("a+b") as file:
        while not _lock(file):
            if time.monotonic() >= deadline:
                raise UpdateError("Práve prebieha kontrola prijatých faktúr. Skús to o chvíľu.")
            time.sleep(0.5)
        yield  # released with the file


def _lock(file) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _private_copy(source: Path, target: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("*.log", "*.lock", "server-*.txt"))
    elif source.exists():
        shutil.copy2(source, target)


def make_backup(version: str, copy: GitCopy | ZipCopy) -> Path:
    """Copy of the data, .env, the Peppol rules and an app without git, readable only by the user."""
    BACKUPS.mkdir(mode=0o700, exist_ok=True)
    folder = BACKUPS / f"{datetime.now():%Y-%m-%d-%H%M%S}-v{version}"
    folder.mkdir(mode=0o700)
    try:
        _private_copy(DATA, folder / "data")
        _private_copy(REPO / ".env", folder / ".env")
        _private_copy(REPO / RULES, folder / "peppol")
        copy.back_up(folder)
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError(f"Zálohu sa nepodarilo uložiť. ({exc})") from exc
    return folder


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def restore_data(backup: Path) -> None:
    # Entry by entry: on Windows the log inside is open, so the folder itself cannot be replaced.
    saved = backup / "data"
    if not saved.exists():  # there were no data before
        saved.mkdir()
    DATA.mkdir(parents=True, exist_ok=True)
    for entry in DATA.iterdir():
        if entry.suffix not in (".log", ".lock"):
            _remove(entry)
    for entry in saved.iterdir():
        _private_copy(entry, DATA / entry.name)


def _sync(uv: str) -> None:
    _run("Knižnice sa nepodarilo nainštalovať.", uv, "sync", "--locked", "--no-dev")


def _install_pango(uv: str) -> None:
    """Windows only: the new version may need newer libraries than the installed ones."""
    if sys.platform == "win32" and (REPO / "app" / "pango.py").exists():
        _run("Knižnicu Pango sa nepodarilo pripraviť.",
             uv, "run", "--locked", "--no-dev", "python", "-m", "app.pango")


class GitCopy:
    def check_unmodified(self) -> None:
        if _git("Stav priečinka sa nepodarilo zistiť.", "status", "--porcelain", "--untracked-files=no"):
            raise UpdateError(MODIFIED)

    def download(self, uv: str, tag: str) -> bool:
        """False if this copy already is the release."""
        # Without --force: a local tag with the same name and different content is an error.
        _git(f"Vydanie {tag} sa nepodarilo stiahnuť.", "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30",
             "fetch", "--no-tags", SOURCE, f"refs/tags/{tag}:refs/tags/{tag}")
        self.tag = tag
        self.original = _git("Verziu sa nepodarilo zistiť.", "rev-parse", "HEAD")
        self.branch = _git("Verziu sa nepodarilo zistiť.", "branch", "--show-current")
        return _git("Verziu sa nepodarilo zistiť.", "rev-parse", f"refs/tags/{tag}^{{commit}}") != self.original

    def back_up(self, folder: Path) -> None:
        pass  # git keeps the original version

    def switch(self) -> None:
        _git(f"Na vydanie {self.tag} sa nepodarilo prepnúť.", "checkout", "--detach", f"refs/tags/{self.tag}")

    def restore(self) -> None:
        _git("Pôvodnú verziu sa nepodarilo vrátiť.", "checkout", "--force", self.branch or self.original)

    def rules_changed(self) -> bool:
        return bool(_git("Zmeny sa nepodarilo zistiť.", "diff", "--name-only", self.original, "HEAD", "--",
                         RULES_SCRIPT))


class ZipCopy:
    """A copy made from fakturacia.zip. The list inside tells the files of the app from those of the user."""

    def __init__(self) -> None:
        self.old = _file_list(REPO)

    def check_unmodified(self) -> None:
        for name, digest in self.old.items():
            path = REPO / name
            if not path.is_file() or _sha256(path) != digest:
                raise UpdateError(f"{MODIFIED} ({name})")

    def download(self, uv: str, tag: str) -> bool:
        """False if this copy already is the release."""
        if tag == f"v{current_version()}":
            return False
        _discard_download()
        DOWNLOADED.mkdir(mode=0o700)
        file = DOWNLOADED / "fakturacia.zip"
        # Downloaded by the app, it has the certificates Windows may lack.
        _run(f"Vydanie {tag} sa nepodarilo stiahnuť.",
             uv, "run", "--locked", "--no-dev", "python", "-m", "app.updates", "--download", tag, str(file))
        self.folder = DOWNLOADED / "app"
        try:
            _unpack(file, self.folder)
            self.new = _file_list(self.folder)
            names = {p.relative_to(self.folder).as_posix() for p in self.folder.rglob("*") if p.is_file()}
            complete = names == {*self.new, FILE_LIST} and all(
                _sha256(self.folder / name) == digest for name, digest in self.new.items())
        except (OSError, ValueError, zipfile.BadZipFile, zlib.error) as exc:
            raise UpdateError(f"Stiahnuté vydanie {tag} sa nedá použiť. ({exc})") from exc
        if not complete or current_version(self.folder) != tag.removeprefix("v"):
            raise UpdateError(f"Stiahnuté vydanie {tag} je neúplné alebo poškodené.")
        # Compared without case: on macOS and Windows a renamed file may still be the old one.
        ours = {name.casefold() for name in self.old}
        for name in self.new:
            if name.casefold() not in ours and os.path.lexists(REPO / name):
                raise UpdateError(f"Vydanie {tag} by prepísalo tvoj súbor {name}. Najprv ho presuň inam.")
        return True

    def back_up(self, folder: Path) -> None:
        self.saved = folder / "aplikacia"
        for name in (*self.old, FILE_LIST):
            target = self.saved / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / name, target)

    def switch(self) -> None:
        self._replace(self.folder, self.old, self.new)

    def restore(self) -> None:
        self._replace(self.saved, self.new, self.old)

    def rules_changed(self) -> bool:
        return self.old.get(RULES_SCRIPT) != self.new.get(RULES_SCRIPT)

    @staticmethod
    def _replace(source: Path, old: dict[str, str], new: dict[str, str]) -> None:
        try:
            for name in old.keys() - new.keys():
                path = REPO / name
                _retry(path.unlink, missing_ok=True)
                for folder in path.parents:
                    if folder == REPO or not folder.is_dir():
                        break
                    shutil.rmtree(folder / "__pycache__", ignore_errors=True)
                    if any(folder.iterdir()):
                        break
                    folder.rmdir()
            # The list goes last: after a power cut it does not match the files and the next update is refused.
            for name in (*new, FILE_LIST):
                target = REPO / name
                target.parent.mkdir(parents=True, exist_ok=True)
                draft = target.with_name(target.name + ".nove")
                try:
                    shutil.copy2(source / name, draft)
                    _retry(os.replace, draft, target)
                finally:
                    draft.unlink(missing_ok=True)
        except (OSError, shutil.Error) as exc:
            raise UpdateError(f"Súbory aplikácie sa nepodarilo vymeniť. ({exc})") from exc


MODIFIED = "V priečinku aplikácie sú upravené súbory. Najprv ich ulož inam alebo vráť."


def _retry(action, *args, **kwargs) -> None:
    """On Windows an antivirus may hold a new file for a moment."""
    for _ in range(20):
        try:
            return action(*args, **kwargs)
        except PermissionError:
            if sys.platform != "win32":
                raise
            time.sleep(0.25)
    action(*args, **kwargs)


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _file_list(folder: Path) -> dict[str, str]:
    """Checksums of the files of a release by their names."""
    files = {}
    for line in (folder / FILE_LIST).read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        files[_checked(name)] = digest
    if "pyproject.toml" not in files:
        raise ValueError(f"neúplný {FILE_LIST}")
    return files


def _checked(name: str) -> str:
    """The name of a file inside the app that is not a place for data of the user."""
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name
            or path.parts[0].casefold() in KEPT or name.casefold().startswith(f"{RULES.as_posix()}/")):
        raise ValueError(f"nepovolený súbor {name}")
    return path.as_posix()


def _unpack(file: Path, folder: Path) -> None:
    """Without the only top folder of the ZIP. Unlike ZipFile.extractall() it keeps executable files."""
    with zipfile.ZipFile(file) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            target = folder / _checked(entry.filename.partition("/")[2])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(entry))
            if entry.external_attr >> 16 & 0o100:
                target.chmod(0o755)


def _discard_download() -> None:
    shutil.rmtree(DOWNLOADED, ignore_errors=True)


def _this_copy() -> GitCopy | ZipCopy:
    if (REPO / ".git").exists():
        return GitCopy()
    if not (REPO / FILE_LIST).exists():
        raise UpdateError("Táto kópia nemá zoznam súborov vydania, preto sa nedá aktualizovať. "
                          "Stiahni nový fakturacia.zip podľa README.")
    try:
        return ZipCopy()
    except (OSError, ValueError) as exc:
        raise UpdateError(f"Zoznam súborov vydania sa nedá prečítať. ({exc})") from exc


def _update_rules(uv: str, changed: bool) -> str:
    """Warning when the rules could not be downloaded; the app works without them too."""
    if (REPO / RULES).exists() and not changed:
        return ""
    _say("Sťahujem pravidlá Peppol")
    try:
        _run("Pravidlá sa nepodarilo stiahnuť.",
             uv, "run", "--locked", "--no-dev", "python", RULES_SCRIPT, "--peppol")
    except UpdateError as exc:
        return f"{exc} Kontrola XML nemusí byť úplná."
    return ""


def _roll_back(uv: str, copy: GitCopy | ZipCopy, backup: Path, data_touched: bool) -> None:
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):  # nothing may interrupt the way back
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    _say("Vraciam pôvodnú verziu")
    problems = []
    steps = [copy.restore, lambda: _sync(uv)]
    if data_touched:
        steps.insert(0, lambda: restore_data(backup))
    for step in steps:  # a failed step must not stop the others
        try:
            step()
        except (UpdateError, OSError, shutil.Error) as exc:
            problems.append(str(exc))
    if problems:
        raise UpdateError("Návrat k pôvodnej verzii nebol úplný: " + " ".join(problems))


def current_version(folder: Path = REPO) -> str:
    return tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def _latest(uv: str) -> str:
    """The release published on GitHub, found by the app (it has the certificates Windows may lack)."""
    tag = _run("Posledné vydanie sa nepodarilo zistiť.",
               uv, "run", "--locked", "--no-dev", "python", "-m", "app.updates").splitlines()[-1]
    if TAG.fullmatch(tag) and _numbers(tag) < _numbers(current_version()):
        raise UpdateError(f"Posledné vydanie {tag} je staršie ako táto kópia. Ak ho naozaj chceš, zadaj ho v príkaze.")
    return tag


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.removeprefix("v").split("."))


def update(tag: str = "") -> dict:
    """Switch to the release. Raises UpdateError with everything back as it was."""
    copy = _this_copy()
    uv = find_uv()
    if address := _wait_until_stopped(5):
        raise UpdateError(f"Aplikácia beží na {address}. Najprv ju ukonči.")
    copy.check_unmodified()
    tag = tag or _latest(uv)
    if not TAG.fullmatch(tag):
        raise UpdateError(f"{tag} nie je číslo vydania, napríklad v1.2.0.")

    try:
        return _install(uv, copy, tag)
    finally:
        _discard_download()


def _install(uv: str, copy: GitCopy | ZipCopy, tag: str) -> dict:
    _say(f"Sťahujem vydanie {tag}")
    if not copy.download(uv, tag):
        return {"ok": True, "tag": tag, "changed": False}

    _say("Ukladám zálohu")
    backup = make_backup(current_version(), copy)
    print(backup, flush=True)
    data_touched = False
    try:
        _say("Inštalujem novú verziu")
        copy.switch()
        _sync(uv)
        _install_pango(uv)
        _say("Skúšam novú verziu")
        data_touched = True
        _run("Nová verzia sa nedá spustiť.", uv, "run", "--locked", "--no-dev", "python", "-c", CHECK)
        warning = _update_rules(uv, copy.rules_changed())
    except BaseException as exc:  # also Ctrl+C
        reason = str(exc) if isinstance(exc, UpdateError) else f"Aktualizácia bola prerušená. ({exc!r})"
        try:
            _roll_back(uv, copy, backup, data_touched)
            reason += " Pôvodná verzia aj dáta sú späť."
        except UpdateError as failed:
            reason += f" {failed}"
        raise UpdateError(f"{reason} Záloha je v priečinku {backup}.") from exc
    return {"ok": True, "tag": tag, "changed": True, "backup": str(backup), "warning": warning}


def _interrupt(*_) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aktualizuje aplikáciu na vydanú verziu.")
    parser.add_argument("tag", nargs="?", default="", help="vydanie, napríklad v1.2.0 (inak posledné)")
    # used by app/updates.py
    parser.add_argument("--result", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--restart", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    for name in ("SIGTERM", "SIGHUP"):  # a closed terminal must not leave a half-done update
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _interrupt)
    if args.restart:
        # The app holds the other end of stdin, so this returns once its process is gone.
        sys.stdin.buffer.read()
        time.sleep(2)  # its launchers from .venv end right after it

    try:
        with no_background_check():
            result = update(args.tag)
    except UpdateError as exc:
        result = {"ok": False, "tag": args.tag, "error": str(exc)}
    except (Exception, KeyboardInterrupt) as exc:
        result = {"ok": False, "tag": args.tag, "error": f"Neočakávaná chyba: {exc!r}"}

    if result["ok"]:
        _say(f"Hotovo, verzia {result['tag']}" if result["changed"] else f"Vydanie {result['tag']} už máš.")
        if result.get("warning"):
            print(result["warning"])
        if result.get("backup"):
            print(f"Záloha z pôvodnej verzie: {result['backup']}")
    else:
        print(f"\nChyba: {result['error']}", flush=True)
    if args.result:
        args.result.parent.mkdir(parents=True, exist_ok=True)
        args.result.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    if args.restart:
        subprocess.Popen(args.restart, stdin=subprocess.DEVNULL)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):  # a Windows console may not know Slovak letters
        if stream:
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
