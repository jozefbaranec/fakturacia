#!/bin/sh
# Nainštaluje Fakturáciu na macOS alebo Linux: ./install.sh
# Môžeš ho spustiť opakovane. Odinštalovanie: ./uninstall.sh
set -eu
cd "$(dirname "$0")"

say() { printf '\n==> %s\n' "$1"; }
fail() { printf '\nChyba: %s\n' "$1" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
pdf_works() { uv run --locked python -c 'import weasyprint' >/dev/null 2>&1; }

[ "$(id -u)" != 0 ] || fail "Nespúšťaj skript cez sudo. Heslo si vypýta sám, keď ho bude treba."

system=$(uname -s)
PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
export PATH
export UV_NO_DEV=1  # without the packages for tests

if ! have uv; then
  say "Inštalujem uv"
  if [ "$system" = Darwin ]; then
    have brew || fail "Najprv nainštaluj Homebrew z https://brew.sh a spusti skript znova."
    brew install uv
  else
    have curl || fail "Najprv nainštaluj curl a spusti skript znova."
    curl -LsSf https://astral.sh/uv/install.sh | sh
  fi
  have uv || fail "Program uv sa po inštalácii nenašiel. Otvor nový terminál a spusti skript znova."
fi

say "Pripravujem Python a knižnice"
uv sync --locked

if ! pdf_works; then
  say "Inštalujem Pango na tvorbu PDF"
  if [ "$system" = Darwin ]; then
    have brew || fail "Najprv nainštaluj Homebrew z https://brew.sh a spusti skript znova."
    brew install pango
  else
    if have apt-get; then
      sudo apt-get update
      sudo apt-get install -y libpango-1.0-0 libharfbuzz0b libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core
    elif have dnf; then
      sudo dnf install -y pango
    else
      fail "Nainštaluj knižnicu Pango správcom balíkov svojho systému a spusti skript znova."
    fi
  fi
  pdf_works || fail "Pango sa nepodarilo načítať. Podrobnosti: uv run python -c 'import weasyprint'"
fi

say "Sťahujem pravidlá Peppol"
uv run --locked python scripts/update_rules.py --peppol ||
  echo "Pravidlá sa nepodarilo stiahnuť, kontrola XML nebude úplná. Neskôr spusti skript znova."

say "Vytváram ikonu"
uv run --locked python scripts/install_launcher.py

say "Hotovo"
if [ "$system" = Darwin ]; then
  echo "Fakturáciu otvoríš z Findera. Ak ju chceš v Docku, potiahni ju tam."
  open -R "$HOME/Applications/Fakturácia.app" || true
else
  echo "Fakturáciu nájdeš v menu aplikácií."
fi
echo "Tento priečinok nepresúvaj ani nemaž, sú v ňom aj tvoje faktúry: $PWD"
