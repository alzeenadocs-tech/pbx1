#!/usr/bin/env bash
# Alzeena PBX — one-shot VPS setup.
#
# Run as root from a checkout of this repository:
#   sudo bash setup-vps.sh --domain pbx.shakiljony.com
#
# What it does:
#   1. Installs Asterisk, nginx, certbot, python3 (+ panel venv/deps) and tools
#   2. Optionally obtains a LetsEncrypt certificate for the PBX hostname
#   3. Backs up any existing /etc/asterisk, installs the cleaned Alzeena
#      config snapshot, fixes external IPs + cert paths for THIS server
#   4. Creates the recording-notice announcement if missing
#   5. Installs the Alzeena bundle + bridge (the bundle's own install.sh)
#   6. Installs the admin panel (service + sudo allow-list wrapper + nginx TLS)
#   7. Configures UFW, enables services, verifies, prints a summary
#
# Options (env vars of the same name in UPPER_CASE also work):
#   --domain HOST          PBX hostname for WSS/TLS (e.g. pbx.shakiljony.com)
#   --public-ip IP         public IPv4 (default: auto-detect)
#   --provider-ip IP       restrict SIP 5060/udp to the provider's IP
#   --bridge-api-url URL   override bridge.json api_url  (default: keep snapshot)
#   --bridge-token TOKEN   override bridge.json token    (default: keep snapshot)
#   --notice-src FILE      audio file for the recording notice (mp3/wav)
#   --certbot-email MAIL   LetsEncrypt contact email
#   --panel-ssh-only       do not open the panel port in the firewall (SSH tunnel)
#   --panel-port PORT      external panel port (default 9443 with TLS;
#                          8443 is taken by CloudPanel on shared VPSs)
#   --with-backend-deps    also install PHP/MariaDB/composer for the Laravel app
#   --skip-certbot         skip certificate issuance
#   --skip-firewall        skip UFW rules
#   --skip-panel           skip the admin panel install
#   --help
#
# Re-running is safe: existing config is backed up first, panel password and
# firewall rules are kept.
set -euo pipefail

DOMAIN="${PBX_HOSTNAME:-}"
PUBLIC_IP="${VPS_PUBLIC_IP:-}"
PROVIDER_IP="${PROVIDER_IP:-}"
BRIDGE_API_URL="${BRIDGE_API_URL:-}"
BRIDGE_TOKEN="${BRIDGE_TOKEN:-}"
NOTICE_SRC="${NOTICE_SRC:-}"
CERTBOT_EMAIL="${CERTBOT_EMAIL:-}"
PANEL_PORT="${PANEL_PORT:-}"
WITH_BACKEND_DEPS=0
SKIP_CERTBOT=0
SKIP_FIREWALL=0
SKIP_PANEL=0
PANEL_SSH_ONLY=0

usage() { sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
    case "$1" in
        --domain) DOMAIN="$2"; shift 2 ;;
        --public-ip) PUBLIC_IP="$2"; shift 2 ;;
        --provider-ip) PROVIDER_IP="$2"; shift 2 ;;
        --bridge-api-url) BRIDGE_API_URL="$2"; shift 2 ;;
        --bridge-token) BRIDGE_TOKEN="$2"; shift 2 ;;
        --notice-src) NOTICE_SRC="$2"; shift 2 ;;
        --certbot-email) CERTBOT_EMAIL="$2"; shift 2 ;;
        --panel-ssh-only) PANEL_SSH_ONLY=1; shift ;;
        --panel-port) PANEL_PORT="$2"; shift 2 ;;
        --with-backend-deps) WITH_BACKEND_DEPS=1; shift ;;
        --skip-certbot) SKIP_CERTBOT=1; shift ;;
        --skip-firewall) SKIP_FIREWALL=1; shift ;;
        --skip-panel) SKIP_PANEL=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

log()  { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run as root: sudo bash setup-vps.sh --domain pbx.shakiljony.com"
command -v apt-get >/dev/null || fail "this script targets Debian/Ubuntu (apt-get not found)"
SRC_DIR=$(cd "$(dirname "$0")" && pwd)
SNAP="$SRC_DIR/asterisk-backup-20261222-081404"
[ -d "$SNAP" ] || fail "config snapshot not found next to this script: $SNAP"
[ -f "$SRC_DIR/alzeena/install.sh" ] || fail "Alzeena bundle not found: $SRC_DIR/alzeena"
if [ "$SKIP_PANEL" = 0 ]; then
    [ -f "$SRC_DIR/admin-panel/alzeena_admin.py" ] || fail "admin panel not found: $SRC_DIR/admin-panel"
fi

# --------------------------------------------------------------------------
log "1/8 Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
PKGS="asterisk nginx certbot python3 python3-venv ufw fail2ban ffmpeg espeak-ng curl git sudo"
if [ "$WITH_BACKEND_DEPS" = 1 ]; then
    PKGS="$PKGS php-fpm php-mysql php-xml php-mbstring php-curl php-zip php-bcmath mariadb-server composer"
fi
apt-get install -y $PKGS

# --------------------------------------------------------------------------
log "2/8 Determining public IP / certificate"
if [ -z "$PUBLIC_IP" ]; then
    PUBLIC_IP=$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)
fi
if [ -z "$PUBLIC_IP" ]; then
    PUBLIC_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
fi
[[ "$PUBLIC_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] \
    || fail "could not determine a public IPv4 — pass --public-ip"
log "public IP: $PUBLIC_IP"

CERT_PATH=""
if [ -n "$DOMAIN" ] && [ "$SKIP_CERTBOT" = 0 ]; then
    if [ ! -f "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]; then
        systemctl stop nginx 2>/dev/null || true
        cert_args=(certonly --standalone -d "$DOMAIN" --non-interactive --agree-tos)
        if [ -n "$CERTBOT_EMAIL" ]; then
            cert_args+=(-m "$CERTBOT_EMAIL")
        else
            cert_args+=(--register-unsafely-without-email)
        fi
        certbot "${cert_args[@]}" || warn "certbot failed — TLS paths in http.conf may not exist yet"
    fi
fi
if [ -n "$DOMAIN" ] && [ -f "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]; then
    CERT_PATH="/etc/letsencrypt/live/$DOMAIN/fullchain.pem"
fi

# --------------------------------------------------------------------------
log "3/8 Installing Asterisk configuration snapshot"
STAMP=$(date +%Y%m%d-%H%M%S)
if [ -d /etc/asterisk ]; then
    cp -a /etc/asterisk "/root/asterisk-pre-alzeena-$STAMP"
    log "previous /etc/asterisk backed up to /root/asterisk-pre-alzeena-$STAMP"
fi
mkdir -p /etc/asterisk
cp -a "$SNAP/." /etc/asterisk/

PUBLIC_IP="$PUBLIC_IP" DOMAIN="$DOMAIN" python3 - <<'PY'
import os, re
from pathlib import Path
ip, domain = os.environ["PUBLIC_IP"], os.environ.get("DOMAIN", "")
p = Path("/etc/asterisk/pjsip.conf")
t = p.read_text()
t = re.sub(r"(external_(?:signaling|media)_address\s*=).*", rf"\g<1>{ip}", t)
p.write_text(t)
if domain:
    h = Path("/etc/asterisk/http.conf")
    h.write_text(h.read_text().replace("pbx.alzeena.online", domain).replace("demo.shakiljony.com", domain).replace("pbx.shakiljony.com", domain))
print("rewrote external addresses to", ip, ("and cert domain to " + domain) if domain else "")
PY

# Asterisk runs as the `asterisk` user and cannot read Let's Encrypt's
# root-only (0600) privkey through the live/ symlink chain (TLS load fails,
# WSS on 8089 never comes up, browsers report WebSocket closed 1006).
# Publish asterisk-readable copies, point every TLS path at them, and keep
# the copies fresh with a certbot deploy hook.
if [ -n "$CERT_PATH" ] && [ -f "$CERT_PATH" ] && [ -f "$(dirname "$CERT_PATH")/privkey.pem" ]; then
    TLS_DIR=/etc/asterisk/tls
    install -d -m 0750 -o root -g asterisk "$TLS_DIR"
    install -m 0644 -o root -g asterisk "$CERT_PATH" "$TLS_DIR/pbx.fullchain.pem"
    install -m 0640 -o root -g asterisk "$(dirname "$CERT_PATH")/privkey.pem" "$TLS_DIR/pbx.key"
    for cfg in /etc/asterisk/http.conf /etc/asterisk/pjsip.conf \
               /etc/asterisk/pjsip-generated.conf /etc/asterisk/ks-incoming.conf \
               /etc/asterisk/alzeena/pjsip.conf; do
        [ -f "$cfg" ] || continue
        sed -i -E 's#/etc/letsencrypt/live/[^/]+/fullchain\.pem#/etc/asterisk/tls/pbx.fullchain.pem#g; s#/etc/letsencrypt/live/[^/]+/privkey\.pem#/etc/asterisk/tls/pbx.key#g' "$cfg"
    done
    mkdir -p /etc/letsencrypt/renewal-hooks/deploy
    {
        echo '#!/usr/bin/env bash'
        echo 'set -euo pipefail'
        echo "DOMAIN=\"$DOMAIN\""
        echo 'LIVE="/etc/letsencrypt/live/$DOMAIN"'
        echo '[ -f "$LIVE/fullchain.pem" ] || exit 0'
        echo 'install -d -m 0750 -o root -g asterisk /etc/asterisk/tls'
        echo 'install -m 0644 -o root -g asterisk "$LIVE/fullchain.pem" /etc/asterisk/tls/pbx.fullchain.pem'
        echo 'install -m 0640 -o root -g asterisk "$LIVE/privkey.pem" /etc/asterisk/tls/pbx.key'
    } > /etc/letsencrypt/renewal-hooks/deploy/asterisk-tls-copy.sh
    chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/asterisk-tls-copy.sh
    log "Asterisk TLS certs published to $TLS_DIR (renewal hook installed)"
fi

# --------------------------------------------------------------------------
log "4/8 Recording notice announcement"
NOTICE_DEST=/var/lib/asterisk/sounds/custom/alzeena-recording-notice.wav
NOTICE_NOTE="already present"
mkdir -p "$(dirname "$NOTICE_DEST")"
if [ -s "$NOTICE_DEST" ]; then
    :
elif [ -n "$NOTICE_SRC" ] && [ -f "$NOTICE_SRC" ]; then
    ffmpeg -y -v error -i "$NOTICE_SRC" -ar 8000 -ac 1 -acodec pcm_s16le "$NOTICE_DEST"
    NOTICE_NOTE="converted from $NOTICE_SRC"
elif command -v espeak-ng >/dev/null; then
    tmpwav=$(mktemp --suffix=.wav)
    espeak-ng -v bn -s 130 -w "$tmpwav" "কলটি মান নিয়ন্ত্রণের জন্য রেকর্ড করা হতে পারে।" 2>/dev/null \
        || espeak-ng -v en -s 135 -w "$tmpwav" "This call may be recorded for quality assurance." \
        || warn "text-to-speech failed"
    if [ -s "$tmpwav" ]; then
        ffmpeg -y -v error -i "$tmpwav" -ar 8000 -ac 1 -acodec pcm_s16le "$NOTICE_DEST"
        NOTICE_NOTE="generated with espeak-ng — LISTEN and replace with your approved recording if wording differs"
    fi
    rm -f "$tmpwav"
fi
if [ ! -s "$NOTICE_DEST" ]; then
    ffmpeg -y -v error -f lavfi -i "sine=frequency=880:duration=1" \
        -ar 8000 -ac 1 -acodec pcm_s16le "$NOTICE_DEST" || true
    NOTICE_NOTE="PLACEHOLDER BEEP generated — replace $NOTICE_DEST with a spoken recording notice before enabling call recording"
fi
chmod 0644 "$NOTICE_DEST" 2>/dev/null || true
log "notice: $NOTICE_NOTE"

# --------------------------------------------------------------------------
log "5/8 Installing Alzeena bundle + bridge"
WORK_BUNDLE=/root/alzeena
if [ -e "$WORK_BUNDLE" ]; then
    mv "$WORK_BUNDLE" "/root/alzeena-prev-$STAMP"
fi
cp -a "$SRC_DIR/alzeena" "$WORK_BUNDLE"
if [ -n "$BRIDGE_API_URL" ] || [ -n "$BRIDGE_TOKEN" ]; then
    BRIDGE_API_URL="$BRIDGE_API_URL" BRIDGE_TOKEN="$BRIDGE_TOKEN" python3 - <<'PY'
import json, os
from pathlib import Path
p = Path("/root/alzeena/bridge.json")
cfg = json.loads(p.read_text())
if os.environ.get("BRIDGE_API_URL"):
    cfg["api_url"] = os.environ["BRIDGE_API_URL"]
if os.environ.get("BRIDGE_TOKEN"):
    cfg["token"] = os.environ["BRIDGE_TOKEN"]
p.write_text(json.dumps(cfg, indent=2) + "\n")
print("bridge.json overrides applied")
PY
fi
bash "$WORK_BUNDLE/install.sh"

# --------------------------------------------------------------------------
PANEL_URL=""
if [ "$SKIP_PANEL" = 0 ]; then
    log "6/8 Installing admin panel"
    PANEL_DIR=/opt/alzeena-pbx-admin
    DATA_DIR=/var/lib/alzeena-pbx-admin
    id pbxadmin >/dev/null 2>&1 || \
        useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin pbxadmin
    usermod -aG asterisk pbxadmin || true
    install -d -m 0755 "$PANEL_DIR"
    install -m 0755 -o root -g root "$SRC_DIR/admin-panel/alzeena_admin.py" "$PANEL_DIR/"
    install -m 0644 -o root -g root "$SRC_DIR/admin-panel/admin_lib.py" "$PANEL_DIR/"
    install -m 0644 -o root -g root "$SRC_DIR/admin-panel/requirements.txt" "$PANEL_DIR/"
    if [ ! -x "$PANEL_DIR/venv/bin/python" ]; then
        python3 -m venv "$PANEL_DIR/venv"
    fi
    "$PANEL_DIR/venv/bin/pip" install -q --disable-pip-version-check \
        -r "$PANEL_DIR/requirements.txt" \
        || warn "PyMySQL install failed — panel works, DB provisioning will be unavailable"
    install -d -m 0700 -o pbxadmin -g pbxadmin "$DATA_DIR" "$DATA_DIR/staging"
    if ! grep -q '"password_hash": "[^"]' "$DATA_DIR/config.json" 2>/dev/null; then
        PANEL_PW=$(openssl rand -hex 12)
        printf '%s' "$PANEL_PW" | PANEL_DATA_DIR="$DATA_DIR" \
            "$PANEL_DIR/venv/bin/python" "$PANEL_DIR/alzeena_admin.py" set-password
        printf '%s\n' "$PANEL_PW" > /root/alzeena-pbx-admin-password.txt
        chmod 0600 /root/alzeena-pbx-admin-password.txt
        log "panel password written to /root/alzeena-pbx-admin-password.txt (0600)"
    fi
    CERT_PATH="$CERT_PATH" DATA_DIR="$DATA_DIR" python3 - <<'PY'
import json, os
from pathlib import Path
p = Path(os.environ["DATA_DIR"]) / "config.json"
cfg = json.loads(p.read_text()) if p.is_file() else {}
cfg["cert_path"] = os.environ.get("CERT_PATH", "")
p.write_text(json.dumps(cfg, indent=2))
p.chmod(0o600)
PY
    # config.json was written as root (0600); the panel runs as pbxadmin
    # and must be able to read it (otherwise: "password is not set").
    chown pbxadmin:pbxadmin "$DATA_DIR/config.json"
    install -m 0755 -o root -g root "$SRC_DIR/admin-panel/alzeena-pbxctl.sh" \
        /usr/local/sbin/alzeena-pbxctl
    printf 'pbxadmin ALL=(root) NOPASSWD: /usr/local/sbin/alzeena-pbxctl\n' \
        > /etc/sudoers.d/alzeena-pbxctl
    chmod 0440 /etc/sudoers.d/alzeena-pbxctl
    visudo -cf /etc/sudoers.d/alzeena-pbxctl >/dev/null \
        || { rm -f /etc/sudoers.d/alzeena-pbxctl; warn "sudoers validation failed — panel operations disabled until fixed"; }
    sed -e "s#__PANEL_DIR__#$PANEL_DIR#g" \
        -e "s#__PYTHON__#$PANEL_DIR/venv/bin/python#g" \
        -e "s#__DATA_DIR__#$DATA_DIR#g" \
        "$SRC_DIR/admin-panel/alzeena-pbx-admin.service" \
        > /etc/systemd/system/alzeena-pbx-admin.service

    if [ -n "$CERT_PATH" ]; then
        PANEL_SCHEME="https"
        PANEL_PORT_OUT="${PANEL_PORT:-9443}"
        PANEL_LISTEN="${PANEL_PORT_OUT} ssl"
    else
        PANEL_SCHEME="http"
        PANEL_PORT_OUT="${PANEL_PORT:-8091}"
        PANEL_LISTEN="$PANEL_PORT_OUT"
    fi
    {
        echo "server {"
        echo "    listen $PANEL_LISTEN;"
        if [ -n "$CERT_PATH" ]; then
            echo "    ssl_certificate $CERT_PATH;"
            echo "    ssl_certificate_key $(dirname "$CERT_PATH")/privkey.pem;"
        fi
        echo "    server_name ${DOMAIN:-$PUBLIC_IP};"
        echo "    client_max_body_size 2m;"
        echo "    location / {"
        echo "        proxy_pass http://127.0.0.1:8090;"
        echo "        proxy_set_header Host \$host;"
        echo "        proxy_set_header X-Real-IP \$remote_addr;"
        echo "        proxy_set_header X-Forwarded-Proto $PANEL_SCHEME;"
        echo "    }"
        echo "}"
    } > /etc/nginx/sites-available/alzeena-pbx-admin.conf
    # *.conf suffix: CloudPanel's nginx.conf includes sites-enabled/*.conf only
    # (stock Ubuntu includes sites-enabled/*, which matches *.conf too).
    rm -f /etc/nginx/sites-enabled/alzeena-pbx-admin
    ln -sf /etc/nginx/sites-available/alzeena-pbx-admin.conf \
        /etc/nginx/sites-enabled/alzeena-pbx-admin.conf
    nginx -t || warn "nginx config test failed — panel vhost not active"
    PANEL_URL="$PANEL_SCHEME://${DOMAIN:-$PUBLIC_IP}:$PANEL_PORT_OUT/"
else
    log "6/8 Admin panel skipped (--skip-panel)"
fi

# --------------------------------------------------------------------------
log "7/8 Firewall + services"
if [ "$SKIP_FIREWALL" = 0 ]; then
    ufw allow 22/tcp >/dev/null
    ufw allow 80/tcp >/dev/null
    ufw allow 443/tcp >/dev/null
    ufw allow 8089/tcp >/dev/null
    if [ "$SKIP_PANEL" = 0 ] && [ "$PANEL_SSH_ONLY" = 0 ]; then
        ufw allow "${PANEL_PORT_OUT}/tcp" >/dev/null
    fi
    if [ -n "$PROVIDER_IP" ]; then
        ufw allow proto udp from "$PROVIDER_IP" to any port 5060 >/dev/null
    else
        ufw allow proto udp from any to any port 5060 >/dev/null
        warn "SIP 5060/udp open to all — re-run with --provider-ip <provider-ip> to restrict it"
    fi
    ufw allow proto udp from any to any port 10000:20000 >/dev/null
    ufw --force enable >/dev/null
    log "ufw enabled"
else
    warn "firewall skipped — configure it yourself (see docs/VPS_SETUP.md)"
fi

systemctl daemon-reload || true
systemctl enable nginx >/dev/null 2>&1 || true
systemctl enable fail2ban >/dev/null 2>&1 || true
systemctl restart asterisk || warn "asterisk restart failed — check: journalctl -u asterisk"
sleep 2
systemctl enable alzeena-bridge >/dev/null 2>&1 || true
systemctl restart alzeena-bridge \
    || warn "bridge start failed — check: journalctl -u alzeena-bridge"
if [ "$SKIP_PANEL" = 0 ]; then
    systemctl enable alzeena-pbx-admin >/dev/null 2>&1 || true
    systemctl restart alzeena-pbx-admin \
        || warn "admin panel start failed — check: journalctl -u alzeena-pbx-admin"
    systemctl restart nginx >/dev/null 2>&1 || warn "nginx restart failed"
fi
if [ "$WITH_BACKEND_DEPS" = 1 ]; then
    for svc in php*-fpm mariadb mysql; do
        systemctl enable "$svc" >/dev/null 2>&1 || true
    done
fi

# --------------------------------------------------------------------------
log "8/8 Verification"
echo "--- trunk registrations ---"
asterisk -rx "pjsip show registrations" 2>/dev/null | head -n 15 || true
echo "--- bridge status ---"
systemctl is-active alzeena-bridge asterisk 2>/dev/null || true
echo "--- notice file ---"
ls -l /var/lib/asterisk/sounds/custom/alzeena-recording-notice.wav 2>/dev/null || echo "MISSING recording notice wav"

SUMMARY=/root/alzeena-setup-summary.txt
{
    echo "Alzeena PBX setup — $(date -Is)"
    echo "Public IP:        $PUBLIC_IP"
    echo "PBX hostname:     ${DOMAIN:-<not set — WSS/TLS needs --domain + cert>}"
    echo "Agent WSS URL:    wss://${DOMAIN:-$PUBLIC_IP}:8089/ws"
    [ -n "$PANEL_URL" ] && echo "Admin panel:      $PANEL_URL"
    [ -f /root/alzeena-pbx-admin-password.txt ] && \
        echo "Panel password:   /root/alzeena-pbx-admin-password.txt (not printed here)"
    echo "Recording notice: $NOTICE_NOTE"
    echo "Pre-setup config backup: /root/asterisk-pre-alzeena-$STAMP"
    echo ""
    echo "NEXT STEPS (backend, if not done yet):"
    echo "  1. Laravel env: TELEPHONY_ENABLED=true, TELEPHONY_WSS_URL=wss://<host>:8089/ws,"
    echo "     TELEPHONY_DOMAIN=<host>, TELEPHONY_PBX_TOKEN must match bridge.json token,"
    echo "     TELEPHONY_RECORDING_ROOT=/var/spool/asterisk/monitor/alzeena"
    echo "  2. In the CRM dashboard create provider/agents/routes, run telephony:export,"
    echo "     then deploy the bundle from the admin panel (PBX operations) or install.sh."
    echo "  3. Test one outgoing + one incoming call; check trunk shows Registered above."
    echo "  4. Rotate any snapshot secrets (tokens/passwords) on a schedule you control."
} | tee "$SUMMARY"

log "Done. Summary saved to $SUMMARY"
