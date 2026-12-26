#!/usr/bin/env bash
# Installs or updates the Alzeena bundle on a PBX that already runs another application.
# Run from the copied bundle folder:  sudo bash install.sh
# It backs up /etc/asterisk, adds #tryinclude lines and never reloads Asterisk by itself.
set -euo pipefail

ETC=/etc/asterisk
INCOMING_CONTEXT=${INCOMING_CONTEXT:-cc-incoming}
SRC=$(cd "$(dirname "$0")" && pwd)
fail() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run as root"
getent passwd asterisk >/dev/null && getent group asterisk >/dev/null || fail "user/group asterisk not found"
for f in pjsip extensions queues manager; do [ -f "$ETC/$f.conf" ] || fail "$ETC/$f.conf not found"; done
for f in pjsip.conf extensions.conf extensions-generated.conf incoming.conf queues.conf manager.conf agent-map.json bridge.json alzeena.py alzeena-bridge.service; do
    [ -f "$SRC/$f" ] || fail "$f is missing from the bundle"
done
[ "$SRC" != "$ETC/alzeena" ] || fail "copy the bundle somewhere else first, for example /root/alzeena"
grep -q "^\[$INCOMING_CONTEXT\]" "$ETC/extensions.conf" \
    || fail "[$INCOMING_CONTEXT] not found in extensions.conf; rerun with INCOMING_CONTEXT=<context of the existing trunk>"
for t in $(grep -hE '^transport=' "$SRC/pjsip.conf" | cut -d= -f2 | sort -u); do
    grep -rqsE "^\[$t\]" "$ETC" --include='*.conf' --exclude-dir=alzeena || fail "transport [$t] does not exist on this PBX"
done

AGI=$(sed -nE 's/^ *astagidir *=>? *([^ ;]+).*/\1/p' "$ETC/asterisk.conf" 2>/dev/null | tail -1)
AGI=${AGI:-/var/lib/asterisk/agi-bin}
[ -d "$AGI" ] || fail "AGI directory $AGI not found"

BACKUP=/root/asterisk-backup-$(date +%Y%m%d-%H%M%S)
cp -a "$ETC" "$BACKUP"
echo "Backup: $BACKUP"

# The files must be in place and readable before anything includes them.
install -d -m 0750 -o root -g asterisk "$ETC/alzeena"
for f in pjsip.conf extensions.conf extensions-generated.conf incoming.conf queues.conf manager.conf agent-map.json bridge.json; do
    install -m 0640 -o root -g asterisk "$SRC/$f" "$ETC/alzeena/$f"
done
install -m 0755 -o root -g root "$SRC/alzeena.py" "$AGI/alzeena.py"
install -d -m 0700 -o asterisk -g asterisk /var/spool/asterisk/alzeena-events
install -d -m 0750 -o asterisk -g asterisk /var/spool/asterisk/monitor/alzeena
if [ -d /etc/systemd/system ]; then
    sed "s#/var/lib/asterisk/agi-bin#$AGI#" "$SRC/alzeena-bridge.service" > /etc/systemd/system/alzeena-bridge.service
fi

for f in pjsip extensions queues manager; do
    # #tryinclude: a missing file can never stop the other application from loading.
    line="#tryinclude alzeena/$f.conf"
    grep -qxF "$line" "$ETC/$f.conf" || printf '\n%s\n' "$line" >> "$ETC/$f.conf"
done
grep -qxF '#tryinclude alzeena/incoming.conf' "$ETC/extensions.conf" \
    || sed -i "/^\[$INCOMING_CONTEXT\]/a #tryinclude alzeena/incoming.conf" "$ETC/extensions.conf"

cat <<EOF

Installed. Nothing is active yet. Review with:
  diff -r $BACKUP $ETC
Then, at a quiet moment:
  asterisk -rx "dialplan reload"
  asterisk -rx "pjsip reload"
  asterisk -rx "queue reload all"
  asterisk -rx "manager reload"
  systemctl daemon-reload && systemctl enable alzeena-bridge && systemctl restart alzeena-bridge
To undo:
  systemctl disable --now alzeena-bridge
  rm -rf $ETC && cp -a $BACKUP $ETC     # then the same four reloads
EOF
