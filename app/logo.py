"""Company logo: checked and normalised on upload, stored in the company's database
(table `assets`), drawn in the invoice header as a data: URI."""

from __future__ import annotations

import base64
import io
import re

from PIL import Image, ImageOps, UnidentifiedImageError

from . import db

ASSET = "logo"
MAX_BYTES = 500 * 1024
# Raster logos are scaled down to this: 18 mm in the PDF is ~560 dpi at 400 px.
MAX_HEIGHT = 400
MAX_WIDTH = 1600

_SVG_ROOT = re.compile(rb"^\s*(<\?xml[^>]*\?>\s*)?(<!--.*?-->\s*)*(<!DOCTYPE svg[^>\[]*>\s*)?(<!--.*?-->\s*)*<svg[\s>]",
                       re.S | re.I)
# Nothing that runs, loads another file or expands entities.
_SVG_FORBIDDEN = re.compile(rb"<script|<foreignObject|<!ENTITY|javascript:|\son[a-z]+\s*=|"
                            rb"(?:xlink:)?href\s*=\s*[\"'](?!#|data:image/)", re.I)


def prepare(data: bytes) -> tuple[str, bytes]:
    """(mime, bytes) to store. PNG and JPEG are re-encoded (RGB or RGBA, at most
    MAX_HEIGHT px high) so the PDF/A writer gets plain images; SVG is kept as is.
    ValueError with a message for the user otherwise."""
    if not data:
        raise ValueError("Vyber súbor s logom")
    if len(data) > MAX_BYTES:
        raise ValueError(f"Logo je väčšie ako {MAX_BYTES // 1024} kB")
    if _SVG_ROOT.match(data):
        if _SVG_FORBIDDEN.search(data):
            raise ValueError("SVG obsahuje skript alebo odkaz na iný súbor – ulož ho ako čisté SVG alebo PNG")
        return "image/svg+xml", data
    try:
        img = Image.open(io.BytesIO(data))
        fmt = img.format
        if fmt not in ("PNG", "JPEG"):
            raise ValueError("Logo musí byť PNG, JPG alebo SVG")
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise ValueError("Súbor nie je obrázok PNG, JPG ani SVG") from e
    img = ImageOps.exif_transpose(img)
    alpha = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
    img = img.convert("RGBA" if alpha else "RGB")
    img.thumbnail((MAX_WIDTH, MAX_HEIGHT), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    if fmt == "JPEG" and not alpha:
        img.save(out, "JPEG", quality=92)
        return "image/jpeg", out.getvalue()
    img.save(out, "PNG", optimize=True)
    return "image/png", out.getvalue()


def save(data: bytes) -> None:
    mime, data = prepare(data)
    db.set_asset(ASSET, mime, data)


def get() -> tuple[str, bytes, str] | None:
    return db.get_asset(ASSET)


def delete() -> None:
    db.delete_asset(ASSET)


def data_uri() -> str | None:
    found = get()
    if not found:
        return None
    mime, data, _ = found
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"
