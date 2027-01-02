"""Fakturácia – local invoicing app (FastAPI)."""

from __future__ import annotations

import asyncio
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import date, timedelta
from itertools import groupby
from threading import Event, Thread
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from starlette._utils import get_route_path
from starlette.websockets import WebSocket

from . import (ai, backups, bank_payments, banks, db, exchange_rates, feedback, fuel_check, fuel_prices, gmail, history, holidays, invoices, journal, languages, licensing, logbook, logo, mailer,
               payment_qr, pdf,
               peppol, peppol_invoices, places, profiles, receipts, received, registry, scanner, schedule, settings_rows, statement, tasks, travel, travel_batch, travel_export, travel_plans, travel_prompt, ubl, ubl_diff,
               updates, validate, vat, version, vies, xlsx)
from .filters import REMEMBERED, Filter, FilterRoute
from .calc import Line, dec, fmt_num, fmt_price, parse_item_number
from .invoices import PARTNER_FIELDS
from .autoexit import SOCKET_PATH
from .sapi import PeppolError
from .security import (LocalHostMiddleware, allowed_hosts, csrf_cookie, protect_forms, same_origin_socket,
                       set_csrf_cookie)
from .web import BASE, initial, templates, ui


def _load_env() -> None:
    env = BASE.parent / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()
profiles.migrate_legacy()

_PROFILE_URL = re.compile(r"^/p/([^/]+)(/.*)?$")
# Paths that do not belong to a single company.
_GLOBAL_PATHS = ("/firmy", "/static", "/aktualizacia", "/podnety", "/favicon.ico", "/favicon.svg")


class ProfileMiddleware:
    """/p/<slug>/faktury/... → the route /faktury/... working on <slug>'s database.
    The prefix becomes the ASGI root_path, so routes stay profile-agnostic."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        m = _PROFILE_URL.match(path)
        if not m:
            if path == "/" or path.startswith(_GLOBAL_PATHS):
                token, action = db.use(None), journal.begin(journal.Action(scope))
                try:
                    return await self.app(scope, receive, send)
                finally:
                    journal.end(action)
                    db.release(token)
            # an old bookmark like /faktury/12: fine when there is only one company
            only = profiles.list_all()
            target = f"/p/{only[0].slug}{path}" if len(only) == 1 else "/firmy"
            if scope.get("query_string") and len(only) == 1:
                target += "?" + scope["query_string"].decode("latin-1")
            return await RedirectResponse(target, status_code=307)(scope, receive, send)
        slug, rest = m.group(1), m.group(2)
        if not profiles.exists(slug):
            return await HTMLResponse("Firma neexistuje", status_code=404)(scope, receive, send)
        if not rest:
            return await RedirectResponse(f"/p/{slug}/faktury")(scope, receive, send)
        token = db.use(profiles.path_of(slug))
        try:
            scope = dict(scope, root_path=scope.get("root_path", "") + f"/p/{slug}")
            action = journal.begin(journal.Action(scope))  # everything this request writes is one change
            try:
                await self.app(scope, receive, send)
            finally:
                journal.end(action)
        finally:
            db.release(token)


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop = Event()
    worker = Thread(target=backups.run_daily, args=(stop,), name="fakturacia-backups")
    worker.start()
    # Not joined: waiting for GitHub must not delay the exit.
    Thread(target=updates.run_daily, args=(stop,), name="fakturacia-updates", daemon=True).start()
    Thread(target=received.run, args=(stop,), name="fakturacia-received", daemon=True).start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.to_thread(worker.join)


app = FastAPI(title="Fakturácia", lifespan=lifespan, dependencies=[Depends(protect_forms)])
app.state.allowed_hosts = allowed_hosts()
app.router.route_class = FilterRoute  # before the first page
app.add_middleware(ProfileMiddleware)
app.add_middleware(LocalHostMiddleware)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Browsers ask for it on their own where no page links to an icon, e.g. for an open PDF."""
    return FileResponse(BASE / "static" / version.CURRENT.favicon, headers={"Cache-Control": "no-cache"})


@app.get("/favicon.svg", include_in_schema=False)
def company_favicon(pismeno: str = ""):
    """The icon with a company's letter, so that tabs of several companies can be told apart."""
    svg = templates.get_template("favicon.svg").render(letter=initial(pismeno))
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})


def _auto_exit() -> bool:
    """Set by `python -m app --auto-exit`."""
    return getattr(app.state, "auto_exit", False)


async def presence(websocket: WebSocket) -> None:
    """Held open by every page; AutoExit counts it."""
    if not _auto_exit() or not same_origin_socket(websocket):
        return await websocket.close()
    await websocket.accept()
    while (await websocket.receive())["type"] != "websocket.disconnect":
        pass


async def draft(websocket: WebSocket) -> None:
    """Held open by a page with unsaved work (static/draft.js), which an update must not interrupt."""
    if not same_origin_socket(websocket):
        return await websocket.close()
    await websocket.accept()
    with updates.draft():
        while (await websocket.receive())["type"] != "websocket.disconnect":
            pass


# Not FastAPI routes: the app-wide form protection depends on an HTTP request.
app.router.add_websocket_route(SOCKET_PATH, presence)
app.router.add_websocket_route("/rozpisane", draft)


def _can_install() -> bool:
    """Only a verified release started by `python -m app`, which can restart itself."""
    return version.CURRENT.released is True and getattr(app.state, "install_update", None) is not None


def _prefix() -> str:
    path = db.current_path()
    return f"/p/{path.stem}" if path else ""


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("msg", request.query_params.get("msg", ""))
    ctx.setdefault("err", request.query_params.get("err", ""))
    ctx["P"] = _prefix()
    ctx["auto_exit"] = _auto_exit()
    ctx["route"] = get_route_path(request.scope)
    ctx["update_tag"] = tag = updates.available()
    ctx["update_installable"] = _can_install()
    ctx["update_result"] = updates.last_result()
    if db.current_path():
        ctx.setdefault("company", db.get_settings().get("company_name") or db.current_path().stem)
        ctx["unseen_received"] = received.unseen()
        ctx["open_tasks"] = tasks.count_open()
        change = request.query_params.get("zmena", "")  # from redirect()
        if ctx["msg"] and change.isdecimal() and len(change) < 19 and history.can_undo(int(change)):
            ctx["undo_id"] = int(change)
    cookie = csrf_cookie(request)
    ctx["csrf_token"] = cookie or secrets.token_urlsafe(32)
    response = ui.TemplateResponse(request, name, ctx, headers={"Cache-Control": "no-store"})
    if cookie is None:
        set_csrf_cookie(request, response, ctx["csrf_token"])
    return response


def redirect(url: str, msg: str = "", err: str = "") -> RedirectResponse:
    if url.startswith("/") and not url.startswith(("/p/", "/firmy")):
        url = _prefix() + url
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
        change = journal.last_change(db.current_path())
        if change and history.can_undo(change):  # render() offers it
            url += f"&zmena={change}"
    if err:
        url += ("&" if "?" in url else "?") + "err=" + quote(err)
    return RedirectResponse(url, status_code=303)


def _partners(include_archived: bool = False):
    with db.tx() as c:
        sql = "SELECT * FROM partners"
        if not include_archived:
            sql += " WHERE archived = 0"
        return [dict(r) for r in c.execute(sql + " ORDER BY name COLLATE NOCASE")]


def _settings_ready(s: dict) -> bool:
    return all(s.get(k) for k in ("company_name", "company_ico", "iban"))


@app.get("/")
def home():
    if db.current_path():
        return redirect("/faktury")
    only = profiles.list_all()
    return RedirectResponse(f"/p/{only[0].slug}/faktury" if len(only) == 1 else "/firmy")


# ---------------- invoices ----------------

@app.get("/faktury", response_class=HTMLResponse)
def invoice_list(request: Request, status: Filter = "", q: Filter = "", year: Annotated[str | None, REMEMBERED] = None):
    all_invoices = invoices.list_all()
    by_year = {}
    for inv in all_invoices:
        by_year.setdefault(f"{inv.issue.year:04d}", []).append(inv)
    this_year = f"{date.today().year:04d}"
    years = by_year.keys() | {this_year}
    # an empty value is the explicit choice "all years"; a missing or unknown year means the current one
    if year != "" and year not in years:
        year = this_year
    period_invoices = by_year.get(year, []) if year else all_invoices
    # the summary follows the year and the search; the status tabs only narrow the table
    found = invoices.filter_list(period_invoices, "", q)
    items = invoices.filter_list(found, status)
    unpaid = invoices.filter_list(found, "unpaid")
    unpaid_totals = {}
    for inv in unpaid:
        unpaid_totals[inv.currency] = unpaid_totals.get(inv.currency, dec(0)) + inv.balance
    settings = db.get_settings()
    last_year = date.today().year - 1
    turnover_totals = {}
    for inv in found:
        turnover_totals[inv.currency] = turnover_totals.get(inv.currency, dec(0)) + inv.totals.gross
    return render(
        request, "invoices.html", invoices=items, status=status, q=q,
        year=year, years=sorted(years, reverse=True), has_invoices=bool(all_invoices),
        unpaid_totals=sorted(unpaid_totals.items()) or [("EUR", dec(0))],
        turnover_totals=sorted(turnover_totals.items()) or [("EUR", dec(0))],
        unpaid_count=len(unpaid),
        overdue_count=sum(1 for v in unpaid if v.is_overdue),
        settings_ready=_settings_ready(settings),
        today=date.today().isoformat(),
        license_notice=None if settings["license_notice_hidden"] == str(last_year)
        else licensing.notice(by_year, last_year),
    )


@app.post("/licencia/skryt")
async def license_notice_hide(request: Request):
    year = str((await request.form()).get("year") or "")
    if year.isdecimal():
        db.save_settings({"license_notice_hidden": year})
    return redirect("/faktury")


def _invoice_form_ctx(header: dict, items: list[dict], *, raw: bool = False, partner_id: int | None = None,
                      item_errors: dict[int, dict[str, str]] | None = None) -> dict:
    """partner_id: the partner of the edited invoice, offered even when archived."""
    settings = db.get_settings()
    partners = [p for p in _partners(include_archived=True) if not p["archived"] or p["id"] == partner_id]
    try:
        default_due_days = invoices.default_due_days(settings)
    except invoices.DueDaysError:  # an existing invoice can be edited even so
        default_due_days = None
    due_days = {}  # partners with an unusable value are left out
    for p in partners:
        try:
            due_days[p["id"]] = invoices.partner_due_days(p, default_due_days)
        except invoices.PartnerDueDaysError:
            pass
    if not raw:
        advance = dec(header.get("advance_amount"))
        header = dict(header, advance_amount=fmt_price(advance) if advance else "",
                      vat_text=vat.custom_text(header.get("vat_text", "")))
        # Only stored values and defaults need formatting. Submitted strings must
        # reach the template unchanged, including values that failed validation.
        items = [
            dict(it, quantity=fmt_num(dec(it.get("quantity"), "1")),
                 unit_price=fmt_price(dec(it["unit_price"])) if "unit_price" in it else "",
                 vat_rate=fmt_num(dec(it.get("vat_rate", settings["default_vat_rate"]))))
            for it in items or [{}]
        ]
    return {"h": header, "items": items or [{}], "partners": partners,
            "regimes": {p["id"]: vat.suggest(settings["company_ic_dph"], p) for p in partners},
            "qr_codes": {p["id"]: payment_qr.suggest(p, header.get("currency") or "EUR") for p in partners},
            "REGIMES": vat.REGIMES, "default_due_days": default_due_days, "due_days": due_days,
            "settings": settings, "item_errors": item_errors or {}}


class InvoiceFormError(ValueError):
    def __init__(self, item_errors: dict[int, dict[str, str]]):
        super().__init__("Oprav označené číselné hodnoty položiek.")
        self.item_errors = item_errors


async def _invoice_form_error(request: Request, invoice_id: int | None, error: ValueError) -> HTMLResponse:
    form = await request.form()
    item_errors = error.item_errors if isinstance(error, InvoiceFormError) else None
    partner_id = _get(invoice_id).partner_id if invoice_id else None
    return render(request, "invoice_form.html", invoice_id=invoice_id, err=str(error),
                  **_invoice_form_ctx(dict(form), _raw_from_form(form), raw=True, partner_id=partner_id,
                                      item_errors=item_errors))


@app.get("/faktury/nova", response_class=HTMLResponse)
def invoice_new(request: Request, partner_id: int | None = None, kopia: int | None = None):
    s = db.get_settings()
    src = invoices.load(kopia) if kopia else None
    try:
        header = invoices.defaults_for_new(s, src.partner_id if src else partner_id)
    except invoices.NumberFormatError:
        return redirect("/nastavenia", err="Pred vystavením faktúry oprav formát čísla v nastaveniach.")
    except invoices.PartnerDueDaysError as e:
        return redirect(f"/partneri/{e.partner_id}", err=str(e))
    except invoices.DueDaysError:
        return redirect("/nastavenia", err="Pred vystavením faktúry oprav predvolenú splatnosť v nastaveniach.")
    items: list[dict] = []
    if src:
        header.update({
            "partner_id": src.partner_id,
            "currency": src.currency,
            "vat_regime": src.vat_regime,
            "vat_text": src.vat_text,
            "qr_code": src.qr_code,
            "pdf_language": src.pdf_language,
            "buyer_reference": src.buyer_reference,
            "order_reference": "",
            "note": src.note,
            "footer_note": src.footer_note,
        })
        items = src.items
    ctx = _invoice_form_ctx(header, items)
    if header["partner_id"] and header["partner_id"] not in {p["id"] for p in ctx["partners"]}:
        ctx["err"] = "Pôvodný odberateľ je archivovaný. Vyber iného alebo ho najprv obnov v časti Partneri."
    return render(request, "invoice_form.html", invoice_id=None, **ctx)


async def _parse_invoice_form(request: Request) -> tuple[dict, list[Line]]:
    form = await request.form()
    header = {k: (form.get(k) or "").strip() for k in [
        "number", "partner_id", "issue_date", "delivery_date", "due_date", "variable_symbol",
        "constant_symbol", "buyer_reference", "order_reference", "currency", "note", "footer_note",
    ]}
    header["currency"] = header["currency"] or "EUR"
    if "advance_amount" in form:
        header["advance_amount"] = (form.get("advance_amount") or "").strip()
    for key in ("vat_regime", "vat_text", "pdf_language", "qr_code"):
        if key in form:
            header[key] = (form.get(key) or "").strip()
    lines = []
    item_errors = {}
    for index, item in enumerate(_raw_from_form(form)):
        if not item["description"].strip() and not item["unit_price"].strip():
            continue
        values = {}
        errors = {}
        for field, label, default in (("quantity", "Množstvo", "1"),
                                      ("unit_price", "Cena", "0"),
                                      ("vat_rate", "DPH", "0")):
            try:
                values[field] = parse_item_number(item[field], label, default)
            except ValueError as e:
                errors[field] = str(e)
        if errors:
            item_errors[index] = errors
        else:
            lines.append(Line(description=item["description"].strip(), unit=item["unit"], **values))
    if item_errors:
        raise InvoiceFormError(item_errors)
    if not header["partner_id"]:
        raise ValueError("Vyber odberateľa")
    if not header["number"]:
        raise ValueError("Vyplň číslo faktúry")
    header["refresh"] = form.get("refresh_snapshots") == "1"
    return header, lines


@app.post("/faktury/nova")
async def invoice_create(request: Request):
    try:
        header, lines = await _parse_invoice_form(request)
        new_id = invoices.save(None, header, lines, True)
    except ValueError as e:
        return await _invoice_form_error(request, None, e)
    return redirect(f"/faktury/{new_id}", msg="Faktúra bola vystavená")


def _raw_from_form(form) -> list[dict]:
    return [
        {"description": d, "quantity": q, "unit": u, "unit_price": p, "vat_rate": v}
        for d, q, u, p, v in zip(form.getlist("desc"), form.getlist("qty"), form.getlist("unit"),
                                 form.getlist("price"), form.getlist("vat"))
    ]


def _get(invoice_id: int):
    inv = invoices.load(invoice_id)
    if not inv:
        raise HTTPException(404, "Faktúra neexistuje")
    return inv


@app.get("/faktury/{invoice_id}", response_class=HTMLResponse)
def invoice_detail(request: Request, invoice_id: int):
    inv = _get(invoice_id)
    return render(request, "invoice_detail.html", inv=inv, today=date.today().isoformat(),
                  check=_check_xml(inv), REGIMES=vat.REGIMES, missing_ids=ubl.parties_without_endpoint(inv))


def _check_xml(inv) -> validate.Result | str:
    """Validation result, or an error message if the validator itself failed."""
    try:
        return validate.validate(ubl.build(inv))
    except Exception as e:  # missing rules, Saxon problem… – show it, don't break the page
        return f"Validáciu XML sa nepodarilo spustiť: {e}"


@app.get("/faktury/{invoice_id}/upravit", response_class=HTMLResponse)
def invoice_edit(request: Request, invoice_id: int):
    inv = _get(invoice_id)
    if inv.locked:
        return redirect(f"/faktury/{invoice_id}", err=invoices.SENT_LOCK)
    return render(request, "invoice_form.html", invoice_id=invoice_id,
                  **_invoice_form_ctx(inv.row, inv.items, partner_id=inv.partner_id))


@app.post("/faktury/{invoice_id}/upravit")
async def invoice_update(request: Request, invoice_id: int):
    inv = _get(invoice_id)
    try:
        header, lines = await _parse_invoice_form(request)
        refresh = header.pop("refresh") or str(inv.partner_id) != header["partner_id"]
        invoices.save(invoice_id, header, lines, refresh)
    except ValueError as e:
        return await _invoice_form_error(request, invoice_id, e)
    return redirect(f"/faktury/{invoice_id}", msg="Faktúra bola uložená")


@app.post("/faktury/{invoice_id}/uhrada")
async def invoice_paid(request: Request, invoice_id: int):
    form = await request.form()
    detail = f"/faktury/{invoice_id}"
    back = form.get("back")
    if back not in {f"/faktury?status={status}" for status in ("", "unpaid", "overdue", "paid")}:
        back = detail
    else:
        # an empty year is kept: it means all years, a missing one the current year
        filters = urlencode({key: form[key] for key in ("year", "q") if key in form})
        if filters:
            back += "&" + filters
    try:
        added = invoices.settle(invoice_id, (form.get("paid_date") or "").strip())
    except ValueError as e:
        return redirect(detail, err=str(e))
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect(back, msg="Úhrada zaznamenaná" if added else "Faktúra je vyrovnaná")


@app.post("/faktury/{invoice_id}/uhrady")
@app.post("/faktury/{invoice_id}/uhrady/{payment_id}")
async def invoice_payment_save(request: Request, invoice_id: int, payment_id: int | None = None):
    form = await request.form()
    detail = f"/faktury/{invoice_id}"
    try:
        invoices.save_payment(
            invoice_id, (form.get("amount") or "").strip(),
            (form.get("payment_date") or "").strip(), payment_id, submission=str(form.get("payment_key") or ""),
        )
    except ValueError as e:
        return redirect(detail, err=str(e))
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect(detail, msg="Úhrada bola uložená")


@app.post("/faktury/{invoice_id}/uhrady/{payment_id}/zmazat")
def invoice_payment_delete(invoice_id: int, payment_id: int):
    try:
        invoices.delete_payment(invoice_id, payment_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect(f"/faktury/{invoice_id}", msg="Úhrada bola odstránená")


@app.post("/faktury/{invoice_id}/zmazat")
def invoice_delete(invoice_id: int):
    try:
        invoices.delete(invoice_id)
    except ValueError as e:
        return redirect(f"/faktury/{invoice_id}", err=str(e))
    return redirect("/faktury", msg="Faktúra bola zmazaná")


@app.get("/faktury/{invoice_id}/pdf")
def invoice_pdf(invoice_id: int, download: int = 0):
    inv = _get(invoice_id)
    disp = "attachment" if download else "inline"
    return Response(pdf.build(inv), media_type="application/pdf",
                    headers={"Content-Disposition": pdf.content_disposition(disp, pdf.pdf_filename(inv))})


@app.get("/faktury/{invoice_id}/xml")
def invoice_xml(invoice_id: int):
    inv = _get(invoice_id)
    return Response(ubl.build(inv), media_type="application/xml",
                    headers={"Content-Disposition": pdf.content_disposition("attachment", pdf.xml_filename(inv))})


@app.get("/faktury/{invoice_id}/nahlad", response_class=HTMLResponse)
def invoice_preview(invoice_id: int):
    return HTMLResponse(pdf.render_html(_get(invoice_id)))


@app.post("/faktury/{invoice_id}/jazyk")
async def invoice_language(request: Request, invoice_id: int):
    _get(invoice_id)
    try:
        invoices.set_language(invoice_id, str((await request.form()).get("pdf_language", "")))
    except ValueError as e:
        return redirect(f"/faktury/{invoice_id}", err=str(e))
    return redirect(f"/faktury/{invoice_id}", msg="Jazyk PDF bol zmenený")


def _send_page(request: Request, inv, **ctx) -> HTMLResponse:
    """Ways to send an invoice; ctx may bring back what the user has already filled in."""
    s, slug = db.get_settings(), db.current_path().stem
    connection = peppol.connection(slug)
    postman = peppol.connectors()[connection.connector] if connection else None
    setup_error = mailer.setup_error(s, slug)
    messages = {code: mailer.message(inv, s, code) for code in languages.LANGUAGES}
    subject, body = messages[inv.pdf_language]
    return render(request, "invoice_send.html", **{
        "inv": inv, "today": date.today().isoformat(),
        "to": inv.buyer.get("email", ""), "cc": inv.buyer.get("email_cc", ""),
        "subject": subject, "body": body, "messages": messages,
        "email_setup_error": setup_error, "email_on": not setup_error,
        "check": _check_xml(inv), "attach_xml": True,
        "pdf_name": pdf.pdf_filename(inv), "xml_name": pdf.xml_filename(inv),
        "peppol_connection": connection, "peppol_problem": peppol_invoices.problem(inv, connection),
        "peppol_receiver": ubl.participants(inv)[1], "peppol_mandatory": peppol_invoices.is_mandatory(inv),
        "peppol_label": postman.label if postman else "", "peppol_test": bool(postman and postman.test),
    } | ctx)


@app.get("/faktury/{invoice_id}/odoslat", response_class=HTMLResponse)
def invoice_send_form(request: Request, invoice_id: int, jazyk: str = ""):
    """jazyk: chosen in an attempt that failed."""
    inv = _get(invoice_id)
    return _send_page(request, inv.in_language(jazyk) if jazyk in languages.LANGUAGES else inv)


@app.post("/faktury/{invoice_id}/odoslat")
async def invoice_send(request: Request, invoice_id: int):
    inv = _get(invoice_id)
    form = await request.form()
    retry = form.get("retry") == "1"  # only for the addresses refused before
    by_email = "to" in form
    sent = ""
    try:
        language = languages.check(form.get("pdf_language") or inv.pdf_language)
    except ValueError as e:
        return _send_page(request, inv, err=str(e))
    if not retry and form.get("peppol") == "1":
        # before the e-mail, so that both carry the same XML
        try:
            document = await run_in_threadpool(peppol_invoices.send, db.current_path().stem, invoice_id,
                                               unregistered=form.get("unregistered") == "1")
        except PeppolError as e:
            filled = {k: form.get(k, "") for k in ("to", "cc", "subject", "body")} if by_email else {}
            return _send_page(request, _get(invoice_id).in_language(language), err=str(e) + (" E-mail nebol odoslaný." if by_email else ""),
                              peppol_on=True, peppol_force=isinstance(e, peppol_invoices.NotRegistered),
                              email_on=by_email, attach_xml=bool(form.get("attach_xml")) or not by_email, **filled)
        sent = _peppol_sent(document)
        inv = _get(invoice_id)
    elif not by_email:
        return _send_page(request, inv, err="Vyber, či faktúru poslať cez Peppol alebo e-mailom.")
    if not by_email:
        return redirect(f"/faktury/{invoice_id}", msg=sent)
    return _send_email(request, inv.in_language(language), form, retry, sent)


def _peppol_sent(document: invoices.PeppolDocument) -> str:
    if document.state == "undeliverable":
        return "Poštár faktúru prevzal, odberateľ ju však cez Peppol zatiaľ prijať nevie."
    if document.state in ("rejected", "failed"):
        return "Faktúru sa cez Peppol nepodarilo doručiť, podrobnosti sú na jej detaile."
    return "Faktúra odišla cez Peppol."


def _send_email(request: Request, inv, form, retry: bool, sent: str) -> Response:
    """inv: in the language chosen for the PDF. sent: what has already happened with it through Peppol."""
    s = db.get_settings()
    if retry:
        s["smtp_bcc"] = form.get("bcc", "")
    atts = [(pdf.pdf_filename(inv), pdf.build(inv), "application", "pdf")]
    if form.get("attach_xml"):
        atts.append((pdf.xml_filename(inv), ubl.build(inv), "application", "xml"))
    try:
        delivery = mailer.send(settings=s, slug=db.current_path().stem,
                               to=form.get("to", ""), cc=form.get("cc", ""),
                               subject=form.get("subject", ""), body=form.get("body", ""),
                               attachments=atts)
    except Exception as e:
        error = f"{sent} E-mail sa odoslať nepodarilo: {e}" if sent else f"Odoslanie zlyhalo: {e}"
        if retry:  # stay with the refused addresses
            return _retry_form(request, inv, form, form.get("to", ""), form.get("cc", ""), form.get("bcc", ""), error)
        return redirect(f"/faktury/{inv.id}/odoslat?jazyk={inv.pdf_language}", err=error)
    reached = any(address not in delivery.refused for address in delivery.to)
    invoices.set_language(inv.id, inv.pdf_language)  # a PDF downloaded later is the one that was sent
    invoices.record_delivery(inv.id, delivery.accepted, reached=reached, append=retry)
    if not delivery.refused:
        return redirect(f"/faktury/{inv.id}", msg=f"{sent} E-mail bol odoslaný." if sent else "Faktúra bola odoslaná")

    # Offer another attempt for the refused addresses only, so the others get no duplicate.
    to, cc, bcc = ([a for a in group if a in delivery.refused]
                   for group in (delivery.to, delivery.cc, delivery.bcc))
    if not to:
        to, cc = cc, []
    if not to:
        to, bcc = bcc, []
    return _retry_form(
        request, inv, form, ", ".join(to), ", ".join(cc), ", ".join(bcc),
        (f"{sent} " if sent else "") + f"Server odmietol: {delivery.refused_text}. Prijal: {', '.join(delivery.accepted)}. "
        "Oprav adresu a odošli znova. Správa pôjde iba na adresy uvedené nižšie.",
    )


def _retry_form(request: Request, inv, form, to: str, cc: str, bcc: str, error: str) -> HTMLResponse:
    return _send_page(request, inv, retry=True, to=to, cc=cc, bcc=bcc, subject=form.get("subject", ""),
                      body=form.get("body", ""), attach_xml=bool(form.get("attach_xml")), email_setup_error="",
                      err=error)


@app.post("/faktury/{invoice_id}/peppol/stav")
def invoice_peppol_refresh(invoice_id: int):
    return _peppol_action(invoice_id, peppol_invoices.refresh, "Stav doručenia bol overený")


@app.post("/faktury/{invoice_id}/peppol/znova")
def invoice_peppol_resume(invoice_id: int):
    return _peppol_action(invoice_id, peppol_invoices.resume)


def _peppol_action(invoice_id: int, action, msg: str = "") -> RedirectResponse:
    _get(invoice_id)
    try:
        document = action(db.current_path().stem, invoice_id)
    except PeppolError as e:
        return redirect(f"/faktury/{invoice_id}", err=str(e))
    return redirect(f"/faktury/{invoice_id}", msg=msg or _peppol_sent(document))


# ---------------- received documents ----------------

# clears the remembered filters, so that documents just added are not hidden
_ALL_RECEIVED = "/prijate?status=&year=&q="


@app.get("/prijate", response_class=HTMLResponse)
def received_list(request: Request, status: Filter = "", q: Filter = "", year: Filter = ""):
    documents = received.list_all()
    years = {d.issue_date[:4] for d in documents if d.issue_date}
    year = year if year in years else ""  # all years, so that nothing new stays hidden
    found = received.filter_list([d for d in documents if not year or d.issue_date.startswith(year)], "", q)
    unpaid = [d for d in received.filter_list(found, "unpaid") if not d.test]
    totals = {}
    for d in unpaid:
        totals[d.currency] = totals.get(d.currency, dec(0)) + d.balance
    slug, settings = db.current_path().stem, db.get_settings()
    connection = peppol.connection(slug)
    return render(request, "received.html", documents=(shown := received.filter_list(found, status)),
                  buyers={d.id: d.check(settings) for d in shown}, repeated=received.repeated(documents), status=status, q=q, year=year,
                  years=sorted(years, reverse=True), has_documents=bool(documents), unpaid_count=len(unpaid),
                  unpaid_totals=sorted(totals.items()) or [("EUR", dec(0))],
                  overdue_count=sum(d.is_overdue for d in unpaid), connection=connection,
                  wiped_after=received.wiped_after(connection.connector) if connection else None,
                  background=_background(), last=received.last(slug), today=date.today().isoformat())


@app.post("/prijate/nacitat")
async def received_download(request: Request):
    everything = (await request.form()).get("everything") == "1"
    try:
        done = await run_in_threadpool(received.download, db.current_path().stem, everything=everything)
    except PeppolError as e:
        return redirect("/prijate", err=str(e))
    msg = f"Nové doklady: {done.added}" if done.added else "Žiadne nové doklady"
    errors = [f"Doklady, ktorých obsah už poštár vymazal: {done.wiped}. V zozname sú označené, vyžiadaj si ich od dodávateľa."
              ] if done.wiped else []
    if done.failed:
        errors.append(f"Doklady, ktoré sa nepodarilo prevziať: {done.failed}. {done.error}")
    url = _ALL_RECEIVED if done.added else "/prijate"
    if errors:
        return redirect(url, msg=msg if done.added else "", err=" ".join(errors))
    return redirect(url, msg=msg)


@app.post("/prijate/nahrat")
async def received_upload(request: Request):
    form = await request.form()
    foreign = form.get("foreign") == "1"
    files = [f for f in form.getlist("files") if not isinstance(f, str) and f.filename]
    if not files:
        return redirect("/prijate", err="Vyber súbory XML s faktúrami.")
    slug = db.current_path().stem
    added, known, waiting, errors, refused = [], [], [], [], False
    for file in files:
        data = await file.read(received.MAX_BYTES + 1)
        try:
            found = await run_in_threadpool(received.upload, data, foreign=foreign)
        except ValueError as e:
            errors.append(f"{file.filename}: {e}")
            refused = refused or isinstance(e, received.ForeignDocument)
        else:
            if found.state == "differs":
                waiting.append((found.id, data))
            else:
                (added if found.state == "added" else known).append(found)
    if len(files) == 1 and (added or known):
        return redirect(f"/prijate/{found.id}", msg="Doklad bol nahratý" if added else
                        f"Doklad {found.number} už v systéme je a je rovnaký, nič sa nezmenilo")
    settings = db.get_settings()
    differing = [u.number for u in added if received.load(u.id).check(settings).problems]
    msg = " · ".join(filter(None, (
        f"Nahraté doklady: {len(added)}" if added else "",
        f"Rovnaké už v systéme sú, nič sa nezmenilo: {_shortened([u.number for u in known], ', ')}" if known else "")))
    err = _shortened(errors, " ")
    if differing:
        err += f" Nahraté, ale údaje tvojej firmy na nich nesedia, pozri detail: {_shortened(differing, ', ')}."
    if refused:
        err += " Ak ich chceš uložiť aj tak, nahraj ich znova a zaškrtni Uložiť aj doklady pre inú firmu."
    if waiting:
        url = f"/prijate/nahrat/{received.wait(slug, waiting)}"
    else:
        url = _ALL_RECEIVED if added else "/prijate"
        if refused:
            url += ("&" if added else "?") + "nahrat=1"
    return redirect(url, msg=msg, err=err.strip())


@app.get("/prijate/nahrat/{token}", response_class=HTMLResponse)
def received_conflicts(request: Request, token: str):
    try:
        conflicts = received.preview(db.current_path().stem, token)
    except ValueError as e:
        return redirect("/prijate", err=str(e))
    return render(request, "received_conflicts.html", conflicts=conflicts, token=token)


@app.post("/prijate/nahrat/{token}")
async def received_conflicts_save(request: Request, token: str):
    form = await request.form()
    slug = db.current_path().stem
    try:
        choices = [str(form.get(f"choice_{n}") or "") for n in range(len(received.preview(slug, token)))]
        done = await run_in_threadpool(received.resolve, slug, token, choices)
    except ValueError as e:
        return redirect("/prijate", err=str(e))
    labels = {"replace": "Prepísané", "add": "Uložené ako ďalšie", "skip": "Preskočené"}
    return redirect("/prijate", msg=" · ".join(f"{labels[k]}: {n}" for k, n in done.items() if n))


def _shortened(texts: list[str], separator: str) -> str:
    """The message goes through the address of the page, so it must not grow with the number of files."""
    return separator.join(texts[:5]) + (f"{separator}A ďalšie: {len(texts) - 5}" if len(texts) > 5 else "")


def _received(document_id: int) -> received.ReceivedDocument:
    found = received.load(document_id)
    if not found:
        raise HTTPException(404, "Doklad neexistuje")
    return found


@app.get("/prijate/{document_id}", response_class=HTMLResponse)
def received_detail(request: Request, document_id: int):
    found = _received(document_id)
    received.mark_seen(document_id)
    buyer = found.check(db.get_settings())
    return render(request, "received_detail.html", doc=found, x=found.content, today=date.today().isoformat(),
                  buyer=buyer, qr=None if found.test or buyer.foreign else pdf.received_qr_svg(found),
                  same=[(other, ubl_diff.changes(other.content, found.content)) for i in found.same
                        if found.content and (other := received.load(i)) and other.content])


@app.post("/prijate/{document_id}/zmazat")
def received_delete(document_id: int):
    _received(document_id)
    try:
        received.delete(document_id)
    except ValueError as e:
        return redirect(f"/prijate/{document_id}", err=str(e))
    return redirect("/prijate", msg="Doklad bol zmazaný")


def _file_response(data: bytes, mime: str, filename: str, *, inline: bool = False) -> Response:
    """A file made by a stranger: the browser must not guess its type or run anything in it."""
    return Response(data, media_type=mime, headers={
        "Content-Disposition": pdf.content_disposition("inline" if inline else "attachment", filename),
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@app.get("/prijate/{document_id}/xml")
def received_xml(document_id: int):
    found = _received(document_id)
    if found.missing:
        raise HTTPException(404, "Obsah dokladu nie je uložený")
    return _file_response(found.xml, "application/xml", pdf.received_filename(found, "xml"))


@app.get("/prijate/{document_id}/pdf")
def received_pdf(document_id: int, download: int = 0, zdroj: str = ""):
    """PDF from the supplier when there is one, otherwise (or with zdroj=xml) made from the XML."""
    found = _received(document_id)
    if not found.content:
        raise HTTPException(404, "Doklad sa nedá zobraziť ako PDF")
    supplied = found.content.supplier_pdf if zdroj != "xml" else None
    return _file_response(supplied.data if supplied else pdf.build_received(found.content), "application/pdf",
                          pdf.received_filename(found, "pdf"), inline=not download)


@app.get("/prijate/{document_id}/prilohy/{position}")
def received_file(document_id: int, position: int):
    found = _received(document_id)
    files = found.content.files if found.content else []
    if not 0 <= position < len(files) or files[position].url:
        raise HTTPException(404, "Príloha neexistuje")
    return _file_response(files[position].data, files[position].mime, files[position].name)


@app.post("/prijate/{document_id}/uhrada")
async def received_paid(request: Request, document_id: int):
    form = await request.form()
    back = f"/prijate/{document_id}"
    if form.get("back") == "list":
        back = "/prijate?" + urlencode({key: form[key] for key in ("status", "year", "q") if key in form})
    try:
        added = received.settle(document_id, str(form.get("paid_date") or "").strip())
    except ValueError as e:
        return redirect(f"/prijate/{document_id}", err=str(e))
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect(back, msg="Úhrada zaznamenaná" if added else "Doklad je vyrovnaný")


@app.post("/prijate/{document_id}/uhrady")
@app.post("/prijate/{document_id}/uhrady/{payment_id}")
async def received_payment_save(request: Request, document_id: int, payment_id: int | None = None):
    form = await request.form()
    try:
        received.save_payment(document_id, str(form.get("amount") or "").strip(),
                              str(form.get("payment_date") or "").strip(), payment_id,
                              submission=str(form.get("payment_key") or ""))
    except ValueError as e:
        return redirect(f"/prijate/{document_id}", err=str(e))
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect(f"/prijate/{document_id}", msg="Úhrada bola uložená")


@app.post("/prijate/{document_id}/uhrady/{payment_id}/zmazat")
def received_payment_delete(document_id: int, payment_id: int):
    try:
        received.delete_payment(document_id, payment_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect(f"/prijate/{document_id}", msg="Úhrada bola odstránená")


# ---------------- bank payments ----------------

@app.get("/banka", response_class=HTMLResponse)
def bank_list(request: Request, stav: Filter = "open"):
    payments = bank_payments.list_all()
    stav = stav if stav in bank_payments.STATES else "open"
    shown = [p for p in payments if not stav or p.state == stav]
    all_invoices = invoices.list_all() if any(p.state == "open" for p in shown) else []
    connected = banks.connections(db.current_path().stem)
    return render(
        request, "bank.html", rows=[(p, bank_payments.suggest(p, all_invoices)) for p in shown],
        stav=stav, STATES=bank_payments.STATES, has_payments=bool(payments),
        connections=connected, connectors=banks.connectors(), earliest=banks.earliest_date().isoformat(),
        since=min((c.since for c in connected.values()), default=date.today()).isoformat(),
    )


def _bank_labels() -> dict[str, str]:
    return {c.id: c.label for c in banks.connectors().values()} | {bank_payments.FILE: "Nahratý výpis"}


@app.post("/banka/nacitat")
async def bank_sync(request: Request):
    text = str((await request.form()).get("since") or "").strip()
    try:
        since = date.fromisoformat(text) if text else None
    except ValueError:
        return redirect("/banka", err="Zadaj platný dátum, od ktorého sa majú platby načítať.")
    slug = db.current_path().stem
    connected = banks.connections(slug)
    if not connected:
        return redirect("/banka", err="Banka nie je pripojená. Pripoj ju v nastaveniach.")
    added, errors = 0, []
    for connector_id in connected:
        try:
            added += await run_in_threadpool(banks.sync, slug, connector_id, since)
        except banks.BankError as exc:
            errors.append(str(exc))
    if errors:
        return redirect("/banka", err=" ".join(errors))
    return redirect(_bank_url(added), msg=_new_payments(added))


@app.post("/banka/vypis")
async def bank_statement_upload(request: Request):
    file = (await request.form()).get("file")
    if not file or isinstance(file, str) or not file.filename:
        return redirect("/banka", err="Vyber súbor s výpisom.")
    data = await file.read(statement.MAX_BYTES + 1)
    try:
        token = await run_in_threadpool(statement.upload, db.current_path().stem, data)
    except statement.StatementError as exc:
        return redirect("/banka", err=str(exc))
    return redirect(f"/banka/vypis/{token}")


@app.get("/banka/vypis/{token}", response_class=HTMLResponse)
def bank_statement_preview(request: Request, token: str):
    try:
        accounts = statement.preview(db.current_path().stem, token)
    except statement.StatementError as exc:
        return redirect("/banka", err=str(exc))
    return render(request, "bank_statement.html", accounts=accounts, token=token, new=sum(a.new for a in accounts),
                  company_iban=db.get_settings()["iban"])


@app.post("/banka/vypis/{token}")
def bank_statement_save(token: str):
    try:
        added = statement.save(db.current_path().stem, token)
    except statement.StatementError as exc:
        return redirect("/banka", err=str(exc))
    return redirect(_bank_url(added), msg=_new_payments(added))


def _bank_url(added: int) -> str:
    """New payments wait to be assigned, a remembered filter must not hide them."""
    return "/banka?stav=open" if added else "/banka"


def _new_payments(added: int) -> str:
    return f"Nové platby: {added}" if added else "Žiadne nové platby"


def _bank_payment(transaction_id: int) -> bank_payments.BankPayment:
    payment = bank_payments.get(transaction_id)
    if not payment:
        raise HTTPException(404, "Platba neexistuje")
    return payment


@app.get("/banka/{transaction_id}", response_class=HTMLResponse)
def bank_payment_detail(request: Request, transaction_id: int, faktura: int | None = None):
    payment = _bank_payment(transaction_id)
    all_invoices = invoices.list_all()
    suggestions = bank_payments.suggest(payment, all_invoices)
    if faktura is not None:
        picked = next((v for v in all_invoices if v.id == faktura), None)
        found = bank_payments.chosen(payment, picked) if picked else None
        suggestions = [found] if found else suggestions
    return render(request, "bank_payment.html", p=payment, suggestions=suggestions, labels=_bank_labels(),
                  choices=bank_payments.choices(payment, all_invoices), picked=faktura)


def _bank_id(form, name: str) -> int:
    try:
        return int(form.get(name) or "")
    except (TypeError, ValueError) as exc:
        raise ValueError("Vyber faktúru.") from exc


@app.post("/banka/{transaction_id}/priradit")
async def bank_payment_assign(request: Request, transaction_id: int):
    form = await request.form()
    detail = f"/banka/{transaction_id}"
    try:
        invoice_id = _bank_id(form, "invoice_id")
        bank_payments.assign(transaction_id, invoice_id, str(form.get("amount") or ""),
                             duplicate_ok=form.get("duplicate") == "1")
    except bank_payments.DuplicatePayment as e:
        return redirect(f"{detail}?faktura={e.invoice_id}", err=str(e))
    except ValueError as e:
        return redirect(detail, err=str(e))
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return _bank_assigned(transaction_id)


def _bank_assigned(transaction_id: int) -> RedirectResponse:
    """Back to the list, or to the rest of the payment that is still to be assigned."""
    left = bank_payments.get(transaction_id).remaining
    return redirect(f"/banka/{transaction_id}" if left else "/banka",
                    msg="Úhrada bola zapísaná na faktúru" + (". Zvyšok platby ostal nepriradený" if left else ""))


@app.post("/banka/{transaction_id}/prepojit")
async def bank_payment_link(request: Request, transaction_id: int):
    form = await request.form()
    try:
        bank_payments.link(transaction_id, _bank_id(form, "invoice_id"), _bank_id(form, "payment_id"))
    except ValueError as e:
        return redirect(f"/banka/{transaction_id}", err=str(e))
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return _bank_assigned(transaction_id)


@app.post("/banka/{transaction_id}/odlozit")
async def bank_payment_ignore(request: Request, transaction_id: int):
    ignored = (await request.form()).get("ignored") == "1"
    try:
        bank_payments.set_ignored(transaction_id, ignored)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect("/banka", msg="Platba bola odložená" if ignored else "Platba je znova na priradenie")


@app.post("/banka/{transaction_id}/uhrady/{payment_id}/zrusit")
def bank_payment_unassign(transaction_id: int, payment_id: int):
    try:
        bank_payments.unassign(transaction_id, payment_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return redirect(f"/banka/{transaction_id}", msg="Priradenie bolo zrušené")


# ---------------- partners ----------------

@app.get("/partneri", response_class=HTMLResponse)
def partner_list(request: Request, archiv: Annotated[int, REMEMBERED] = 0, q: Filter = ""):
    rows = _partners(include_archived=bool(archiv))
    if q:
        ql = q.lower()
        rows = [p for p in rows if ql in p["name"].lower() or ql in p["ico"]]
    return render(request, "partners.html", partners=rows, archiv=archiv, q=q)


@app.get("/partneri/novy", response_class=HTMLResponse)
def partner_new(request: Request):
    return render(request, "partner_form.html", p={"country": "SK"}, partner_id=None)


@app.get("/partneri/{partner_id}", response_class=HTMLResponse)
def partner_edit(request: Request, partner_id: int):
    with db.tx() as c:
        p = c.execute("SELECT * FROM partners WHERE id = ?", (partner_id,)).fetchone()
        n = c.execute("SELECT count(*) FROM invoices WHERE partner_id = ?", (partner_id,)).fetchone()[0]
    if not p:
        raise HTTPException(404)
    return render(request, "partner_form.html", p=dict(p), partner_id=partner_id, invoice_count=n)


def _partner_values(form) -> dict:
    v = {k: (form.get(k) or "").strip() for k in PARTNER_FIELDS}
    v["country"] = (v["country"] or "SK").upper()
    v["due_days"] = invoices.parse_due_days(v["due_days"])
    v["pdf_language"] = languages.check(form.get("pdf_language") or languages.DEFAULT)
    if not v["name"]:
        raise ValueError("Názov partnera je povinný")
    if v["qr_code"] not in (payment_qr.AUTOMATIC, *payment_qr.FORMATS):
        raise ValueError("Neznámy formát QR kódu.")
    return v


@app.post("/partneri/novy")
async def partner_create(request: Request):
    form = await request.form()
    try:
        v = _partner_values(form)
    except ValueError as e:
        return render(request, "partner_form.html", p=dict(form), partner_id=None, err=str(e))
    with db.tx() as c:
        cols = ", ".join(v)
        pid = c.execute(f"INSERT INTO partners ({cols}) VALUES ({', '.join('?' * len(v))})",
                        list(v.values())).lastrowid
    if form.get("then") == "invoice":
        return redirect(f"/faktury/nova?partner_id={pid}")
    return redirect("/partneri?q=", msg=f"Partner {v['name']} bol pridaný")


@app.post("/partneri/{partner_id}")
async def partner_update(request: Request, partner_id: int):
    form = await request.form()
    try:
        v = _partner_values(form)
    except ValueError as e:
        return render(request, "partner_form.html", p=dict(form), partner_id=partner_id, err=str(e))
    v["archived"] = 1 if form.get("archived") else 0
    with db.tx() as c:
        sets = ", ".join(f"{k} = ?" for k in v)
        if not c.execute(f"UPDATE partners SET {sets} WHERE id = ?", [*v.values(), partner_id]).rowcount:
            raise HTTPException(404, "Partner neexistuje")
    return redirect("/partneri", msg="Partner bol uložený")


@app.post("/partneri/{partner_id}/zmazat")
def partner_delete(partner_id: int):
    with db.tx() as c:
        n = c.execute("SELECT count(*) FROM invoices WHERE partner_id = ?", (partner_id,)).fetchone()[0]
        if n:
            return redirect(f"/partneri/{partner_id}",
                            err="Partner má faktúry – namiesto zmazania ho archivuj")
        c.execute("DELETE FROM partners WHERE id = ?", (partner_id,))
    return redirect("/partneri", msg="Partner bol zmazaný")


# ---------------- business trips ----------------

def _task_action(msg: str, action, *args, back: str = "/ulohy") -> RedirectResponse:
    try:
        action(*args)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        return redirect(back, err=str(e))
    return redirect(back, msg=msg)


@app.get("/ulohy", response_class=HTMLResponse)
def task_list(request: Request, stav: Filter = "open"):
    state = stav if stav in tasks.STATES else "open"
    return render(request, "tasks.html", tasks=tasks.find(state), state=state, STATES=tasks.STATES)


@app.post("/ulohy")
async def task_add(request: Request):
    text = str((await request.form()).get("text", ""))
    return _task_action("Úloha bola pridaná", tasks.add, text, back="/ulohy?stav=open")


@app.post("/ulohy/{task_id}")
async def task_update(request: Request, task_id: int):
    return _task_action("Úloha bola uložená", tasks.update, task_id, str((await request.form()).get("text", "")))


@app.post("/ulohy/{task_id}/stav")
async def task_state(request: Request, task_id: int):
    done = (await request.form()).get("done") == "1"
    return _task_action("Úloha je hotová" if done else "Úloha je znova otvorená", tasks.set_done, task_id, done)


@app.post("/ulohy/{task_id}/zmazat")
def task_delete(task_id: int):
    return _task_action("Úloha bola zmazaná", tasks.delete, task_id)


# ---------------- travel ----------------

def _travel_month(value: str) -> str:
    try:
        return travel.check_month(value)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


def _trip(trip_id: int) -> travel.Trip:
    found = travel.load(trip_id)
    if not found:
        raise HTTPException(404, "Cesta neexistuje")
    return found


def _travel_action(back: str, msg: str, action, *args, failed: str | None = None) -> RedirectResponse:
    """failed: where to go after an error, when it is another page"""
    try:
        action(*args)
    except ValueError as e:
        return redirect(failed or back, err=str(e))
    return redirect(back, msg=msg)


@app.get("/cesty", response_class=HTMLResponse)
def travel_list(request: Request, year: Filter = "", mesiac: str = "", osoba: Filter = ""):
    """mesiac: the month to open, also decides the year. osoba: only the trips and money of this person"""
    this_month = date.today().isoformat()[:7]
    opened = _travel_month(mesiac) if mesiac else this_month
    years = travel.years() | {this_month[:4], opened[:4]}
    if mesiac or year not in years:
        year = opened[:4]
    travellers = travel.travellers(year)
    person = next((p for p in travellers if str(p["id"]) == osoba), None)  # may have no trip in another year
    months = travel.in_year(year, person["id"] if person else None)
    return render(request, "travel.html", months=months, travellers=travellers, person=person, year=year, years=sorted(years, reverse=True), opened=opened,
                  requested=bool(mesiac), total=sum((m.total for m in months), dec(0)), count=sum(len(m.trips) for m in months),
                  km=sum(m.km for m in months), to_check=sum(m.to_check for m in months),
                  fuel_use=fuel_check.of_trips([t for m in months for t in m.trips], person["id"] if person else None),
                  fuel_gaps=fuel_check.gaps(year, person["id"] if person else None), weekdays=travel_plans.WEEKDAYS,
                  receipts_waiting=receipts.count(), has_people=any(not p["archived"] for p in travel.people()))


@app.post("/cesty/hromadne")
async def travel_bulk(request: Request):
    form = await request.form()
    try:
        trips = await run_in_threadpool(travel.chosen_trips, form.getlist("trips"))
        if form.get("akcia") == "zmazat":
            returned = await run_in_threadpool(receipts.delete_trips, trips)
            msg = f"Zmazané cesty: {len(trips)}" + (f". Doklady vrátené medzi čakajúce bločky: {returned}" if returned else "")
        else:
            await run_in_threadpool(travel.change_trips, trips, form)
            msg = f"Zmenené cesty: {len(trips)}"
    except ValueError as e:
        return redirect(f"/cesty?mesiac={_travel_month(str(form.get('mesiac') or date.today().isoformat()[:7]))}", err=str(e))
    return redirect(f"/cesty?mesiac={trips[-1].month}", msg=msg)


@app.post("/cesty/mesiac/{month}/uzavriet")
def travel_month_close(month: str):
    return _travel_action(f"/cesty?mesiac={_travel_month(month)}", "Mesiac je uzavretý", travel.close, month)


@app.post("/cesty/mesiac/{month}/otvorit")
def travel_month_reopen(month: str):
    return _travel_action(f"/cesty?mesiac={_travel_month(month)}", "Mesiac je znova otvorený", travel.reopen, month)


@app.get("/cesty/vykaz/{month}/{person_id}")
def travel_statement(month: str, person_id: int, download: int = 0):
    found = next((s for s in travel.statements(_travel_month(month)) if s.person["id"] == person_id), None)
    if not found:
        raise HTTPException(404, "Osoba v tomto mesiaci nemá cesty")
    return _file_response(pdf.build_travel(found, db.supplier_snapshot(db.get_settings())), "application/pdf",
                          pdf.travel_filename(found), inline=not download)


def _month_with_trips(month: str) -> travel.Month:
    found = travel.whole_month(_travel_month(month))
    if not found.trips:
        raise HTTPException(404, "V tomto mesiaci nie sú žiadne cesty")
    return found


@app.get("/cesty/suhrn/{month}")
def travel_summary(month: str, download: int = 0):
    """What everybody gets, for the accountant."""
    found = _month_with_trips(month)
    return _file_response(pdf.build_travel_summary(found, db.supplier_snapshot(db.get_settings())), "application/pdf",
                          pdf.travel_summary_filename(month), inline=not download)


@app.get("/cesty/suhrn/{month}/priloha")
def travel_summary_details(month: str):
    _month_with_trips(month)
    return _file_response(travel_export.export(month), xlsx.MIME, pdf.travel_summary_filename(month, "xlsx"))


@app.get("/cesty/udaje", response_class=HTMLResponse)
def travel_setup(request: Request):
    """People, vehicles and rates."""
    return render(request, "travel_setup.html", people=travel.people(), vehicles=travel.vehicles(), rates=travel.rates(),
                  refuels=travel.refuels(), routes=travel.routes(), cars=logbook.cars(),
                  pocket_percent=db.get_settings()["travel_pocket_percent"])


@app.post("/cesty/ludia")
@app.post("/cesty/ludia/{row_id}")
async def travel_person_save(request: Request, row_id: int | None = None):
    return _travel_action("/cesty/udaje", "Osoba bola uložená", travel.save_person, row_id, await request.form())


@app.post("/cesty/ludia/{row_id}/zmazat")
def travel_person_delete(row_id: int):
    return _travel_action("/cesty/udaje", "Osoba bola zmazaná", travel.delete_person, row_id)


@app.post("/cesty/vozidla")
@app.post("/cesty/vozidla/{row_id}")
async def travel_vehicle_save(request: Request, row_id: int | None = None):
    return _travel_action("/cesty/udaje", "Vozidlo bolo uložené. Už zapísané cesty sa nezmenili.",
                          travel.save_vehicle, row_id, await request.form())


@app.post("/cesty/vozidla/{row_id}/zmazat")
def travel_vehicle_delete(row_id: int):
    return _travel_action("/cesty/udaje", "Vozidlo bolo zmazané", travel.delete_vehicle, row_id)


@app.post("/cesty/trasy")
@app.post("/cesty/trasy/{row_id}")
async def travel_route_save(request: Request, row_id: int | None = None):
    return _travel_action("/cesty/udaje", "Trasa bola uložená", travel.save_route, row_id, await request.form())


@app.post("/cesty/trasy/{row_id}/zmazat")
def travel_route_delete(row_id: int):
    return _travel_action("/cesty/udaje", "Trasa bola zmazaná", travel.delete_route, row_id)


@app.post("/cesty/{trip_id}/trasa")
def trip_route_add(trip_id: int):
    return _travel_action(f"/cesty/{trip_id}", "Trasa je medzi častými. Prioritu jej nastavíš v Ľudia, vozidlá a sadzby.",
                          travel.add_route, _trip(trip_id))


# logbook of company cars

@app.post("/cesty/sluzobne")
@app.post("/cesty/sluzobne/{row_id}")
async def logbook_car_save(request: Request, row_id: int | None = None):
    return _travel_action("/cesty/udaje", "Služobné vozidlo bolo uložené", logbook.save_car, row_id, await request.form())


@app.post("/cesty/sluzobne/{row_id}/zmazat")
def logbook_car_delete(row_id: int):
    return _travel_action("/cesty/udaje", "Služobné vozidlo bolo zmazané", logbook.delete_car, row_id)


def _car(car_id) -> dict:
    try:
        return logbook.car(car_id)
    except ValueError as e:
        raise HTTPException(404, "Vozidlo neexistuje") from e


def _logbook_url(car_id: int | str, day: str) -> str:
    return f"/cesty/kniha-jazd?auto={car_id}&mesiac={day[:7]}"


def _logbook_page(request: Request, car: dict | None, month: str, **ctx) -> HTMLResponse:
    first = date.fromisoformat(f"{month}-01")
    return render(request, "logbook.html", car=car, cars=logbook.cars(), month=month, people=travel.people(), logbook=logbook,
                  previous=(first - timedelta(days=1)).isoformat()[:7], next=(first + timedelta(days=31)).isoformat()[:7],
                  closed=travel.is_closed(month), missing=len(logbook.trips_without_rides(month)), book=logbook.month(car["id"], month) if car else None, **ctx)


@app.get("/cesty/kniha-jazd", response_class=HTMLResponse)
def logbook_page(request: Request, auto: Annotated[int | None, REMEMBERED] = None, mesiac: Filter = ""):
    cars = [c for c in logbook.cars() if not c["archived"]]
    return _logbook_page(request, _car(auto) if auto is not None else next(iter(cars), None),
                         _travel_month(mesiac or date.today().isoformat()[:7]))


def _odometer_page(request: Request, car: dict, month: str, values: dict, **ctx) -> HTMLResponse:
    return render(request, "logbook_fill.html", car=car, cars=logbook.cars(), month=month, values=values, closed=travel.is_closed(month),
                  trips=logbook.trips_without_rides(month), **ctx)


@app.get("/cesty/kniha-jazd/doplnit", response_class=HTMLResponse)
def logbook_fill(request: Request, auto: int, mesiac: str):
    """The odometer of many trips at once."""
    return _odometer_page(request, _car(auto), _travel_month(mesiac), {})


@app.post("/cesty/kniha-jazd/doplnit")
async def logbook_fill_save(request: Request):
    form = await request.form()
    car, month = _car(form.get("auto")), _travel_month(form.get("mesiac") or "")
    try:
        count = logbook.add_many(car["id"], month, form)
    except ValueError as e:
        return _odometer_page(request, car, month, dict(form), err=str(e))
    return redirect(_logbook_url(car["id"], month), msg=f"Cesty zapísané do knihy jázd: {count}")


@app.get("/cesty/kniha-jazd/export")
def logbook_export(auto: int, rok: str):
    car = _car(auto)
    if not re.fullmatch(r"20\d\d", rok):
        raise HTTPException(404, "Neplatný rok")
    plate = re.sub(r"[^\w]+", "-", car["plate"]).strip("-")
    return _file_response(logbook.export(auto, rok, db.get_settings()), xlsx.MIME, f"kniha-jazd-{plate}-{rok}.xlsx")


@app.post("/cesty/kniha-jazd/jazdy")
@app.post("/cesty/kniha-jazd/jazdy/{ride_id}")
async def logbook_ride_save(request: Request, ride_id: int | None = None):
    form = await request.form()
    car = _car(form.get("car_id"))
    try:
        saved = logbook.save_ride(ride_id, form)
    except ValueError as e:
        day = (logbook.ride(ride_id) or {}).get("starts_at", "") if ride_id is not None else str(form.get("starts_at") or "")
        month = day[:7] if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", day[:7]) else date.today().isoformat()[:7]
        return _logbook_page(request, car, month, values=dict(form) | {"id": ride_id}, err=str(e))
    return redirect(_logbook_url(car["id"], saved["starts_at"]), msg="Jazda bola uložená")


@app.post("/cesty/kniha-jazd/jazdy/{ride_id}/zmazat")
def logbook_ride_delete(ride_id: int):
    ride = logbook.ride(ride_id)
    if not ride:
        raise HTTPException(404, "Jazda neexistuje")
    return _travel_action(_logbook_url(ride["car_id"], ride["starts_at"]), "Jazda bola zmazaná", logbook.delete_ride, ride_id)


@app.post("/cesty/kniha-jazd/doklady")
async def logbook_cost_add(request: Request):
    form = await request.form()
    car, day = _car(form.get("car_id")), str(form.get("issued_on") or "")
    month = day if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])-\d\d", day) else date.today().isoformat()
    return await run_in_threadpool(_travel_action, _logbook_url(car["id"], month), "Náklad bol pridaný", logbook.add_cost, form,
                                   await _uploaded(form, "file"))


@app.get("/cesty/kniha-jazd/doklady/{cost_id}")
def logbook_cost_file(cost_id: int):
    return _stored_file(logbook.cost_file(cost_id))


@app.post("/cesty/kniha-jazd/doklady/{cost_id}/zmazat")
def logbook_cost_delete(cost_id: int):
    cost = next(iter(travel.rows("SELECT car_id, bought_on FROM travel_car_costs WHERE id = ?", (cost_id,))), None)
    if not cost:
        raise HTTPException(404, "Doklad neexistuje")
    return _travel_action(_logbook_url(cost["car_id"], cost["bought_on"]), "Doklad bol zmazaný", logbook.delete_cost, cost_id)


@app.post("/cesty/{trip_id}/jazdy")
async def trip_rides_add(request: Request, trip_id: int):
    trip, form = _trip(trip_id), await request.form()
    try:
        logbook.add_trip_rides(trip, form)
    except ValueError as e:
        return _trip_page(request, trip, ride=dict(form), stops=logbook.stops(form), err=str(e))
    return redirect(f"/cesty/{trip_id}", msg="Jazdy sú v knihe jázd")


# regular trips

def _plan_page(request: Request, values: dict, found: travel_plans.Overview | None = None, chosen: set[str] = frozenset(), **ctx) -> HTMLResponse:
    """values: settings with the period, chosen: the days and trips from receipts to mark, given: what the user filled in for them"""
    ctx = {"given": {}, "shown": "", "prompt": "", "notes": [], "earlier": [], "question": "", "left_out": []} | ctx
    no_agreement = bool(found) and any(str(v["id"]) in found.vehicle_ids and not v["agreed_on"] for v in travel.vehicles())
    return render(request, "travel_plan.html", t=values, no_agreement=no_agreement, other_routes=any(values.get(k) for k in travel_plans.ROUTES), lists={k: values.get(k) or [] for k in ("crew", "weekdays", "holidays")},
                  found=found, days=found.days if found else [], chosen=chosen, saved=travel_plans.plans(), plans=travel_plans, holidays=holidays, routes=travel.routes(),
                  people=[p for p in travel.people() if not p["archived"]], vehicles=[v for v in travel.vehicles() if not v["archived"]],
                  prices_page=fuel_prices.PAGE, pocket_percent=db.get_settings()["travel_pocket_percent"], ai=_ai(), prompt_length=travel_prompt.MAX_LENGTH, **ctx)


def _plan_defaults() -> dict:
    """The empty form: this month and the usual times."""
    first, people = date.today().replace(day=1), [p for p in travel.people() if not p["archived"]]
    return {"first": first.isoformat(), "last": ((first + timedelta(days=31)).replace(day=1) - timedelta(days=1)).isoformat(),
            "leaves_at": "08:00", "returns_at": "16:00", "origin": db.get_settings()["company_city"],
            "holidays": ["sk"], "crew": [str(people[0]["id"])] if len(people) == 1 else []}


def _ready(found: travel_plans.Overview) -> set[str]:
    """Days and trips that are marked without asking the user."""
    return {d.id for d in found.days if d.sure and (d.price or not d.vehicle_id)} | {e.id for e in found.extras if e.complete}


@app.get("/cesty/pravidelne", response_class=HTMLResponse)
def plan_page(request: Request, pouzit: int | None = None):
    if not any(not p["archived"] for p in travel.people()):
        return redirect("/cesty/udaje", err="Najprv pridaj aspoň jednu osobu, ktorá chodí na cesty.")
    defaults = _plan_defaults()
    if pouzit is not None:
        plan = next((p for p in travel_plans.plans() if p["id"] == pouzit), None)
        if not plan:
            raise HTTPException(404, "Nastavenie neexistuje")
        gone = travel_plans.missing_routes(plan["settings"])
        err = f"Niektorá častá trasa už neexistuje. Skontroluj dni: {', '.join(travel_plans.WEEKDAYS[int(k[-1])] for k in gone)}." if gone else ""
        return _plan_page(request, plan["settings"] | {k: defaults[k] for k in ("first", "last")}, **({"err": err} if err else {}))
    return _plan_page(request, defaults)


async def _plan_from_prompt(request: Request, form) -> HTMLResponse:
    """The form and its days as the user described them, nothing is saved. A further text changes what is on the screen."""
    defaults, connection, prompt = _plan_defaults(), _ai(), str(form.get("prompt") or "")
    earlier, question = [str(e) for e in form.getlist("earlier")], str(form.get("question") or "")
    current = travel_prompt.current_form(str(form.get("current") or "")) if earlier else None
    try:
        if not connection:
            raise ValueError("AI nie je pripojená. Pripojíš ju v nastaveniach.")
        plan = await run_in_threadpool(travel_prompt.read, connection, prompt, defaults, None, current, earlier, question)
    except ValueError as e:
        if current:
            return await _shown_plan(request, current, err=str(e), prompt=prompt)
        return _plan_page(request, defaults, err=str(e), prompt=prompt, earlier=earlier, question=question)
    ctx = {"notes": plan.notes, "earlier": [*earlier, prompt.strip()][-travel_prompt.MAX_EARLIER:], "question": plan.question, "left_out": plan.left_out}
    try:
        found = await run_in_threadpool(travel_plans.overview, plan.form, plan.source)
    except ValueError as e:
        return _plan_page(request, plan.values, err=f"Formulár je vyplnený, ešte ho doplň. {e}", **ctx)
    if not found.days:
        return _plan_page(request, plan.values, err="V tomto období taký deň nie je.", **ctx)
    chosen = _ready(found)
    if current:  # what the user has filled in and marked by hand stays
        before = travel_plans.settings(current)
        if all(before[k] == plan.values[k] for k in ("transport", "vehicle_id")):
            await run_in_threadpool(travel_plans.keep_prices, found, current, plan.source != travel_plans.AUTO)
            chosen = _ready(found)
        same_trip = all(before[k] == plan.values[k] for k in ("origin", "destination", "purpose"))
        ctx["given"] = {k: v for k, v in current.items() if same_trip or not re.fullmatch(r"purpose_\d{4}-\d\d-\d\d", k)}
        chosen |= set(current.getlist("days")) & {d.id for d in found.days if not d.skipped}
        seen = {e.id for e in found.extras if f"seen_{e.id}" in current}
        chosen = chosen - seen | seen & set(current.getlist("extras"))
    chosen -= travel_prompt.left_days(found, plan.left_out)
    return _plan_page(request, plan.values, found, chosen, shown=travel_plans.fingerprint(plan.form), **ctx)


def _conversation(form) -> dict:
    """Earlier texts for AI and what came of them, so that the next step does not lose them."""
    return {k: [str(v) for v in form.getlist(k)][:20] for k in ("earlier", "notes", "left_out")} | {"question": str(form.get("question") or "")}


async def _shown_plan(request: Request, form, source: str = travel_plans.AUTO, err: str = "", **ctx) -> HTMLResponse:
    """The submitted form with its days."""
    ctx = _conversation(form) | ctx
    values = travel_plans.settings(form) | {k: form.get(k) or "" for k in ("first", "last")}
    shown, wanted = travel_plans.fingerprint(form), set(form.getlist("days")) | set(form.getlist("extras"))
    same = form.get("shown") == shown
    try:
        found = await run_in_threadpool(travel_plans.overview, form, source)
    except ValueError as e:
        return _plan_page(request, values, err=err or str(e), **ctx)
    if not found.days:
        return _plan_page(request, values, err=err or "V tomto období taký deň nie je.", **ctx)
    unpriced = await run_in_threadpool(travel_plans.keep_prices, found, form, source != travel_plans.AUTO) if same else set()
    free = {d.id for d in found.days if not d.skipped} | {e.id for e in found.extras if not e.problem}
    ready = _ready(found) - travel_prompt.left_days(found, ctx["left_out"])
    if source != travel_plans.AUTO:
        wanted |= ready & unpriced  # not marked until now only because of the price
    return _plan_page(request, values, found, free & wanted if same else ready, shown=shown, given=dict(form) if same else {}, err=err, **ctx)


@app.post("/cesty/pravidelne")
async def plan_submit(request: Request):
    form = await request.form()
    if form.get("akcia") == "zadanie":
        return await _plan_from_prompt(request, form)
    err = ""
    source = {"ceny-urad": travel_plans.OFFICE, "ceny-blocky": travel_plans.REFUELS}.get(form.get("akcia"), travel_plans.AUTO)
    if source == travel_plans.OFFICE:
        fuel_prices.retry()
    if form.get("akcia") == "vytvorit":
        if form.get("shown") == travel_plans.fingerprint(form):
            try:
                count = await run_in_threadpool(travel_plans.create, form)
                return redirect(f"/cesty?mesiac={max(form.getlist('days') or [form.get('last') or ''])[:7]}&osoba=", msg=f"Vytvorené cesty: {count}")
            except ValueError as e:
                err = str(e)
        else:
            err = "Nastavenie sa zmenilo. Skontroluj dni a potvrď ich znova."
    return await _shown_plan(request, form, source, err)


@app.post("/cesty/pravidelne/{plan_id}/zmazat")
def plan_delete(plan_id: int):
    return _travel_action("/cesty/pravidelne", "Nastavenie je zabudnuté", travel_plans.delete, plan_id)


@app.get("/cesty/cena-paliva")
def travel_fuel_price(vozidlo: int, den: date):
    """Price from the Statistical Office for the trip form."""
    vehicle = next((v for v in travel.vehicles() if v["id"] == vozidlo), None)
    if not vehicle:
        raise HTTPException(404, "Vozidlo neexistuje")
    try:
        return fuel_prices.on_day(vehicle["fuel"], den)
    except fuel_prices.PriceError as e:
        return {"error": str(e), "options": [], "chosen": "", "refuels": travel_plans.last_refuels(vozidlo, den)}


@app.get("/cesty/krajiny")
def travel_destination_countries(kam: str = ""):
    """For the script of the form: countries named in the destination."""
    return {"countries": places.countries(kam)}


@app.get("/cesty/kurz")
def travel_exchange_rate(mena: str, den: date):
    """Rate of the European Central Bank for a trip that started in the month of the day."""
    if mena not in {r.currency for r in travel.COUNTRIES.values()} - {"EUR"}:
        raise HTTPException(404, "Mena neexistuje")
    try:
        return {"rate": fmt_num(exchange_rates.for_trip(mena, den))}
    except exchange_rates.ExchangeError as e:
        return {"error": str(e)}


async def _uploaded(form, name: str) -> tuple[str, bytes]:
    """Name and data of a receipt, both empty when none was chosen."""
    file = form.get(name)
    return (file.filename or "", await file.read(travel.MAX_PHOTO + 1)) if file and not isinstance(file, str) else ("", b"")


@app.post("/cesty/tankovania")
async def travel_refuel_add(request: Request):
    form = await request.form()
    return await run_in_threadpool(_travel_action, "/cesty/udaje", "Tankovanie bolo pridané", travel.add_refuel, form,
                                   await _uploaded(form, "refuel_file"))


@app.post("/cesty/tankovania/{row_id}/zmazat")
def travel_refuel_delete(row_id: int):
    return _travel_action("/cesty/udaje", "Tankovanie bolo zmazané", travel.delete_refuel, row_id)


@app.get("/cesty/tankovania/{row_id}")
def travel_refuel_file(row_id: int):
    return _stored_file(travel.refuel_file(row_id))


def _stored_file(found: dict | None) -> Response:
    if not found:
        raise HTTPException(404, "Súbor dokladu nie je uložený")
    return _file_response(found["data"], found["mime"], found["filename"], inline=True)


@app.post("/cesty/sadzby")
async def travel_rates_add(request: Request):
    return _travel_action("/cesty/udaje", "Sadzby boli pridané", travel.add_rates, await request.form())


@app.post("/cesty/vreckove")
async def travel_pocket_save(request: Request):
    form = await request.form()
    return _travel_action("/cesty/udaje", "Predvolené vreckové je uložené",
                          lambda: db.save_settings({"travel_pocket_percent": travel.percent(form.get("pocket_percent"))}))


@app.post("/cesty/sadzby/{row_id}/zmazat")
def travel_rates_delete(row_id: int):
    return _travel_action("/cesty/udaje", "Sadzby boli zmazané", travel.delete_rates, row_id)


def _trip_form(request: Request, trip_id: int | None, t, crew: set[int], chosen: set[int] = frozenset(), **ctx) -> HTMLResponse:
    """chosen: ids of the refuellings, stays: countries of the trip"""
    if trip_id is None:  # receipts can be added right in the form
        ctx |= {"ai": _ai(), "scanner": scanner.AVAILABLE, "prompt_length": travel_prompt.MAX_LENGTH}
    return render(request, "travel_form.html", pocket_percent=db.get_settings()["travel_pocket_percent"], trip_id=trip_id, t=t, crew=crew, chosen=chosen, refuels=travel.refuels(),
                  routes=travel.routes() if trip_id is None else [], prices_page=fuel_prices.PAGE,
                  people=[p for p in travel.people() if not p["archived"] or p["id"] in crew],
                  vehicles=[v for v in travel.vehicles() if not v["archived"] or str(v["id"]) == str(t.get("vehicle_id"))], **ctx)


def _refused_trip(request: Request, trip_id: int | None, form, err: str, **ctx) -> HTMLResponse:
    """The form as it was sent, with the reason."""
    crew, chosen = ({int(i) for i in form.getlist(k) if i.isdigit()} for k in ("crew", "refuels"))
    offered, fuel = ([int(i) for i in form.getlist(k) if i.isdigit()] for k in ("offered", "offered_fuel"))
    near, taken = receipts.waiting(offered) if offered else [], set(form.getlist("receipts"))
    return _trip_form(request, trip_id, dict(form), crew, chosen, err=err, taken=taken, stays=travel.stay_rows(form), receipts=near,
                      arrival=receipts.arrival([r for r in near if str(r.row["id"]) in taken], str(form.get("destination") or "")),
                      fuel=receipts.waiting(fuel) if fuel else [], ask=trip_id is None and form.get("ask") == "1", **_conversation(form) | ctx)


async def _trip_save(request: Request, trip_id: int | None) -> Response:
    form = await request.form()
    file = await _uploaded(form, "refuel_file")
    try:
        if trip_id is None and form.get("reminded") and form.get("took_place") != "1":
            raise ValueError("Potvrď, že sa cesta naozaj uskutočnila a cieľ aj účel sú správne.")
        if trip_id is None and form.getlist("receipts"):
            saved = await run_in_threadpool(receipts.create_trip, form, file)
        else:
            saved = await run_in_threadpool(travel.save, trip_id, form, file)
    except ValueError as e:
        return _refused_trip(request, trip_id, form, str(e))
    if trip_id is None and form.getlist("receipts"):
        left = await run_in_threadpool(lambda: len(receipts.suggestions(receipts.waiting(), db.get_settings()["company_city"])))
        if left:  # straight to the next one
            return redirect("/cesty/blocky", msg=f"Cesta {form['destination']} bola uložená. Zostávajúce návrhy: {left}")
    return redirect(f"/cesty/{saved}", msg="Cesta bola uložená")


# receipts waiting to be assigned

def _ai() -> ai.Connection | None:
    return ai.connection(db.current_path().stem)


def _receipts_page(request: Request, found: list[receipts.Receipt], template: str = "travel_receipts.html", **ctx) -> HTMLResponse:
    def month(day: str) -> str:
        return travel.month_label(day[:7]) if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])-\d\d", day) else "Bez dátumu"
    ctx = {"rok": "", "opened": False} | ctx
    ctx["assigned"] = [(name, list(rows)) for name, rows in groupby(ctx.get("assigned", ()), lambda r: month(r["day"]))]
    return render(request, template, receipts=found, groups=[(name, list(rows)) for name, rows in groupby(found, lambda r: month(r.form["issued_on"]))],
                  ai=_ai(), scanner=scanner.AVAILABLE, waiting_count=receipts.count(), years=receipts.assigned_years(),
                  people=[p for p in travel.people() if not p["archived"]],
                  vehicles=[v for v in travel.vehicles() if not v["archived"]], cars=[c for c in logbook.cars() if not c["archived"]], **ctx)


@app.get("/cesty/blocky", response_class=HTMLResponse)
def receipt_list(request: Request, priradene: int = 0, rok: Filter = ""):
    """priradene: those already at a trip, by the year in rok"""
    if priradene:
        years = receipts.assigned_years()
        if rok not in years:
            rok = next(iter(years), str(date.today().year))
        return _receipts_page(request, [], rok=rok, assigned=receipts.assigned(rok))
    found = receipts.waiting()
    return _receipts_page(request, found, suggestions=receipts.suggestions(found, db.get_settings()["company_city"]))


@app.post("/cesty/blocky")
async def receipt_upload(request: Request, kamera: int = 0):
    """kamera: answer with the ids, for the script with the camera"""
    form = await request.form()
    files = [(f.filename or "", await f.read(travel.MAX_PHOTO + 1)) for f in form.getlist("files") if not isinstance(f, str)]
    try:
        added, problems = await run_in_threadpool(receipts.upload, files, str(form.get("payer") or ""), bool(kamera))
    except ValueError as e:
        if kamera:
            return JSONResponse({"error": str(e)}, status_code=400)
        return redirect("/cesty/blocky", err=str(e))
    if kamera:
        return JSONResponse({"ids": added, "error": " ".join(problems)})
    # the page reads the new ones right after an upload, never on its own later
    batch = "?citat=" + ",".join(map(str, added)) if added and _ai() else ""
    return redirect("/cesty/blocky" + batch, msg=f"Nahraté súbory: {len(added)}" if added else "",
                    err=" ".join(problems))


@app.get("/cesty/skener")
def scanner_list():
    try:
        return JSONResponse({"scanners": scanner.scanners()})
    except scanner.ScannerError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.post("/cesty/skener")
async def scanner_scan(request: Request):
    form = await request.form()
    payer = str(form.get("payer") or "")
    try:
        receipts.check_payer(payer)  # before the scanner starts
        pages = await run_in_threadpool(scanner.scan, str(form.get("scanner") or ""))
        added, problems = await run_in_threadpool(receipts.upload, pages, payer, True)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"ids": added, "error": " ".join(problems)})


@app.get("/cesty/blocky/{receipt_id}")
def receipt_file(receipt_id: int, cele: int = 0):
    """cele: also what is cropped"""
    return _stored_file(receipts.file(receipt_id, bool(cele)))


@app.post("/cesty/blocky/{receipt_id}/orezat")
async def receipt_crop(request: Request, receipt_id: int, novy: int = 0):
    """novy: the marked part is another receipt, return its card"""
    form = await request.form()
    try:
        if novy:
            added = await run_in_threadpool(receipts.add_part, receipt_id, str(form.get("crop") or ""))
            return _receipts_page(request, receipts.waiting([added]), "_travel_receipts.html")
        await run_in_threadpool(receipts.set_crop, receipt_id, str(form.get("crop") or ""))
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return JSONResponse({})


@app.post("/cesty/blocky/potvrdit")
async def receipts_assign_ready(request: Request):
    form = await request.form()
    done, problems = await run_in_threadpool(receipts.assign_ready, [str(p) for p in form.getlist("proposal")])
    return redirect("/cesty/blocky", msg=f"Potvrdené bločky: {done}" if done else "",
                    err=" ".join(problems) or ("" if done else "Vyber aspoň jeden bloček."))


@app.post("/cesty/blocky/{receipt_id}/precitat")
def receipt_read(request: Request, receipt_id: int, karta: int = 0):
    """karta: return only what came from the file, for the script on the page"""
    try:
        ids = receipts.read(_ai(), receipt_id)
    except ValueError as e:
        if karta:
            raise HTTPException(409, str(e)) from e
        return redirect("/cesty/blocky", err=str(e))
    if karta:
        return _receipts_page(request, receipts.waiting(ids), "_travel_receipts.html")
    return redirect("/cesty/blocky")


@app.post("/cesty/blocky/{receipt_id}/priradit")
async def receipt_assign(request: Request, receipt_id: int):
    form = await request.form()
    try:
        done = await run_in_threadpool(receipts.assign, receipt_id, form)
    except ValueError as e:
        return _receipts_page(request, receipts.with_submitted(receipt_id, receipts.submitted_values(form)), opened=True, err=str(e))
    return redirect("/cesty/blocky", msg=done)


@app.post("/cesty/blocky/{receipt_id}/kurz")
async def receipt_convert(request: Request, receipt_id: int):
    """Convert to euros by the day in the form, the other values stay as they were written."""
    form = await request.form()
    try:
        values, err = await run_in_threadpool(receipts.convert, receipt_id, form), ""
    except ValueError as e:
        values, err = receipts.submitted_values(form), str(e)
    return _receipts_page(request, receipts.with_submitted(receipt_id, values), opened=True, err=err)


@app.post("/cesty/blocky/{receipt_id}/zmazat")
def receipt_delete(receipt_id: int):
    return _travel_action("/cesty/blocky", "Bloček bol zmazaný", receipts.delete, receipt_id)


def _ids(text: str) -> list[int]:
    return [int(i) for i in text.split(",") if i.isdecimal()]


def _forgotten_trip(request: Request, day: str, vehicle_id: int, route_id: str, home: str) -> HTMLResponse:
    """Only what the user chose is filled in, never another destination or purpose."""
    vehicle = next((v for v in travel.vehicles() if v["id"] == vehicle_id), None)
    route = next((r for r in travel.routes() if str(r["id"]) == route_id), None)
    if not vehicle or route_id and not route:
        raise HTTPException(404, "Vozidlo alebo častá trasa neexistuje")
    values = {"origin": home, "starts_at": f"{day}T08:00", "ends_at": f"{day}T16:00"}
    stays = []
    if route:
        values = {k: route[k] for k in ("origin", "destination", "country", "purpose", "km", "special_km")} | {
            "starts_at": f"{day}T{route['leaves_at'] or '08:00'}", "ends_at": f"{day}T{route['returns_at'] or '16:00'}"}
        if route["country"]:
            stays = [{"country": route["country"], "entered": f"{day}T{route['border_out']}" if route["border_out"] else ""}]
            values["abroad_to"] = f"{day}T{route['border_back']}" if route["border_back"] else ""
    offer = receipts.offer([], home, day, day)
    return _trip_form(request, None, offer.values | values | {"transport": travel.PRIVATE_CAR, "vehicle_id": vehicle_id, "fuel_source": "statistics", "reminded": "1"},
                      {vehicle["person_id"]}, receipts=offer.receipts, fuel=offer.fuel, taken=set(), stays=stays)


@app.get("/cesty/nova", response_class=HTMLResponse)
def trip_new(request: Request, mesiac: str = "", kopia: int | None = None, blocky: str = "", den: date | None = None, vozidlo: int | None = None, trasa: str = ""):
    """blocky: ids of waiting receipts, the trip is proposed from them. den, vozidlo, trasa: a forgotten trip the user remembered
    by the spare fuel, trasa is empty when it was not one of the frequent routes"""
    people = [p for p in travel.people() if not p["archived"]]
    if not people:
        return redirect("/cesty/udaje", err="Najprv pridaj aspoň jednu osobu, ktorá chodí na cesty.")
    if kopia is not None:
        source = _trip(kopia)
        return _trip_form(request, None, source.row | {"starts_at": "", "ends_at": "", "abroad_to": "", "fuel_prices": ""},
                          {p["id"] for p in source.crew}, {r["id"] for r in source.refuels},
                          # the rate and the exchange rate are filled in again for the new day
                          stays=[{"country": s["country"]} for s in source.stays])
    home = db.get_settings()["company_city"]
    alone = {people[0]["id"]} if len(people) == 1 else set()
    if blocky:
        offer = receipts.offer(_ids(blocky), home, whole=True)
        if offer.taken:
            return _trip_form(request, None, offer.values, offer.crew or alone, offer.refuels, receipts=offer.receipts, fuel=offer.fuel,
                              taken=offer.taken, seen=offer.seen, arrival=offer.arrival)
        return redirect("/cesty/blocky", err="Vybrané bločky už nečakajú alebo nemajú dátum.")
    if den and vozidlo is not None:
        return _forgotten_trip(request, den.isoformat(), vozidlo, trasa, home)
    today = date.today().isoformat()
    return _empty_trip(request, f"{_travel_month(mesiac)}-01" if mesiac and mesiac != today[:7] else today)


def _empty_trip(request: Request, day: str, **ctx) -> HTMLResponse:
    home, people = db.get_settings()["company_city"], [p for p in travel.people() if not p["archived"]]
    offer = receipts.offer([], home, day, day)
    return _trip_form(request, None, offer.values | {"starts_at": f"{day}T08:00", "ends_at": f"{day}T16:00", "origin": home, "fuel_source": "statistics"},
                      {people[0]["id"]} if len(people) == 1 else set(), receipts=offer.receipts, fuel=offer.fuel, taken=set(), ask=True, **ctx)


# trips described in the user's own words

def _batch_page(request: Request, form, source: str = travel_plans.AUTO, **ctx) -> HTMLResponse:
    """More trips to confirm, as they are in the form."""
    found = travel_batch.rows(form, source)
    return render(request, "travel_batch.html", rows=found, chosen=travel_batch.marked(found, form), max_nights=travel_plans.MAX_NIGHTS,
                  people=[p for p in travel.people() if not p["archived"]], vehicles=[v for v in travel.vehicles() if not v["archived"]],
                  ai=_ai(), prompt_length=travel_prompt.MAX_LENGTH, **ctx)


def _last_refuel(vehicle_id: str, day: str, source: str) -> dict | None:
    """The refuelling to choose in the form of one trip, when the office has no price or the user wants it."""
    vehicle = next(v for v in travel.vehicles() if str(v["id"]) == vehicle_id)
    if source == travel_plans.AUTO:
        try:
            fuel_prices.on_day(vehicle["fuel"], date.fromisoformat(day))
            return None
        except fuel_prices.PriceError:
            pass
    return next(iter(travel_plans.last_refuels(vehicle["id"], date.fromisoformat(day))), None) if source != travel_plans.OFFICE else None


def _described_trip(request: Request, values: dict, source: str, old, **ctx) -> HTMLResponse:
    """The form of one trip filled in from its settings. old: the form on the screen when the trip continues it"""
    first, last = values["first"], travel_prompt._last_day(values["first"], values["nights"])
    t = {k: values[k] for k in ("origin", "destination", "country", "purpose", "transport", "note", "vehicle_id", "km", "special_km", "trailer", "pocket_percent")} | {
        "starts_at": f"{first}T{values['leaves_at']}", "ends_at": f"{last}T{values['returns_at']}", "fuel_source": "statistics",
        "abroad_to": f"{last}T{values['border_back']}" if values["border_back"] else ""}
    stays = [{"country": values["country"], "entered": f"{first}T{values['border_out']}" if values["border_out"] else ""}] if values["country"] else []
    chosen, taken, same_day = set(), set(), False
    if old is not None:
        same_day = (old.get("starts_at") or "")[:10] == first and (old.get("ends_at") or "")[:10] == last
        if values["country"] and old.get("country") == values["country"] and all(old.get(k) == t[k] for k in ("starts_at", "ends_at")):
            stays, t["abroad_to"] = travel.stay_rows(old), old.get("abroad_to") or ""
        if same_day:
            taken = set(old.getlist("receipts"))
    if values["transport"] == travel.PRIVATE_CAR and values["vehicle_id"]:
        if same_day and old.get("vehicle_id") == values["vehicle_id"] and source == travel_plans.AUTO:
            t |= {k: old.get(k) or "" for k in ("fuel_source", "fuel_prices", "refuel_on", "refuel_price", "refuel_quantity")}
            chosen = {int(i) for i in old.getlist("refuels") if i.isdigit()}
        elif refuel := _last_refuel(values["vehicle_id"], first, source):
            t["fuel_source"] = "receipt"
            if refuel["box"] == "refuels":
                chosen.add(refuel["id"])
            else:
                taken.add(str(refuel["id"]))
    offer = receipts.offer([], db.get_settings()["company_city"], first, last, True, added=[int(i) for i in taken if i.isdigit()])
    amounts = {k: v for k, v in old.items() if k.startswith(("amount_", "price_"))} if same_day else {}
    return _trip_form(request, None, offer.values | amounts | t, {int(c) for c in values["crew"]}, chosen, receipts=offer.receipts, fuel=offer.fuel, taken=taken,
                      stays=stays, ask=True, **ctx)


async def _trips_from_prompt(request: Request, form) -> HTMLResponse:
    """The form of a new trip, or the list of more trips, as the user described them. Nothing is saved."""
    prompt, connection, today = str(form.get("prompt") or ""), _ai(), date.today().isoformat()
    earlier, question = [str(e) for e in form.getlist("earlier")], str(form.get("question") or "")
    shown = travel_prompt.current_form(str(form.get("current") or "")) if earlier else None
    more = shown is not None and "trip" in shown
    current = [] if shown is None else [s for _, s in travel_batch.trips(shown)] if more else [travel_prompt.of_trip(shown)]
    try:
        if not connection:
            raise ValueError("AI nie je pripojená. Pripojíš ju v nastaveniach.")
        found = await run_in_threadpool(travel_prompt.read_trips, connection, prompt, _plan_defaults() | {"first": today, "last": today}, None, current, earlier, question)
        if not found.plans and not found.regular:
            raise ValueError(" ".join([found.question or "V texte nie je žiadna cesta. Napíš aspoň deň a kam.", *found.notes]))
    except ValueError as e:
        if more:
            return await run_in_threadpool(_batch_page, request, shown, err=str(e), **_conversation(shown) | {"prompt": prompt})
        if shown is not None:
            return await run_in_threadpool(_refused_trip, request, None, shown, str(e), prompt=prompt)
        return await run_in_threadpool(_empty_trip, request, today, err=str(e), prompt=prompt, earlier=earlier, question=question)
    if found.regular:  # the same text for the page that can do it
        return await _plan_from_prompt(request, FormData([("prompt", prompt), *(("earlier", e) for e in earlier)]))
    ctx = {"notes": found.notes, "question": found.question, "earlier": [*earlier, prompt.strip()][-travel_prompt.MAX_EARLIER:]}
    if len(found.plans) == 1:
        old = shown if found.numbers[0] and not more else None
        return await run_in_threadpool(_described_trip, request, found.plans[0].values, found.source, old, **ctx)
    composed = travel_batch.compose([p.values for p in found.plans], found.numbers, shown if more else None)
    return await run_in_threadpool(_batch_page, request, composed, found.source, **ctx)


@app.post("/cesty/nova/viac")
async def trips_create(request: Request):
    form, err = await request.form(), ""
    if form.get("akcia") != "skontrolovat":
        try:
            saved = await run_in_threadpool(travel_batch.create, form)
            month = max(travel.load(i).month for i in saved)
            return redirect(f"/cesty?mesiac={month}&osoba=", msg=f"Vytvorené cesty: {len(saved)}")
        except ValueError as e:
            err = str(e)
    return await run_in_threadpool(_batch_page, request, form, err=err, **_conversation(form))


@app.get("/cesty/nova/blocky")
def trip_receipts(request: Request, blocky: str = "", od: date | None = None, do: date | None = None, vlastne: int = 0, cele: int = 0, pridane: str = ""):
    """For the script of the form. blocky: ids of the chosen receipts. od, do: days in the form, vlastne: set by the user.
    cele: choose the whole suggested trip. pridane: ids of receipts added in this form."""
    first, last = (d.isoformat() if d and d.year in range(travel.MOMENT_YEARS[0], travel.MOMENT_YEARS[1] + 1) else "" for d in (od, do))
    offer = receipts.offer(_ids(blocky), db.get_settings()["company_city"], first, last,
                           bool(vlastne), bool(cele), _ids(pridane))

    def rows(found: list[receipts.Receipt], name: str) -> str:
        return render(request, "_trip_receipts.html", receipts=found, offered=name, taken=offer.taken, t=offer.values).body.decode()
    values = {"fuel_source": "statistics"} | offer.values if offer.taken else {}
    return JSONResponse({"rows": rows(offer.receipts, "offered"), "fuel": rows(offer.fuel, "offered_fuel"), "values": values, "crew": sorted(offer.crew),
                         "refuels": sorted(offer.refuels), "seen": offer.seen, "arrival": offer.arrival})


@app.post("/cesty/nova")
async def trip_create(request: Request):
    form = await request.form()
    if form.get("akcia") == "zadanie":
        return await _trips_from_prompt(request, form)
    return await _trip_save(request, None)


def _trip_page(request: Request, trip: travel.Trip, **ctx) -> HTMLResponse:
    return render(request, "travel_detail.html", t=trip, closed=travel.is_closed(trip.month), new_route=travel.route_of(trip),
                  cars=[c for c in logbook.cars() if not c["archived"]] if trip.transport == logbook.COMPANY_CAR else [],
                  rides=logbook.trip_rides(trip.id), **ctx)


@app.get("/cesty/{trip_id}", response_class=HTMLResponse)
def trip_detail(request: Request, trip_id: int):
    return _trip_page(request, _trip(trip_id))


@app.get("/cesty/{trip_id}/upravit", response_class=HTMLResponse)
def trip_edit(request: Request, trip_id: int):
    trip = _trip(trip_id)
    return _trip_form(request, trip_id, trip.row, {p["id"] for p in trip.crew}, {r["id"] for r in trip.refuels}, stays=trip.stays)


@app.post("/cesty/{trip_id}/upravit")
async def trip_update(request: Request, trip_id: int):
    _trip(trip_id)
    return await _trip_save(request, trip_id)


@app.post("/cesty/{trip_id}/zmazat")
def trip_delete(trip_id: int):
    trip = _trip(trip_id)
    try:
        returned = receipts.delete_trip(trip)
    except ValueError as e:
        return redirect(f"/cesty/{trip_id}", err=str(e))
    return redirect(f"/cesty?mesiac={trip.month}", msg="Cesta bola zmazaná" + (
        f". Doklady vrátené medzi čakajúce bločky: {returned}" if returned else ""))


@app.post("/cesty/{trip_id}/strava")
async def trip_meals(request: Request, trip_id: int):
    return _travel_action(f"/cesty/{trip_id}", "Stravné je prepočítané", travel.save_free_meals, _trip(trip_id), await request.form())


@app.post("/cesty/{trip_id}/doklady")
async def trip_document_add(request: Request, trip_id: int):
    trip, form = _trip(trip_id), await request.form()
    try:
        await run_in_threadpool(travel.add_document, trip, form, *await _uploaded(form, "file"))
    except ValueError as e:
        return redirect(f"/cesty/{trip_id}", err=str(e))
    return redirect(f"/cesty/{trip_id}", msg="Doklad bol pridaný")


@app.get("/cesty/{trip_id}/doklady/{document_id}")
def trip_document(trip_id: int, document_id: int):
    return _stored_file(travel.document_file(trip_id, document_id))


@app.post("/cesty/{trip_id}/doklady/{document_id}/zmazat")
def trip_document_delete(trip_id: int, document_id: int):
    return _travel_action(f"/cesty/{trip_id}", "Doklad bol zmazaný", travel.delete_document, _trip(trip_id), document_id)


# ---------------- VAT number check (EU VIES) ----------------

@app.get("/overit-ic-dph")
@app.get("/firmy/overit-ic-dph")  # also without a company, e.g. in the new company form
def vat_check(ic_dph: str = ""):
    return JSONResponse(vies.check(ic_dph).to_dict())


# ---------------- settings ----------------

def _bank_connectors(slug: str, origin: str) -> dict[str, list[tuple]]:
    """Bank → (connector, its connection, callback URL) of every environment."""
    found = {}
    for c in banks.connectors().values():
        found.setdefault(c.bank, []).append((c, banks.connection(slug, c.id), origin + _bank_path(c.id) + "/callback"))
    return found


# Rows of the settings page with the settings saved by its form.
_SETTINGS_ROWS = {
    "firma": [k for k in db.DEFAULT_SETTINGS if k.startswith("company_")],
    "banka": ["bank_name", "iban", "bic"],
    "cislovanie": ["number_format", "default_due_days", "default_vat_rate"],
    "vzhlad": ["issued_by", "default_note", "default_footer"],
    "email": ["email_provider"] + [k for k in db.DEFAULT_SETTINGS if k.startswith("smtp_")],
    "sprava": [k for k in db.DEFAULT_SETTINGS if k.startswith(("email_subject", "email_body"))],
}


def _render_settings(request: Request, settings: dict, *, preview_number: str = "",
                     number_format_error: str = "", due_days_error: str = "") -> HTMLResponse:
    slug = db.current_path().stem
    gmail_account, gmail_local_error = None, ""
    try:
        gmail_account = gmail.account(slug)
    except gmail.GmailError:
        pass
    try:
        _gmail_origin(request)
    except gmail.GmailError as exc:
        gmail_local_error = str(exc)
    try:
        bank_origin, bank_local_error = _bank_origin(request), ""
    except banks.BankError as exc:
        bank_origin, bank_local_error = "", str(exc)
    try:
        _peppol_origin(request)
        peppol_local_error = ""
    except PeppolError as exc:
        peppol_local_error = str(exc)
    try:
        peppol_id = peppol.participant(settings)
    except PeppolError:
        peppol_id = ""
    found = logo.get()
    stored = db.get_settings()
    plain = lambda text: text.replace("\r\n", "\n").strip()  # browsers send CRLF
    changed = {k for k in stored if plain(settings.get(k, "")) != plain(stored[k])}
    unsaved_rows = {row for row, keys in _SETTINGS_ROWS.items() if changed.intersection(keys)}
    params = request.query_params
    open_rows = unsaved_rows | {params.get("cast", "")} | {
        row for row, on in (("platby", "banka" in params), ("peppol", "peppol" in params), ("ai", "ai" in params),
                            ("cislovanie", number_format_error or due_days_error)) if on}
    bank_connectors, background, connected_ai = _bank_connectors(slug, bank_origin), _background(), _ai()
    has_password, peppol_connection = bool(mailer.password(slug)), peppol.connection(slug)
    try:
        next_number = invoices.next_number(stored["number_format"])
    except invoices.NumberFormatError:
        next_number = ""
    rows = settings_rows.rows(
        stored, next_number=next_number, has_logo=bool(found), bank_connectors=bank_connectors,
        gmail_email=gmail_account.email if gmail_account else "", has_password=has_password,
        peppol_connection=peppol_connection, peppol_connectors=peppol.connectors(), peppol_id=peppol_id,
        background=background, ai=connected_ai, is_dev=version.CURRENT.is_dev, update_checks=updates.enabled())
    response = render(request, "settings.html", s=settings, slug=slug, bank_local_error=bank_local_error,
                      rows=rows, open_rows=open_rows, unsaved_rows=unsaved_rows,
                      PEPPOL_STATES=settings_rows.PEPPOL_STATES,
                      bank_open=params.get("banka", ""),
                      peppol_open="peppol" in params, peppol_local_error=peppol_local_error,
                      peppol_id=peppol_id, peppol_connection=peppol_connection,
                      peppol_connectors=peppol.connectors(),
                      bank_connectors=bank_connectors, bank_names=banks.names(),
                      bank_listed=banks.listed(settings["bank_name"]), logo_version=found[2] if found else None,
                      password_env=mailer.password_env(slug),
                      has_password=has_password, gmail_account=gmail_account,
                      gmail_local_error=gmail_local_error,
                      google_configured=gmail.configured(), preview_number=preview_number,
                      number_format_error=number_format_error, due_days_error=due_days_error,
                      update_checks=updates.enabled(), background=background,
                      ai_providers=ai.PROVIDERS.values(), ai_connection=connected_ai)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/nastavenia", response_class=HTMLResponse)
def settings_form(request: Request):
    settings = db.get_settings()
    errors = _settings_errors(settings)
    preview_number = "" if "number_format_error" in errors else invoices.next_number(settings["number_format"])
    return _render_settings(request, settings, preview_number=preview_number, **errors)


def _settings_errors(values: dict) -> dict[str, str]:
    """Errors of the submitted or stored settings, named as _render_settings() takes them."""
    errors = {}
    try:
        if "number_format" in values:
            invoices.validate_number_format(values["number_format"].strip())
    except invoices.NumberFormatError as e:
        errors["number_format_error"] = str(e)
    try:
        invoices.parse_due_days(values.get("default_due_days", ""))
    except invoices.DueDaysError as e:
        errors["due_days_error"] = str(e)
    return errors


@app.post("/nastavenia")
async def settings_save(request: Request):
    form = await request.form()
    values = {k: v for k, v in form.items() if isinstance(v, str)}
    if errors := _settings_errors(values):
        return _render_settings(request, db.get_settings() | values, **errors)
    db.save_settings(values)
    return redirect("/nastavenia", msg="Nastavenia boli uložené")


@app.get("/nastavenia/logo")
def logo_image():
    found = logo.get()
    if not found:
        raise HTTPException(404)
    mime, data, _ = found
    # an SVG opened directly must not run anything, even though uploads are checked
    return Response(data, media_type=mime, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


@app.post("/nastavenia/logo")
async def logo_upload(request: Request):
    form = await request.form()
    upload = form.get("file")
    if not upload or isinstance(upload, str) or not upload.filename:
        return redirect("/nastavenia?cast=vzhlad", err="Vyber súbor s logom")
    data = await upload.read(logo.MAX_BYTES + 1)
    try:
        logo.save(data)
    except ValueError as e:
        return redirect("/nastavenia?cast=vzhlad", err=str(e))
    return redirect("/nastavenia", msg="Logo bolo uložené")


@app.post("/nastavenia/logo/zmazat")
def logo_delete():
    logo.delete()
    return redirect("/nastavenia", msg="Logo bolo odstránené")


@app.post("/nastavenia/email/test")
async def settings_test_email(request: Request):
    form = await request.form()
    settings = db.get_settings()
    for key in ("email_provider", "company_name", "smtp_host", "smtp_port", "smtp_security", "smtp_user", "smtp_from"):
        if isinstance(value := form.get(key), str):
            settings[key] = value.strip()
    if settings["email_provider"] != "gmail" and settings["smtp_security"] not in ("starttls", "ssl", "none"):
        raise HTTPException(400, "Vyber platné zabezpečenie SMTP.")
    try:
        recipient = await run_in_threadpool(
            mailer.send_test, settings=settings, slug=db.current_path().stem, to=str(form.get("to", "")))
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"message": f"Odoslané na {recipient}"}


@app.post("/nastavenia/zaloha")
def settings_backup():
    try:
        backups.send_now(db.current_path(), date.today())
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"message": "Záloha bola odoslaná e-mailom"}


@app.post("/nastavenia/aktualizacie")
async def settings_update_checks(request: Request):
    on = (await request.form()).get("enabled") == "1"
    updates.set_enabled(on)
    return redirect("/nastavenia", msg=f"Kontrola nových vydaní je {'zapnutá' if on else 'vypnutá'}")


def _background() -> dict:
    """Check for received invoices while the application is closed; one task for all copies of it."""
    owner = schedule.owner()
    return {"supported": schedule.supported(), "enabled": owner == schedule.this_copy(db.DATA_DIR),
            "other": owner.root if owner and owner != schedule.this_copy(db.DATA_DIR) else None}


@app.post("/nastavenia/kontrola")
async def settings_background_check(request: Request):
    on = (await request.form()).get("enabled") == "1"
    try:
        if on:
            await run_in_threadpool(schedule.enable, schedule.this_copy(db.DATA_DIR))
        elif _background()["enabled"]:
            await run_in_threadpool(schedule.disable)
    except schedule.ScheduleError as exc:
        return redirect("/nastavenia?cast=kontrola", err=str(exc))
    return redirect("/nastavenia", msg=f"Kontrola prijatých faktúr na pozadí je {'zapnutá' if on else 'vypnutá'}")


def _check_updates() -> str:
    if version.CURRENT.is_dev:
        raise HTTPException(409, "Vývojová kópia sa neaktualizuje.")
    try:
        return updates.check_now(date.today())
    except (OSError, ValueError) as exc:
        raise HTTPException(502, f"Nové vydanie sa nepodarilo zistiť. Skús to neskôr. ({exc})") from exc


@app.post("/nastavenia/aktualizacie/skontrolovat")
def settings_check_updates():
    tag = _check_updates()
    if not tag:
        return {"message": "Máš najnovšiu verziu.",
                "link": {"url": _prefix() + "/aktualizacia/novinky", "text": "Čo je nové"}}
    return {"message": f"Vyšla verzia {tag}. Ulož rozrobené zmeny a obnov stránku, hore uvidíš oznam."}


_GMAIL_STATE_COOKIE = "fakturacia_gmail_state"
_GMAIL_SETTINGS = "/nastavenia/gmail"


def _local_origin(request: Request, error: type[ValueError], what: str) -> str:
    """Access data may be entered, and a bank or Google may return, only over the local address."""
    if (request.url.scheme != "http" or request.url.hostname not in ("127.0.0.1", "::1", "localhost")
            or not request.client or request.client.host not in ("127.0.0.1", "::1")):
        port = request.scope["server"][1]  # where the server listens, a proxy may use another one
        raise error(f"Nastavenia {what} otvor cez lokálnu adresu aplikácie http://127.0.0.1:{port}.")
    return request.state.origin


def _gmail_origin(request: Request) -> str:
    return _local_origin(request, gmail.GmailError, "Gmailu")


def _bank_origin(request: Request) -> str:
    return _local_origin(request, banks.BankError, "banky")


@app.post(_GMAIL_SETTINGS + "/heslo")
async def gmail_app_password(request: Request):
    form = await request.form()
    try:
        _gmail_origin(request)
        await run_in_threadpool(mailer.connect_gmail, db.current_path().stem,
                                str(form.get("gmail_email", "")), str(form.get("gmail_app_password", "")))
    except ValueError as exc:
        return redirect("/nastavenia?cast=email", err=str(exc))
    db.save_settings({"email_provider": "gmail"})
    return redirect("/nastavenia", msg="Účet Google bol pripojený")


@app.post(_GMAIL_SETTINGS + "/pripojit")
def gmail_connect(request: Request):
    try:
        origin = _gmail_origin(request)
        path = _prefix() + _GMAIL_SETTINGS
        url, state = gmail.start_authorization(db.current_path().stem, origin + path + "/callback")
    except gmail.GmailError as exc:
        return redirect("/nastavenia?cast=email", err=str(exc))
    response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(_GMAIL_STATE_COOKIE, state, max_age=gmail.AUTH_TIMEOUT, httponly=True, path=path)
    return response


@app.get(_GMAIL_SETTINGS + "/callback")
def gmail_callback(request: Request, state: str = "", code: str = ""):
    path = _prefix() + _GMAIL_SETTINGS
    browser_state = request.cookies.get(_GMAIL_STATE_COOKIE, "")
    try:
        callback_url = _gmail_origin(request) + path + "/callback"
        gmail.finish_authorization(db.current_path().stem, callback_url, state, browser_state, code)
        db.save_settings({"email_provider": "gmail"})
        response = redirect("/nastavenia", msg="Účet Google bol pripojený")
    except gmail.GmailError as exc:
        response = redirect("/nastavenia?cast=email", err=str(exc))
    if state and state == browser_state:
        response.delete_cookie(_GMAIL_STATE_COOKIE, path=path)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.post(_GMAIL_SETTINGS + "/odpojit")
def gmail_disconnect(request: Request):
    try:
        _gmail_origin(request)
        gmail.disconnect(db.current_path().stem)
    except gmail.GmailError as exc:
        return redirect("/nastavenia?cast=email", err=str(exc))
    except OSError:
        return redirect("/nastavenia?cast=email", err="Účet Google sa nepodarilo odpojiť.")
    response = redirect("/nastavenia", msg="Účet Google bol odpojený z aplikácie")
    response.delete_cookie(_GMAIL_STATE_COOKIE, path=_prefix() + _GMAIL_SETTINGS)
    return response


_BANK_STATE_COOKIE = "fakturacia_bank_state"


def _bank_path(connector_id: str) -> str:
    return f"{_prefix()}/nastavenia/banka/{connector_id}"


def _bank_error(connector_id: str, message: str) -> RedirectResponse:
    """Back to the settings of that bank, which stay open and show the message."""
    query = urlencode({"banka": connector_id, "err": message})
    return redirect(f"/nastavenia?{query}#platby")


@app.post("/nastavenia/banka/{connector_id}/pripojit")
async def bank_connect(request: Request, connector_id: str):
    form = await request.form()
    try:
        callback_url = _bank_origin(request) + _bank_path(connector_id) + "/callback"
        # the rest of the settings form comes along, so that leaving for the bank does not lose it
        values = {k: v for k, v in form.items() if k in db.DEFAULT_SETTINGS and isinstance(v, str)}
        if errors := _settings_errors(values):
            return _render_settings(request, db.get_settings() | values, **errors)
        db.save_settings(values)
        found = await run_in_threadpool(
            banks.start, db.current_path().stem, connector_id,
            {k: str(form.get(k) or "") for k in ("client_id", "client_secret", "token")}, callback_url)
    except banks.BankError as exc:
        return _bank_error(connector_id, str(exc))
    if found is None:
        pause = banks.connectors()[connector_id].pause
        return redirect("/banka", msg="Banka bola pripojená. " + (
            f"Platby môžeš načítať o {pause} sekúnd" if pause else "Teraz môžeš načítať platby"))
    url, state = found
    response = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(_BANK_STATE_COOKIE, state, max_age=banks.AUTH_TIMEOUT, httponly=True,
                        path=_bank_path(connector_id))
    return response


@app.get("/nastavenia/banka/{connector_id}/callback")
def bank_callback(request: Request, connector_id: str, state: str = "", code: str = ""):
    browser_state = request.cookies.get(_BANK_STATE_COOKIE, "")
    path = _bank_path(connector_id)
    try:
        banks.finish(db.current_path().stem, connector_id, _bank_origin(request) + path + "/callback",
                     state, browser_state, code)
        response = redirect("/banka", msg="Banka bola pripojená. Teraz môžeš načítať platby")
    except banks.BankError as exc:
        response = _bank_error(connector_id, str(exc))
    if state and state == browser_state:
        response.delete_cookie(_BANK_STATE_COOKIE, path=path)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.post("/nastavenia/banka/{connector_id}/odpojit")
def bank_disconnect(request: Request, connector_id: str):
    try:
        _bank_origin(request)
        banks.disconnect(db.current_path().stem, connector_id)
    except banks.BankError as exc:
        return _bank_error(connector_id, str(exc))
    except OSError:
        return _bank_error(connector_id, "Banku sa nepodarilo odpojiť.")
    return redirect("/nastavenia", msg="Banka bola odpojená z aplikácie. Načítané platby ostali uložené")


# ---------------- digital postman ----------------

def _peppol_origin(request: Request) -> str:
    return _local_origin(request, PeppolError, "Peppolu")


def _peppol_result(msg: str = "", err: str = "") -> RedirectResponse:
    """Back to the settings with the Peppol part open; an error is shown there."""
    return redirect("/nastavenia?" + urlencode({"peppol": 1} | ({"err": err} if err else {"msg": msg})) + "#peppol")


def _ai_page(msg: str = "", err: str = ""):
    return redirect("/nastavenia?" + urlencode({"ai": 1} | ({"err": err} if err else {"msg": msg})) + "#ai")


@app.post("/nastavenia/ai/pripojit")
async def ai_connect(request: Request):
    form = await request.form()
    try:
        _local_origin(request, ai.AIError, "AI")
        await run_in_threadpool(ai.connect, db.current_path().stem, str(form.get("service") or ""), str(form.get("key") or ""))
    except ai.AIError as e:
        return _ai_page(err=str(e))
    return _ai_page("AI je pripojená")


@app.post("/nastavenia/ai/odpojit")
def ai_disconnect(request: Request):
    try:
        _local_origin(request, ai.AIError, "AI")
        ai.disconnect(db.current_path().stem)
    except (ai.AIError, OSError) as e:
        return _ai_page(err=str(e) if isinstance(e, ai.AIError) else "AI sa nepodarilo odpojiť.")
    return _ai_page("Kľúč bol z aplikácie odstránený")


@app.post("/nastavenia/peppol/pripojit")
async def peppol_connect(request: Request):
    form = await request.form()
    try:
        _peppol_origin(request)
        # DIČ may have been filled in just now, so the rest of the settings is saved first
        values = {k: v for k, v in form.items() if k in db.DEFAULT_SETTINGS and isinstance(v, str)}
        if errors := _settings_errors(values):
            return _render_settings(request, db.get_settings() | values, **errors)
        db.save_settings(values)
        await run_in_threadpool(
            peppol.connect, db.current_path().stem,
            *(str(form.get(k) or "") for k in ("connector", "client_id", "client_secret")), db.get_settings())
    except PeppolError as exc:
        return _peppol_result(err=str(exc))
    return _peppol_result("Prístup k poštárovi je overený a uložený")


@app.post("/nastavenia/peppol/stav")
def peppol_refresh(request: Request):
    try:
        _peppol_origin(request)
        peppol.refresh(db.current_path().stem, db.get_settings())
    except PeppolError as exc:
        return _peppol_result(err=str(exc))
    return _peppol_result("Stav firmy u poštára bol overený")


@app.post("/nastavenia/peppol/odpojit")
def peppol_disconnect(request: Request):
    try:
        _peppol_origin(request)
        peppol.disconnect(db.current_path().stem)
    except PeppolError as exc:
        return _peppol_result(err=str(exc))
    except OSError:
        return _peppol_result(err="Poštára sa nepodarilo odpojiť.")
    return _peppol_result("Prístup k poštárovi bol z aplikácie odstránený")


# ---------------- updates ----------------

@app.post("/aktualizacia", status_code=202)
async def update_install(request: Request):
    tag = (await request.form()).get("tag")
    if not _can_install():
        raise HTTPException(409, "Táto kópia sa nedá aktualizovať z aplikácie. Postup je v README.")
    if not tag or tag != updates.available():
        raise HTTPException(409, "Ponuka vydania sa medzitým zmenila. Obnov stránku.")
    if updates.drafts_open():
        raise HTTPException(409, "Máš rozpísanú faktúru alebo e-mail. Dokonči ich alebo zavri ich stránku.")
    if mailer.sending():
        raise HTTPException(409, "Práve sa odosiela e-mail. Skús to o chvíľu.")
    app.state.install_update(tag)
    return {"instance": updates.INSTANCE}


@app.post("/aktualizacia/skontrolovat")
def update_check():
    """The same check as in the settings, for the page that works without a company."""
    try:
        tag = _check_updates()
    except HTTPException as exc:
        return redirect("/firmy", err=exc.detail)
    return redirect("/firmy", msg="" if tag else "Máš najnovšiu verziu.")  # a new release has its own notice


@app.get("/aktualizacia/novinky", response_class=HTMLResponse)  # also under /p/<slug>, to keep the company
def release_news(request: Request):
    return render(request, "news.html", releases=updates.release_notes(),
                  all_url=f"{updates.PROJECT_URL}/releases")


@app.get("/aktualizacia/stav")
def update_status():
    return JSONResponse({"instance": updates.INSTANCE}, headers={"Cache-Control": "no-store"})


@app.post("/aktualizacia/skryt")
def update_hide_result():
    updates.forget_result()
    return RedirectResponse("/", status_code=303)


# ---------------- bug reports and feature requests ----------------
# Also under /p/<slug>: keeps the company and can use its e-mail account.

def _can_send_feedback() -> bool:
    path = db.current_path()
    return path is not None and not mailer.setup_error(db.get_settings(), path.stem)


def _render_feedback(request: Request, form=None, **ctx) -> HTMLResponse:
    try:
        issues, issues_error = feedback.open_issues(), ""
    except (OSError, ValueError) as exc:
        issues, issues_error = [], f"Zoznam z GitHubu sa nepodarilo načítať. ({exc})"
    return render(request, "feedback.html", issues=issues, issues_error=issues_error, KINDS=feedback.KINDS,
                  form=form or {}, email=feedback.MAINTAINER_EMAIL, sends=_can_send_feedback(),
                  issues_url=feedback.ISSUES_URL, security_url=feedback.SECURITY_URL, **ctx)


@app.get("/podnety", response_class=HTMLResponse)
def feedback_page(request: Request):
    return _render_feedback(request)


@app.post("/podnety/github")
async def feedback_github(request: Request):
    form = await request.form()
    try:
        return RedirectResponse(feedback.Report.from_form(form).github_url, status_code=303)
    except ValueError as exc:
        return await run_in_threadpool(_render_feedback, request, form, err=str(exc))


@app.post("/podnety/email")
async def feedback_email(request: Request):
    if not feedback.MAINTAINER_EMAIL:
        raise HTTPException(404)
    form = await request.form()
    try:
        report = feedback.Report.from_form(form)
    except ValueError as exc:
        return await run_in_threadpool(_render_feedback, request, form, err=str(exc))
    if not _can_send_feedback():
        return await run_in_threadpool(_render_feedback, request, form, report=report)
    try:
        # Without the hidden copy that the company sets for its invoices.
        await run_in_threadpool(
            mailer.send, settings=db.get_settings() | {"smtp_bcc": ""}, slug=db.current_path().stem,
            to=feedback.MAINTAINER_EMAIL, subject=report.subject, body=report.body, attachments=[])
    except Exception as exc:  # the message can still go out from a mail program
        return await run_in_threadpool(_render_feedback, request, form, report=report,
                                       err=f"Odoslanie zlyhalo: {exc}")
    return redirect("/podnety", msg="Ďakujeme, správa bola odoslaná")


# ---------------- history of changes ----------------

@app.get("/historia", response_class=HTMLResponse)
def history_list(request: Request, oblast: Filter = "", strana: int = 1):
    page = min(max(strana, 1), 1_000_000)
    changes, more = history.find(oblast, page)
    return render(request, "history.html", changes=changes, more=more, page=page, area=oblast, AREAS=history.AREAS)


@app.post("/historia/{change_id}/vratit")
def history_undo(change_id: int):
    try:
        label = history.undo(change_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        return redirect("/historia?oblast=", err=str(e))
    return redirect("/historia?oblast=", msg=f"Zmena je vrátená späť: {label}")


# ---------------- companies (billing profiles) ----------------

@app.get("/firmy", response_class=HTMLResponse)
def company_list(request: Request):
    return render(request, "companies.html", companies=profiles.list_all(), lookup_source=registry.source(),
                  archived=profiles.list_all(archived=True))


@app.get("/firmy/hladat")
def company_search(q: str = ""):
    """Live lookup in public registers for the new-company form."""
    try:
        found = registry.search(q)
    except registry.RegistryError as e:
        return JSONResponse({"results": [], "error": str(e)}, status_code=502)
    return {"results": [c.as_json() for c in found], "source": registry.source()}


@app.post("/firmy/nova")
async def company_create(request: Request):
    form = await request.form()
    details = {k: v for k, v in form.items() if k.startswith("company_") and isinstance(v, str)}
    try:
        p = profiles.create(form.get("name") or "", form.get("slug") or "", details)
    except ValueError as e:
        return redirect("/firmy", err=str(e))
    hint = "skontroluj údaje z registra a doplň bankové spojenie" if details.get("company_ico") \
        else "doplň jej údaje"
    return redirect(f"/p/{p.slug}/nastavenia", msg=f"Firma {p.label} bola založená – {hint}")


@app.post("/firmy/import")
async def company_import(request: Request):
    form = await request.form()
    upload = form.get("file")
    if not upload or isinstance(upload, str) or not upload.filename:
        return redirect("/firmy", err="Vyber súbor s databázou firmy")
    try:
        p = profiles.import_bytes(await upload.read(), upload.filename, form.get("slug") or "")
    except ValueError as e:
        return redirect("/firmy", err=str(e))
    return redirect("/firmy", msg=f"Firma {p.label} bola importovaná")


@app.get("/firmy/{slug}/export")
def company_export(slug: str):
    if not profiles.exists(slug):
        raise HTTPException(404, "Firma neexistuje")
    name = f"{slug}-{date.today():%Y%m%d}.sqlite"
    return Response(profiles.export_bytes(slug), media_type="application/vnd.sqlite3",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/firmy/{slug}/archivovat")
def company_archive(slug: str):
    try:
        profiles.archive(slug)
    except ValueError as e:
        return redirect("/firmy", err=str(e))
    return redirect("/firmy", msg="Firma bola presunutá do archívu")


@app.post("/firmy/{slug}/obnovit")
def company_restore(slug: str):
    try:
        profiles.restore(slug)
    except ValueError as e:
        return redirect("/firmy", err=str(e))
    return redirect("/firmy", msg="Firma bola obnovená z archívu")
