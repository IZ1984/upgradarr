#!/bin/sh
# Starts Upgradarr as an ordinary user, never as root.
# - Started as root (the usual case): make sure the config folder belongs to PUID:PGID,
#   then drop to that user. Only /config is touched; media folders are never changed.
# - Started with "user:" / --user: run as that user, as is.
set -e
if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-1000}"
  PGID="${PGID:-1000}"
  mkdir -p /config
  chown "$PUID:$PGID" /config 2>/dev/null || true
  find /config -maxdepth 1 -type f ! -user "$PUID" -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
