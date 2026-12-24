"""Pango for Windows is downloaded from a WeasyPrint release (app/pango.py)."""

import hashlib
import io
import os
import subprocess
import sys
import zipfile

import pytest

from app import pango

PREFIX = "onedir/weasyprint/"


@pytest.fixture
def release(tmp_path, monkeypatch):
    files = ["weasyprint.exe", "_internal/libpango-1.0-0.dll", "_internal/zlib1.dll", "_internal/python314.dll",
             "_internal/libcrypto-3.dll", "_internal/ucrtbase.dll", "_internal/zopfli.libs/libother.dll",
             "_internal/etc/fonts/fonts.conf", "_internal/etc/fonts/conf.d/45-latin.conf"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in files:
            archive.writestr(PREFIX + name, name)
    data = buffer.getvalue()
    monkeypatch.setattr(pango, "_download", lambda: data)
    monkeypatch.setattr(pango, "SHA256", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(pango, "FOLDER", tmp_path / ".pango" / pango.VERSION)
    monkeypatch.setattr(pango.sys, "platform", "win32")
    return pango.FOLDER


def test_only_the_needed_files_are_unpacked(release):
    pango.install()
    found = {p.relative_to(release).as_posix() for p in release.rglob("*") if p.is_file()}
    assert found == {"bin/libpango-1.0-0.dll", "bin/zlib1.dll", "etc/fonts/fonts.conf",
                     "etc/fonts/conf.d/45-latin.conf"}
    assert [p.name for p in release.parent.iterdir()] == [pango.VERSION]


def test_changed_archive_is_refused(release, monkeypatch, capsys):
    monkeypatch.setattr(pango, "SHA256", "0" * 64)
    monkeypatch.setattr(pango, "_problem", lambda: "cannot load library")
    assert pango.main() == 1
    assert "kontrolný súčet" in capsys.readouterr().out
    assert not release.exists()


def test_working_pango_is_kept(release, monkeypatch):
    monkeypatch.setattr(pango, "_problem", lambda: "")
    assert pango.main() == 0
    assert not release.exists()


def test_missing_pango_is_downloaded(release, monkeypatch):
    monkeypatch.setattr(pango, "_problem", lambda: "" if release.exists() else "cannot load library")
    assert pango.main() == 0
    assert (release / "bin" / "libpango-1.0-0.dll").exists()


def test_downloaded_pango_replaces_the_setting(release, monkeypatch):
    monkeypatch.setenv("WEASYPRINT_DLL_DIRECTORIES", "C:\\msys64\\ucrt64\\bin")
    pango.activate()
    assert os.environ["WEASYPRINT_DLL_DIRECTORIES"] == "C:\\msys64\\ucrt64\\bin"
    pango.install()
    pango.activate()
    assert os.environ["WEASYPRINT_DLL_DIRECTORIES"] == str(release / "bin")


def test_fonts_are_found():
    """Fontconfig without its configuration only warns and the PDF has squares instead of letters."""
    code = ("from app import pdf; import sys; "
            "sys.stdout.buffer.write(pdf.HTML(string='<p style=\"font-family: sans-serif\">Žltý kôň').write_pdf())")
    done = subprocess.run([sys.executable, "-c", code], cwd=pango.ROOT, capture_output=True)
    errors = done.stderr.decode(errors="replace")
    assert done.returncode == 0, errors
    assert "fontconfig" not in errors.lower()
    import pypdf
    assert "Žltý kôň" in pypdf.PdfReader(io.BytesIO(done.stdout)).pages[0].extract_text()
