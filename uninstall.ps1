# Odstráni ikonu Fakturácie na Windows:
#   uninstall.cmd (dvojklikom alebo z terminálu)
# Faktúry, nastavenia, uv ani Pango nemaže.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:Path += ";$env:USERPROFILE\.local\bin"
$env:UV_NO_DEV = '1'  # without the packages for tests
uv run --locked python scripts/install_launcher.py --uninstall
exit $LASTEXITCODE
