# Nainštaluje Fakturáciu na Windows:
#   install.cmd (dvojklikom alebo z terminálu)
# Môžeš ho spustiť opakovane. Odinštalovanie: uninstall.cmd
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Say($text) { Write-Host "`n==> $text" }
function Fail($text) { Write-Host "`nChyba: $text" -ForegroundColor Red; exit 1 }

$env:Path += ";$env:USERPROFILE\.local\bin"
$env:UV_NO_DEV = '1'  # without the packages for tests
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say 'Inštalujem uv'
    powershell -ExecutionPolicy Bypass -c 'irm https://astral.sh/uv/install.ps1 | iex'
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Fail 'Program uv sa po inštalácii nenašiel. Otvor nové okno PowerShellu a spusti skript znova.'
    }
}

# Always x64, on ARM it runs emulated: saxonche has no ARM64 build and Pango from the README is x64 too.
$env:UV_PYTHON = "cpython-$((Get-Content .python-version -TotalCount 1).Trim())-windows-x86_64-none"

Say 'Pripravujem Python a knižnice'
uv sync --locked
if ($LASTEXITCODE) { Fail 'Knižnice sa nepodarilo nainštalovať.' }

# The setting made by setx is not visible in windows opened earlier.
if (-not $env:WEASYPRINT_DLL_DIRECTORIES) {
    $env:WEASYPRINT_DLL_DIRECTORIES = [Environment]::GetEnvironmentVariable('WEASYPRINT_DLL_DIRECTORIES', 'User')
}
uv run --locked python -c 'import weasyprint'
if ($LASTEXITCODE) {
    Fail 'Chýba knižnica Pango na tvorbu PDF. Nainštaluj ju podľa časti Windows v README.md a spusti skript znova.'
}

Say 'Sťahujem pravidlá Peppol'
uv run --locked python scripts/update_rules.py --peppol
if ($LASTEXITCODE) {
    Write-Host 'Pravidlá sa nepodarilo stiahnuť, kontrola XML nebude úplná. Neskôr spusti skript znova.'
}

Say 'Vytváram ikonu'
uv run --locked python scripts/install_launcher.py
if ($LASTEXITCODE) { Fail 'Ikonu sa nepodarilo vytvoriť.' }

Say 'Hotovo'
Write-Host 'Fakturáciu nájdeš v ponuke Štart a na ploche.'
Write-Host "Tento priečinok nepresúvaj ani nemaž, sú v ňom aj tvoje faktúry: $PSScriptRoot"
