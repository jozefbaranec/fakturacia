import importlib.util
from pathlib import Path

import pytest
from lxml import html
from PIL import Image

from app import version
from app.main import app
from app.web import templates
from web_client import FormClient

REPO = Path(__file__).resolve().parent.parent
STATIC = REPO / "app" / "static"


@pytest.mark.parametrize("released, name", [(True, "favicon.ico"), (None, "favicon.ico"), (False, "favicon-dev.ico")])
def test_page_links_to_a_favicon_that_loads(monkeypatch, released, name):
    copy = version.Copy("1.1.0", released, "abc1234")
    monkeypatch.setattr(version, "CURRENT", copy)
    monkeypatch.setitem(templates.globals, "app_copy", copy)
    client = FormClient(app)
    [url] = html.fromstring(client.get("/firmy").text).xpath("//head/link[@rel='icon']/@href")
    assert url.startswith(f"/static/{name}?v=")
    for path in (url, "/favicon.ico"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/")
        assert response.content == (STATIC / name).read_bytes()


def test_favicons_match_the_app_icon(tmp_path):
    spec = importlib.util.spec_from_file_location("make_favicon", REPO / "scripts" / "make_favicon.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    script.main(tmp_path)
    for name in ("favicon.ico", "favicon-dev.ico"):
        with Image.open(STATIC / name) as saved, Image.open(tmp_path / name) as fresh:
            assert saved.ico.sizes() == fresh.ico.sizes() == set(script.SIZES)
            for size in script.SIZES:
                image = saved.ico.getimage(size).convert("RGBA")
                assert image.tobytes() == fresh.ico.getimage(size).convert("RGBA").tobytes(), (name, size)
                assert image.getchannel("A").getbbox() == (0, 0, *size)  # no transparent margin
