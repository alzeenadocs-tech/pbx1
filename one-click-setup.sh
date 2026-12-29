#!/usr/bin/env bash
# Alzeena PBX — ONE-CLICK setup for a fresh VPS.
#
#   sudo bash one-click-setup.sh
#
# Defaults (override with flags/env):
#   --domain pbx.shakiljony.com   PBX hostname (WSS + admin panel)
#   --panel-port 9443             admin panel port (9443 avoids CloudPanel)
#   --backend-path DIR            Laravel CRM dir (auto-detected:
#                                 /home/alzeena/htdocs/demo.shakiljony.com)
#   --skip-backend-sync           skip CRM export/deploy sync
#   --provider-ip IP              restrict SIP 5060/udp to the provider
#   (any other setup-vps.sh flag is passed through)
#
# Prerequisite: DNS A record for the PBX hostname -> this VPS IP must
# already exist (Cloudflare proxy OFF / DNS only), or certbot will fail.
#
# What it does:
#   1. Runs setup-vps.sh (packages, certificate, Asterisk config, admin
#      panel, firewall). All field fixes are built in: panel port 9443,
#      .conf nginx vhost, panel config ownership, Asterisk-readable TLS
#      cert copies in /etc/asterisk/tls + certbot renewal hook.
#   2. If the CRM backend is on this VPS: telephony:export, deploy the
#      generated files (skipping the legacy cc-incoming splice), reload,
#      and enable the incoming route matching the provider DID.
#   3. Prints the panel URL and next steps.
set -euo pipefail

DOMAIN="${PBX_HOSTNAME:-pbx.shakiljony.com}"
PANEL_PORT_ARG=""
BACKEND_PATH="${BACKEND_PATH:-/home/alzeena/htdocs/demo.shakiljony.com}"
SKIP_BACKEND_SYNC=0
PASS=()

usage() { sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
    case "$1" in
        --domain) DOMAIN="$2"; shift 2 ;;
        --panel-port) PANEL_PORT_ARG="$2"; shift 2 ;;
        --backend-path) BACKEND_PATH="$2"; shift 2 ;;
        --skip-backend-sync) SKIP_BACKEND_SYNC=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) PASS+=("$1"); shift ;;
    esac
done

[ "$(id -u)" = 0 ] || { echo "ERROR: run as root: sudo bash one-click-setup.sh" >&2; exit 1; }
cd "$(dirname "$0")"
[ -f setup-vps.sh ] || { echo "ERROR: setup-vps.sh not found next to this script" >&2; exit 1; }

warn() { printf 'WARNING: %s\n' "$*" >&2; }

# --------------------------------------------------------------------------
SETUP_ARGS=(--domain "$DOMAIN")
[ -n "$PANEL_PORT_ARG" ] && SETUP_ARGS+=(--panel-port "$PANEL_PORT_ARG")
if [ ${#PASS[@]} -gt 0 ]; then SETUP_ARGS+=("${PASS[@]}"); fi

printf '\n==> Running PBX setup (domain: %s)\n' "$DOMAIN"
bash setup-vps.sh "${SETUP_ARGS[@]}"

# --------------------------------------------------------------------------
# Optional: sync telephony config from a co-located Laravel CRM backend.
SYNCED="skipped (backend not found on this VPS)"
if [ "$SKIP_BACKEND_SYNC" = 0 ] && [ -f "$BACKEND_PATH/artisan" ]; then
    OWNER=$(stat -c %U "$BACKEND_PATH")
    run_artisan() {
        if [ "$OWNER" != "root" ] && command -v runuser >/dev/null 2>&1; then
            (cd "$BACKEND_PATH" && runuser -u "$OWNER" -- php artisan "$@")
        else
            (cd "$BACKEND_PATH" && php artisan "$@")
        fi
    }
    printf '\n==> CRM backend found at %s — syncing telephony config...\n' "$BACKEND_PATH"
    STAGING="$BACKEND_PATH/storage/app/private/telephony-staging/alzeena"
    if run_artisan telephony:export && [ -f "$STAGING/bridge.json" ]; then
        cp -a /etc/asterisk "/root/asterisk-backup-oneclick-$(date +%Y%m%d-%H%M%S)"
        # NOTE: the export's own install.sh expects a [cc-incoming] context
        # (legacy shared-PBX splice) — copy only the generated files instead.
        install -m 0640 -o root -g asterisk \
            "$STAGING"/{pjsip.conf,extensions.conf,extensions-generated.conf,queues.conf,manager.conf,agent-map.json,bridge.json} \
            /etc/asterisk/alzeena/
        asterisk -rx "dialplan reload" >/dev/null
        asterisk -rx "pjsip reload" >/dev/null
        asterisk -rx "queue reload all" >/dev/null
        asterisk -rx "manager reload" >/dev/null
        systemctl restart alzeena-bridge
        SYNCED="deployed from backend export"
        printf '==> Backend config deployed.\n'
        # Enable the incoming route whose DID matches the provider username
        # (a disabled route or +880-prefixed DID here caused missed calls).
        DID=$(run_artisan tinker --execute='echo \App\Models\SipProvider::find(1)?->username;' | tr -d '\r' | tail -n 1)
        case "${DID:-}" in
            ''|*[!0-9+]*)
                warn "could not read provider username (got: '${DID:-}'), route not auto-enabled — enable it in the dashboard Routes tab" ;;
            *)
                run_artisan tinker --execute="\Illuminate\Support\Facades\DB::table(\"sip_routes\")->where(\"did\", \"$DID\")->update([\"enabled\" => 1]);" >/dev/null
                printf '==> Incoming route for DID %s enabled.\n' "$DID" ;;
        esac
    else
        warn "backend export failed or staging not found — PBX setup is done, run the export/deploy manually (see docs/STEP_BY_STEP_GUIDE.md)"
    fi
fi

# --------------------------------------------------------------------------
PANEL_PORT_OUT="${PANEL_PORT_ARG:-9443}"
cat <<EOF

==> ONE-CLICK SETUP DONE
PBX hostname : $DOMAIN
Agent WSS    : wss://$DOMAIN:8089/ws
Admin panel  : https://$DOMAIN:$PANEL_PORT_OUT/  (password: /root/alzeena-pbx-admin-password.txt)
Backend sync : $SYNCED
Details      : /root/alzeena-setup-summary.txt

Next:
  1. Agents log in to the CRM dashboard and click "Connect agent".
  2. Test one incoming call to the DID; check it rings an available agent.
  3. If an old PBX server still runs the same trunk account, stop its
     Asterisk so the provider registration binding stays on this server.
  4. Laravel env on the backend must have TELEPHONY_WSS_URL=wss://$DOMAIN:8089/ws
     and TELEPHONY_DOMAIN=$DOMAIN (plus config:clear after changing).
EOF
