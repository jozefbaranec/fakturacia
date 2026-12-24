# Súbory iných autorov

Licencia [MIT](LICENSE) platí pre kód aplikácie. Neplatí pre pravidlá na kontrolu XML v priečinku `app/rules/`. Verzie sú v [app/rules/VERSIONS.txt](app/rules/VERSIONS.txt).

## Súčasť repozitára

### UBL 2.1 XML Schema

- Priečinok: `app/rules/ubl-2.1/`
- Autor: OASIS Open, [UBL 2.1](https://docs.oasis-open.org/ubl/UBL-2.1.html)
- Podmienky: súbory sa môžu kopírovať a šíriť, ak v nich ostane oznámenie o autorských právach. Úplné znenie je v hlavičkách súborov `.xsd`. Balík OASIS obsahuje aj schémy podpisov XAdES (ETSI) a XML Signature (W3C).
- Súbory sú nezmenené.

### Pravidlá EN 16931

- Priečinok: `app/rules/en16931/`
- Zdroj: [ConnectingEurope/eInvoicing-EN16931](https://github.com/ConnectingEurope/eInvoicing-EN16931)
- Licencia: European Union Public Licence (EUPL) 1.2, znenie v [app/rules/en16931/LICENSE.txt](app/rules/en16931/LICENSE.txt)
- Súbory sú nezmenené.

## Sťahuje sa pri inštalácii

### Pravidlá Peppol BIS Billing 3.0

- Priečinok: `app/rules/peppol/`, nie je súčasťou repozitára
- Zdroj: [OpenPEPPOL/peppol-bis-invoice-3](https://github.com/OpenPEPPOL/peppol-bis-invoice-3)
- Autorské práva má OpenPeppol AISBL. Licenciu, ktorá by dovoľovala ďalšie šírenie, sme nenašli. Súbor si preto každý používateľ stiahne priamo zo zdroja cez `scripts/update_rules.py --peppol`. **Nepridávaj ho do repozitára.**
- Skript ho v počítači používateľa preloží do XSLT nástrojom [SchXslt2](https://codeberg.org/SchXslt/schxslt2).

### Pango pre Windows

- Priečinok: `.pango/`, nie je súčasťou repozitára
- Zdroj: vydanie [WeasyPrint](https://github.com/Kozea/WeasyPrint/releases) pre Windows, knižnice v ňom pochádzajú z [MSYS2](https://packages.msys2.org/)
- Obsahuje Pango, GLib, HarfBuzz, Fontconfig a ich závislosti. Každá knižnica má vlastnú licenciu, Pango a GLib majú LGPL.
- Používateľ si ich stiahne priamo zo zdroja cez `app/pango.py`. Súbory sú nezmenené.

## Knižnice

Knižnice pre Python nie sú súčasťou repozitára. Inštaluje ich `uv` podľa `pyproject.toml` a každá má vlastnú licenciu.
