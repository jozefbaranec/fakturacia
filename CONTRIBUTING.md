# Ako prispieť

Oprava, nápad aj hlásenie chyby potešia. Issues a pull requesty môžu byť po slovensky, česky alebo po anglicky.

## Žiadne skutočné údaje

Do issues, pull requestov, testov ani snímok obrazovky nedávaj skutočné faktúry, databázy, prihlasovacie údaje ani údaje svojich zákazníkov. Použi vymyslené firmy, IČO a adresy.

Ak sa do issue dostane heslo alebo kľúč, hneď ho zmeň. Samotné zmazanie textu nestačí.

## Hlásenie chyby

Napíš, čo si robil, čo si čakal a čo sa stalo. Pomôže aj operačný systém a výpis z terminálu bez osobných údajov. Zraniteľnosti nahlasuj súkromne podľa [SECURITY.md](SECURITY.md).

## Úprava kódu

1. Pri väčšej zmene najprv otvor issue, aby sme sa dohodli na riešení.
2. Priprav si vývojovú kópiu podľa [README](README.md#inštalácia-pre-vývojárov) vrátane pravidiel Peppol.
3. Na skúšanie použi samostatný priečinok s dátami, nie svoje faktúry:

   ```bash
   FAKTURACIA_DATA=data-demo uv run python -m app --port 8767
   ```

   Port 8765 patrí bežnej inštalácii. Na vývoj je 8766 a na ukážkové dáta 8767, rovnako ako v `.claude/launch.json`. Kópia mimo vydanej verzie má v hlavičke štítok **DEV**.

4. K oprave pridaj test, ktorý bez nej zlyhá.
5. Pred odoslaním spusti všetky testy:

   ```bash
   uv run python -m pytest
   ```

6. Otvor pull request do vetvy `main`. Drž ho pri jednej téme a opíš, ako si zmenu overil.

Zmena štruktúry databázy potrebuje novú migráciu na konci zoznamu `MIGRATIONS` v `app/db.py`. Existujúce migrácie nemeň, používatelia ich už majú spustené.

Zmeny v databáze firmy zapisujú triggre z `app/journal.py`, ktoré vznikajú podľa schémy, takže nová tabuľka sa zapisuje sama. Do databázy preto zapisuj cez `db.tx()` alebo `db.atomic()`. Novú adresu s formulárom, tabuľku aj stĺpec pomenuj v `app/history_labels.py`, inak zlyhá `tests/test_history.py`. Pravidlo, ktoré bráni ručnej úprave (napríklad uzavretý mesiac), doplň aj do vrátenia zmeny v `app/history.py`.

Ďalšia banka je nová trieda podľa `Connector` v `app/banks.py`, doplnená do `connectors()`. Rieši iba komunikáciu s bankou. Návod, ako banku pripojiť, je šablóna v `app/templates/bank_guides/` a konektor ju uvádza v `guide`. Prístupové údaje si pýta cez `needs_client` (Client ID a Client secret) alebo `needs_token` (token z internet bankingu). Názov v `bank` určuje, pri ktorej banke sa v nastaveniach zobrazí. Testovacie prostredie tej istej banky je ďalší konektor s rovnakým `bank`, v nastaveniach sa medzi nimi prepína. Ukladanie prístupov, platieb a párovanie sú spoločné. Vývojová kópia ponúka aj testovaciu banku s vymyslenými platbami a testovacie prostredie Tatra banky, vydaná verzia nie.

Ďalší digitálny poštár je nová trieda podľa `Postman` v `app/peppol.py`, doplnená do `connectors()`. Národné rozhranie SAPI-SK je spoločné v `app/sapi.py`, rozšírenia jedného poštára patria do jeho modulu, napríklad `app/verteco.py`. Návod je šablóna v `app/templates/peppol_guides/`.

Ďalšia služba AI je nová trieda podľa `Provider` v `app/ai.py`, doplnená do `PROVIDERS`. Návod, ako získať kľúč, je šablóna v `app/templates/ai_guides/` pomenovaná podľa jej `id`.

Výpis zo súboru číta `app/statement.py`. Do testov patria iba vymyslené výpisy.

Stránka so zoznamom si pamätá posledné filtre (`app/filters.py`). Každý nový filter označ v parametroch funkcie typom `Filter`, prípadne `Annotated[int, REMEMBERED]`. Odkazy a formuláre, ktoré filter menia, ho musia poslať aj prázdny, inak sa použije zapamätaná hodnota. Parameter, ktorý filtrom nie je, doplň do `NOT_FILTERS` v `tests/test_filters.py`, inak test zlyhá.

Ikony do karty prehliadača (`favicon.ico` a oranžová `favicon-dev.ico` pre vývojovú kópiu) vznikajú z `app/static/icon.png`. Po zmene ikony spusti `uv run python scripts/make_favicon.py`. Na stránkach firmy sa namiesto nich použije `app/templates/favicon.svg` s prvým písmenom jej názvu, zmenu ikony prekresli aj tam.

Stránka **Chyby a návrhy** (`app/feedback.py`) predvypĺňa formuláre z `.github/ISSUE_TEMPLATE/` podľa názvu súboru a `id` polí. Pri ich zmene uprav aj `KINDS`. Adresa na podnety e-mailom je `MAINTAINER_EMAIL`. Ak je prázdna, aplikácia e-mail neponúka.

## Licencia príspevkov

Aplikácia má [vlastnú licenciu](LICENSE) a väčším firmám sa licencuje osobitne. Odoslaním príspevku potvrdzuješ, že je tvoj alebo ho smieš poskytnúť, a dávaš autorovi aplikácie bezplatný, časovo a územne neobmedzený nevýhradný súhlas používať ho, upravovať, šíriť a licencovať aj ďalej, a to pod touto licenciou, pod inou licenciou aj komerčne. Autorom príspevku ostávaš ty.

## Nové vydanie

Verzia v `pyproject.toml` je číslo najbližšieho vydania a štítok v gite je `v` + to isté číslo, napríklad `v1.1.0`. Ak sa nezhodujú, aj vydaná kópia sa označí ako **DEV**. Aplikácia ponúka používateľom posledné vydanie z GitHubu, preto štítok nestačí, treba k nemu zverejniť aj vydanie s opisom zmien. Opis uvidia používatelia v aplikácii na stránke **Čo je nové**, preto ho píš pre nich. Zobrazia sa nadpisy, zoznamy, zvýraznený text, kód a odkazy `https`, obrázky a tabuľky nie. Predbežné vydania (pre-release) neponúka a štítok musí mať tvar `v1.2.3`.

Po zverejnení vydania k nemu workflow **Release ZIP** do pár minút priloží `fakturacia.zip`, na ktorý odkazuje README. Skontroluj, že tam je, dovtedy odkaz na stiahnutie nefunguje. Ak chýba, spusti workflow ručne so štítkom vydania (od v2.3.0). ZIP vytvára `scripts/make_zip.py` a pridá doň `SUBORY.sha256`, zoznam súborov s kontrolnými súčtami. Bez neho sa kópia zo ZIP nedá aktualizovať, preto prikladaj iba súbor z tohto skriptu. Priložený súbor nemaž ani nenahrádzaj, vynulovalo by to počet stiahnutí. Zistíš ho takto:

```bash
gh api repos/jozefbaranec/fakturacia/releases --jq '.[] | "\(.tag_name) \([.assets[].download_count] | add // 0)"'
```

Aktualizáciu na nové vydanie robí `scripts/update.py` z **pôvodnej** verzie. Nová verzia sa musí dať spustiť cez `uv run --locked --no-dev` a musí mať `app.main` a `profiles.list_all()`, ktorými ju skúša.

Pri novej verzii WeasyPrintu skontroluj aj Pango pre Windows: v `app/pango.py` zmeň `VERSION` a `SHA256` podľa stránky vydania WeasyPrintu. Test **Installation on Windows** overí, že sa dá stiahnuť a vytvorí PDF.

Hneď po vydaní zvýš verziu na ďalšiu plánovanú a spusti `uv lock`.

## Cesty v prehliadačoch

Samostatný test používa dočasnú firmu a simulované čítanie bločkov. Pred vydaním alebo po zmene formulárov Ciest ho spusti v Chromiu, Firefoxe a WebKite. Prvý príkaz stiahne prehliadače, druhý spustí testy.

```bash
uv run --locked --with playwright python -m playwright install chromium firefox webkit
uv run --locked --with playwright python -m pytest -q tests/browser_travel.py
```
