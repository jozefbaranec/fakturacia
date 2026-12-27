"""scripts/update.py on a small project with real git and uv; runs on Windows too."""

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import locks

SCRIPT = Path(__file__).parent.parent / "scripts" / "update.py"
SOURCE = "https://github.com/jozefbaranec/fakturacia.git"
PYTHON = getattr(sys, "_base_executable", sys.executable)
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "FAKTURACIA_")) and k != "VIRTUAL_ENV"}
ENV["FORCE_COLOR"] = "1"  # as set by some terminals
UV = os.environ.get("UV") or shutil.which("uv")

PROFILES = """
from pathlib import Path
def list_all(archived=False):
    (Path("data") / "firma.sqlite").write_text("{content}")
"""
APP = """
import sys
from pathlib import Path
Path("data/restarted.txt").write_text(" ".join(sys.argv[1:]))
"""
RULES = """
from pathlib import Path
Path("app/rules/peppol").mkdir(parents=True, exist_ok=True)
Path("app/rules/peppol/rules.txt").write_text("{version}")
"""


def git(root, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
         "-c", "tag.gpgsign=false", "-c", "core.autocrlf=false", *args],
        cwd=root, env=ENV, check=True, capture_output=True, text=True).stdout.strip()


def _write(root, version, **files):
    contents = {
        "pyproject.toml": f'[project]\nname = "pokus"\nversion = "{version}"\nrequires-python = ">=3.13"\n',
        ".gitignore": ".venv/\n__pycache__/\ndata/\n.env\nzalohy/\nuv.lock.tmp\napp/rules/\n",
        "app/__init__.py": "", "app/main.py": "", "app/__main__.py": APP,
        "app/updates.py": 'print("v1.2.0")\n',
        "app/profiles.py": PROFILES.format(content=version),
        "scripts/update_rules.py": RULES.format(version=version),
    } | files
    for name, text in contents.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    shutil.copy(SCRIPT, root / "scripts" / "update.py")
    if "uv.lock" not in files:
        subprocess.run([UV, "lock", "--offline"], cwd=root, env=ENV, check=True, capture_output=True)
    git(root, "add", ".")
    git(root, "commit", "-m", version)
    git(root, "tag", f"v{version}")


@pytest.fixture(scope="module")
def releases(tmp_path_factory):
    root = tmp_path_factory.mktemp("vydania")
    git(root, "init", "-b", "main")
    _write(root, "1.1.0")
    _write(root, "1.2.0")
    _write(root, "1.3.0", **{"app/main.py": 'raise RuntimeError("pokazené")\n'})
    # fails only after the data were changed
    _write(root, "1.4.0", **{"app/profiles.py": PROFILES.format(content="zničené") + '    raise RuntimeError("migrácia")\n'})
    _write(root, "1.5.0", **{"uv.lock": "nezmysel"})
    return root


@pytest.fixture
def copy(releases, tmp_path):
    root = tmp_path / "Moje faktúry"
    git(tmp_path, "clone", "--no-tags", str(releases), str(root))
    git(root, "fetch", "origin", "refs/tags/v1.1.0:refs/tags/v1.1.0")
    git(root, "checkout", "v1.1.0")
    git(root, "remote", "set-url", "origin", str(tmp_path / "cudzí repozitár"))
    git(root, "config", f"url.{releases.as_uri()}.insteadOf", SOURCE)
    (root / "data").mkdir()
    (root / "data" / "firma.sqlite").write_text("moje faktúry", encoding="utf-8")
    (root / "data" / "fakturacia.log").write_text("výpis", encoding="utf-8")
    (root / ".env").write_text("HESLO=1", encoding="utf-8")
    (root / "app" / "rules" / "peppol").mkdir(parents=True)
    (root / "app" / "rules" / "peppol" / "rules.txt").write_text("1.1.0")
    return root


def run(copy, *args):
    done = subprocess.run([PYTHON, "scripts/update.py", *args, "--result", str(copy / "vysledok.json")],
                          cwd=copy, env=ENV, capture_output=True, text=True, encoding="utf-8")
    result = json.loads((copy / "vysledok.json").read_text(encoding="utf-8"))
    assert done.returncode == (0 if result["ok"] else 1), done.stdout + done.stderr
    return result


def data(copy):
    return (copy / "data" / "firma.sqlite").read_text(encoding="utf-8")


def tag(copy):
    return git(copy, "describe", "--tags")


def assert_untouched(copy):
    assert tag(copy) == "v1.1.0"
    assert data(copy) == "moje faktúry"
    assert (copy / "data" / "fakturacia.log").exists()
    assert (copy / "app" / "rules" / "peppol" / "rules.txt").read_text() == "1.1.0"


def test_updates_to_the_latest_release_with_a_private_backup(copy):
    result = run(copy)
    assert (result["ok"], result["tag"], result["warning"]) == (True, "v1.2.0", "")
    assert tag(copy) == "v1.2.0"
    assert data(copy) == "1.2.0"  # migrated by the new version
    assert (copy / "app" / "rules" / "peppol" / "rules.txt").read_text() == "1.2.0"
    backup = Path(result["backup"])
    assert (backup / "data" / "firma.sqlite").read_text(encoding="utf-8") == "moje faktúry"
    assert (backup / ".env").read_text(encoding="utf-8") == "HESLO=1"
    if os.name != "nt":
        assert backup.stat().st_mode & 0o777 == backup.parent.stat().st_mode & 0o777 == 0o700
    assert run(copy, "v1.2.0")["changed"] is False


@pytest.mark.parametrize("target, reason", [
    ("v1.3.0", "pokazené"), ("v1.4.0", "migrácia"), ("v1.5.0", "Knižnice")])
def test_failure_returns_the_version_and_data(copy, target, reason):
    (copy / "data" / "novy").mkdir()
    result = run(copy, target)
    assert reason in result["error"]
    assert "zalohy" in result["error"] and "sú späť" in result["error"]
    assert "\x1b" not in result["error"]
    assert_untouched(copy)
    assert (copy / "data" / "novy").is_dir()


def test_failure_returns_to_the_branch(copy):
    git(copy, "checkout", "-b", "vetva")
    run(copy, "v1.3.0")
    assert git(copy, "branch", "--show-current") == "vetva"


def test_running_app_is_refused(copy):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        marker = copy / "data" / f"server-{port}.txt"
        marker.write_text(f"127.0.0.1 {port}")
        assert f"127.0.0.1:{port}" in run(copy)["error"]
    assert_untouched(copy)
    assert not (copy / "zalohy").exists()


def test_background_check_and_update_exclude_each_other(copy, monkeypatch):
    spec = importlib.util.spec_from_file_location("update_script", SCRIPT)
    update = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(update)
    monkeypatch.setattr(update, "DATA", copy / "data")
    path = copy / "data" / locks.CHECK
    with locks.held(path), pytest.raises(update.UpdateError, match="kontrola prijatých"):
        with update.no_background_check(0):
            pass
    with update.no_background_check(0), locks.held(path) as free:
        assert not free
    # the locked file must not get in the way of the backup and its return, on Windows it can be neither read nor deleted
    result = run(copy, "v1.4.0")
    assert "sú späť" in result["error"]
    assert not list((copy / "zalohy").rglob("*.lock"))


def test_modified_files_are_refused(copy):
    (copy / "app" / "main.py").write_text("# moja zmena\n")
    assert "upravené súbory" in run(copy)["error"]
    assert (copy / "app" / "main.py").read_text() == "# moja zmena\n"
    assert_untouched(copy)


@pytest.mark.parametrize("target", ["v9.9.9", "main", "--upload-pack=x", "v1.2.0-rc1"])
def test_only_official_releases_are_installed(copy, target):
    if target.startswith("-"):
        done = subprocess.run([PYTHON, "scripts/update.py", target], cwd=copy, env=ENV, capture_output=True)
        assert done.returncode
    else:
        assert not run(copy, target)["ok"]
    assert_untouched(copy)


def test_different_local_tag_is_not_installed(copy):
    git(copy, "tag", "v1.2.0")
    assert "nepodarilo stiahnuť" in run(copy, "v1.2.0")["error"]
    assert_untouched(copy)


@pytest.mark.parametrize("target", ["v1.2.0", "v1.3.0"])
def test_waits_for_the_app_and_restarts_it(copy, target):
    updater = subprocess.Popen(
        [PYTHON, "scripts/update.py", target, "--result", str(copy / "vysledok.json"),
         "--restart", sys.executable, "-m", "app", "--port", "9000"],
        cwd=copy, env=ENV, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    assert_untouched(copy)
    updater.stdin.close()
    updater.wait(60)
    restarted = copy / "data" / "restarted.txt"
    for _ in range(100):
        if restarted.exists() and restarted.read_text():
            break
        time.sleep(0.1)
    assert restarted.read_text() == "--port 9000"
    assert tag(copy) == ("v1.2.0" if target == "v1.2.0" else "v1.1.0")
