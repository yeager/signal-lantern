#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOMAIN="signal-lantern"
POT="$ROOT/locale/$DOMAIN.pot"
PO_DIR="$ROOT/po"

cd "$ROOT"
mkdir -p locale

xgettext \
  --from-code=UTF-8 \
  --language=Python \
  --keyword=_ \
  --keyword=N_ \
  --add-comments=Translators \
  --keyword=ngettext:1,2 \
  --package-name="$DOMAIN" \
  --output="$POT" \
  src/signallantern/{app,window,charts,checks,processes,system_page,mini}.py

for po in "$PO_DIR"/*.po; do
  [ -e "$po" ] || continue
  msgmerge --update --no-fuzzy-matching --backup=none "$po" "$POT"
done

echo "Updated $POT and merged translations in $PO_DIR"
