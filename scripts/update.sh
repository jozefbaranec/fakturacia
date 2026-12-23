#!/bin/sh
# Aktualizuje Fakturáciu na macOS alebo Linuxe: scripts/update.sh [vydanie]
# Bez čísla vydania použije posledné. Pred zmenou uloží zálohu a pri chybe všetko vráti.
set -eu
cd "$(dirname "$0")/.."
PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
export PATH
command -v uv >/dev/null 2>&1 || { echo "Chyba: program uv sa nenašiel. Spusti ./install.sh." >&2; exit 1; }
python=$(uv python find --system 3.13) || { echo "Chyba: Python 3.13 sa nenašiel. Spusti ./install.sh." >&2; exit 1; }
# exec: the update replaces this file, which the shell would otherwise go on reading
exec "$python" scripts/update.py "$@"
