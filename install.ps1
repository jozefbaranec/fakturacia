# Nainštaluje Fakturáciu na Windows:
#   install.cmd (dvojklikom alebo z terminálu)
#   install.cmd --port 9000
# Bez voľby --port sa opýta a ponúkne naposledy zvolený port, pri prvej inštalácii 8765.
# Môžeš ho spustiť opakovane. Odinštalovanie: uninstall.cmd
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Say($text) { Write-Host "`n==> $text" }
function Fail($text) { Write-Host "`nChyba: $text" -ForegroundColor Red; exit 1 }
function Test-Port($text) { $text -match '^[0-9]{1,5}$' -and [int]$text -ge 1 -and [int]$text -le 65535 }

$launcherOptions = @()
if ($args.Count) {
    if ($args.Count -eq 2 -and $args[0] -in '--port', '-Port') { $port = "$($args[1])" }
    elseif ($args.Count -eq 1 -and "$($args[0])" -like '--port=*') { $port = "$($args[0])".Substring(7) }
    else { Fail 'Neznáma voľba. Použitie: install.cmd [--port 9000]' }
    if (-not (Test-Port $port)) {
        Fail "Neplatný port '$port', zadaj číslo od 1 do 65535."
    }
    $launcherOptions = '--port', $port
}
elseif (-not [Console]::IsInputRedirected) {  # otherwise scripts/install_launcher.py keeps the port
    $saved = "$(Get-Content data/launcher-port.txt -TotalCount 1 -ErrorAction SilentlyContinue)".Trim()
    if (-not (Test-Port $saved)) { $saved = '8765' }
    while ($true) {
        $port = "$(Read-Host "Port aplikácie, Enter ponechá $saved")".Trim()
        if (-not $port) { $port = $saved }
        if (Test-Port $port) { break }
        Write-Host 'Neplatný port, zadaj číslo od 1 do 65535.'
    }
    $launcherOptions = '--port', $port
}

$env:Path += ";$env:USERPROFILE\.local\bin"
$env:UV_NO_DEV = '1'  # without the packages for tests
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say 'Inštalujem uv'
    powershell -ExecutionPolicy Bypass -c 'irm https://astral.sh/uv/install.ps1 | iex'
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Fail 'Program uv sa po inštalácii nenašiel. Otvor nové okno PowerShellu a spusti skript znova.'
    }
}

# Always x64, on ARM it runs emulated: saxonche has no ARM64 build and Pango (app/pango.py) is x64 too.
$env:UV_PYTHON = "cpython-$((Get-Content .python-version -TotalCount 1).Trim())-windows-x86_64-none"

Say 'Pripravujem Python a knižnice'
uv sync --locked
if ($LASTEXITCODE) { Fail 'Knižnice sa nepodarilo nainštalovať.' }

# The setting made by setx is not visible in windows opened earlier.
if (-not $env:WEASYPRINT_DLL_DIRECTORIES) {
    $env:WEASYPRINT_DLL_DIRECTORIES = [Environment]::GetEnvironmentVariable('WEASYPRINT_DLL_DIRECTORIES', 'User')
}
Say 'Pripravujem Pango na tvorbu PDF'
uv run --locked python -m app.pango
if ($LASTEXITCODE) {
    Fail 'Bez knižnice Pango sa nedá vytvoriť PDF. Skontroluj pripojenie a antivírus a spusti skript znova. Ďalšie možnosti sú v README.md v časti Riešenie problémov.'
}

Say 'Sťahujem pravidlá Peppol'
uv run --locked python scripts/update_rules.py --peppol
if ($LASTEXITCODE) {
    Write-Host 'Pravidlá sa nepodarilo stiahnuť, kontrola XML nebude úplná. Neskôr spusti skript znova.'
}

Say 'Vytváram ikonu'
uv run --locked python scripts/install_launcher.py @launcherOptions
if ($LASTEXITCODE) { Fail 'Ikonu sa nepodarilo vytvoriť.' }

Say 'Hotovo'
Write-Host 'Fakturáciu nájdeš v ponuke Štart a na ploche.'
Write-Host "Tento priečinok nepresúvaj ani nemaž, sú v ňom aj tvoje faktúry: $PSScriptRoot"
