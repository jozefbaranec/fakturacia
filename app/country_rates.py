"""Basic daily meal allowance abroad by country, § 1 of the measure of the Ministry of Finance 401/2012 Z. z. in the
wording in force since 30 January 2026. The higher rates of mobile workers in road transport (§ 1a) are not here.

A trip stores the rate it was saved with, so a change here does not touch older trips."""

from __future__ import annotations

from decimal import Decimal
from typing import NamedTuple


class Rate(NamedTuple):
    amount: Decimal
    currency: str


_TABLE = {
    "EUR": """
        Afganistan 32, Albánsko 33, Andorra 42, Angola 40, Argentína 37, Arménsko 27, Azerbajdžan 28, Bahrajn 39, Bangladéš
        36, Belgicko 45, Bhután 30, Bielorusko 39, Bolívia 32, Bosna a Hercegovina 40, Botswana 33, Brazília 40, Brunej 27,
        Bulharsko 36, Burkina 36, Burundi 43, Cyprus 41, Čad 39, Čile 37, Čierna Hora 40, Čína 38, Džibutsko 38, Egypt 40,
        Ekvádor 45, Eritrea 38, Estónsko 42, Etiópia 40, Filipíny 31, Fínsko 50, Francúzsko 45, Gabon 45, Grécko 42,
        Gruzínsko 29, Guyana 38, Holandsko 45, Chorvátsko 40, India 38, Indonézia 42, Irak 35, Irán 37, Írsko 53, Island 55,
        Izrael 48, Jemen 35, Jordánsko 36, Južná Afrika 38, Južný Sudán 35, Kambodža 29, Kamerun 38, Katar 35, Kazachstan 45,
        Keňa 45, Kirgizsko 37, Kiribati 38, Kolumbia 39, Komory 27, Konžská demokratická republika 40, Konžská republika 40,
        Kórejská ľudovodemokratická republika 34, Kórejská republika 40, Kuba 45, Kuvajt 38, Laos 34, Lesotho 32, Libanon 37,
        Líbya 45, Litva 40, Lotyšsko 40, Luxembursko 50, Macedónsko 37, Madagaskar 31, Maďarsko 39, Malajzia 32, Malawi 34,
        Maldivy 41, Malta 45, Marshallove ostrovy 38, Maurícius 34, Mauritánia 30, Mexiko 35, Mikronézia 38, Mjanmarsko 41,
        Moldavsko 40, Monako 45, Mongolsko 40, Mozambik 35, Namíbia 31, Nauru 38, Nemecko 45, Nepál 36, Nigéria 47, Omán 38,
        Pakistan 35, Palau 38, Papua-Nová Guinea 30, Paraguaj 31, Peru 40, Pobrežie Slonoviny 38, Poľsko 37, Portugalsko 43,
        Rakúsko 45, Rumunsko 43, Rusko 39, Rwanda 41, San Maríno 45, Saudská Arábia 36, Seychely 35, Singapur 35, Slovinsko
        38, Somálsko 32, Spojené arabské emiráty 35, Srbsko 43, Srí Lanka 37, Sudán 42, Surinam 42, Svazijsko 29, Svätý
        Vincent a Grenadíny 38, Sýria 30, Šalamúnove ostrovy 38, Španielsko 43, Tadžikistan 32, Taliansko 45, Tanzánia 42,
        Thajsko 31, Togo 36, Tonga 38, Tunisko 37, Turecko 44, Turkménsko 33, Tuvalu 38, Uganda 42, Ukrajina 37, Uruguaj 37,
        Uzbekistan 39, Vanuatu 38, Vatikán 45, Venezuela 46, Vietnam 36, Východný Timor 38, Zambia 33, Zimbabwe 39""",
    "USD": """
        Alžírsko 42, Antigua a Barbuda 52, Bahamy 47, Barbados 54, Belize 45, Benin 47, Dominika 41, Dominikánska republika
        50, Gambia 33, Ghana 55, Grenada 46, Guatemala 38, Guinea 43, Guinea-Bissau 46, Haiti 55, Honduras 38, Jamajka 56,
        Kapverdy 38, Kostarika 45, Libéria 55, Mali 46, Maroko 35, Niger 42, Nikaragua 44, Nový Zéland 48, Panama 42,
        Rovníková Guinea 45, Salvádor 40, Samoa 36, Senegal 41, Sierra Leone 48, Spojené štáty 60, Stredoafrická republika
        31, Svätá Lucia 40, Svätý Krištof a Nevis 57, Svätý Tomáš a Princov Ostrov 37, Trinidad a Tobago 56""",
    "AUD": """
        Austrália 74, Fidži 55""",
    "CZK": """
        Česko 600""",
    "DKK": """
        Dánsko 380""",
    "JPY": """
        Japonsko 6500""",
    "CAD": """
        Kanada 65""",
    "CHF": """
        Lichtenštajnsko 80, Švajčiarsko 80""",
    "NOK": """
        Nórsko 420""",
    "GBP": """
        Spojené kráľovstvo 37""",
    "SEK": """
        Švédsko 455""",
}

_LETTERS = {c: n for n, c in enumerate("aáäbcčdďeéfghiíjklĺľmnňoóôpqrŕsštťuúvwxyýzž")}


def _slovak(name: str) -> list[int]:
    return [_LETTERS.get(c, -1) for c in name.casefold()]


COUNTRIES: dict[str, Rate] = {name: rate for name, rate in sorted(
    ((name, Rate(Decimal(amount), currency)) for currency, table in _TABLE.items()
     for name, amount in (" ".join(item.split()).rsplit(" ", 1) for item in table.split(","))), key=lambda x: _slovak(x[0]))}
