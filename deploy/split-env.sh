#!/usr/bin/env bash
# One-time move: split the repo's .env into one env file per container,
# stored outside the repo (default: ../confradar-secrets next to the repo).
#   web.env    CONFRADAR_DB_PATH, CONFRADAR_ADMIN_PASSWORD, CONFRADAR_DOMAIN
#   caddy.env  CONFRADAR_DOMAIN, CONFRADAR_CONTACT_EMAIL
#   agent.env  everything except the admin password (API key, models, ...)
# The old .env is moved into that folder as env.original (nothing is deleted).
# Usage, from anywhere:  bash deploy/split-env.sh
set -euo pipefail
cd "$(dirname "$0")/.."                       # repo root
SRC=.env
DEST="${CONFRADAR_SECRETS_DIR:-../confradar-secrets}"
[ -f "$SRC" ] || { echo "no .env in $(pwd), nothing to do"; exit 1; }
if [ -e "$DEST/web.env" ]; then echo "$DEST/web.env exists already, stopping"; exit 1; fi
umask 077                                     # new files readable by you only
mkdir -p "$DEST"
pick() { grep -E "^(export )?($1)=" "$SRC" | sed -E 's/^export //' || true; }
pick 'CONFRADAR_DB_PATH|CONFRADAR_ADMIN_PASSWORD|CONFRADAR_DOMAIN' > "$DEST/web.env"
pick 'CONFRADAR_DOMAIN|CONFRADAR_CONTACT_EMAIL'                    > "$DEST/caddy.env"
grep -E '^(export )?[A-Za-z_][A-Za-z0-9_]*=' "$SRC" | sed -E 's/^export //' \
  | grep -v -E '^CONFRADAR_ADMIN_PASSWORD=' > "$DEST/agent.env" || true
mv "$SRC" "$DEST/env.original"
chmod 600 "$DEST/env.original"
chmod 700 "$DEST"
for f in web caddy agent; do
  echo "$DEST/$f.env: $(cut -d= -f1 "$DEST/$f.env" | tr '\n' ' ')"
done
grep -q '^CONFRADAR_ADMIN_PASSWORD=.' "$DEST/web.env" || echo "WARNING: web.env has no admin password; the site will refuse to start"
grep -q '^CONFRADAR_DOMAIN=.' "$DEST/caddy.env" || echo "WARNING: caddy.env has no domain"
