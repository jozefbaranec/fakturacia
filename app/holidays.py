"""Public holidays on which people do not work, Sundays aside.

Slovakia: Act 241/1993, § 2 with the exception for 2026 in § 4b. The state holidays of 1 September, 28 October and
17 November are working days. Austria: Arbeitsruhegesetz, § 7 (2). Valid for the years since 2025, older trips are refused."""

from __future__ import annotations

from datetime import date, timedelta

_WEEKEND = {5: "sobota", 6: "nedeľa"}
COUNTRIES = {"sk": "Slovensko", "at": "Rakúsko"}

_FIXED = {
    "sk": {(1, 1): "Deň vzniku SR", (1, 6): "Zjavenie Pána", (5, 1): "Sviatok práce", (5, 8): "Deň víťazstva nad fašizmom",
           (7, 5): "Sviatok sv. Cyrila a Metoda", (8, 29): "Výročie SNP", (9, 15): "Sedembolestná Panna Mária",
           (11, 1): "Sviatok všetkých svätých", (12, 24): "Štedrý deň", (12, 25): "Prvý sviatok vianočný",
           (12, 26): "Druhý sviatok vianočný"},
    "at": {(1, 1): "Nový rok", (1, 6): "Traja králi", (5, 1): "Štátny sviatok", (8, 15): "Nanebovzatie Panny Márie",
           (10, 26): "Národný sviatok", (11, 1): "Sviatok všetkých svätých", (12, 8): "Nepoškvrnené počatie Panny Márie",
           (12, 25): "Prvý sviatok vianočný", (12, 26): "Druhý sviatok vianočný"},
}
_FROM_EASTER = {  # days after Easter Sunday
    "sk": {-2: "Veľký piatok", 1: "Veľkonočný pondelok"},
    "at": {1: "Veľkonočný pondelok", 39: "Nanebovstúpenie Pána", 50: "Svätodušný pondelok", 60: "Božie telo"},
}
_WORKED = {date(2026, 5, 8), date(2026, 9, 15)}  # in Slovakia


def rest(day: date, countries=("sk",)) -> str:
    """Why people usually do not work on the day: a holiday or a weekend. Empty on working days."""
    names = [f"{name(c, day)} ({COUNTRIES[c]})" for c in COUNTRIES if c in countries and name(c, day)]
    return ", ".join(names) or _WEEKEND.get(day.weekday(), "")


def easter(year: int) -> date:
    """Easter Sunday of the Gregorian calendar (Meeus, Jones, Butcher)."""
    a, (b, c) = year % 19, divmod(year, 100)
    d, e = divmod(b, 4)
    h = (19 * a + b - d - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = h + m - 7 * ((a + 11 * h + 22 * m) // 451) + 114
    return date(year, n // 31, n % 31 + 1)


def name(country: str, day: date) -> str:
    """Name of the holiday, empty on other days."""
    if country == "sk" and day in _WORKED:
        return ""
    return _FIXED[country].get((day.month, day.day)) or _FROM_EASTER[country].get((day - easter(day.year)) // timedelta(days=1), "")
