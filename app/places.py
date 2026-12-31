"""Countries of the places named as the destination of a trip. Works offline, the destination is never sent anywhere."""

from __future__ import annotations

import re
import unicodedata

from .country_rates import COUNTRIES

# Other names of countries and larger or nearby cities, in Slovak, in the local language and in English.
# Names that are also Slovak towns or belong to more countries (Most, Brest) are left out.
_PLACES = {
    "Česko": """Česká republika, ČR, Czechia, Praha, Prague, Brno, Ostrava, Plzeň, Liberec, Olomouc, České Budějovice, Hradec Králové, Ústí nad Labem,
        Pardubice, Zlín, Havířov, Kladno, Opava, Frýdek-Místek, Karviná, Jihlava, Teplice, Karlovy Vary, Mladá Boleslav, Prostějov, Přerov,
        Třebíč, Znojmo, Kolín, Příbram, Cheb, Uherské Hradiště, Hodonín, Břeclav, Mikulov, Vsetín, Kroměříž, Třinec, Český Krumlov, Kutná Hora""",
    "Rakúsko": """Österreich, Austria, Viedeň, Wien, Vienna, Graz, Štajerský Hradec, Linz, Salzburg, Innsbruck, Klagenfurt, Villach, Wels, St. Pölten,
        Sankt Pölten, Dornbirn, Bregenz, Wiener Neustadt, Eisenstadt, Schwechat, Hainburg, Kittsee, Parndorf, Bruck an der Leitha, Krems, Steyr""",
    "Maďarsko": """Magyarország, Hungary, Budapešť, Budapest, Győr, Ráb, Debrecín, Debrecen, Segedín, Szeged, Miškovec, Miskolc, Pécs, Päťkostolie, Šopron,
        Sopron, Mosonmagyaróvár, Komárom, Esztergom, Ostrihom, Székesfehérvár, Kecskemét, Nyíregyháza, Veszprém, Szombathely, Tatabánya, Vác, Eger""",
    "Poľsko": """Polska, Poland, Varšava, Warszawa, Warsaw, Krakov, Kraków, Cracow, Vroclav, Wrocław, Poznaň, Poznań, Gdansk, Gdaňsk, Gdańsk, Gdynia, Sopot, Lodž,
        Łódź, Lodz, Katovice, Katowice, Štetín, Szczecin, Lublin, Bialystok, Białystok, Rzeszów, Bielsko-Biała, Bielsko-Biala, Gliwice, Toruń, Bydgoszcz,
        Zakopane, Nowy Targ, Nowy Sącz, Opole, Čenstochová, Częstochowa, Cieszyn""",
    "Ukrajina": "Ukraine, Kyjev, Kyiv, Ľvov, Lvov, Lviv, Užhorod, Uzhhorod, Mukačevo, Odesa, Odessa, Charkov, Kharkiv, Dnipro, Ivano-Frankivsk",
    "Nemecko": """Deutschland, Germany, Berlín, Mníchov, München, Munich, Hamburg, Frankfurt, Kolín nad Rýnom, Köln, Cologne, Stuttgart, Düsseldorf, Lipsko,
        Leipzig, Drážďany, Dresden, Norimberg, Nürnberg, Nuremberg, Hannover, Hanover, Brémy, Bremen, Dortmund, Essen, Duisburg, Bochum, Bonn, Münster,
        Mannheim, Karlsruhe, Augsburg, Wiesbaden, Mainz, Heidelberg, Freiburg, Ulm, Regensburg, Rezno, Pasov, Passau, Ingolstadt, Erlangen, Würzburg,
        Potsdam, Postupim, Chemnitz, Magdeburg, Erfurt, Jena, Weimar, Rostock, Kiel, Lübeck, Kassel, Aachen, Saarbrücken, Darmstadt, Wolfsburg,
        Bielefeld, Braunschweig, Baden-Baden, Görlitz""",
    "Švajčiarsko": """Schweiz, Suisse, Switzerland, Zürich, Zurich, Ženeva, Genève, Geneva, Genf, Bazilej, Basel, Bern, Lausanne, Luzern, Lucerne, Lugano,
        Winterthur, St. Gallen, Davos, Zug""",
    "Lichtenštajnsko": "Liechtenstein, Vaduz",
    "Taliansko": """Italia, Italy, Rím, Roma, Rome, Miláno, Milano, Milan, Benátky, Venezia, Venice, Florencia, Firenze, Florence, Turín, Torino, Turin, Neapol, Napoli,
        Naples, Bologna, Verona, Terst, Trieste, Janov, Genova, Padova, Bergamo, Bari, Palermo, Catania, Pisa, Rimini, Udine, Bolzano, Brescia, Parma, Modena""",
    "Francúzsko": """France, Paríž, Paris, Lyon, Marseille, Nice, Cannes, Štrasburg, Strasbourg, Toulouse, Bordeaux, Lille, Nantes, Montpellier, Grenoble, Rennes, Dijon""",
    "Španielsko": """España, Spain, Madrid, Barcelona, Valencia, Sevilla, Seville, Malaga, Málaga, Bilbao, Alicante, Zaragoza, Granada, Palma de Mallorca, Las Palmas""",
    "Portugalsko": "Portugal, Lisabon, Lisboa, Lisbon, Porto, Faro, Braga, Coimbra, Funchal",
    "Belgicko": "Belgium, België, Belgique, Brusel, Bruxelles, Brussels, Antverpy, Antwerpen, Antwerp, Gent, Ghent, Bruggy, Brugge, Bruges, Liège, Leuven",
    "Holandsko": """Nederland, Netherlands, The Netherlands, Amsterdam, Rotterdam, Haag, Den Haag, The Hague, Utrecht, Eindhoven, Groningen, Maastricht, Delft,
        Leiden, Haarlem, Breda, Tilburg, Arnhem, Nijmegen""",
    "Luxembursko": "Luxembourg, Luxemburg",
    "Spojené kráľovstvo": """Veľká Británia, Anglicko, Škótsko, Wales, UK, United Kingdom, Great Britain, England, Scotland, Londýn, London, Manchester,
        Birmingham, Liverpool, Edinburgh, Edinburg, Glasgow, Bristol, Leeds, Oxford, Cambridge, Cardiff, Belfast, Newcastle, Sheffield, Nottingham, Brighton""",
    "Írsko": "Ireland, Dublin, Cork, Galway, Limerick",
    "Dánsko": "Danmark, Denmark, Kodaň, København, Copenhagen, Aarhus, Odense, Aalborg, Billund",
    "Švédsko": "Sverige, Sweden, Štokholm, Stockholm, Göteborg, Gothenburg, Malmö, Uppsala, Lund, Linköping",
    "Nórsko": "Norge, Norway, Oslo, Bergen, Trondheim, Stavanger, Tromsø",
    "Fínsko": "Suomi, Finland, Helsinki, Espoo, Tampere, Turku, Oulu",
    "Island": "Iceland, Reykjavík",
    "Estónsko": "Estonia, Tallinn, Tartu",
    "Lotyšsko": "Latvia, Riga",
    "Litva": "Lithuania, Vilnius, Kaunas",
    "Slovinsko": "Slovenija, Slovenia, Ľubľana, Ljubljana, Maribor, Koper, Bled, Portorož",
    "Chorvátsko": "Hrvatska, Croatia, Záhreb, Zagreb, Split, Rijeka, Zadar, Dubrovník, Dubrovnik, Pula, Osijek, Šibenik, Poreč, Varaždín, Varaždin",
    "Srbsko": "Srbija, Serbia, Belehrad, Beograd, Belgrade, Nový Sad, Novi Sad, Niš, Subotica",
    "Bosna a Hercegovina": "Bosna, Sarajevo, Banja Luka, Mostar",
    "Čierna Hora": "Montenegro, Podgorica, Budva",
    "Macedónsko": "Severné Macedónsko, North Macedonia, Skopje, Ohrid",
    "Albánsko": "Albania, Tirana",
    "Rumunsko": """România, Romania, Bukurešť, București, Bucharest, Kluž, Cluj, Cluj-Napoca, Temešvár, Timișoara, Brašov, Brașov, Sibiu, Oradea, Arad, Iași, Constanța""",
    "Bulharsko": "Bulgaria, Sofia, Plovdiv, Varna, Burgas",
    "Moldavsko": "Moldova, Kišiňov, Chișinău",
    "Grécko": "Greece, Atény, Athens, Solún, Thessaloniki, Heraklion, Rodos, Korfu, Patras",
    "Turecko": "Türkiye, Turkey, Istanbul, Ankara, Izmir, Antalya",
    "Cyprus": "Nikózia, Nicosia, Larnaka, Limassol, Pafos",
    "Malta": "Valletta, Sliema",
    "Spojené štáty": """USA, Spojené štáty americké, United States, New York, Washington, Los Angeles, San Francisco, Chicago, Boston, Seattle, Las Vegas,
        Miami, Houston, Dallas, Austin, Atlanta, Denver, San Diego, Philadelphia, Orlando""",
    "Kanada": "Canada, Toronto, Montreal, Montréal, Vancouver, Ottawa, Calgary",
    "Spojené arabské emiráty": "SAE, UAE, Dubaj, Dubai, Abú Zabí, Abu Dhabi",
    "Izrael": "Israel, Tel Aviv, Jeruzalem, Jerusalem, Haifa",
    "Čína": "China, Peking, Beijing, Šanghaj, Shanghai, Šen-čen, Shenzhen, Kanton, Guangzhou",
    "Japonsko": "Japan, Tokio, Tokyo, Osaka, Kjóto, Kyoto",
    "Kórejská republika": "Južná Kórea, South Korea, Soul, Seoul",
    "India": "Naí Dillí, New Delhi, Dillí, Delhi, Bombaj, Mumbai, Bangalore, Bengaluru",
    "Singapur": "Singapore",
    "Austrália": "Australia, Sydney, Melbourne, Brisbane, Perth",
}

_LETTERS = str.maketrans("łŁøØđĐ", "lLoOdD")
_AND = {"a", "and", "und"}


def _words(text: str) -> tuple[str, ...]:
    plain = unicodedata.normalize("NFD", text.translate(_LETTERS))
    return tuple(re.findall(r"\w+", "".join(ch for ch in plain if not unicodedata.combining(ch)).casefold()))


_KNOWN = {_words(name): name for name in COUNTRIES} | {
    _words(place): country for country, places in _PLACES.items() for place in places.split(",")}
_LONGEST = max(map(len, _KNOWN))


def countries(destination: str) -> list[str]:
    """Foreign countries in the order they are named, empty when nothing is recognized. A place counts only at the start
    of a part of the text, so „Berlin Mitte“ is Berlin and „Hotel Praha, Košice“ is not Praha."""
    found = []
    for part in re.split(r"[,;:/()+&>–—\n]|\s-+\s", destination):
        words = _words(part)
        while words:
            while words and (words[0][0].isdigit() or len(words) > 1 and len(words[0]) == 1 and words[1][0].isdigit()):
                words = words[1:]  # postal code, also with the letter of the country
            size = next((n for n in range(_LONGEST, 0, -1) if words[:n] in _KNOWN), 0)
            if size:
                found.append(_KNOWN[words[:size]])
            joined = next((n for n in range(size, len(words)) if words[n] in _AND), len(words))
            words = words[joined + 1:]
    return list(dict.fromkeys(found))
