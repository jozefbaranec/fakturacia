"""Deliver e-mails through Gmail or a custom SMTP server."""

from __future__ import annotations

import os
import smtplib
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from threading import Lock

from . import gmail, tls
from .languages import LANGUAGES

SMTP_SETUP_ERROR = "SMTP server nie je nastavený."
GMAIL_SMTP = {"smtp_host": "smtp.gmail.com", "smtp_port": "587", "smtp_security": "starttls"}
GMAIL_LOGIN_ERROR = ("Google odmietol prihlásenie. Skontroluj adresu a heslo aplikácie. "
                     "Po zmene hesla účtu Google treba vytvoriť nové heslo aplikácie.")


def _split(addrs: str) -> list[str]:
    return [a.strip() for a in (addrs or "").replace(";", ",").split(",") if a.strip()]


def message(inv, settings: dict, language: str) -> tuple[str, str]:
    """Subject and body from the templates for the language."""
    suffix = "" if language == "sk" else f"_{language}"
    return tuple(fill(settings[f"email_{part}{suffix}"], inv, settings, language) for part in ("subject", "body"))


def fill(template: str, inv, settings: dict, language: str = "sk") -> str:
    values = {
        "cislo": inv.number,
        "suma": LANGUAGES[language].money(inv.payable, inv.currency),
        "splatnost": LANGUAGES[language].date(inv.due),
        "vs": inv.variable_symbol,
        "firma": settings.get("company_name", ""),
        "odberatel": inv.buyer.get("name", ""),
    }
    out = template
    for k, v in values.items():
        out = out.replace("{" + k + "}", v)
    return out


def password_env(slug: str) -> str:
    """Name of the .env variable with the SMTP password of one company."""
    return "FAKTURACIA_SMTP_PASSWORD_" + slug.upper().replace("-", "_")


def password(slug: str) -> str:
    """SMTP password of a company; falls back to the shared FAKTURACIA_SMTP_PASSWORD."""
    return os.environ.get(password_env(slug)) or os.environ.get("FAKTURACIA_SMTP_PASSWORD", "")


def setup_error(settings: dict, slug: str) -> str:
    if settings.get("email_provider") == "gmail":
        try:
            gmail.account(slug)
        except gmail.GmailError as exc:
            return str(exc)
    elif not settings.get("smtp_host"):
        return SMTP_SETUP_ERROR
    return ""


@dataclass(frozen=True)
class Delivery:
    """Whom the mail server took the message for. It does not confirm delivery to a mailbox."""
    to: list[str]
    cc: list[str]
    bcc: list[str]
    refused: dict[str, str] = field(default_factory=dict)  # address -> reason

    @property
    def accepted(self) -> list[str]:
        return [a for a in self.to + self.cc + self.bcc if a not in self.refused]

    @property
    def refused_text(self) -> str:
        return ", ".join(f"{address} ({reason})" for address, reason in self.refused.items())


def _refusal(reply: tuple[int, bytes | str]) -> str:
    code, text = reply
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return " ".join(f"{code} {text}".split())


@contextmanager
def _smtp(settings: dict, secret: str):
    """A connected and logged in SMTP server."""
    host = settings["smtp_host"]
    port = int(settings.get("smtp_port") or 587)
    security = settings.get("smtp_security", "starttls")
    ctx = tls.context()
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, context=ctx, timeout=30)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
    with server:
        if security == "starttls":
            server.starttls(context=ctx)
        if settings.get("smtp_user"):
            server.login(settings["smtp_user"], secret)
        yield server


@contextmanager
def _gmail_smtp(email: str, app_password: str):
    try:
        with _smtp(GMAIL_SMTP | {"smtp_user": email}, app_password) as server:
            yield server
    except smtplib.SMTPAuthenticationError as exc:
        raise gmail.GmailError(GMAIL_LOGIN_ERROR) from exc


def _single_address(text: str) -> Address:
    try:
        address = Address(addr_spec=text.strip())
    except (ValueError, HeaderParseError) as exc:
        raise ValueError("Zadaj jednu platnú e-mailovú adresu.") from exc
    if not address.username or not address.domain or "," in text or ";" in text:
        raise ValueError("Zadaj jednu platnú e-mailovú adresu.")
    return address


def connect_gmail(slug: str, email: str, app_password: str) -> None:
    """Save the app password of a Gmail account once Google accepts it."""
    address = _single_address(email).addr_spec
    app_password = "".join(app_password.split())  # Google shows it in groups of four
    if len(app_password) != 16 or not (app_password.isascii() and app_password.isalnum()):
        raise ValueError("Heslo aplikácie má 16 znakov. Bežné heslo k účtu Google sa použiť nedá.")
    try:
        with _gmail_smtp(address, app_password):
            pass
    except OSError as exc:
        raise ValueError("Nepodarilo sa spojiť so serverom Gmailu. Skontroluj pripojenie a skús to znova.") from exc
    gmail.save_app_password(slug, address, app_password)


_sending = 0
_sending_lock = Lock()


def sending() -> bool:
    return _sending > 0


@contextmanager
def _counted():
    global _sending
    with _sending_lock:
        _sending += 1
    try:
        yield
    finally:
        with _sending_lock:
            _sending -= 1


@_counted()
def send(*, settings: dict, slug: str, subject: str, body: str,
         attachments: list[tuple[str, bytes, str, str]], to: str = "", cc: str = "",
         to_self: bool = False, html: str = "") -> Delivery:
    """html: formatted version of body for clients that can show it.

    Raises when no recipient was accepted; some may still be in Delivery.refused."""
    account = None
    if settings.get("email_provider") == "gmail":
        account = gmail.account(slug)
        sender = account.email
    else:
        if not settings.get("smtp_host"):
            raise ValueError(SMTP_SETUP_ERROR)
        sender = settings.get("smtp_from") or settings.get("smtp_user")
    if not sender:
        raise ValueError("Chýba adresa odosielateľa (Nastavenia → E-mailový účet)")

    name, addr = parseaddr(sender)
    if to_self:
        if not addr or not Address(addr_spec=addr).domain:
            raise ValueError("Na zálohovanie nastav platnú adresu odosielateľa.")
        to_addrs, cc_addrs, bcc_addrs = [addr], [], []
    else:
        to_addrs, cc_addrs = _split(to), _split(cc)
        bcc_addrs = _split(settings.get("smtp_bcc", ""))
    if not to_addrs:
        raise ValueError("Chýba adresa príjemcu")
    recipients = to_addrs + cc_addrs + bcc_addrs

    msg = EmailMessage()
    msg["From"] = formataddr((name or settings.get("company_name", ""), addr))
    msg["To"] = ", ".join(to_addrs)
    if cc_addrs:
        msg["Cc"] = ", ".join(cc_addrs)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=addr.split("@")[-1] if "@" in addr else None)
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    for filename, data, maintype, subtype in attachments:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)

    if account and not account.app_password:
        if bcc_addrs:
            msg["Bcc"] = ", ".join(bcc_addrs)
        gmail.send(account, msg)
        return Delivery(to_addrs, cc_addrs, bcc_addrs)

    smtp = _gmail_smtp(account.email, account.app_password) if account else _smtp(settings, password(slug))
    with smtp as server:
        try:
            refused = dict(server.send_message(msg, to_addrs=recipients))
        except smtplib.SMTPRecipientsRefused as exc:
            delivery = Delivery(to_addrs, cc_addrs, bcc_addrs, {a: _refusal(r) for a, r in exc.recipients.items()})
            raise ValueError(f"Server odmietol všetkých príjemcov: {delivery.refused_text}") from exc
    return Delivery(to_addrs, cc_addrs, bcc_addrs, {a: _refusal(r) for a, r in refused.items()})


def send_test(*, settings: dict, slug: str, to: str) -> str:
    recipient = _single_address(to)
    subject = "Testovací e-mail z Fakturácie"
    if company := settings.get("company_name"):
        subject += f" – {company}"
    body = "Odosielanie e-mailov z aplikácie Fakturácia funguje."
    send(settings=settings | {"smtp_bcc": ""}, slug=slug, to=recipient.addr_spec, cc="",
         subject=subject, body=body, attachments=[])
    return recipient.addr_spec
