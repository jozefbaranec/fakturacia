"""A failed update of the validation rules must leave the working ones in place."""

import pytest

from scripts import update_rules


def _snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def rules(tmp_path, monkeypatch):
    folder = tmp_path / "rules"
    for name in update_rules.OPEN_RULES + ("peppol",):
        (folder / name).mkdir(parents=True)
        (folder / name / "rule.txt").write_text(f"old {name}")
    (folder / "VERSIONS.txt").write_text("old")
    monkeypatch.setattr(update_rules, "RULES", folder)
    return folder


@pytest.mark.parametrize("peppol_only", [False, True])
def test_failed_download_keeps_current_rules(rules, monkeypatch, peppol_only):
    def stage_open(staging):
        for name in update_rules.OPEN_RULES:
            (staging / name).mkdir()

    def fail(_url):
        raise OSError("offline")

    monkeypatch.setattr(update_rules, "stage_open_rules", stage_open)
    monkeypatch.setattr(update_rules, "fetch", fail)
    before = _snapshot(rules)
    with pytest.raises(OSError, match="offline"):
        update_rules.update(peppol_only)
    assert _snapshot(rules) == before


def test_failed_replacement_restores_current_rules(rules, tmp_path):
    staging = tmp_path / "staging"
    (staging / "ubl-2.1").mkdir(parents=True)
    (staging / "ubl-2.1" / "rule.txt").write_text("new")
    before = _snapshot(rules)
    with pytest.raises(FileNotFoundError):  # en16931 was not staged
        update_rules.replace_rules(staging, ("ubl-2.1", "en16931"))
    assert _snapshot(rules) == before


def test_successful_replacement(rules, tmp_path):
    staging = tmp_path / "staging"
    (staging / "peppol").mkdir(parents=True)
    (staging / "peppol" / "new.txt").write_text("new")
    update_rules.replace_rules(staging, ("peppol",))
    assert _snapshot(rules / "peppol") == {"new.txt": b"new"}
    assert (rules / "en16931" / "rule.txt").read_text() == "old en16931"
