"""Release notes: read from the public feed on GitHub and reduced to safe HTML."""

from __future__ import annotations

from html import escape

import lxml.html
from lxml import etree

ATOM = "{http://www.w3.org/2005/Atom}"
# Everything else loses its tag and attributes, only the text stays.
KEPT = {"p", "ul", "ol", "li", "strong", "em", "code", "pre", "blockquote", "del"}
HEADINGS = {"h1": "h3", "h2": "h3", "h3": "h4", "h4": "h4", "h5": "h4", "h6": "h4"}  # below the version
DROPPED = {"script", "style", "template", "iframe", "object", "svg", "math"}


def _render(node) -> str:
    """Builds new HTML instead of editing the received one, so nothing unknown can get through."""
    inner = escape(node.text or "") + "".join(_render(child) + escape(child.tail or "") for child in node)
    tag = node.tag
    if not isinstance(tag, str) or tag in DROPPED:  # not a string: a comment
        return ""
    if tag == "br":
        return "<br>"
    if tag == "a" and node.get("href", "").startswith("https://"):
        return f'<a href="{escape(node.get("href"))}" target="_blank" rel="noopener noreferrer">{inner}</a>'
    tag = HEADINGS.get(tag, tag if tag in KEPT else "")
    return f"<{tag}>{inner}</{tag}>" if tag else inner


def clean(html: str) -> str:
    return _render(lxml.html.fragment_fromstring(html, create_parent="div")).strip() if html.strip() else ""


def parse(feed: bytes) -> list[dict[str, str]]:
    """Tag, date and safe HTML of every release in the feed. Raises ValueError."""
    try:
        root = etree.fromstring(feed, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as exc:
        raise ValueError(f"neplatný zoznam vydaní ({exc})") from exc
    found = []
    for entry in root.iter(f"{ATOM}entry"):
        link = entry.find(f"{ATOM}link")
        html = clean(entry.findtext(f"{ATOM}content") or "")
        if link is not None and html:
            found.append({"tag": link.get("href", "").rpartition("/")[2],
                          "date": (entry.findtext(f"{ATOM}updated") or "")[:10], "html": html})
    return found
