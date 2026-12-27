import plistlib
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest

from app import check, locks, notify, received, schedule

ODD = schedule.Copy(Path("/Moje 'faktúry' & 100% $x \"a\""), Path("/Moje 'faktúry' & 100% $x \"a\"/data"))
PYTHON = Path("/a b/.venv/bin/python")
HOLD = "import sys; from pathlib import Path; from app import locks\n" \
       "with locks.held(Path(sys.argv[1])) as free: print(free, flush=True); sys.stdin.read()"


# ---------- definitions ----------

def test_definitions_tell_their_copy():
    assert schedule._owner_macos(schedule.macos_agent(PYTHON, ODD)) == ODD
    assert schedule._owner_linux(schedule.linux_service(PYTHON, ODD).encode()) == ODD
    windows = schedule.Copy(Path("C:\\Moje faktúry & spol"), Path("C:\\Moje faktúry & spol\\data"))
    assert schedule._owner_windows(schedule.windows_task(PYTHON, windows, "PC\\Ján").encode("utf-16")) == windows


def test_macos_agent_catches_up_after_sleep():
    agent = plistlib.loads(schedule.macos_agent(PYTHON, ODD))
    assert agent["ProgramArguments"] == [str(PYTHON), "-m", "app.check", "--data", str(ODD.data)]
    assert agent["RunAtLoad"] and "StartInterval" not in agent
    assert [t["Hour"] for t in agent["StartCalendarInterval"]] == [1, 5, 9, 13, 17, 21]


def test_windows_task_runs_as_the_user():
    task = ElementTree.fromstring(schedule.windows_task(PYTHON, ODD, "PC\\Ján").encode("utf-16"))
    values = {e.tag.partition("}")[2]: e.text for e in task.iter()}
    assert (values["UserId"], values["RunLevel"], values["StartWhenAvailable"]) == ("PC\\Ján", "LeastPrivilege", "true")


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd")
def test_systemd_accepts_the_units(tmp_path):
    copy = schedule.Copy(tmp_path / "100% $x", tmp_path / "100% $x" / "data")
    copy.data.mkdir(parents=True)
    service = tmp_path / f"{schedule.UNIT}.service"
    service.write_text(schedule.linux_service(Path(sys.executable), copy), encoding="utf-8")
    service.with_suffix(".timer").write_text(schedule.linux_timer(), encoding="utf-8")
    result = subprocess.run(["systemd-analyze", "verify", "--man=no", str(service), str(service.with_suffix(".timer"))],
                            capture_output=True, text=True)
    assert schedule.UNIT not in result.stderr and result.returncode == 0, result.stderr
    subprocess.run(["systemd-analyze", "calendar", f"*-*-* {','.join(f'{h:02}' for h in schedule.HOURS)}:23:00"],
                   check=True, capture_output=True)


def test_enable_takes_over_and_disable_removes(tmp_path, system_commands):
    schedule.enable(ODD)
    here = schedule.this_copy(tmp_path)
    schedule.enable(here)
    assert schedule.owner() == here and system_commands
    schedule.disable()
    assert schedule.owner() is None
    count = len(system_commands)
    schedule.disable()
    assert len(system_commands) == count


def test_failed_enable_leaves_nothing(tmp_path, monkeypatch):
    def fail(*command, check=True):
        if check:
            raise schedule.ScheduleError("zakázané")
        return 1
    monkeypatch.setattr(schedule, "_run", fail)
    monkeypatch.setattr(schedule.time, "sleep", lambda s: None)
    with pytest.raises(schedule.ScheduleError, match="zakázané"):
        schedule.enable(schedule.this_copy(tmp_path))
    assert schedule.owner() is None


# ---------- the check ----------

@pytest.fixture
def runs(monkeypatch):
    """Results of downloads to return; the notifications shown are in `shown`."""
    class Runs:
        results, shown, failing, downloads = [], [], False, 0
    found = Runs()
    found.results, found.shown = [], []

    def download_all():
        found.downloads += 1
        return found.results.pop(0) if found.results else received.AllDownloads(0, False, False)
    monkeypatch.setattr(received, "download_all", download_all)
    monkeypatch.setattr(received, "failing_long", lambda: found.failing)
    monkeypatch.setattr(notify, "show", lambda *texts: found.shown.append(texts))
    monkeypatch.setattr(check.time, "sleep", lambda s: None)
    monkeypatch.setattr(check.logfile, "log_to", lambda path: None)
    monkeypatch.setenv("FAKTURACIA_DATA", "")  # restored after the test
    return found


def test_check_announces_new_documents(runs, tmp_path):
    runs.results = [received.AllDownloads(2, False, False)]
    check.main(["--data", str(tmp_path)])
    assert [heading for heading, _ in runs.shown] == ["Nové prijaté doklady: 2"]
    check.main(["--data", str(tmp_path)])
    assert len(runs.shown) == 1


def test_check_waits_for_the_network(runs, tmp_path):
    runs.results = [received.AllDownloads(0, True, True), received.AllDownloads(1, False, False)]
    check.main(["--data", str(tmp_path)])
    assert runs.downloads == 2 and len(runs.shown) == 1
    runs.results = [received.AllDownloads(0, True, True)] * 9
    runs.failing = True
    check.main(["--data", str(tmp_path)])
    assert runs.downloads == 2 + check.ATTEMPTS and "nedarí" in runs.shown[-1][0]


def test_check_leaves_the_work_to_others(runs, tmp_path):
    with locks.held(tmp_path / locks.CHECK):
        check.main(["--data", str(tmp_path)])
    with socket.create_server(("127.0.0.1", 0)) as server:
        (tmp_path / "server-1.txt").write_text(f"127.0.0.1 {server.getsockname()[1]}")
        check.main(["--data", str(tmp_path)])
    check.main(["--data", str(tmp_path / "zmazané")])
    assert runs.downloads == 0 and not (tmp_path / "zmazané").exists()
    check.main(["--data", str(tmp_path)])  # the server crashed and left its record behind
    assert runs.downloads == 1


def test_lock_holds_between_processes(tmp_path):
    path = tmp_path / locks.CHECK
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(path)], cwd=schedule.ROOT, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert other.stdout.readline().strip() == "True"
        with locks.held(path) as free:
            assert not free
    finally:
        other.kill()
        other.communicate()
    with locks.held(path, 5) as free:  # released by the system
        assert free


def test_check_runs_as_a_process(tmp_path):
    subprocess.run([sys.executable, "-m", "app.check", "--data", str(tmp_path)], cwd=schedule.ROOT, check=True)
    assert "Nové doklady: 0." in (tmp_path / "kontrola.log").read_text(encoding="utf-8")


def test_notification_is_optional(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("notify-send")
    monkeypatch.setattr(notify.subprocess, "run", missing)
    notify.show("a", "b")
