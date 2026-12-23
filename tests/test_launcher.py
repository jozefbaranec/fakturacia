import importlib.util
import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "install_launcher", Path(__file__).parent.parent / "scripts" / "install_launcher.py")
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


macos_only = pytest.mark.skipif(sys.platform != "darwin", reason="needs osacompile")


@pytest.fixture
def odd_repo(tmp_path, monkeypatch):
    repo = tmp_path / "Moje 'faktúry' $HOME"
    repo.mkdir()
    log = repo / "data" / "fakturacia.log"
    monkeypatch.setattr(launcher, "REPO", repo)
    monkeypatch.setattr(launcher, "LOG", log)
    monkeypatch.setattr(launcher, "APP_ARGS", ["-m", "app", "--log-file", str(log)])
    return repo


@pytest.mark.skipif(os.name == "nt", reason="shell script")
def test_macos_script_runs_uv_in_the_repository(odd_repo, tmp_path):
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    uv.chmod(0o755)
    script = tmp_path / "start.sh"
    script.write_text(launcher.macos_script(str(uv)), encoding="utf-8")
    # wait for the background job of the script
    result = subprocess.run(["sh", "-c", '. "$0"; wait', str(script)], check=True, capture_output=True, text=True)
    assert result.stdout.strip().isdigit()
    assert launcher.LOG.read_text().splitlines() == [
        "run", "--no-dev", "--directory", str(odd_repo), "python", *launcher.APP_ARGS]


@macos_only
def test_macos_bundle_stays_open_and_is_signed(odd_repo, tmp_path):
    launcher.install_macos("/usr/bin/uv", tmp_path / "Applications")
    [bundle] = launcher.install_macos("/usr/bin/uv", tmp_path / "Applications")  # reinstall
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["OSAAppletStayOpen"] is True
    assert not info.get("LSUIElement")
    assert (bundle / "Contents" / "Resources" / "icon.icns").stat().st_size
    subprocess.run(["codesign", "--verify", "--strict", str(bundle)], check=True)


def test_linux_entry_quotes_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "REPO", Path("/home/a b/100% $x"))
    monkeypatch.setattr(launcher, "APP_ARGS", ["-m", "app"])
    [path] = launcher.install_linux("/usr/bin/uv", tmp_path / "applications")
    assert ('Exec="/usr/bin/uv" "run" "--no-dev" "--directory" "/home/a b/100%% \\\\$x" "python" "-m" "app" "--window"\n'
            in path.read_text(encoding="utf-8"))


def test_windows_arguments_quote_paths(monkeypatch):
    monkeypatch.setattr(launcher, "REPO", r"C:\Moje faktúry")
    monkeypatch.setattr(launcher, "APP_ARGS", ["-m", "app"])
    assert launcher.windows_arguments() == r'run --no-dev --directory "C:\Moje faktúry" pythonw -m app --window'


@pytest.mark.parametrize("system", [pytest.param("macos", marks=macos_only), "linux"])
def test_uninstall_removes_only_own_icon(odd_repo, tmp_path, monkeypatch, system):
    install, uninstall = getattr(launcher, f"install_{system}"), getattr(launcher, f"uninstall_{system}")
    folder = tmp_path / "applications"
    assert uninstall(folder) == []
    [icon] = install("/usr/bin/uv", folder)

    with monkeypatch.context() as other_copy:
        other_copy.setattr(launcher, "REPO", odd_repo.parent)
        assert uninstall(folder) == []
    assert icon.exists()

    assert uninstall(folder) == [icon]
    assert not icon.exists()
    assert odd_repo.exists()
