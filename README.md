# Fakturácia

*A local, single-user invoicing app for Slovak businesses: accessible PDF/A-3 and PDF/UA-1 invoices with PAY by square or EPC (SEPA) QR codes and embedded UBL 2.1 / Peppol BIS Billing 3.0 XML. It runs on your own computer and keeps all data there. The interface and documentation are in Slovak. Source-available under its own license, written in Slovak: free for businesses with an annual turnover of up to EUR 200,000.*

Lokálna aplikácia na vystavovanie a prijímanie faktúr. Beží na tvojom počítači a faktúry ukladá iba tam. Pre firmy s ročným obratom do 200 000 € je zadarmo, väčšie potrebujú [licenciu](#licencia).

![Zoznam faktúr](docs/screenshots/faktury.png)

## Obsah

- [Čo vie](#čo-vie) a [čo nevie](#čo-nevie)
- [Inštalácia](#inštalácia)
  - [Zmena portu](#zmena-portu)
  - [Odinštalovanie](#odinštalovanie)
- [Ako aplikácia beží](#ako-aplikácia-beží)
- [Prvá faktúra](#prvá-faktúra)
- [Odosielanie e-mailov](#odosielanie-e-mailov)
- [Platby z banky](#platby-z-banky)
  - [Pripojenie Tatra banky](#pripojenie-tatra-banky)
  - [Pripojenie Fio banky](#pripojenie-fio-banky)
  - [Výpis zo súboru](#výpis-zo-súboru)
  - [Priradenie k faktúram](#priradenie-k-faktúram)
- [Digitálny poštár (Peppol)](#digitálny-poštár-peppol)
- [Prijaté faktúry](#prijaté-faktúry)
  - [Kontrola prijatých faktúr na pozadí](#kontrola-prijatých-faktúr-na-pozadí)
- [Pracovné cesty](#pracovné-cesty)
  - [Bločky](#bločky)
- [Firmy a dáta](#firmy-a-dáta)
- [Úlohy](#úlohy)
- [História zmien](#história-zmien)
- [Zálohovanie a obnova](#zálohovanie-a-obnova)
- [Aktualizácia](#aktualizácia)
  - [Verzia a databáza](#verzia-a-databáza)
- [Chyby a návrhy](#chyby-a-návrhy)
- [Bezpečnosť](#bezpečnosť)
- [Premenné prostredia](#premenné-prostredia)
- [Riešenie problémov](#riešenie-problémov)
- [Vývoj](#vývoj)
  - [Inštalácia pre vývojárov](#inštalácia-pre-vývojárov)
  - [Vydaná verzia cez Git](#vydaná-verzia-cez-git)
- [Licencia](#licencia)

## Čo vie

- viac vlastných firiem, každá vo vlastnej databáze (export / import / archív)
- partneri (odberatelia) s vyhľadaním údajov podľa názvu, IČO alebo IČ DPH
- overenie IČ DPH v registri EÚ VIES
- vystavenie, úprava a kopírovanie faktúr, číselný rad
- faktúry bez DPH pre platiteľov v EÚ: služby s prenesením daňovej povinnosti (reverse charge) a dodanie tovaru
- Prístupné PDF (PDF/A-3a a PDF/UA-1) s QR kódom **PAY by square** alebo [európskym EPC QR](#qr-kód-na-faktúre), logom a vloženým XML
- PDF [po slovensky, nemecky alebo anglicky](#jazyk-faktúry), podľa voľby pri každej faktúre
- XML **UBL 2.1 / EN 16931 / Peppol BIS Billing 3.0** a jeho kontrola priamo v počítači
- odoslanie e-mailom cez Gmail alebo vlastný SMTP
- odoslanie do siete Peppol cez digitálneho poštára, podľa voľby pri každej faktúre
- [príjem faktúr a dobropisov](#prijaté-faktúry) z Peppolu alebo zo súboru XML: pôvodné XML, PDF, prílohy, kontrola údajov odberateľa, evidencia úhrad a QR kód na zaplatenie
- [kontrola prijatých faktúr na pozadí](#kontrola-prijatých-faktúr-na-pozadí) aj pri zavretej aplikácii, s oznámením o nových dokladoch
- ručné zadávanie úhrad vrátane čiastočných, odpočet zálohy, prehľad neuhradených a po splatnosti
- načítanie prijatých platieb z Tatra banky, Fio banky alebo zo súboru s výpisom (XML camt.053) a ich priradenie k faktúram po potvrdení
- [pracovné cesty](#pracovné-cesty): posádka, doklady, stravné, náhrada za súkromné auto, pravidelné cesty, návrhy ciest z bločkov, kniha jázd a mesačný výkaz na úhradu v PDF
- [úlohy](#úlohy) firmy ako textové poznámky
- [história zmien](#história-zmien) s možnosťou vrátiť ich späť
- denné zálohy e-mailom
- oznam o novom vydaní, pri kópii stiahnutej cez Git aj [aktualizácia so zálohou](#aktualizácia) priamo z aplikácie
- nahlásenie chyby alebo návrhu a prehľad už evidovaných

### Čo nevie

- Trojstranný obchod, vývoz mimo EÚ a tuzemské prenesenie daňovej povinnosti. XML by malo nesprávnu kategóriu DPH.
- Súhrnný výkaz k faktúram do EÚ.
- Preklad popisov položiek, poznámky a pätičky. Na cudzojazyčnú faktúru ich napíš v jej jazyku.
- Vystavenie dobropisu. Zatiaľ ho vybavíš v portáli [poštára](#digitálny-poštár-peppol).
- Prijaté faktúry bez XML vo formáte UBL, napríklad papierové alebo iba v PDF. Nedajú sa naskenovať ani zadať ručne.
- Spracovanie prijatej samofaktúry. Uloží sa iba jej XML.
- Priradenie odchádzajúcich platieb z banky k prijatým faktúram. Úhrady zapisuješ ručne.
- Hromadný export prijatých faktúr pre účtovníka.
- Prihlasovanie a viac používateľov. Pozri [Bezpečnosť](#bezpečnosť).

> **Bez záruky.** Aplikácia nenahrádza účtovné ani daňové poradenstvo. Za správnosť vystavených dokladov zodpovedáš ty.

| Faktúra | PDF |
|---|---|
| ![Detail faktúry](docs/screenshots/detail.png) | ![Faktúra v PDF](docs/screenshots/pdf.png) |

## Inštalácia

Stiahneš si ZIP posledného vydania, Git nepotrebuješ. Ak chceš aplikáciu upravovať, pokračuj na [Inštaláciu pre vývojárov](#inštalácia-pre-vývojárov).

Čo treba pripraviť vopred:

- **Windows 10 a 11** (64-bitový): nič. Na počítači s procesorom ARM potrebuješ Windows 11.
- **macOS:** nainštaluj [Homebrew](https://brew.sh).
- **Linux** (Debian, Ubuntu, Fedora): zvyčajne nič, inštalácia potrebuje iba `curl`.

Python inštalovať nemusíš. Ak v počítači nie je verzia 3.13, inštalácia ju stiahne sama.

Inštalácia na Windows sa overuje automatickým testom na Windows Server 2025. Na Windows 10 zatiaľ vyskúšaná nebola.

1. Stiahni [fakturacia.zip](https://github.com/jozefbaranec/fakturacia/releases/latest/download/fakturacia.zip), je to vždy posledné vydanie.
2. Súbor rozbaľ a priečinok presuň tam, kde má aplikácia zostať. Budú v ňom aj tvoje faktúry, preto ho nenechávaj medzi stiahnutými súbormi.
3. Spusti inštaláciu:
   - **Windows:** v rozbalenom priečinku dvakrát klikni na `install.cmd`. Ak Windows zobrazí upozornenie na neznámu aplikáciu, zvoľ **Ďalšie informácie → Napriek tomu spustiť**.
   - **macOS a Linux:** otvor Terminál, napíš `cd` a medzeru, potiahni priečinok do okna a stlač **Enter**. Potom spusti:

     ```bash
     sh install.sh
     ```

### Priebeh inštalácie

Na začiatku sa skript opýta na port, na ktorom má aplikácia bežať. Stlač **Enter** a ostane 8765. Iné číslo zadaj, iba ak tento port používa iný program.

Skript potom doplní `uv`, Python a Pango, ak chýbajú, stiahne pravidlá Peppol na kontrolu XML a vytvorí ikonu aplikácie. Na konci vypíše, ako aplikáciu spustiť a ukončiť. Spustiť ho môžeš aj opakovane.

- **macOS:** nakoniec sa otvorí Finder s označenou aplikáciou. Ak ju chceš v Docku, potiahni ju tam.
- **Linux:** pri inštalácii Pango si skript vypýta heslo správcu.
- **Windows:** skript `install.ps1` nespúšťaj priamo, Windows to predvolene blokuje. Pango sa stiahne z [vydania knižnice WeasyPrint](https://github.com/Kozea/WeasyPrint/releases) (32 MB) do priečinka `.pango/` v aplikácii. Ak už máš funkčné Pango z MSYS2, skript ho použije a nič nesťahuje.
- **Windows 11 s procesorom ARM**, napríklad v Parallels: skript použije Python pre x64, ktorý beží cez emuláciu. Aplikáciu ulož na disk Windows, nie do zdieľaného priečinka.

### Zmena portu

Ukonči aplikáciu, spusti inštaláciu znova a na otázku zadaj číslo portu od 1 do 65535. Čísla do 1023 bývajú vyhradené pre systém. Port môžeš zadať aj priamo v príkaze, vtedy sa inštalácia neopýta. Na macOS a Linuxe:

```bash
./install.sh --port 9000
```

Na Windows v PowerShelli:

```powershell
.\install.cmd --port 9000
```

Ikona potom spúšťa aplikáciu na `http://127.0.0.1:9000`. Ďalšia inštalácia tento port ponúkne ako predvolený.

### Odinštalovanie

Na macOS a Linuxe:

```bash
./uninstall.sh
```

Na Windows dvakrát klikni na `uninstall.cmd` alebo spusti:

```powershell
.\uninstall.cmd
```

Odstráni sa ikona, aj z plochy, a vypne sa [kontrola prijatých faktúr na pozadí](#kontrola-prijatých-faktúr-na-pozadí). Z Docku ikonu potiahni von ručne. **Faktúry a nastavenia ostanú v priečinku aplikácie**, preto ho zmaž, až keď ich máš zálohované. Programy `uv` a Pango ostanú tiež, lebo ich môžu používať iné aplikácie. Pango stiahnuté na Windows je v priečinku aplikácie a zmaže sa s ním.

## Ako aplikácia beží

Fakturácia nemá vlastné okno s faktúrami, používa tvoj prehliadač. Ikona spustí na pozadí malý server a otvorí stránku `http://127.0.0.1:8765`. Tá je dostupná iba na tvojom počítači.

| Systém | Kde nájdeš ikonu |
|---|---|
| macOS | `Fakturácia` v priečinku `Applications` v domovskom priečinku, dá sa pridať do Docku |
| Windows | `Fakturacia` v ponuke Štart a na ploche |
| Linux | `Fakturácia` v menu aplikácií a na ploche |

**Ukončenie:** zavri všetky karty s aplikáciou. Po zavretí poslednej sa server do pol minúty sám ukončí. Kým je otvorená aspoň jedna karta, beží ďalej. Počas pripájania účtu Google alebo banky čaká najviac 10 minút.

**Filtre:** zoznamy si v prehliadači pamätajú posledný výber, napríklad rok, stav, osobu alebo hľadaný text, pre každú firmu zvlášť. Platí, kým ho nezmeníš, aj po zatvorení aplikácie. Na začiatku nového roka preto prepni rok ručne.

Ak prehliadač uspí nepoužívanú kartu, server sa môže ukončiť tiež. Vtedy klikni na ikonu znova.

Kým server beží, vidíš to aj v systéme a môžeš ho hneď vypnúť:

- **macOS:** Fakturácia je v Docku označená ako spustená. Klik na ikonu otvorí stránku a **Ukončiť** (⌘Q) server hneď vypne.
- **Windows a Linux:** v paneli úloh je minimalizované okno Fakturácie s tlačidlami **Otvoriť** a **Ukončiť**. Zavretie okna server tiež vypne.

Na Linuxe spúšťač zatiaľ nebol overený v grafickom prostredí. Niektoré prostredia, napríklad GNOME, ikony na ploche predvolene nezobrazujú alebo si pri prvom spustení vypýtajú potvrdenie. Vtedy použi menu aplikácií.

Výpis servera je v súbore `data/fakturacia.log`. Pozri sa doň, keď sa aplikácia neotvorí. Po presunutí priečinka s aplikáciou spusti inštaláciu znova, aby ikona smerovala na nové miesto.

## Prvá faktúra

1. Na stránke **Firmy** začni písať názov alebo IČO svojej firmy, vyber ju zo zoznamu a klikni na **Založiť firmu**. Údaje môžeš zadať aj ručne.
2. V **Nastaveniach** skontroluj adresu, IČO, DIČ a IČ DPH. Doplň **IBAN**, bez neho na faktúre nebude QR kód. Môžeš nahrať aj logo.
3. V časti **Partneri** pridaj odberateľa.
4. Klikni na **+ Nová faktúra**, vyber odberateľa, vyplň položky a klikni na **Vystaviť faktúru**.
5. Na detaile faktúry skontroluj náhľad a výsledok kontroly XML. Potom stiahni PDF alebo faktúru pošli e-mailom.

### QR kód na faktúre

Banky v rôznych krajinách čítajú rôzne QR kódy. Aplikácia dá na faktúru jeden, predvyplní ho podľa krajiny odberateľa a na faktúre ho môžeš zmeniť. Iný predvolený kód nastavíš na karte partnera, napríklad slovenskému odberateľovi, ktorý platí z rakúskeho účtu.

- **PAY by square** čítajú slovenské banky. Predvyplní sa odberateľom zo Slovenska.
- **Európsky EPC QR** používajú banky v eurozóne, v Rakúsku ako „Zahlen mit Code“ a v Nemecku ako GiroCode. Predvyplní sa všetkým zahraničným odberateľom. Funguje iba pre faktúry v eurách a neobsahuje dátum splatnosti. Variabilný symbol je v správe pre príjemcu, napríklad `VS20260001 Faktura 20260001`, a aplikácia ho pri načítaní platieb z banky rozpozná.
- **Žiadny** kód na faktúru nedá.

České banky používajú vlastnú QR Platbu, ktorú aplikácia nevytvára. Európsky kód nemusia prečítať, preto odberateľovi s českým účtom môžeš zvoliť **Žiadny**.

Faktúry vystavené pred touto voľbou majú naďalej PAY by square, kým ich neupravíš.

### Jazyk faktúry

PDF môže byť po slovensky, nemecky alebo anglicky. Predvolený jazyk nastavíš na karte partnera a na novej faktúre sa predvyplní. Zmeniť ho môžeš vo formulári faktúry, na jej detaile aj pred odoslaním e-mailom. Uloží sa k faktúre, takže neskôr stiahnuté PDF aj PDF v zálohe budú v jazyku, v ktorom si faktúru poslal.

- Prekladajú sa označenia údajov, merné jednotky zo zoznamu, formát súm a dátumov a povinný text pri faktúrach bez DPH do EÚ. Popisy položiek, poznámka a pätička zostanú tak, ako ich napíšeš.
- E-mail má pre každý jazyk vlastný predmet a text, upravíš ich v **Nastaveniach** v časti **E-mail**.
- XML od jazyka PDF nezávisí. Jazyk preto zmeníš aj po odoslaní cez Peppol, keď sa faktúra už upraviť nedá.

## Odosielanie e-mailov

V nastaveniach firmy rozbaľ **E-mailový účet** a vyber spôsob odosielania. Gmail pripojíš priamo v nastaveniach. Pri ostatných spôsoboch ulož prihlasovacie údaje do súboru `.env`, ktorý vytvoríš skopírovaním `.env.example`, a po jeho zmene reštartuj aplikáciu.

- **Gmail s heslom aplikácie.** V účte Google zapni dvojstupňové overenie a na stránke [Heslá aplikácií](https://myaccount.google.com/apppasswords) vytvor heslo. Otvor aplikáciu cez lokálnu adresu `http://127.0.0.1:8765`, vyber **Gmail**, zadaj adresu a heslo aplikácie a klikni na **Pripojiť Gmail**. Heslo sa uloží, až keď ho Google prijme. Ak stránka s heslami nie je dostupná, napríklad ju zakázal správca firemného účtu, použi Google OAuth.
- **Vlastný SMTP.** Vyplň server, port, zabezpečenie a podľa potreby používateľa a odosielateľa. Heslo ulož ako `FAKTURACIA_SMTP_PASSWORD_<SKRATKA>` alebo použi spoločné `FAKTURACIA_SMTP_PASSWORD`. Skratku napíš veľkými písmenami a pomlčky nahraď znakom `_`, napríklad `FAKTURACIA_SMTP_PASSWORD_MOJA_FIRMA`.
- **Gmail cez Google OAuth (pokročilé).** V projekte Google Cloud povoľ **Gmail API** a vytvor klienta OAuth typu **Desktop app**. Jeho údaje `client_id` a `client_secret` ulož ako `FAKTURACIA_GOOGLE_CLIENT_ID` a `FAKTURACIA_GOOGLE_CLIENT_SECRET`. Otvor aplikáciu cez lokálnu adresu `http://127.0.0.1:8765`, vyber **Gmail** a v časti **Pokročilé** klikni na **Prihlásiť sa cez Google**. Aplikácia použije adresu pripojeného účtu a oprávnenie `gmail.send`. [Návod Googlu pre aplikácie na počítači](https://developers.google.com/identity/protocols/oauth2/native-app)

Pri OAuth s jediným Google účtom môžeš použiť režim **Personal**. Pri projekte typu **External** v stave **Testing** pridaj svoj účet medzi testovacích používateľov a po siedmich dňoch ho pripoj znova. [Publikum a stav aplikácie v Google Auth Platform](https://support.google.com/cloud/answer/15549945)

Prístup ku Gmailu vrátane hesla aplikácie sa ukladá nešifrovane a samostatne pre každú firmu v `data/gmail/`, mimo databázy firmy, jej exportu a záloh e-mailom. Heslo aplikácie umožňuje aj čítanie pošty, preto tento priečinok chráň. Po importe firmy na inom počítači pripoj účet Google v jej nastaveniach. Odpojenie v aplikácii zmaže iba uložený prístup. Heslo aplikácie zrušíš na stránke [Heslá aplikácií](https://myaccount.google.com/apppasswords), prístup cez OAuth v [nastaveniach účtu Google](https://myaccount.google.com/connections).

## Platby z banky

Aplikácia vie načítať prijaté platby a navrhnúť k nim faktúru. Pripojiť sa dá Tatra banka a Fio banka, pri ostatných môžeš [nahrať výpis zo súboru](#výpis-zo-súboru). Úhradu zapíše až po tvojom potvrdení a do banky nič nezadáva, pýta si iba čítanie účtov.

### Pripojenie Tatra banky

Potrebuješ službu [Premium API – účty](https://www.tatrabanka.sk/sk/business/ucty-platby/premium-api-ucty/). Je určená pre účty firmy, ktorá si aplikáciu na portáli zaregistruje, preto má každá firma vlastné prístupové údaje. Na ostrú prevádzku treba s bankou podpísať zmluvu. Cenu a podmienky si over v banke.

Aplikáciu otvor cez lokálnu adresu `http://127.0.0.1:8765`. V **Nastaveniach** v časti **Bankové spojenie** vyber **Tatra banka** a rozbaľ **Načítanie platieb z banky**. Nájdeš tam návod s odkazmi na portál banky a s hodnotami, ktoré stačí skopírovať:

1. registrácia na [developerskom portáli](https://developer.tatrabanka.sk/), schvaľuje ju banka, zvyčajne do jedného pracovného dňa,
2. pridanie aplikácie na portáli,
3. žiadosť o produkčný plán a zmluva s bankou,
4. skopírovanie **Client ID** a **Client secret** do nastavení,
5. pripojenie, výber účtov a potvrdenie prístupu v banke.

Redirect URL obsahuje port a skratku firmy. Po ich zmene ju uprav aj na portáli.

Pripojenie, návrat na lokálnu adresu aj načítanie platieb sú vyskúšané v testovacom prostredí banky (sandbox). So skutočným účtom a produkčným plánom ešte vyskúšané neboli.

Súhlas platí najviac 180 dní. Po jeho skončení ťa aplikácia vyzve, aby si banku pripojil znova. Banka sprístupňuje najviac 15 mesiacov histórie, pri účtoch iných bánk pridaných cez Tatra banku 13.

### Pripojenie Fio banky

[API Bankovníctvo](https://www.fio.sk/bankove-sluzby/api-bankovnictvo) je zadarmo a netreba si nič registrovať. Stačí token, ktorý v internet bankingu vytvorí majiteľ účtu alebo oprávnená osoba.

Aplikáciu otvor cez lokálnu adresu `http://127.0.0.1:8765`. V **Nastaveniach** v časti **Bankové spojenie** vyber **Fio banka** a rozbaľ **Načítanie platieb z banky**, kde je celý návod:

1. v internet bankingu otvor **Nastavenia → API** a vytvor token iba s právom **Sledovanie účtu** a s automatickým predlžovaním,
2. po potvrdení počkaj 5 minút,
3. vlož token do nastavení a klikni na **Pripojiť**.

Token platí pre jeden účet a najviac 180 dní. Pri automatickom predlžovaní sa platnosť obnoví každým prihlásením do internet bankingu alebo Smartbankingu. Keď ho banka prestane prijímať, aplikácia ťa vyzve na nový.

Banka dovoľuje jedno načítanie za 30 sekúnd, preto po pripojení chvíľu počkaj. Pohyby staršie ako 90 dní treba najprv odomknúť v **Nastavenia → API** kliknutím na zámok pri tokene, prístup k nim potom trvá 10 minút.

Banka nemá testovacie prostredie. Konektor je napísaný podľa jej manuálu a so skutočným účtom ešte vyskúšaný nebol.

### Výpis zo súboru

Bez pripojenia banky stačí výpis vo formáte **XML camt.053** (banky ho volajú aj SEPA XML), ktorý si stiahneš z internet bankingu. Na stránke **Banka** rozbaľ **Nahrať výpis zo súboru**, nájdeš tam aj návod, kde ho v ktorej banke hľadať. Aplikácia najprv ukáže účet, obdobie a počet nových platieb a uloží ich až po potvrdení. Ak IBAN výpisu nie je v nastaveniach firmy, upozorní ťa.

- Výpisy sa môžu prekrývať a kombinovať s pripojením banky, platba sa nezdvojí. Porovnáva sa dátum, suma, mena, variabilný symbol a účet platiteľa, preto výpis sťahuj za celé dni.
- Súbor môže mať najviac 10 MB. PDF, CSV ani ZIP aplikácia nečíta. Súbor sa neukladá, zostanú z neho iba prijaté platby.

Čítanie je napísané podľa [štandardu Slovenskej bankovej asociácie](https://www.sbaonline.sk/wp-content/uploads/2021/07/xml-statement-sk-2_6.docx) a vyskúšané so skutočným výpisom z Tatra banky. S výpismi iných bánk ešte vyskúšané nebolo.

### Priradenie k faktúram

Na stránke **Banka** klikni na **Načítať z banky** alebo nahraj výpis. Opakované načítanie platby nezdvojí. Faktúra sa hľadá podľa meny a variabilného symbolu, potom podľa symbolu v správe a nakoniec podľa rovnakého zostatku.

- Ak je faktúra jednoznačná, stačí **Potvrdiť**. Inak ju vyber v detaile platby.
- Nižšia platba sa zapíše ako čiastočná úhrada. Preplatok ostane na platbe a môžeš ho priradiť k ďalšej faktúre alebo odložiť.
- Ak si už úhradu zadal ručne, aplikácia ťa upozorní a ponúkne jej prepojenie s platbou.
- Priradenie zrušíš v detaile platby alebo faktúry. Ručne zadaná úhrada pritom ostane.

Prístupy k banke sa ukladajú nešifrovane a pre každú firmu samostatne v `data/bank/`, mimo jej databázy, exportu a záloh e-mailom. Načítané platby sú v databáze firmy, preto v exporte a zálohách sú. **Odpojiť v aplikácii** zmaže iba uložený prístup, súhlas alebo token zrušíš v banke.

## Digitálny poštár (Peppol)

V **Nastaveniach** v časti **Peppol** pripojíš firmu k poštárovi [Verteco](https://peppol.verteco.digital/). Je tam aj návod vrátane výberu poštára na portáli Finančnej správy. Potrebuješ slovenské DIČ v údajoch firmy a API kľúč z portálu Verteco (Client ID a Client secret).

Aplikácia overí prístup a ukáže, či je firma aktívna, čaká na výber alebo jej príjem ešte drží iný poštár. Pripojiť sa dá aj firma, ktorá poštára ešte nemá. Po výbere klikni na **Overiť stav**.

### Odoslanie faktúry cez Peppol

Na detaile faktúry klikni na **Odoslať** a zaškrtni **Poslať cez Peppol**, **Poslať e-mailom** alebo oboje. Peppol nie je vopred zaškrtnutý a pred odoslaním ho ešte potvrdíš.

- Aplikácia najprv skontroluje XML vo vlastných pravidlách aj u poštára a overí, či je odberateľ v sieti. Ak nie je, faktúra neodíde, kým to výslovne nepovolíš.
- Odoslané XML sa uloží a faktúra sa zamkne, **nedá sa upraviť ani zmazať**. Ak ju poštár odmietne ešte pred odoslaním do siete, ostane odomknutá.
- Keď sa spojenie preruší, na detaile klikni na **Skúsiť znova**. Pošle sa to isté XML s rovnakým kľúčom, preto neodíde dvakrát.
- Stav doručenia a hlásenia Finančnej správe zobrazíš na detaile cez **Overiť doručenie**.
- V testovacej prevádzke faktúru dostane iba firma pridaná v testovacej sieti, skutočnému odberateľovi nepríde. Faktúra sa nezamkne.

### Prevádzka a prístup

Testovacia prevádzka má samostatný účet aj kľúče. Firma má naraz jedno pripojenie, nové nahradí predošlé.

Prístup sa ukladá nešifrovane v `data/peppol/`, mimo databázy firmy, exportu a záloh e-mailom. **Odpojiť v aplikácii** zmaže iba uložený prístup. Kľúč zrušíš v portáli Verteco a výber poštára sa tým nemení.

Spojenie je napísané podľa dokumentácie Verteco a národného rozhrania SAPI-SK 1.0. Odoslanie je vyskúšané v testovacej prevádzke Verteco medzi dvoma firmami v jednom účte. Prevzatie dokladu je vyskúšané na skúšobnom rozhraní Verteco, [príjem](#prijaté-faktúry) skutočnej faktúry od dodávateľa ešte nie. Ostrá prevádzka, doručenie cez iného poštára a odoslanie faktúry neplatiteľa DPH ešte vyskúšané neboli.

## Prijaté faktúry

Prijaté faktúry a dobropisy sú v časti **Prijaté**. Dostanú sa tam dvoma cestami: od poštára cez Peppol alebo nahratím súboru XML. Na nahratie súboru poštára netreba.

### Príjem od poštára

1. [Pripoj firmu k poštárovi](#digitálny-poštár-peppol). Prijímať sa dá iba cez jedného.
2. **V portáli poštára zapni archív prijatých dokladov.** Verteco bez neho obsah natrvalo vymaže, predvolene po 14 dňoch.
3. V **Nastaveniach** zapni [kontrolu na pozadí](#kontrola-prijatých-faktúr-na-pozadí). Bez nej sa doklady sťahujú, iba keď je aplikácia otvorená.

Otvorená aplikácia ich načíta po spustení, potom každú hodinu a vždy, keď klikneš na **Načítať od poštára**.

- Pôvodné XML sa uloží bez zmeny do databázy firmy aj s prílohami. Poštárovi sa prevzatie potvrdí až po uložení.
- Ak podľa posledného dokladu archív zapnutý nie je, zoznam na to upozorní. O doklade, ktorý sa už stiahnuť nedal, ostane záznam **Chýba obsah**, aby si si ho vyžiadal od dodávateľa.
- Keď od toho istého dodávateľa príde ďalší doklad s rovnakým číslom, aplikácia upozorní a ukáže rozdiely.
- Doklad z Peppolu sa nedá zmazať ani prepísať.
- Po obnove zo staršej zálohy použi **Načítať aj prevzaté**. Doklady, ktorých obsah už poštár vymazal, sa takto získať nedajú.

### Nahratie XML

Faktúru, ktorá prišla inak, napríklad e-mailom, pridáš cez **Nahrať XML**, aj viac súborov naraz. Musí byť vo formáte UBL, ktorý používa Peppol.

- **Doklad pre inú firmu** sa uloží, iba ak to výslovne povolíš.
- **Rovnaký doklad**, ktorý už máš, aplikácia iba oznámi.
- **Rovnaké číslo a iné údaje:** aplikácia ukáže rozdiely a spýta sa, či doklad preskočiť, uložiť ako ďalší alebo prepísať. Opravenú faktúru ulož ako ďalší doklad, uchovať treba aj pôvodnú. Prepísanie je pre súbor nahratý omylom.
- Nahratý doklad sa dá zmazať.

### Kontrola a zaplatenie

- Pri každom doklade aplikácia v zozname a na detaile upozorní, ak na ňom IČO, DIČ, IČ DPH, názov alebo PSČ tvojej firmy chýba alebo nesedí s **Nastaveniami**.
- Neuhradená faktúra má na detaile QR kód PAY by square na zostatok a tlačidlá na kopírovanie účtu, variabilného symbolu a sumy.
- Ak dodávateľ nepriložil PDF, aplikácia ho vytvorí z XML. Pri platení sa riaď číslom účtu z detailu, je z XML.
- Úhrady zapisuješ ručne. Platby z banky sa zatiaľ priraďujú iba k vystaveným faktúram.
- Doklad, ktorý sa nedá prečítať, a samofaktúra sa iba uložia. Dá sa stiahnuť ich XML.

### Uchovanie

Platiteľ DPH musí elektronické faktúry uchovávať v XML 10 rokov od konca roka, ktorého sa týkajú. Prijaté doklady sú v databáze firmy, teda aj v jej exporte a zálohách, preto si [zálohuj](#zálohovanie-a-obnova) `data/`. Veľké prílohy zväčšujú aj zálohu e-mailom a tá sa pri prekročení limitu schránky neodošle.

### Kontrola prijatých faktúr na pozadí

V **Nastaveniach** v časti **Prijaté faktúry na pozadí** zapneš kontrolu, ktorá beží aj pri zavretej aplikácii. Na začiatku je vypnutá a platí pre všetky firmy pripojené k poštárovi.

- Každé 4 hodiny sa na chvíľu spustí bez okna, stiahne nové doklady a skončí. Kontrolu zmeškanú pre uspatý alebo vypnutý počítač doplní po jeho zapnutí. Pri otvorenej aplikácii nerobí nič, tá kontroluje sama.
- Nové doklady ohlási oznámením bez mien a súm. Oznámi aj to, keď sa načítanie nedarí viac ako deň.
- Spúšťa ju plánovač systému: `launchd` na macOS, Plánovač úloh na Windows a používateľský `systemd` na Linuxe. Správcovské heslo netreba. macOS môže po zapnutí ohlásiť novú položku na pozadí s názvom Python.
- V počítači je iba jedna a patrí jednej kópii aplikácie. Nová inštalácia si zapnutú kontrolu prevezme, odinštalovanie ju vypne. Pred presunutím alebo zmazaním priečinka ju vypni, alebo potom spusti inštaláciu znova.
- Výpis je v `data/kontrola.log`.

Pri vypnutom počítači sa nestiahne nič, preto maj v portáli poštára zapnutý aj archív.

## Pracovné cesty

Na stránke **Cesty** eviduješ pracovné cesty zamestnancov a konateľov. Každý rok je prehľad mesiacov so súčtami, po rozbalení mesiaca vidíš jeho cesty a výkazy na úhradu. Náhrady sa počítajú podľa zákona č. 283/2002 Z. z.

1. V **Ľudia, vozidlá a sadzby** pridaj ľudí a ich súkromné vozidlá so spotrebou z dokladu vozidla.
2. Pridaj cestu: termín, odkiaľ a kam, krajinu, účel, dopravu a posádku. Pri súkromnom vozidle aj kilometre a tankovanie alebo cenu paliva.
   - **Zahraničné stravné** sa nastaví podľa krajiny. Krajinu väčších a blízkych miest vyplní aplikácia sama podľa cieľa, napríklad pri Berlíne Nemecko, a pri viacerých mestách pridá každú krajinu. Ak cieľ nepozná, vyber ju ručne. Dátum vstupu do krajiny a návratu do SR sa prevezme zo začiatku a konca cesty, časy uprav podľa prechodu hranice. Celé dátumy zadávaš pri viacerých krajinách alebo cez **Hranica v iný deň**. Základná sadzba sa vyplní z opatrenia č. 401/2012 Z. z. Ak cesta viedla cez viac krajín, pridaj každú z nich aj s tranzitom. Za každý deň sa použije sadzba krajiny, v ktorej bolo najviac hodín, pri rovnosti tá vyššia (§ 13 ods. 5). Sadzba v inej mene, napríklad v českých korunách, sa prepočíta kurzom Európskej centrálnej banky platným k prvému dňu mesiaca, v ktorom sa cesta začala. Sadzbu aj kurz môžeš prepísať. Predvolené percento vreckového nastavíš v **Ľudia, vozidlá a sadzby**.
   - **Cena paliva** sa pri voľbe Štatistický úrad načíta sama podľa dňa, keď cesta začala. Úrad zverejňuje týždenné priemery s oneskorením, preto pri čerstvej ceste cena ešte môže chýbať. Pri elektrine si vyberieš druh nabíjania. Cenu môžeš zadať aj ručne. Úrad je predvolený, keď k dňom cesty nepatrí žiadne tankovanie. Keď je nedostupný, ponúkne sa posledné tankovanie vozidla pred cestou.
   - **Čas odchodu** sa pri ceste z bločkov odhadne podľa prvého bločku v cieli a kilometrov častej trasy, návrat podľa posledného. Ak by odchod nestačil na prvý bloček, aplikácia upozorní. Je to iba odhad, uprav ho podľa skutočnosti.
   - **Časté trasy** pridáš v **Ľudia, vozidlá a sadzby** alebo priamo z uloženej cesty. Pri novej ceste potom trasu vyberieš a vyplní sa odkiaľ a kam, krajina, účel, vozidlo a kilometre. Trasa si môže pamätať aj čas odchodu a návratu a pri zahraničnej čas prechodu hranice. Navrchu sú trasy s vyššou prioritou. Pri ceste z bločkov sa použije sama, ak sedí cieľ.
   - **Pravidelné cesty** vytvoríš naraz, napríklad zo Stupavy do Nitry každý utorok a štvrtok. Vyberieš dni v týždni, obdobie, trasu, dopravu a posádku. Ak v niektoré dni jazdíš inam, vyber pre ne častú trasu, napríklad v pondelok a stredu Brno a v utorok a štvrtok Žilinu. Kilometre sa vezmú vždy z nej, časy a účel vtedy, keď ich má vyplnené. Účel môžeš zmeniť aj pri každom dni zvlášť. Aplikácia ukáže zoznam dní, vynechá dni pracovného pokoja na Slovensku alebo v Rakúsku a dni, keď už niekto z posádky alebo vozidlo v tom čase cestuje. Ak je v ten deň iná cesta v inom čase, deň zostane neoznačený s upozornením. Pracovné dni sú po týždňoch a označíš ich naraz všetky, po týždňoch alebo iba tie s bločkom. Víkendy sú zvlášť a neoznačené, rovnako dni pred dátumom dohody o používaní vozidla. Dni s takým upozornením neoznačia ani tlačidlá pre všetky dni. Vytvoria sa iba cesty, ktoré potvrdíš. Nastavenie zostane uložené na ďalší mesiac. Čakajúce [bločky](#bločky) uvidíš pri dňoch, ku ktorým patria, a pri vytvorení ciest sa hneď priradia. Deň s bločkom z iného miesta zostane neoznačený. Pri tankovaní v inom meste si vyberieš: ak bolo po ceste, označ deň, ak cesta viedla tam, označ ju medzi ďalšími cestami. Bločky z iných dní a miest zoznam ponúkne ako ďalšie cesty, takže celé obdobie potvrdíš naraz. Víkendy a sviatky sú pri nich vyznačené a samy sa neoznačia. Pri súkromnom vozidle sa cena paliva doplní zo Štatistického úradu. Keď ju úrad ešte nezverejnil alebo je nedostupný, použije sa posledné tankovanie vozidla najneskôr v deň cesty a pri vytvorení sa k ceste priradí ako doklad o cene. Ak bolo tankovanie mimo domova a v ten deň nemáš cestu, bloček ďalej čaká s návrhom cesty, kým ju nevytvoríš alebo bloček nezmažeš. Tankovanie pri vozidle zostane. Použijú sa uložené tankovania aj čakajúce bločky, ktoré netreba skontrolovať. Tlačidlami nad zoznamom načítaš všetky ceny znova z úradu alebo z posledného bločku pred cestou. Pri služobnom doplníš tachometer po cestách naraz v knihe jázd.
   - **Zadanie textom:** ak máš pripojenú [vlastnú AI](#bločky), pravidelné cesty opíšeš vlastnými slovami, napríklad „Stupava – Nitra každý utorok a štvrtok od septembra do konca roka, súkromné auto Fabia“. AI iba vyplní formulár. Čo v texte nie je, doplní aplikácia z naposledy použitého nastavenia alebo z častej trasy a zvyšok doplníš ty. Jednotlivé dni alebo obdobie môžeš v texte aj vynechať. Ďalším textom predošlé zadanie zmeníš alebo doplníš, napríklad „vynechaj aj október“. Ručné úpravy pritom zostanú. Ak je zadanie nejednoznačné, napríklad máš dve rovnaké autá, AI sa opýta a odpovieš do toho istého poľa. Podmienku, ktorú formulár nepozná, napríklad každý druhý týždeň, aplikácia vypíše a dni upravíš ručne. Cesty sa vytvoria až po potvrdení dní.
   - **Nová cesta textom:** rovnaké pole je aj v **Nová cesta**. Jedna cesta sa vyplní do formulára, napríklad „12. januára Stupava – Žilina, školenie, auto Fabia“. Ak v texte opíšeš viac ciest alebo dátumov, aplikácia ukáže ich zoznam, kde každú upravíš a označíš tie, ktoré sa majú vytvoriť. Opakovanie podľa dní v týždni otvorí Pravidelné cesty. Cena paliva sa doplní zo Štatistického úradu a keď ju nemá, z posledného tankovania. Čakajúce bločky k cestám zo zoznamu priradíš po ich vytvorení v časti Bločky.
3. V detaile cesty zaškrtni jedlá, ktoré boli zadarmo, a prilož doklady (PDF, JPG, PNG alebo WEBP). Pri doklade urči, kto ho zaplatil. Čo zaplatila firma, sa nepreplatí.
4. Po skončení mesiaca skontroluj upozornenia, mesiac uzavri a stiahni podklady:
   - **Súhrn všetkých osôb** v PDF pre účtovníka: koľko sa vyplatí každej osobe, rozdelené na stravné, vreckové, náhradu za km, palivo a výdavky. Kým mesiac neuzavrieš, je označený ako predbežný.
   - **Príloha** v Exceli s detailmi k súhrnu: cesty, stravné po dňoch a doklady.
   - **Výkaz** v PDF pre jednu osobu na podpis.

   Uzavretý mesiac sa nedá meniť, kým ho znova neotvoríš.

V rozbalenom mesiaci môžeš označiť viac ciest a naraz im zmeniť účel, čas odchodu a návratu alebo kilometre, prípadne ich zmazať. Ak sa niektorá zmeniť nedá, nezmení sa žiadna. Doklady so súborom sa po zmazaní vrátia medzi čakajúce bločky.

Hore vyberieš rok a osobu, aplikácia si [výber zapamätá](#ako-aplikácia-beží). Pri vybranej osobe vidíš iba jej cesty a sumy, ktoré dostane ona.

Aplikácia upozorní, keď je človek alebo vozidlo v rovnakom čase na dvoch cestách, ten istý súbor je priložený viackrát, doklad nie je z času cesty alebo k výdavku chýba súbor. Uložiť cestu sa dá aj s upozornením.

- **Súkromné vozidlo:** náhradu dostane jeho majiteľ, ktorý musí byť v posádke. Skladá sa zo základnej náhrady za kilometer, ktorá pokrýva aj opotrebovanie, a z náhrady za palivo. Doklad o tankovaní preto slúži iba na preukázanie ceny a nepreplatí sa. Patrí k vozidlu, takže jedno tankovanie vyberieš pri viacerých cestách. Zákon žiada písomnú dohodu o používaní vozidla.
- **Kontrola paliva:** pod mesiacmi vidíš, koľko kilometrov majú v danom roku uložené cesty každého súkromného vozidla a na koľko približne stačí natankované palivo. Napríklad 200 litrov pri spotrebe 7 l/100 km stačí asi na 2 850 km. Počítajú sa tankovania od mesiaca pred prvou cestou do poslednej cesty, aj tie z čakajúcich bločkov, ktoré netreba skontrolovať. Keď majú cesty o viac ako 20 % a zároveň o viac ako 500 km navyše, aplikácia upozorní. Uloženie cesty ani uzavretie mesiaca neblokuje. Výpočet je orientačný: bločky môžu chýbať a palivo zahŕňa aj súkromné jazdy.
- **Zabudnuté cesty:** keď sa medzi dvoma tankovaniami minulo viac paliva, ako vysvetľujú uložené cesty, pod kontrolou paliva uvidíš obdobie, približný počet zostávajúcich kilometrov a pracovné dni bez cesty. Napríklad 50 litrov pri spotrebe 7 l/100 km stačí asi na 710 km. Ak majú uložené cesty 400 km, zostáva približne 310 km. Spotrebované množstvo sa odhaduje podľa druhého tankovania, akoby bola nádrž vždy plná. Cesta v deň tankovania sa počíta do obdobia pred ním. Obdobie sa ukáže, keď zostáva aspoň 100 km. Keď si na cestu spomenieš, vyber deň a častú trasu, ktorá sa do zostávajúcich kilometrov zmestí, alebo zadaj iné miesto. Otvorí sa formulár novej cesty, v ktorom skontroluješ cieľ, účel a časy a potvrdíš, že sa cesta uskutočnila. Nič sa neoznačí ani nevytvorí samo. Zostávajúce kilometre sú orientačné a nie sú dôkazom cesty: palivo zahŕňa aj súkromné jazdy a nádrž nemusela byť plná.
- **Sadzby:** aplikácia pozná sumy platné od 1. 12. 2025. Keď ministerstvo vyhlási nové, pridaj ich ručne alebo aktualizuj aplikáciu. Sadzby v zahraničí pozná v znení od 30. 1. 2026, novú zadáš priamo pri ceste.
- **Zaokrúhľovanie pri zahraničnej ceste.** Stravné v zahraničí a vreckové sa vo výkaze zobrazujú aj so zlomkami centa. Celková suma za každú osobu a cestu sa zaokrúhli nahor na cent. Rozdiel uvádza výkaz aj príloha v Exceli. Mesiace uzavreté vo vývojovej verzii so schémou 13 zachovajú pôvodný výpočet až do opätovného otvorenia.
- **Mesiac:** cesta patrí do mesiaca, v ktorom sa skončila.
- **Doklady** sú v databáze firmy. Fotky sa zmenšia na 2000 px, preto si originály nechaj. V zálohe e-mailom je najviac 12 MB najnovších súborov, úplnú kópiu urobíš cez **Firmy → Exportovať**.

Čo výpočet nepokrýva:

- výplatu v inej mene ako euro a preddavky,
- vyššie sadzby v zahraničí pre mobilných zamestnancov v cestnej doprave a návrat do SR počas jednej cesty,
- sčítanie krátkych ciest a osobitné dohody pri povolaniach s častou zmenou pracoviska (§ 5 ods. 4 a 5),
- plug-in hybridy a vozidlá na dve palivá, pri ktorých sa náhrada dohaduje osobitne (§ 7 ods. 7 a 8),
- presný čas v deň zmeny letného času, ráta sa ako 24 hodín.

### Kniha jázd

Služobné vozidlo pridáš v **Ľudia, vozidlá a sadzby** spolu s dátumom, od ktorého knihu vedieš, a stavom tachometra v ten deň. V **Cesty → Kniha jázd** má každé vozidlo svoje mesiace.

- **Jazdy:** každá jazda z miesta A do miesta B má vlastný riadok s vodičom, časmi, účelom a tachometrom pred jazdou a po nej. Pri ceste služobným vozidlom zadáš v jej detaile tachometer na začiatku a na konci a pridáš jeden alebo viac cieľov, aplikácia z nich spraví jednotlivé jazdy. Stav v cieli predvyplní polovicou medzi predchádzajúcim a ďalším stavom. Je to odhad, skutočný stav prepíš. Čas pri cieli je nepovinný, bez neho má jazda v knihe iba dátum. Ak tachometer chýba pri viacerých cestách, kniha ponúkne **Doplniť naraz**: tabuľku skončených ciest v mesiaci. Riadky, ktoré necháš prázdne, počkajú. Jazdu bez pracovnej cesty, napríklad po meste, pridáš priamo v knihe.
- **Súkromné jazdy** sa neevidujú. Kniha iba ukáže, koľko kilometrov medzi služobnými jazdami pribudlo. Upozorní, keď tachometer klesne, jazdy sa prekrývajú alebo jazda nesedí s cestou.
- **Tankovania a náklady:** čo zaplatila firma, pridáš v knihe alebo z bločkov. Čo zaplatil zamestnanec na ceste, patrí k ceste a v knihe sa zobrazí tiež, ak pri doklade vyberieš vozidlo.
- **Excel** obsahuje vozidlo so stavmi tachometra po mesiacoch, jazdy a nákupy za celý rok.

Kniha má miesto na údaje, ktoré pri odpočte celej DPH z vozidla žiada § 85n zákona o DPH. Na taký odpočet v nej nenechávaj odhadnuté stavy tachometra ani jazdy bez času. Taký odpočet však platí iba pre vozidlo používané výlučne na podnikanie. Či sa ťa týka, over s účtovníkom.

### Bločky

V **Cesty → Bločky** nahráš naraz fotky, skeny aj PDF. Na jednej strane môže byť aj viac bločkov, každý sa priradí zvlášť. Aplikácia ku každému navrhne cestu podľa dátumu, času a miesta, tankovanie navrhne k súkromnému vozidlu a jeho cestám. K ceste sa bloček dostane, až keď návrh potvrdíš.

**Čakajú** sú bločky, ktoré treba potvrdiť, **Priradené** sú tie pri cestách a tankovaniach. Oba zoznamy sú po mesiacoch od najstaršieho. Kliknutím na riadok bloček rozbalíš. **Potvrdiť, čo sedí** ukáže bločky, pri ktorých súhlasí dátum aj miesto cesty (pri tankovaní dátum a vozidlo), a potvrdí vybrané naraz. Neisté údaje a možné duplikáty v ňom nie sú.

Ak k bločkom nesedí žiadna uložená cesta, stránka ich zoskupí do **Navrhnutých ciest**. K sebe patria bločky z rovnakého dňa a miesta alebo od rovnakej osoby. Viac dní spojí doklad za ubytovanie, cestovný lístok tam a späť alebo bločky z toho istého mesta v dňoch po sebe. V cieli častej trasy je bez ubytovania každý deň samostatná cesta. Bločky iba z vlastného mesta, možné duplikáty a uzavreté mesiace sa nenavrhujú. Návrh vždy skontroluješ a uložíš.

Bločky môžeš vybrať aj ručne: označ tie, ktoré k ceste patria, a klikni na **Nová cesta z vybraných**. Aplikácia predvyplní dni, cieľ, posádku a pri tankovaní aj vozidlo. Časy sú iba odhad, preto ich oprav podľa skutočnosti a doplň účel a kilometre. Bločky sa priradia, až keď cestu uložíš.

Formulár novej cesty ponúka aj ostatné čakajúce bločky z dní cesty a z dňa pred ňou a po nej. Keď niektorý označíš alebo odznačíš, dni, cieľ a vozidlo sa upravia, tvoje vlastné zmeny zostanú. Nové bločky nahráš, odfotíš alebo naskenuješ priamo vo formulári cez **Pridať bločky**, rozpísaná cesta zostane. Tankovania uložené pri vozidle sa v dňoch cesty označia samy a pri súkromnom vozidle sú v ponuke aj čakajúce bločky z tankovania do mesiaca od cesty. Tie jej dni nemenia. Prepočítanú sumu a cenu paliva v inej mene môžeš opraviť aj tu.

Keď cestu zmažeš, jej doklady so súborom sa vrátia medzi čakajúce aj s potvrdeným dátumom, sumou a poznámkou, takže ich môžeš priradiť k inej ceste. Tankovania ostanú pri vozidle. Doklady bez súboru sa zmažú s cestou.

- **AI:** údaje z bločkov prečíta tvoj vlastný účet Claude alebo ChatGPT. Pripojíš ho API kľúčom v **Nastavenia → Vlastná AI**, kde je aj návod, ako kľúč získať. Platí sa podľa spotreby, zvlášť od bežného predplatného. Bez AI údaje vyplníš ručne. Ak vlastnú AI nemáš a máš záujem o pomoc, napíš cez **Nahlásiť chybu alebo navrhnúť funkciu**. AI sa môže pomýliť, preto sumu a dátum pred potvrdením skontroluj.
- **Kamera:** po kliknutí na **Odfotiť kamerou** nechaj vyznačený rám chvíľu prázdny a potom doň prikladaj bločky. Fotka vznikne sama, keď je obraz pokojný a ostrý, alebo tlačidlom. Ukladá sa a AI dostane iba časť v ráme. Kamera funguje na adrese `127.0.0.1` alebo `localhost`.
- **Skener:** na Macu tlačidlo **Skenovať** použije skener pripojený káblom alebo cez sieť. Bločky polož na sklo vedľa seba alebo vlož do podávača. Na Windows a Linuxe sken nahraj ako súbor.
- **Orezanie:** AI na fotke nájde okraje bločku a k ceste sa uloží iba bloček, bez pozadia. Orezanie pred potvrdením skontroluj, dá sa upraviť. Ak je na fotke viac bločkov a AI ich nerozdelila, pri orezávaní každý ďalší vyznač a klikni na **Uložiť ako nový bloček**. Celá fotka sa po potvrdení zahodí. Službe AI sa však posiela ešte neorezaná, iba z ručne rozdelenej fotky dostane len vyznačenú časť. PDF sa neorezáva.
- **QR kód:** na fotkách slúži na odhalenie bločku nahratého dvakrát, kamera taký bloček odmietne. Bežne je v ňom iba identifikátor, nie suma ani položky. Z PDF sa nečíta.
- **Iná mena:** sumu v českých korunách a ďalších menách, pre ktoré Európska centrálna banka vyhlasuje kurz, aplikácia prepočíta na eurá. Použije kurz platný k prvému dňu mesiaca, v ktorom bol bloček zaplatený. Zákon takto určuje kurz pre výdavky pri vyslaní (§ 29 ods. 2), pre bežnú cestu ho neurčuje, preto si postup over s účtovníkom. Pôvodná suma a kurz zostanú v poznámke dokladu. Ak opravíš dátum alebo sa kurz nenačítal, klikni na **Prepočítať podľa dátumu**. Sumu môžeš prepísať, napríklad podľa výpisu z karty. Hromadne sa takéto bločky nepotvrdzujú.

## Firmy a dáta

Každá firma (fakturačný profil) má vlastnú databázu `data/profiles/<skratka>.sqlite` s údajmi firmy,
odberateľmi a vystavenými aj prijatými faktúrami. Stránky firmy sú pod `/p/<skratka>/…`.
Ikona v karte prehliadača má v rohu prvé písmeno názvu firmy, aby si rozoznal karty viacerých firiem.

- **Prenos na iný počítač:** na stránke Firmy **Exportovať** a na druhom počítači **Importovať**
  (alebo skopíruj súbor do `data/profiles/`, keď aplikácia nebeží). Nastavenie odosielania na druhom počítači dokonči podľa zvoleného spôsobu.
- **Logo:** v **Nastaveniach** firmy nahraj PNG, JPG alebo SVG (do 500 kB). Uloží sa do databázy firmy,
  takže sa prenesie s exportom, a zobrazí sa v hlavičke PDF všetkých jej faktúr.
- **Archív:** archivovaná firma sa presunie do `data/profiles/archiv/`, nič sa nemaže.
- **Údaje z registrov:** pri zakladaní firmy aj pri partnerovi píš do poľa s menom názov, IČO alebo
  IČ DPH. Aplikácia firmu vyhľadá v Registri právnických osôb (ŠÚ SR, bez kľúča) a doplní adresu,
  IČO a zápis v registri. IČ DPH sa hľadá vo VIES (aj zahraničné firmy). Pri slovenskej firme sa
  doplní aj DIČ a IČO z RPO. Vyhľadávanie podľa názvu v RPO trvá niekoľko sekúnd. Ak do `.env`
  doplníš `FAKTURACIA_AUTOFORM_TOKEN`
  ([Autoform od Slovensko.Digital](https://ekosystem.slovensko.digital/sluzby/autoform), platený),
  hľadá sa rýchlejšie a pri hľadaní podľa názvu sa doplní aj DIČ a IČ DPH.

## Úlohy

Tlačidlo **Úlohy** vpravo hore otvorí zoznam toho, čo treba vo firme urobiť, v paneli nad stránkou, na ktorej práve si. Rozpísaný formulár pod ním zostane, ako bol. Celú stránku úloh otvoríš na novej karte cez ⌘ alebo Ctrl a kliknutie.

Úloha je textová poznámka. Môžeš ju upraviť, označiť ako hotovú, znova otvoriť alebo zmazať. Počet otvorených úloh vidíš na tlačidle. Úlohy sú v databáze firmy, takže sa prenesú s jej exportom aj zálohou. Prílohy sa k nim zatiaľ pridať nedajú.

## História zmien

Aplikácia zapisuje každú zmenu faktúr, úhrad, prijatých dokladov, platieb z banky, ciest, partnerov, úloh a nastavení firmy. V **Histórii** vidíš, kedy sa čo zmenilo a aké hodnoty boli predtým a potom. Zapisuje sa od verzie, ktorá históriu pridala, staršie zmeny v nej nie sú.

Tlačidlo **História** vpravo hore otvorí históriu v paneli nad stránkou, na ktorej práve si. Začne zmenami z tejto časti aplikácie. Panel zavrieš tlačidlom, klávesom Esc alebo kliknutím mimo neho. Ak si v ňom niečo vrátil, stránka sa obnoví. Rozpísaný formulár zostane, ako bol. Celú stránku histórie otvoríš na novej karte cez ⌘ alebo Ctrl a kliknutie.

Zmenu vrátiš tlačidlom **Vrátiť späť** v histórii alebo hneď po uložení pri potvrdení hore na stránke. Vráti sa vždy celá, napríklad zmazaná faktúra aj s položkami a úhradami. Aj vrátenie je zmena, takže sa dá tiež vrátiť.

Vrátiť sa nedá:

- zmena záznamu, ktorý sa odvtedy znova zmenil. Najprv vráť novšiu zmenu, história ju pomenuje.
- pridanie záznamu, na ktorý nadväzuje iný, napríklad partnera s faktúrou alebo faktúry s neskoršou úhradou,
- odoslanie e-mailu alebo faktúry cez Peppol a úprava faktúry, ktorá cez Peppol odišla,
- príjem dokladov od digitálneho poštára a načítanie platieb z banky,
- zmena ciest, jázd a nákladov v uzavretom mesiaci, kým ho neotvoríš,
- zmazanie alebo nahradenie súboru po 90 dňoch, dovtedy si aplikácia súbor necháva,
- zmena z verzie aplikácie, ktorá mala inú štruktúru databázy. V histórii zostane.

Číslo faktúry, ktorej vystavenie vrátiš, sa ďalšej faktúre neponúkne, rovnako ako po zmazaní.

História je v databáze firmy, teda aj v jej exporte a v zálohách. Zostávajú v nej aj údaje zo zmazaných záznamov. Súbory zmazaných dokladov sa do zálohy e-mailom nepridávajú. Zakladanie a archivovanie firiem ani prístupy k banke, Gmailu, poštárovi a AI sa vrátiť nedajú.

## Zálohovanie a obnova

Všetko podstatné je v priečinku `data/` a v súbore `.env`:

| Čo | Obsah |
|---|---|
| `data/profiles/` | databázy firiem vrátane archivovaných, s vystavenými aj prijatými faktúrami a pracovnými cestami |
| `data/gmail/` | prístupy ku Gmailu |
| `data/bank/` | prístupy k bankám |
| `data/peppol/` | prístupy k digitálnemu poštárovi |
| `data/ai/` | API kľúče k AI na čítanie bločkov a zadanie ciest textom, uložené nešifrovane |
| `.env` | heslá a kľúče |

### Ručná záloha

1. Zastav aplikáciu cez **Ctrl+C**, pri spustení ikonou zavri všetky jej stránky a počkaj pol minúty. Počas behu môžu byť posledné zmeny ešte mimo hlavného súboru databázy.
2. Skopíruj `data/` a `.env` na bezpečné miesto. Obsahujú faktúry, heslá a prístupy, preto zálohu šifruj alebo ju drž na šifrovanom disku.

Jednu firmu môžeš zálohovať aj za behu cez **Firmy → Exportovať**.

Zálohu firmy e-mailom odošleš hneď cez **Nastavenia → Zálohovanie → Zálohovať teraz**, aj keď sa údaje nezmenili. Má rovnaký obsah ako [automatická záloha](#automatické-zálohy-e-mailom) a potrebuje nastavené odosielanie e-mailov.

### Obnova

- **Celá aplikácia:** nainštaluj ju podľa návodu vyššie, pred prvým spustením do jej priečinka skopíruj `data/` a `.env` a spusti ju.
- **Jedna firma:** cez **Firmy → Import** vyber súbor `.sqlite` z exportu alebo zo zálohy v e-maile. Ak firma s rovnakou skratkou existuje, zadaj inú.

Obnovu si vyskúšaj skôr, než ju budeš potrebovať.

### Automatické zálohy e-mailom

Pri spustení servera a počas jeho chodu aplikácia skontroluje každú firmu vrátane archivovaných raz za kalendárny deň. Prvú zálohu odošle po nastavení e-mailu a ďalšej dennej kontrole. Potom odošle zálohu iba vtedy, keď sa databáza firmy líši od naposledy úspešne odoslanej zálohy. Pri chybe odoslania sa ďalší pokus vykoná pri nasledujúcej dennej kontrole. Chyba sa zobrazí v logu servera.

Pre každú firmu príde samostatný e-mail na jej vlastnú adresu odosielateľa. Pri Gmaili je to adresa pripojeného účtu. Pri SMTP sa použije nastavený odosielateľ alebo adresa SMTP používateľa.

**Príloha nie je šifrovaná.** Kto má prístup k tejto schránke, má prístup aj k faktúram. Automatické zálohy sa zapnú spolu s nastavením odosielania e-mailov.

E-mail obsahuje aj prehľad faktúr, odkazy na stiahnutie aplikácie a postup obnovy.

Príloha ZIP obsahuje databázu `<skratka>.sqlite`, PDF a UBL XML faktúr vygenerované z tejto databázy a pokyny v súbore `OBNOVA.txt`. Faktúry sú spolu v priečinku `faktury/` ako `faktura_<číslo>.pdf` a `faktura_<číslo>.xml`. Znaky, ktoré názov súboru nemôže obsahovať, napríklad lomku, nahradí pomlčka. Databázu obnovíš cez **Firmy → Import**. E-mailové prihlasovacie údaje a pripojenie na banku a digitálneho poštára treba po obnove doplniť samostatne.

## Aktualizácia

Aplikácia raz za deň zistí na GitHube, či vyšlo nové vydanie, a zobrazí oznam s odkazom **Čo je nové**. Poznámky k vydaniam si uloží, preto ich otvoríš aj bez internetu, kedykoľvek klikom na číslo verzie v pätičke. Bez tvojho potvrdenia nič neinštaluje. Hneď ju spustíš tlačidlom **Skontrolovať aktualizácie** na stránke **Firmy** (aj keď ešte žiadnu nemáš) alebo v **Nastaveniach**. Vypneš ju v **Nastaveniach** v časti **Aktualizácie**, platí to pre všetky firmy.

Klikni na **Aktualizovať** a stránku nechaj otvorenú. Funguje to v kópii stiahnutej ako ZIP aj cez Git. Aplikácia:

1. ukončí server,
2. stiahne nové vydanie z GitHubu, kópia zo ZIP ako `fakturacia.zip`,
3. uloží zálohu `data/` a `.env` do priečinka `zalohy/`, pri kópii zo ZIP aj pôvodné súbory aplikácie,
4. nainštaluje nové vydanie, vyskúša ho a doplní pravidlá Peppol,
5. spustí sa znova.

Tvoje faktúry a nastavenia ostanú na mieste. Priečinok aplikácie sa nepremenuje, aj keď má v názve číslo staršej verzie. Nepremenúvaj ho ani ručne, ikona by ho nenašla.

Ak niečo zlyhá, vráti pôvodnú verziu aj dáta a zobrazí dôvod. Kým máš rozpísanú faktúru alebo e-mail, aktualizácia sa nespustí.

Postup pre Windows zatiaľ nebol vyskúšaný v bežnej inštalácii.

### Z terminálu

Aplikáciu najprv ukonči. Na macOS a Linuxe:

```bash
scripts/update.sh
```

Na Windows:

```powershell
scripts\update.cmd
```

Skript urobí to isté ako tlačidlo, len aplikáciu nespustí. Ak chceš konkrétne vydanie, pridaj jeho číslo, napríklad `scripts/update.sh v2.3.0`. Kópia zo ZIP sa vie prepnúť iba na v2.3.0 a novšie. Skript nič nezmení, ak aplikácia beží alebo sú v jej priečinku upravené súbory.

### Zo ZIP verzie 2.2.0 a staršej

Kópia zo ZIP sa vie sama aktualizovať až od verzie 2.3.0. Staršiu treba ešte raz vymeniť ručne:

1. Ukonči aplikáciu.
2. Stiahni [fakturacia.zip](https://github.com/jozefbaranec/fakturacia/releases/latest/download/fakturacia.zip) posledného vydania a rozbaľ ho do **nového** priečinka. Starý neprepisuj.
3. Zo starého priečinka skopíruj do nového celý priečinok `data` a súbor `.env`, ak ho máš. Vo Finderi ho zobrazíš klávesmi **⌘⇧.** (bodka).
4. V novom priečinku spusti [inštaláciu](#inštalácia). Ikona bude odteraz otvárať novú verziu.
5. Skontroluj, že vidíš svoje firmy a faktúry. Starý priečinok si nechaj ako zálohu, kým si nie si istý, že je všetko v poriadku. Sú v ňom faktúry a prístupy.

### Z verzie 1.0.0 cez Git

Vydanie v1.0.0 aktualizačný skript ešte nemá. Zastav aplikáciu, urob [ručnú zálohu](#ručná-záloha) a prepni sa na nové vydanie takto:

```bash
git fetch --tags origin
```

```bash
git checkout $(git describe --tags --abbrev=0 origin/main)
```

Potom spusti `./install.sh`, na Windows `install.cmd`.

### Zálohy z aktualizácií

Každá aktualizácia tlačidlom alebo skriptom vytvorí priečinok `zalohy/<dátum-čas>-v<pôvodná verzia>/`. Obsahuje faktúry, heslá a prístupy a **nie je šifrovaný**. Na macOS a Linuxe ho otvorí iba tvoj používateľ. Staré zálohy sa samy nemažú, nepotrebné zmaž ručne. Sú na tom istom disku, preto nenahrádzajú [zálohu inde](#zálohovanie-a-obnova).

### Verzia a databáza

Číslo verzie je v pätičke každej stránky. Štítok **DEV** v hlavičke a oranžová ikona v karte prehliadača znamenajú, že kópia nestojí na vydanej verzii, a skutočné faktúry v nej nevystavuj. Ak je pri verzii „neoverená kópia“, aplikácia to nevedela zistiť. Pri kópii zo ZIP verzie 2.2.0 a staršej je to v poriadku.

Ak nová verzia mení databázu, zmena sa urobí pri prvom otvorení firmy. Pôvodný súbor sa predtým uloží vedľa neho ako `<súbor>.bak-<dátum-čas>`.

**Návrat k staršej verzii:** zastav aplikáciu, vráť sa na staršie vydanie (napríklad `git checkout v1.0.0`) a priečinok `data/` nahraď priečinkom `data/` zo zálohy v `zalohy/`. Pri kópii zo ZIP rozbaľ staršie vydanie do nového priečinka, daj doň `data/` a `.env` zo zálohy a spusti v ňom inštaláciu, aby naň smerovala ikona. Staršia verzia novšiu databázu neotvorí, preto na to nestačí `scripts/update.sh` so starším číslom. Faktúry vystavené po aktualizácii v zálohe nebudú.

## Chyby a návrhy

V pätičke každej stránky klikni na **Nahlásiť chybu alebo navrhnúť funkciu**. Aplikácia načíta z GitHubu otvorené chyby a návrhy a zoradí ich podľa podpory. Pri písaní názvu upozorní na podobné.

- **Podpora:** **Podporiť na GitHube** otvorí issue, kde pod opisom klikneš na smajlíka a vyberieš 👍. Potrebuješ účet GitHub.
- **Nový podnet:** **Pokračovať na GitHube** otvorí vyplnený formulár. Skontroluj ho a odošli až tam. K chybe sa doplní verzia aplikácie a systém.
- **Bez účtu GitHub:** pošli podnet alebo podporu e-mailom na [fakturacia@zpis.sk](mailto:fakturacia@zpis.sk). Ak má firma nastavené [odosielanie e-mailov](#odosielanie-e-mailov), nový podnet odošle aplikácia z jej adresy hneď po kliknutí na **Odoslať e-mailom**. Inak pripraví text, ktorý pošleš zo svojej schránky.

Issues sú verejné, preto do nich nepíš skutočné údaje. Zoznam sa načítava iba po otvorení tejto stránky a do GitHubu sa pri tom neposielajú žiadne tvoje údaje.

## Bezpečnosť

Aplikácia **nemá prihlasovanie**. Kto sa dostane na jej adresu, vidí a môže meniť všetky faktúry a posielať e-maily tvojím menom.

- Spúšťaj ju iba na `127.0.0.1`, čo je predvolené nastavenie.
- Nesprístupňuj ju do internetu ani do siete, ktorej neveríš. Spojenie nie je šifrované (HTTP).
- Súbory `.env` a `data/` nikomu neposielaj a nepridávaj do gitu. Repozitár ich ignoruje.

Aplikácia prijíma adresy `localhost`, `127.0.0.1` a `[::1]`. Príkaz `python -m app --host …` pridá aj zadanú adresu. Pri spustení cez uvicorn alebo pri počúvaní na všetkých rozhraniach pridaj ďalšie adresy do `FAKTURACIA_ALLOWED_HOSTS`. Formuláre sú chránené tokenom a kontrolou pôvodu požiadavky, ani to však nenahrádza prihlasovanie.

**Kam aplikácia posiela údaje:** pri vyhľadávaní firmy do Registra právnických osôb, VIES alebo Autoformu odošle hľadaný text. Faktúry a zálohy odchádzajú iba cez e-mailovú službu, ktorú nastavíš. Ak pripojíš banku, aplikácia sa jej pri načítaní pýta na účty a pohyby, údaje o faktúrach jej neposiela. Ak pripojíš digitálneho poštára, pri pripojení a overení stavu mu pošle prístupové údaje a DIČ firmy. Faktúru a DIČ odberateľa dostane iba vtedy, keď pri nej zvolíš odoslanie cez Peppol. Na nové prijaté doklady sa ho pýta po otvorení aplikácie a každú hodinu, pri zapnutej kontrole na pozadí aj po zavretí každé 4 hodiny, a prevzaté mu potvrdí. Pri dennej kontrole nových vydaní si aplikácia z GitHubu zistí číslo posledného vydania a stiahne poznámky k vydaniam. Neposiela pritom žiadne údaje o tebe, firme ani faktúrach, GitHub však ako každý server vidí tvoju IP adresu. Kontrolu môžeš vypnúť v **Nastaveniach**. Pri aktualizácii si z GitHubu stiahne nové vydanie. Ak pripojíš AI, dostane bločky, ktoré nahráš na prečítanie alebo odfotíš kamerou. Keď zadáš cesty textom, dostane tento text aj predošlé texty toho istého zadania, nastavenie týchto ciest, dnešný dátum, mená osôb, názvy vozidiel a časté trasy. Iné údaje sa jej neposielajú. Môže si ich uchovať približne 30 dní. Pri ceste súkromným vozidlom si aplikácia zo Štatistického úradu stiahne ceny palív za daný rok, údaje o ceste ani vozidle mu neposiela. Kontrola XML prebieha v počítači.

Zraniteľnosť nahlás podľa [SECURITY.md](SECURITY.md).

## Premenné prostredia

Nastavujú sa v súbore `.env`, vzor je v [.env.example](.env.example). Všetky sú voliteľné. Po zmene aplikáciu reštartuj.

| Premenná | Význam |
|---|---|
| `FAKTURACIA_SMTP_PASSWORD` | spoločné heslo SMTP |
| `FAKTURACIA_SMTP_PASSWORD_<SKRATKA>` | heslo SMTP jednej firmy, má prednosť |
| `FAKTURACIA_GOOGLE_CLIENT_ID`, `FAKTURACIA_GOOGLE_CLIENT_SECRET` | klient OAuth pre Gmail |
| `FAKTURACIA_AUTOFORM_TOKEN` | rýchlejšie vyhľadávanie firiem |
| `FAKTURACIA_ALLOWED_HOSTS` | ďalšie povolené adresy oddelené čiarkou, bez schémy a portu |
| `FAKTURACIA_DATA` | iný priečinok s dátami. **V `.env` nefunguje**, zadaj ju pri spustení: `FAKTURACIA_DATA=/cesta/k/datam uv run python -m app`, v PowerShelli `$env:FAKTURACIA_DATA = "C:\cesta\k\datam"; uv run python -m app` |

## Riešenie problémov

- **`cannot load library 'libpango…'`**: chýba Pango alebo ho Python nenašiel. Spusti inštaláciu znova. Na macOS potom skús `export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib:$DYLD_FALLBACK_LIBRARY_PATH`.
- **Pango sa na Windows nedá stiahnuť alebo načítať**: súbor mohol zablokovať antivírus, [WeasyPrint býva falošne označený za malvér](https://github.com/Kozea/WeasyPrint/issues/2081). Ak chceš Pango stiahnuť znova, zmaž priečinok `.pango` a spusti `install.cmd`. Druhá možnosť je [MSYS2](https://www.msys2.org/): v okne **MSYS2 UCRT64** spusti `pacman -S mingw-w64-ucrt-x86_64-pango`, zmaž priečinok `.pango` a spusti `install.cmd`.
- **„Na http://127.0.0.1:8765 už niečo beží“**: aplikácia už beží v inom okne alebo port používa iný program. Pri spúšťaní ikonou sa v tom prípade otvorí cudzia stránka alebo chyba. [Zmeň port](#zmena-portu), pri spúšťaní z terminálu použi `uv run --no-dev python -m app --port 9000`.
- **„… je z novšej verzie aplikácie“**: databázu už otvorila novšia verzia. Aktualizuj aplikáciu alebo obnov staršiu zálohu.
- **„Pravidlá Peppol nie sú nainštalované“**: spusti `uv run python scripts/update_rules.py --peppol` a aplikáciu reštartuj.
- **V PDF chýba QR kód**: v **Nastaveniach** doplň platný IBAN a skontroluj, či faktúra nemá **QR kód na faktúre** nastavený na **Žiadny**.
- **Aplikácia sa po aktualizácii neobnovila**: spusti ju znova. Podrobnosti sú v `data/fakturacia.log` alebo v termináli, záloha v `zalohy/`.
- **„Nepovolená adresa aplikácie“**: otvor `http://127.0.0.1:8765` (alebo s portom, ktorý si zvolil) alebo adresu pridaj do `FAKTURACIA_ALLOWED_HOSTS`.

## Vývoj

### Inštalácia pre vývojárov

Potrebuješ Git, [uv](https://docs.astral.sh/uv/getting-started/installation/) a knižnicu Pango na tvorbu PDF. Python 3.13 si `uv` stiahne samo. Vývojovú kópiu maj v inom priečinku než aplikáciu, v ktorej vystavuješ skutočné faktúry.

**1. Systémové knižnice a uv**

macOS s [Homebrew](https://brew.sh):

```bash
brew install uv pango
```

Debian a Ubuntu:

```bash
sudo apt install git curl libpango-1.0-0 libharfbuzz0b libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core
```

Fedora:

```bash
sudo dnf install git curl pango
```

Na Debiane, Ubuntu a Fedore potom nainštaluj uv:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows:

1. Nainštaluj [Git](https://git-scm.com/downloads/win) s predvolenými nastaveniami.
2. V PowerShelli nainštaluj uv: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`.
3. Otvor nové okno PowerShellu. Na počítači s procesorom ARM pred prvým `uv run` nastav Python pre x64: `$env:UV_PYTHON = "cpython-3.13-windows-x86_64-none"`.

**2. Zdrojový kód**

```bash
git clone https://github.com/jozefbaranec/fakturacia.git
```

```bash
cd fakturacia
```

Na Windows stiahni Pango:

```powershell
uv run python -m app.pango
```

Stiahni pravidlá Peppol na kontrolu XML. Stačí to raz. S aplikáciou sa nešíria, lebo na to nemajú otvorenú licenciu. Bez nich kontrola XML nebude úplná a niektoré testy zlyhajú.

```bash
uv run python scripts/update_rules.py --peppol
```

**3. Spustenie**

```bash
uv run python -m app --port 8766
```

Server sa spustí na http://127.0.0.1:8766 a adresa sa otvorí v prehliadači. Klávesom **ENTER** v termináli ju otvoríš znova, **Ctrl+C** server ukončí. Na rozdiel od spustenia ikonou sa po zavretí poslednej karty sám neukončí, to zapína voľba `--auto-exit`. Ak už server beží, príkaz len otvorí prehliadač.

Ďalšie voľby: `--host …`, `--no-browser`, `--window`, `--log-file …`. Pred použitím `--host` si prečítaj časť [Bezpečnosť](#bezpečnosť).

Ikonu z vývojovej kópie nevytváraj, prepísala by ikonu bežnej inštalácie.

### Vydaná verzia cez Git

Aj aplikáciu na skutočné faktúry môžeš mať cez Git. Nové vydania nainštaluješ tlačidlom **Aktualizovať** rovnako ako pri ZIP. V samostatnom priečinku ju naklonuj ako vyššie a prepni sa na posledné vydanie:

```bash
git checkout $(git describe --tags --abbrev=0 origin/main)
```

Potom spusti `./install.sh`, na Windows `.\install.cmd`. Systémové knižnice, `uv` aj ikonu pripraví skript.

### Testy a príspevky

```bash
uv run python -m pytest
```

Bežná inštalácia používa predvolene port 8765, vývoj 8766 a ukážkové dáta 8767.

Ako prispieť, je v [CONTRIBUTING.md](CONTRIBUTING.md). Chyby a plánované úpravy sú v [GitHub issues](https://github.com/jozefbaranec/fakturacia/issues).

Pravidlá na kontrolu XML sú v `app/rules/`, ich verzie v `app/rules/VERSIONS.txt`. Pri aktualizácii zmeň verzie v `scripts/update_rules.py` a spusti ho bez parametrov.

## Licencia

Od verzie 2.1.0 má aplikácia [vlastnú licenciu v slovenčine](LICENSE). Kód je verejný, môžeš ho čítať, upravovať aj šíriť ďalej pod tou istou licenciou. Nie je to však open source licencia, ostré používanie má podmienky:

- **Obrat do 200 000 € ročne: zadarmo.** Počítajú sa všetky výnosy firmy bez DPH za posledné skončené účtovné obdobie, v jednoduchom účtovníctve alebo pri paušálnych výdavkoch príjmy z podnikania. Nová firma má aplikáciu zadarmo aspoň do konca prvého účtovného obdobia.
- **Vyšší obrat: treba licenciu od autora.** Napíš na [fakturacia@zpis.sk](mailto:fakturacia@zpis.sk). Ak firma hranicu prekročila a v predchádzajúcom období ešte nie, môže aplikáciu bez nej používať 6 mesiacov od konca obdobia, v ktorom ju prekročila. Ak ju prekročila v dvoch obdobiach po sebe, táto lehota sa už neopakuje. Vyskúšať si ju môžeš bez licencie.
- **K dokladom z obdobia, keď si aplikáciu smel používať, máš prístup vždy.** Zobraziť, exportovať a zálohovať ich môžeš aj potom bez licencie, bez ohľadu na obrat.
- **Účtovník** ju môže používať pre klientov, ktorí tieto podmienky spĺňajú. Ponúkať samotnú aplikáciu iným ako platenú alebo hostovanú službu bez súhlasu autora nemožno.

Aplikácia nič neblokuje a o obrate nikomu nič neposiela. Ak faktúry v eurách za minulý rok presiahnu hranicu, iba na to upozorní v zozname faktúr.

Každá verzia prejde štyri roky po zverejnení pod licenciu MIT. Vydania do 1.9.0 a kód zverejnený pred verziou 2.0.0 ostávajú pod licenciou MIT natrvalo. Verzia 2.0.0 vyšla pod anglickou Business Source License 1.1 s rovnakou hranicou obratu a platí pre ňu znenie, ktoré je v nej priložené. Toto je zhrnutie, záväzné je znenie v súbore [LICENSE](LICENSE).

Pravidlá v `app/rules/` pochádzajú od iných autorov a majú vlastné podmienky, pozri [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
