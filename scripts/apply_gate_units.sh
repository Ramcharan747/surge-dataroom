#!/usr/bin/env bash
# One-off, run as root on the server before the first deploy of the upload gate (migrations 020 and 024).
# Hardens clamd, narrows its socket to the clamav group, tunes clamd and freshclam, and installs the
# API, worker and job-slice units. Every file it changes is copied to *.pre-gate first.
set -euo pipefail
APP=${APP:-/srv/dataroom}
D=${D:-$APP/deploy}

backup() { [ -e "$1" ] && [ ! -e "$1.pre-gate" ] && cp -a "$1" "$1.pre-gate" || true; }

# key value lines from a settings file into a clamav conf: replace the key if present, else append
setconf() {
  local conf=$1 settings=$2
  backup "$conf"
  grep -vE '^\s*(#|$)' "$settings" | while read -r k v; do
    if grep -qE "^$k\s" "$conf"; then
      # several lines may share a key (DatabaseMirror): only single-valued keys are replaced
      [ "$k" = DatabaseMirror ] && continue
      sed -i -E "s|^$k\s.*|$k $v|" "$conf"
    else
      echo "$k $v" >> "$conf"
    fi
  done
}

CLAMD_CONF=${CLAMD_CONF:-/etc/clamav/clamd.conf} FRESH_CONF=${FRESH_CONF:-/etc/clamav/freshclam.conf}
setconf "$CLAMD_CONF" "$D/clamav/clamd.conf.settings"
sed -i -E 's|^LocalSocketMode\s.*|LocalSocketMode 660|' "$CLAMD_CONF"
setconf "$FRESH_CONF" "$D/clamav/freshclam.conf.settings"
[ "${CONF_ONLY:-}" = 1 ] && exit 0   # dry run on copies: CONF_ONLY=1 CLAMD_CONF=... FRESH_CONF=... D=...

install -d /etc/systemd/system/clamav-daemon.service.d /etc/systemd/system/clamav-daemon.socket.d
install -m 644 "$D/clamav/clamav-daemon.override.conf" /etc/systemd/system/clamav-daemon.service.d/override.conf
install -m 644 "$D/clamav/clamav-daemon.socket.override.conf" /etc/systemd/system/clamav-daemon.socket.d/override.conf

for u in dataroom-api.service dataroom-worker.service dataroom-convert.service; do
  backup /etc/systemd/system/$u
  install -m 644 "$D/$u" /etc/systemd/system/
done
install -m 644 "$D/dataroom-jobs.slice" /etc/systemd/system/

systemctl daemon-reload
systemctl restart clamav-daemon.socket clamav-daemon.service clamav-freshclam.service
for i in $(seq 60); do [ -S /run/clamav/clamd.ctl ] && break; sleep 1; done
stat -c '%a %U:%G %n' /run/clamav/clamd.ctl
systemctl is-active clamav-daemon clamav-freshclam
