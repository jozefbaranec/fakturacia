"""Make the browser favicons from app/static/icon.png. Run it after changing the icon:

uv run python scripts/make_favicon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
SIZES = [(s, s) for s in (16, 32, 48)]


def images() -> dict[str, Image.Image]:
    """File name → full-size image of the favicon."""
    with Image.open(STATIC / "icon.png") as source:
        icon = source.convert("RGBA")
    icon = icon.crop(icon.getchannel("A").getbbox())  # the transparent margin is there only for macOS
    r, g, b, a = icon.split()
    # Swapping red and blue turns the blue background orange and keeps white white and green green.
    return {"favicon.ico": icon, "favicon-dev.ico": Image.merge("RGBA", (b, g, r, a))}


def main(folder: Path = STATIC) -> None:
    for name, image in images().items():
        image.save(folder / name, sizes=SIZES)


if __name__ == "__main__":
    main()
