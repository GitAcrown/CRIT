#!/usr/bin/env bash
# Passage de CRIT en services systemd, sur raspserver. Rejouable sans danger.
#
#   1. venv propre au dépôt (.venv) et dépendances ;
#   2. données rangées dans data/ (le bot doit être arrêté : la base est déplacée) ;
#   3. services utilisateur crit-bot et crit-api, activés et démarrés.
#
# Au premier démarrage, la base passe au schéma versionné ; une copie de l'ancienne est
# gardée dans data/sauvegardes/.
set -euo pipefail

cd "$(dirname "$0")/.."
RACINE="$(pwd)"

if ! systemctl --user is-active --quiet crit-bot; then
  for pid in $(pgrep -f "python[0-9.]* bot.py" || true); do
    if [ "$(readlink "/proc/$pid/cwd")" = "$RACINE" ]; then
      echo "Le bot tourne encore hors systemd (pid $pid) : arrêtez-le d'abord (&shutdown)." >&2
      exit 1
    fi
  done
fi

echo "· venv et dépendances"
[ -x .venv/bin/python ] || /usr/bin/python3.12 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

echo "· données dans data/"
mkdir -p data
ANCIEN=cogs/reviews/data
if [ -f "$ANCIEN/carnet.db" ] && [ ! -f data/carnet.db ]; then
  for suffixe in "" -wal -shm; do
    [ -f "$ANCIEN/carnet.db$suffixe" ] && mv "$ANCIEN/carnet.db$suffixe" "data/carnet.db$suffixe"
  done
  echo "  carnet.db déplacée"
fi
if [ -f "$ANCIEN/dyn_fiches.db" ] && [ ! -f data/fiches.db ]; then
  for suffixe in "" -wal -shm; do
    [ -f "$ANCIEN/dyn_fiches.db$suffixe" ] && mv "$ANCIEN/dyn_fiches.db$suffixe" "data/fiches.db$suffixe"
  done
  echo "  fiches.db déplacée"
fi
if [ -d "$ANCIEN/legacy" ]; then
  mkdir -p data/archives
  mv "$ANCIEN/legacy" "data/archives/bases-par-serveur-$(date +%Y%m%d)"
  echo "  anciennes bases par serveur archivées"
fi
rmdir "$ANCIEN" 2>/dev/null || true

echo "· migration de la base"
.venv/bin/python -c "from core.schema import preparer; from core.db import chemin_base; print('  schéma en version', preparer(chemin_base()))"

echo "· services"
mkdir -p ~/.config/systemd/user
for service in crit-bot crit-api; do
  install -m 644 "deploy/$service.service" ~/.config/systemd/user/$service.service
done
systemctl --user daemon-reload
systemctl --user enable --now crit-api.service crit-bot.service
sleep 5
systemctl --user --no-pager --lines=0 status crit-api.service crit-bot.service || true
curl -fsS http://127.0.0.1:8810/api/v1/sante && echo
