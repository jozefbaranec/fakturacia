# Ako prispieť

Oprava, nápad aj hlásenie chyby potešia. Issues a pull requesty môžu byť po slovensky, česky alebo po anglicky.

## Žiadne skutočné údaje

Do issues, pull requestov, testov ani snímok obrazovky nedávaj skutočné faktúry, databázy, prihlasovacie údaje ani údaje svojich zákazníkov. Použi vymyslené firmy, IČO a adresy.

Ak sa do issue dostane heslo alebo kľúč, hneď ho zmeň. Samotné zmazanie textu nestačí.

## Hlásenie chyby

Napíš, čo si robil, čo si čakal a čo sa stalo. Pomôže aj operačný systém a výpis z terminálu bez osobných údajov. Zraniteľnosti nahlasuj súkromne podľa [SECURITY.md](SECURITY.md).

## Úprava kódu

1. Pri väčšej zmene najprv otvor issue, aby sme sa dohodli na riešení.
2. Nainštaluj aplikáciu podľa [README](README.md#inštalácia) vrátane pravidiel Peppol.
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

Odoslaním príspevku súhlasíš, že bude zverejnený pod licenciou [MIT](LICENSE).

## Nové vydanie

Verzia v `pyproject.toml` je číslo najbližšieho vydania a štítok v gite je `v` + to isté číslo, napríklad `v1.1.0`. Ak sa nezhodujú, aj vydaná kópia sa označí ako **DEV**. Hneď po vydaní zvýš verziu na ďalšiu plánovanú a spusti `uv lock`.
