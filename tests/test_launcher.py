import importlib.util
import os
import plistlib
import shutil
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
    script.write_text(launcher.macos_script(str(uv), 9000), encoding="utf-8")
    # wait for the background job of the script
    result = subprocess.run(["sh", "-c", '. "$0"; wait', str(script)], check=True, capture_output=True, text=True)
    assert result.stdout.strip().isdigit()
    assert launcher.LOG.read_text().splitlines() == [
        "run", "--no-dev", "--directory", str(odd_repo), "python", *launcher.APP_ARGS, "--port", "9000"]


@macos_only
def test_macos_bundle_stays_open_and_is_signed(odd_repo, tmp_path):
    launcher.install_macos("/usr/bin/uv", tmp_path / "Applications", 8765)
    [bundle] = launcher.install_macos("/usr/bin/uv", tmp_path / "Applications", 9000)  # reinstall
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["OSAAppletStayOpen"] is True
    assert not info.get("LSUIElement")
    assert (bundle / "Contents" / "Resources" / "icon.icns").stat().st_size
    subprocess.run(["codesign", "--verify", "--strict", str(bundle)], check=True)
    # a click on the icon of the running app
    source = subprocess.run(["osadecompile", str(bundle)], check=True, capture_output=True, text=True).stdout
    assert 'open location "http://127.0.0.1:9000"' in source


def test_linux_entry_quotes_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "REPO", Path("/home/a b/100% $x"))
    monkeypatch.setattr(launcher, "APP_ARGS", ["-m", "app"])
    [path] = launcher.install_linux("/usr/bin/uv", tmp_path / "applications", 9000)
    assert ('Exec="/usr/bin/uv" "run" "--no-dev" "--directory" "/home/a b/100%% \\\\$x" "python" "-m" "app" "--port" "9000" "--window"\n'
            in path.read_text(encoding="utf-8"))


def test_windows_arguments_quote_paths(monkeypatch):
    monkeypatch.setattr(launcher, "REPO", r"C:\Moje faktúry")
    monkeypatch.setattr(launcher, "APP_ARGS", ["-m", "app"])
    assert launcher.windows_arguments(9000) == (
        r'run --no-dev --directory "C:\Moje faktúry" pythonw -m app --port 9000 --window')


@pytest.mark.parametrize("system", [pytest.param("macos", marks=macos_only), "linux"])
def test_uninstall_removes_only_own_icon(odd_repo, tmp_path, monkeypatch, system):
    install, uninstall = getattr(launcher, f"install_{system}"), getattr(launcher, f"uninstall_{system}")
    folder = tmp_path / "applications"
    assert uninstall(folder) == []
    [icon] = install("/usr/bin/uv", folder, 8765)

    with monkeypatch.context() as other_copy:
        other_copy.setattr(launcher, "REPO", odd_repo.parent)
        assert uninstall(folder) == []
    assert icon.exists()

    assert uninstall(folder) == [icon]
    assert not icon.exists()
    assert odd_repo.exists()


@pytest.mark.skipif(os.name == "nt", reason="file modes")
def test_linux_desktop_icon(odd_repo, tmp_path):
    desktop = tmp_path / "Plocha"
    desktop.mkdir()
    for port in (8765, 9000):  # reinstall
        [path] = launcher.desktop_linux("/usr/bin/uv", desktop, port)
    assert os.access(path, os.X_OK)
    assert '"9000"' in path.read_text(encoding="utf-8")
    assert launcher.uninstall_linux(desktop) == [path]
    assert list(desktop.iterdir()) == []

    path.write_text("cudzí súbor", encoding="utf-8")
    assert launcher.desktop_linux("/usr/bin/uv", desktop, 8765) == []
    assert launcher.uninstall_linux(desktop) == []
    assert path.read_text(encoding="utf-8") == "cudzí súbor"


def test_installation_goes_on_without_desktop(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "desktop_folder", lambda: None)
    assert launcher.add_to_desktop("uv", 8765) == []

    def denied(*_):
        raise PermissionError("bez prístupu")

    monkeypatch.setattr(launcher, "desktop_folder", lambda: tmp_path)
    monkeypatch.setattr(launcher, "desktop_linux", denied)
    assert launcher.add_to_desktop("uv", 8765) == []
    assert "Skratku na ploche sa nepodarilo vytvoriť" in capsys.readouterr().out


@pytest.mark.parametrize(("system", "place"), [
    ("darwin", "Applications"), ("win32", "v ponuke Štart"), ("linux", "v menu aplikácií")])
def test_instructions(system, place):
    with_icon = launcher.instructions(system, 9000, on_desktop=True)
    without_icon = launcher.instructions(system, 9000, on_desktop=False)
    assert "na ploche" in with_icon and "na ploche" not in without_icon
    for text in (with_icon, without_icon):
        assert place in text
        assert "http://127.0.0.1:9000 " in text
        assert str(launcher.REPO) in text


def test_reinstall_keeps_chosen_port(tmp_path, monkeypatch):
    ports = []
    monkeypatch.setattr(launcher, "PORT_FILE", tmp_path / "data" / "launcher-port.txt")
    monkeypatch.setattr(launcher, "find_uv", lambda *_: "uv")
    monkeypatch.setattr(launcher, "desktop_folder", lambda: None)
    for system in ("macos", "linux", "windows"):
        monkeypatch.setattr(launcher, f"install_{system}", lambda *args: ports.append(args[-1]) or [])
    for argv in ([], ["--port", "9000"], [], ["--port", "9001"], []):
        launcher.main(argv)
    launcher.PORT_FILE.write_text("poškodené")
    launcher.main([])
    assert ports == [8765, 9000, 9000, 9001, 9001, 8765]


def test_background_check_follows_the_icon(tmp_path, monkeypatch, capsys):
    schedule = launcher.schedule
    launcher.move_background_check()
    assert schedule.owner() is None  # the installation never turns it on
    old = schedule.Copy(tmp_path / "stara", tmp_path / "stara" / "data")
    schedule.enable(old)
    launcher.remove_background_check()
    assert schedule.owner() == old  # belongs to another copy
    launcher.move_background_check()
    assert schedule.owner() == schedule.Copy(launcher.REPO, launcher.REPO / "data")
    launcher.remove_background_check()
    assert schedule.owner() is None


BAD_PORTS = ["", "0", "65536", "99999999999999999999", "-1", "80a", "80.5"]


@pytest.mark.parametrize("port", [*BAD_PORTS, "٣"])
def test_launcher_rejects_invalid_port(port, capsys):
    with pytest.raises(SystemExit) as exc:
        launcher.main([f"--port={port}"])
    assert exc.value.code == 2
    assert "od 1 do 65535" in capsys.readouterr().err


@pytest.fixture(params=["install.sh", "install.ps1"])
def installer(request, tmp_path):
    """Runs a copy of the installer with a fake uv, returns the result and the uv calls."""
    if os.name == "nt":
        pytest.skip("the fake programs are shell scripts")
    command = ["sh"]
    if request.param == "install.ps1":
        if not shutil.which("pwsh"):
            pytest.skip("needs PowerShell")
        command = ["pwsh", "-NoProfile", "-File"]
    repo = Path(__file__).parent.parent
    for name in (request.param, ".python-version"):
        shutil.copy(repo / name, tmp_path / name)
    log = tmp_path / "calls.txt"
    programs = tmp_path / "bin"
    programs.mkdir()
    for name in ("uv", "open"):
        (programs / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "$CALLS"\n')
        (programs / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}", "CALLS": str(log)}

    def run(*args, stdin=subprocess.DEVNULL):
        log.unlink(missing_ok=True)
        result = subprocess.run([*command, str(tmp_path / request.param), *args], env=env,
                                stdin=stdin, timeout=60, capture_output=True, text=True, encoding="utf-8")
        return result, log.read_text().splitlines() if log.exists() else []

    return run


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="install.sh refuses root")
@pytest.mark.parametrize(("args", "options"), [
    ([], ""), (["--port", "9000"], " --port 9000"), (["--port=65535"], " --port 65535")])
def test_installer_passes_port_to_launcher(installer, args, options):
    result, calls = installer(*args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"uv run --locked python scripts/install_launcher.py{options}" in calls


@pytest.mark.parametrize(("args", "error"), [
    *(([f"--port={port}"], "od 1 do 65535") for port in BAD_PORTS),
    (["--port", "abc"], "od 1 do 65535"),
    (["--port"], "Neznáma voľba"),
    (["9000"], "Neznáma voľba"),
    (["--port", "9000", "x"], "Neznáma voľba"),
])
def test_installer_rejects_bad_options_before_any_change(installer, args, error):
    result, calls = installer(*args)
    assert result.returncode == 1
    assert error in result.stdout + result.stderr
    assert calls == []


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="install.sh refuses root")
@pytest.mark.parametrize(("saved", "answers", "port", "offered"), [
    (None, "\n", 8765, 8765),
    ("9000", "\n", 9000, 9000),
    ("9000", "9001\n", 9001, 9000),
    ("zle", "abc\n70000\n9002\n", 9002, 8765),
])
def test_installer_asks_for_port_in_terminal(installer, tmp_path, saved, answers, port, offered):
    if saved:
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "launcher-port.txt").write_text(saved + "\n")
    terminal, stdin = os.openpty()
    try:
        os.write(terminal, answers.encode())
        result, calls = installer(stdin=stdin)
    finally:
        os.close(terminal)
        os.close(stdin)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Enter ponechá {offered}" in result.stdout
    assert result.stdout.count("Neplatný port") == answers.count("\n") - 1
    assert f"uv run --locked python scripts/install_launcher.py --port {port}" in calls
