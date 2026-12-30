import os
import subprocess

import pytest

from app import version
from app.main import app
from app.web import templates
from web_client import FormClient

BADGE = 'class="dev-badge"'


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
         "-c", "tag.gpgsign=false", *args],
        cwd=root, env=env, check=True, capture_output=True,
    )


@pytest.fixture
def plain(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.1.0"\n', encoding="utf-8")
    return tmp_path


@pytest.fixture
def repo(plain):
    git(plain, "init")
    git(plain, "add", ".")
    git(plain, "commit", "-m", "Prvý")
    return plain


@pytest.mark.parametrize("tag_args", [[], ["-a", "-m", "Vydanie"]])
def test_commit_with_the_version_tag_is_released(repo, tag_args):
    git(repo, "tag", *tag_args, "v1.1.0")
    copy = version.detect(repo)
    assert (copy.version, copy.released, copy.is_dev) == ("1.1.0", True, False)
    assert copy.label == "1.1.0"


def test_commit_after_the_release_is_dev(repo):
    git(repo, "tag", "v1.1.0")
    git(repo, "commit", "--allow-empty", "-m", "Ďalší")
    copy = version.detect(repo)
    assert copy.is_dev
    assert copy.commit and copy.commit in copy.label


@pytest.mark.parametrize("tag", [None, "pokus", "v1.0.0"])
def test_without_the_matching_tag_is_dev(repo, tag):
    if tag:
        git(repo, "tag", tag)
    assert version.detect(repo).is_dev


def test_worktree_is_recognized(repo, tmp_path_factory):
    git(repo, "tag", "v1.1.0")
    tree = tmp_path_factory.mktemp("worktree") / "copy"
    git(repo, "worktree", "add", "--detach", str(tree))
    assert version.detect(tree).released is True


def test_git_variables_of_another_repository_are_ignored(repo, monkeypatch):
    git(repo, "tag", "v1.1.0")
    monkeypatch.setenv("GIT_DIR", str(repo / "inde"))
    assert version.detect(repo).released is True


def test_copy_without_git_folder_inside_another_repository_is_unknown(repo):
    inner = repo / "rozbalene"
    inner.mkdir()
    (inner / "pyproject.toml").write_text('[project]\nversion = "1.1.0"\n', encoding="utf-8")
    copy = version.detect(inner)
    assert (copy.released, copy.is_dev) == (None, False)
    assert copy.label == "1.1.0 · neoverená kópia"


def test_copy_from_the_zip_of_a_release_is_released(plain):
    (plain / version.FILE_LIST).write_text("", encoding="utf-8")
    copy = version.detect(plain)
    assert (copy.released, copy.label) == (True, "1.1.0")


def test_broken_git_folder_is_unknown(plain):
    (plain / ".git").mkdir()
    assert version.detect(plain).released is None


@pytest.mark.parametrize("error", [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 3)])
def test_missing_or_stuck_git_is_unknown(repo, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(version.subprocess, "run", fail)
    assert version.detect(repo).released is None


@pytest.mark.parametrize("released, badge, footer", [
    (True, False, "Verzia 1.1.0<"),
    (False, True, "Verzia 1.1.0 · vývojová kópia (abc1234)<"),
    (None, False, "Verzia 1.1.0 · neoverená kópia<"),
])
def test_page_shows_version_and_dev_badge(monkeypatch, released, badge, footer):
    monkeypatch.setitem(templates.globals, "app_copy", version.Copy("1.1.0", released, "abc1234"))
    page = FormClient(app).get("/firmy").text
    assert (BADGE in page) is badge
    assert footer in page


def test_requests_do_not_run_git(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("git sa nemá spúšťať pri požiadavke")

    monkeypatch.setattr(version.subprocess, "run", fail)
    assert FormClient(app).get("/firmy").status_code == 200
