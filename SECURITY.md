# Bezpečnosť

## Nahlásenie zraniteľnosti

Zraniteľnosť nahlás súkromne cez GitHub: karta **Security** → **Report a vulnerability**. Neotváraj verejné issue.

Opíš postup, dopad a verziu z pätičky aplikácie. Neprikladaj skutočné faktúry, databázy, prihlasovacie údaje ani súbory z `data/peppol/`.

Projekt udržiavam vo voľnom čase, preto neviem zaručiť termín odpovede. Opravy vychádzajú iba pre aktuálnu vetvu `main`.

## Čo nie je zraniteľnosť

Aplikácia je určená pre jedného používateľa na `127.0.0.1` a zámerne nemá prihlasovanie. Prístup k údajom po jej sprístupnení v sieti cez `--host` je známe obmedzenie opísané v [README](README.md#bezpečnosť).

Prístup k digitálnemu poštárovi (Peppol) sa zámerne ukladá nešifrovane v `data/peppol/`, a preto je aj v zálohách priečinka `data/`, ktoré robí aktualizácia v `zalohy/`. Kto má prístup k tvojmu používateľskému účtu v počítači, vie ho prečítať. Ak máš podozrenie, že kľúč unikol, zruš ho v portáli poštára. Odpojenie v aplikácii zmaže iba uložený prístup.

Obídenie ochrany formulárov, kontroly adresy servera alebo prístup k údajom z cudzej webovej stránky zraniteľnosť je. Rovnako aj únik prístupu k poštárovi inam, napríklad do exportu firmy, zálohy e-mailom alebo chybového hlásenia, a odoslanie faktúry cez Peppol bez potvrdenia používateľa.

---

*Please report vulnerabilities privately via GitHub: **Security** → **Report a vulnerability**. Do not open a public issue.*
