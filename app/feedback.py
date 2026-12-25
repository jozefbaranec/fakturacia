"""Bug reports and feature requests: open GitHub issues, a prefilled new issue and an e-mail instead of it."""

from __future__ import annotations

import json
import platform
import time
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from . import updates, version

# Mailbox for people without a GitHub account. If empty, the app offers no e-mail.
MAINTAINER_EMAIL = "fakturacia@zpis.sk"

ISSUES_URL = f"{updates.PROJECT_URL}/issues"
SECURITY_URL = f"{updates.PROJECT_URL}/security/advisories/new"
# Works without an account, at most 60 requests an hour from one address, hence the cache.
API_URL = "https://api.github.com/repos/jozefbaranec/fakturacia/issues?state=open&per_page=100"
MAX_RESPONSE = 5_000_000  # bytes
CACHE_TTL = 10 * 60  # seconds
# GitHub refuses addresses over about 8 kB, and its sign-in page encodes this one once more.
MAX_URL = 4500

# kind -> (name, issue form in .github/ISSUE_TEMPLATE, id of its description field)
KINDS = {"chyba": ("Chyba", "chyba.yml", "popis"), "navrh": ("Návrh", "navrh.yml", "problem")}

_cache: tuple[float, list[Issue]] | None = None


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    kind: str
    votes: int

    @property
    def url(self) -> str:
        return f"{ISSUES_URL}/{self.number}"

    @property
    def support_mail(self) -> str:
        return mailto(f"Podporujem #{self.number}: {self.title}", f"Aj mne by pomohlo: {self.title}\n{self.url}")


def open_issues() -> list[Issue]:
    """Most supported first. Raises OSError or ValueError when GitHub cannot be read."""
    global _cache
    if _cache and time.monotonic() - _cache[0] < CACHE_TTL:
        return _cache[1]
    with updates.open_url(API_URL, "GET") as response:
        data = json.loads(response.read(MAX_RESPONSE))
    try:
        found = [Issue(number=int(i["number"]), title=str(i["title"]),
                       kind="chyba" if any(label["name"] == "bug" for label in i["labels"]) else "navrh",
                       votes=int(i["reactions"]["+1"]))
                 for i in data if "pull_request" not in i]
    except (KeyError, TypeError) as exc:
        raise ValueError("neznáma odpoveď GitHubu") from exc
    found.sort(key=lambda i: (-i.votes, -i.number))
    _cache = (time.monotonic(), found)
    return found


def system() -> str:
    if mac := platform.mac_ver()[0]:
        return f"macOS {mac}"
    return f"{platform.system()} {platform.release()}".strip()


@dataclass(frozen=True)
class Report:
    kind: str
    title: str
    text: str

    @classmethod
    def from_form(cls, form) -> Report:
        kind, title, text = (str(form.get(k) or "").strip() for k in ("kind", "title", "text"))
        title = " ".join(title.split())
        if kind not in KINDS or not title or not text:
            raise ValueError("Vyplň názov aj opis.")
        return cls(kind, title, text)

    @property
    def github_url(self) -> str:
        _, template, field = KINDS[self.kind]
        values = {"template": template, "title": self.title, field: self.text}
        if self.kind == "chyba":
            values |= {"system": system(), "verzia": version.CURRENT.label}
        url = f"{ISSUES_URL}/new?{urlencode(values)}"
        if len(url) > MAX_URL:
            raise ValueError("Opis je na predvyplnenie pridlhý. Skráť ho, zvyšok doplníš na GitHube.")
        return url

    @property
    def subject(self) -> str:
        return f"{KINDS[self.kind][0]}: {self.title}"

    @property
    def body(self) -> str:
        return f"{self.text}\n\nVerzia aplikácie: {version.CURRENT.label}\nSystém: {system()}\n"

    @property
    def mailto(self) -> str:
        return mailto(self.subject, self.body)


def mailto(subject: str, body: str) -> str:
    # Mail programs do not read + as a space, and lines end with CRLF (RFC 6068).
    body = "\r\n".join(body.splitlines())
    return f"mailto:{MAINTAINER_EMAIL}?subject={quote(subject, safe='')}&body={quote(body, safe='')}"
