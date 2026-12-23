#!/bin/sh
# Odstráni ikonu Fakturácie na macOS alebo Linuxe: ./uninstall.sh
# Faktúry, nastavenia, uv ani Pango nemaže.
set -eu
cd "$(dirname "$0")"
PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
export PATH
export UV_NO_DEV=1  # without the packages for tests
command -v uv >/dev/null 2>&1 || { echo "Chyba: program uv sa nenašiel." >&2; exit 1; }
uv run --locked python scripts/install_launcher.py --uninstall
