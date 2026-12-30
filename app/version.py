"""Which version is running, and whether this copy is a release or a development one."""

from __future__ import annotations

import os
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE_LIST = "SUBORY.sha256"  # only in the ZIP of a release, see scripts/make_zip.py
GIT_TIMEOUT = 3  # seconds per command, so a stuck git cannot block the start


@dataclass(frozen=True)
class Copy:
    version: str
    released: bool | None  # None: cannot be told
    commit: str = ""

    @property
    def is_dev(self) -> bool:
        return self.released is False

    @property
    def favicon(self) -> str:
        """File in app/static, made by scripts/make_favicon.py."""
        return "favicon-dev.ico" if self.is_dev else "favicon.ico"

    @property
    def label(self) -> str:
        if self.is_dev:
            return f"{self.version} · vývojová kópia ({self.commit})"
        return self.version if self.released else f"{self.version} · neoverená kópia"


def _git(root: Path, *args: str) -> str:
    # Variables like GIT_DIR (set in git hooks) would point git to another repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", "--git-dir", str(root / ".git"), *args],
        cwd=root, env=env, check=True, capture_output=True, text=True, encoding="utf-8",
        timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # no console flashing under pythonw
    ).stdout


def detect(root: Path = ROOT) -> Copy:
    """A release is a commit tagged v<version from pyproject.toml>; any other commit is a development copy.
    Without git it is a copy made from the ZIP of a release, which contains the list of its files."""
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if not (root / ".git").exists():  # a file in a worktree
        return Copy(version, True if (root / FILE_LIST).exists() else None)
    try:
        commit = _git(root, "rev-parse", "--short", "HEAD").strip()
        tags = _git(root, "tag", "--points-at", "HEAD").split()
    except (OSError, ValueError, subprocess.SubprocessError):
        return Copy(version, None)
    return Copy(version, f"v{version}" in tags, commit)


# Read once at startup: it describes the code that is running, even if the files change later.
CURRENT = detect()
