import pytest

from app import db, profiles, registry, vies
from app.main import app
from tests.web_client import FormClient

RPO_VZORMAT = {
    "id": 1000001,
    "identifiers": [{"value": "10000001", "validFrom": "1992-04-29"}],
    "fullNames": [{"value": "VZORMAT , a.s.", "validFrom": "1998-11-30", "validTo": "2008-05-29"},
                  {"value": "VZORMAT, a.s.", "validFrom": "2008-05-30"}],
    "addresses": [{"validFrom": "2006-06-16", "street": "Vzorová", "regNumber": 0, "buildingNumber": "1",
                   "postalCodes": ["90001"], "municipality": {"value": "Bratislava"},
                   "country": {"value": "Slovenská republika", "code": "703"}},
                  {"validFrom": "1992-04-29", "validTo": "2006-06-15", "street": "Stará", "regNumber": 0,
                   "postalCodes": ["90002"], "municipality": {"value": "Bratislava"},
                   "country": {"value": "Slovenská republika", "code": "703"}}],
    "sourceRegister": {"value": {"value": "Obchodný register", "code": "1"},
                       "registrationOffices": [{"value": "Mestský súd Bratislava III", "validFrom": "1992-04-29"}],
                       "registrationNumbers": [{"value": "Sa/9999/B", "validFrom": "1992-04-29"}]},
}
RPO_VZORMAT_TRANS = {
    "identifiers": [{"value": "10000002"}], "fullNames": [{"value": "VZORMAT TRANS a.s."}],
    "addresses": [{"street": "Vzorová", "regNumber": 205, "buildingNumber": "18", "postalCodes": ["90003"],
                   "municipality": {"value": "Bratislava - mestská časť Ružinov"}, "country": {"code": "703"}}],
}
RPO_OLD_VZORMAT_SERVICE = {  # a former name that matched; current name does not start with the query
    "identifiers": [{"value": "10000003"}],
    "fullNames": [{"value": "VZORMAT SERVIS spol. s r.o", "validTo": "2002-12-15"}, {"value": "INAKOST, spol. s r.o."}],
    "addresses": [{"street": "", "regNumber": 12, "postalCodes": ["90001"], "municipality": {"value": "Vzorovo"},
                   "country": {"code": "703"}}],
}


def test_rpo_company_maps_current_values():
    c = registry.rpo_company(RPO_VZORMAT)
    assert (c.name, c.ico, c.street, c.zip, c.city, c.country) == (
        "VZORMAT, a.s.", "10000001", "Vzorová 1", "900 01", "Bratislava", "SK")
    assert c.register == ("Zapísaná v Obchodnom registri Mestského súdu Bratislava III, "
                          "oddiel Sa, vložka č. 9999/B")
    assert c.address == "Vzorová 1, 900 01 Bratislava"
    assert c.settings() == {"company_name": "VZORMAT, a.s.", "company_ico": "10000001",
                            "company_street": "Vzorová 1", "company_zip": "900 01",
                            "company_city": "Bratislava", "company_country": "SK",
                            "company_register": c.register}
    assert registry.rpo_company(RPO_VZORMAT_TRANS).street == "Vzorová 205/18"
    # a village without streets: the municipality and the number
    assert registry.rpo_company(RPO_OLD_VZORMAT_SERVICE).street == "Vzorovo 12"


def test_register_entry():
    assert registry.register_entry("Živnostenský register", "Okresný úrad Žilina", "580-12345") == \
        "Zapísaný v Živnostenskom registri Okresného úradu Žilina, č. 580-12345"
    assert registry.register_entry("Register občianskych združení", "MV SR", "VVS/1-900/90-99999") == \
        "Register občianskych združení, MV SR, č. VVS/1-900/90-99999"


def test_autoform_company():
    c = registry.autoform_company({
        "cin": "10000004", "tin": 2020777777, "vatin": "SK2020777777", "name": "Príklad.Digital",
        "street": "Ukážková", "reg_number": 205, "building_number": "18",
        "formatted_street": "Ukážková 205/18", "postal_code": "900 04",
        "municipality": "Bratislava - mestská časť Karlova Ves", "country": "Slovenská republika",
        "registration_office": "MV SR", "registration_number": "VVS/1-900/90-99999"})
    assert (c.ico, c.dic, c.ic_dph, c.street, c.zip, c.country) == (
        "10000004", "2020777777", "SK2020777777", "Ukážková 205/18", "900 04", "SK")


def _fake_rpo(monkeypatch, results):
    calls = []

    def fake(url, params, headers=None):
        calls.append((url, params))
        return {"results": results}

    monkeypatch.setattr(registry, "_get_json", fake)
    monkeypatch.delenv("FAKTURACIA_AUTOFORM_TOKEN", raising=False)
    registry._cache.clear()
    return calls


def test_search_by_name_and_ico(monkeypatch):
    calls = _fake_rpo(monkeypatch, [RPO_OLD_VZORMAT_SERVICE, RPO_VZORMAT_TRANS, RPO_VZORMAT])
    found = registry.search("  vzormat ")
    assert [c.ico for c in found] == ["10000001", "10000002", "10000003"]  # prefix matches first
    assert calls == [(registry.RPO_URL, {"fullName": "vzormat", "onlyActive": "true"})]
    registry.search("Vzormat")  # cached
    assert len(calls) == 1

    registry.search("10 000 001")
    assert calls[-1][1] == {"identifier": "10000001"}
    registry.search("234567")  # IČO without leading zeros
    assert calls[-1][1] == {"identifier": "00234567"}
    assert registry.search("ab") == [] and registry.search("1234") == [] and len(calls) == 3


def test_search_endpoint(monkeypatch):
    _fake_rpo(monkeypatch, [RPO_VZORMAT])
    client = FormClient(app)
    data = client.get("/firmy/hladat", params={"q": "vzormat"}).json()
    assert data["source"] == "rpo"
    hit = data["results"][0]
    assert (hit["name"], hit["ico"], hit["address"]) == ("VZORMAT, a.s.", "10000001",
                                                          "Vzorová 1, 900 01 Bratislava")
    assert hit["settings"]["company_city"] == "Bratislava"

    def down(url, params, headers=None):
        raise registry.RegistryError("Register nie je dostupný")

    monkeypatch.setattr(registry, "_get_json", down)
    registry._cache.clear()
    r = client.get("/firmy/hladat", params={"q": "priklad"})
    assert r.status_code == 502 and r.json()["error"] == "Register nie je dostupný"


def test_create_company_with_register_data(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    client = FormClient(app)
    form = {"name": "VZORMAT, a.s.", "slug": "", **registry.rpo_company(RPO_VZORMAT).settings(),
            "company_dic": " ", "company_iban_hack": "x"}
    form.pop("company_name")
    r = client.post("/firmy/nova", data=form, follow_redirects=False)
    assert r.headers["location"].startswith("/p/vzormat-a-s/nastavenia")
    token = db.use(profiles.path_of("vzormat-a-s"))
    try:
        s = db.get_settings()
    finally:
        db.release(token)
    assert (s["company_name"], s["company_ico"], s["company_zip"], s["company_city"]) == (
        "VZORMAT, a.s.", "10000001", "900 01", "Bratislava")
    assert s["company_register"].endswith("vložka č. 9999/B") and s["company_dic"] == ""
    assert "company_iban_hack" not in s
    assert "Hľadám" not in client.get("/firmy").text and "lookup.js" in client.get("/firmy").text


def test_search_by_vat_number(monkeypatch):
    calls = _fake_rpo(monkeypatch, [RPO_VZORMAT_TRANS, RPO_VZORMAT])
    checked = []

    def fake_check(ic_dph):
        checked.append(ic_dph)
        if ic_dph.startswith("CZ"):
            return vies.Check(valid=True, country="CZ", number="12345678", name="Příklad Auto a.s.",
                              street="Ukázková 869", zip="10000", city="Praha")
        if ic_dph == "SK2020999999":
            return vies.Check(valid=False, country="SK", number="2020999999")
        if ic_dph == "SK2020888888":
            return vies.Check(valid=None, error="Služba VIES je momentálne nedostupná, skús to neskôr")
        return vies.Check(valid=True, country="SK", number="2020666666", name="VZORMAT, a.s.",
                          street="Vzorová 1", zip="90001", city="Bratislava")

    monkeypatch.setattr(vies, "check", fake_check)
    (c,) = registry.search("sk 2020 666 666")
    assert checked == ["SK2020666666"]
    assert (c.name, c.ic_dph, c.dic, c.zip, c.country) == ("VZORMAT, a.s.", "SK2020666666", "2020666666",
                                                           "900 01", "SK")
    # IČO and register entry from RPO: searched without the legal form, matched exactly
    assert calls[-1][1] == {"fullName": "VZORMAT", "onlyActive": "true"}
    assert (c.ico, c.register.endswith("9999/B")) == ("10000001", True)

    (cz,) = registry.search("CZ12345678")
    assert (cz.country, cz.ic_dph, cz.dic, cz.ico) == ("CZ", "CZ12345678", "", "")
    assert registry.search("SK2020999999") == []
    with pytest.raises(registry.RegistryError, match="VIES"):
        registry.search("SK2020888888")


def test_partner_form_has_lookup(data_dir):
    profiles.create("Moja s.r.o.", "moja")
    html = FormClient(app).get("/p/moja/partneri/novy").text
    assert 'data-lookup="/firmy/hladat"' in html and "lookup.js" in html


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    return tmp_path


def test_vat_check_in_new_company_form(data_dir, monkeypatch):
    monkeypatch.setattr(vies, "check", lambda ic_dph: vies.Check(valid=True, country="SK", number="2020123456",
                                                                 name="Moja Firma s.r.o."))
    client = FormClient(app)
    html = client.get("/firmy").text
    assert 'data-vies-url="/firmy/overit-ic-dph"' in html and "vies.js" in html
    # no company exists yet: the check must not redirect to a company
    r = client.get("/firmy/overit-ic-dph", params={"ic_dph": "SK2020123456"}, follow_redirects=False)
    assert r.status_code == 200 and r.json()["valid"] is True and r.json()["number"] == "2020123456"


# ---------------- 429 Too Many Requests ----------------

class _Resp:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *a):
        return self.body


def _too_many(retry_after=None):
    import email.message
    import urllib.error
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(registry.RPO_URL, 429, "Too Many Requests", headers, None)


@pytest.fixture
def http(monkeypatch):
    """Replays the given responses (an exception is raised) and records requests and sleeps."""
    state = {"responses": [], "calls": 0, "sleeps": []}

    def urlopen(req, timeout=None, context=None):
        state["calls"] += 1
        r = state["responses"].pop(0)
        if isinstance(r, Exception):
            raise r
        return _Resp(r)

    monkeypatch.setattr(registry.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(registry.time, "sleep", state["sleeps"].append)
    registry._cooldown.clear()
    yield state
    registry._cooldown.clear()


def test_429_short_retry_after_is_retried(http):
    http["responses"] = [_too_many("2"), b'{"results": []}']
    assert registry._get_json(registry.RPO_URL, {"q": "x"}) == {"results": []}
    assert http["calls"] == 2 and http["sleeps"] == [2.0]


def test_429_gives_clear_message_and_cools_down(http):
    http["responses"] = [_too_many("120")]
    with pytest.raises(registry.RegistryError, match="preťažený.*o 120 s"):
        registry._get_json(registry.RPO_URL, {"q": "x"})
    # during the cooldown the register is not asked at all
    with pytest.raises(registry.RegistryError, match="preťažený"):
        registry._get_json(registry.RPO_URL, {"q": "y"})
    assert http["calls"] == 1 and http["sleeps"] == []
    # another register is not affected
    http["responses"] = [b"[]"]
    assert registry._get_json(registry.AUTOFORM_URL, {"q": "x"}) == []


def test_429_without_retry_after_uses_default_cooldown(http):
    http["responses"] = [_too_many()]
    with pytest.raises(registry.RegistryError, match=f"o {registry.COOLDOWN_DEFAULT} s"):
        registry._get_json(registry.RPO_URL, {"q": "x"})
    assert http["sleeps"] == []


def test_429_twice_after_retry_gives_up(http):
    http["responses"] = [_too_many("1"), _too_many("1")]
    with pytest.raises(registry.RegistryError, match="preťažený"):
        registry._get_json(registry.RPO_URL, {"q": "x"})
    assert http["calls"] == 2 and http["sleeps"] == [1.0]


def test_retry_after_http_date():
    import email.utils
    import time as _time
    assert 50 < registry._retry_after(email.utils.formatdate(_time.time() + 60, usegmt=True)) <= 60
    assert registry._retry_after(email.utils.formatdate(_time.time() - 60, usegmt=True)) == 0
    assert registry._retry_after("nonsense") is None and registry._retry_after(None) is None


def test_other_http_error_unchanged(http):
    import urllib.error
    http["responses"] = [urllib.error.HTTPError(registry.RPO_URL, 500, "err", None, None)]
    with pytest.raises(registry.RegistryError, match="Register odpovedal chybou 500"):
        registry._get_json(registry.RPO_URL, {"q": "x"})
