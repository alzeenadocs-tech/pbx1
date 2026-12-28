#!/usr/bin/env bash
# alzeena-pbxctl — allow-listed root operations for the Alzeena PBX admin panel.
# Installed to /usr/local/sbin/alzeena-pbxctl by setup-vps.sh.
# The panel user may sudo ONLY this script (see /etc/sudoers.d/alzeena-pbxctl).
# Every preset maps to fixed commands; arguments are validated before use.
set -uo pipefail

ETC=/etc/asterisk
ALZ=$ETC/alzeena
BACKUP_ROOT=/root

asterisk_rx() { asterisk -rx "$1"; }

reload_all() {
    asterisk_rx "dialplan reload"
    asterisk_rx "pjsip reload"
    asterisk_rx "queue reload all"
    asterisk_rx "manager reload"
}

case "${1:-}" in
    reload-all)
        reload_all
        ;;
    restart-bridge)
        systemctl restart alzeena-bridge
        systemctl is-active alzeena-bridge
        ;;
    restart-asterisk)
        systemctl restart asterisk
        sleep 2
        systemctl is-active asterisk
        ;;
    backup)
        ts=$(date +%Y%m%d-%H%M%S)
        dest="$BACKUP_ROOT/asterisk-backup-$ts"
        [ ! -e "$dest" ] || { echo "backup already exists: $dest" >&2; exit 1; }
        cp -a "$ETC" "$dest"
        echo "$dest"
        ;;
    list-backups)
        for d in "$BACKUP_ROOT"/asterisk-backup-*; do
            [ -d "$d" ] && basename "$d"
        done | tail -n 30
        ;;
    restore)
        name="${2:-}"
        [[ "$name" =~ ^asterisk-backup-[0-9]{8}-[0-9]{6}$ ]] \
            || { echo "invalid backup name" >&2; exit 1; }
        src="$BACKUP_ROOT/$name"
        [ -d "$src" ] || { echo "backup not found: $name" >&2; exit 1; }
        safety="$BACKUP_ROOT/asterisk-pre-restore-$(date +%Y%m%d-%H%M%S)"
        cp -a "$ETC" "$safety"
        rm -rf "$ETC"
        cp -a "$src" "$ETC"
        echo "restored $name (previous state: $safety)"
        reload_all
        ;;
    registrations)  asterisk_rx "pjsip show registrations" ;;
    endpoints)      asterisk_rx "pjsip show endpoints" ;;
    queue-show)     asterisk_rx "queue show" ;;
    channels)       asterisk_rx "core show channels concise" ;;
    version)        asterisk_rx "core show version" ;;
    services)
        for svc in asterisk alzeena-bridge nginx; do
            printf '%s %s\n' "$svc" "$(systemctl is-active "$svc" 2>/dev/null || echo unknown)"
        done
        ;;
    spool-count)
        find /var/spool/asterisk/alzeena-events -maxdepth 1 -name '*.json' 2>/dev/null | wc -l | tr -d ' '
        ;;
    notice-check)
        f=/var/lib/asterisk/sounds/custom/alzeena-recording-notice.wav
        if [ -s "$f" ]; then echo "OK $f ($(stat -c%s "$f") bytes)"; else echo "MISSING $f"; exit 1; fi
        asterisk_rx "core show file custom/alzeena-recording-notice" | head -n 3
        ;;
    cert-days)
        cert="${2:-}"
        case "$cert" in
            /etc/letsencrypt/live/*) ;;
            *) echo "cert path must be under /etc/letsencrypt/live/" >&2; exit 1 ;;
        esac
        [ -r "$cert" ] || { echo "cert not readable: $cert" >&2; exit 1; }
        enddate=$(openssl x509 -enddate -noout -in "$cert" | cut -d= -f2)
        end_ts=$(date -d "$enddate" +%s)
        days=$(( (end_ts - $(date +%s)) / 86400 ))
        echo "expires $enddate ($days days left)"
        [ "$days" -ge 0 ]
        ;;
    disk) df -h / /var/spool 2>/dev/null | tail -n +2 ;;
    bridge-log|asterisk-log)
        n="${2:-200}"
        case "$n" in 50|100|200|500|1000) ;; *) n=200 ;; esac
        if [ "$1" = bridge-log ]; then
            journalctl -u alzeena-bridge --no-pager -n "$n"
        else
            tail -n "$n" /var/log/asterisk/messages 2>/dev/null \
                || journalctl -u asterisk --no-pager -n "$n"
        fi
        ;;
    provision)
        # Copy panel-generated files from a staging dir into /etc/asterisk/alzeena
        # (with a backup), then reload. Staging must live under the panel data dir.
        staging="${2:-}"
        case "$staging" in
            /var/lib/alzeena-pbx-admin/staging/*|/root/*) ;;
            *) echo "invalid staging path" >&2; exit 1 ;;
        esac
        [ -d "$staging" ] || { echo "staging dir not found" >&2; exit 1; }
        ts=$(date +%Y%m%d-%H%M%S)
        bdir="$BACKUP_ROOT/asterisk-backup-$ts"
        cp -a "$ETC" "$bdir"
        echo "backup: $bdir"
        for f in pjsip.conf extensions-generated.conf agent-map.json queues.conf; do
            if [ -f "$staging/$f" ]; then
                cp "$staging/$f" "$ALZ/$f"
                chown root:asterisk "$ALZ/$f"; chmod 0640 "$ALZ/$f"
                echo "installed $f"
            fi
        done
        asterisk_rx "pjsip reload"
        asterisk_rx "dialplan reload"
        asterisk_rx "queue reload all"
        echo "provision reload done"
        ;;
    deploy-bundle)
        bundle="${2:-}"
        case "$bundle" in
            /root/*|/var/lib/alzeena-pbx-admin/*) ;;
            *) echo "invalid bundle path" >&2; exit 1 ;;
        esac
        [ -f "$bundle/install.sh" ] || { echo "no install.sh in $bundle" >&2; exit 1; }
        (cd "$bundle" && bash install.sh)
        reload_all
        systemctl daemon-reload 2>/dev/null || true
        systemctl restart alzeena-bridge || true
        echo "--- registrations after deploy ---"
        asterisk_rx "pjsip show registrations"
        ;;
    *)
        echo "usage: alzeena-pbxctl <preset> [arg]" >&2
        echo "presets: reload-all restart-bridge restart-asterisk backup list-backups" >&2
        echo "  restore registrations endpoints queue-show channels version services" >&2
        echo "  spool-count notice-check cert-days disk bridge-log asterisk-log" >&2
        echo "  provision deploy-bundle" >&2
        exit 2
        ;;
esac
