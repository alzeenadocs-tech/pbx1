# Alzeena PBX

Asterisk configuration and Python AGI bridge for the Alzeena call center.
This server previously shared a PBX with another tenant; that tenant has been
fully removed, so everything here is Alzeena-only.

## Layout

- `alzeena/` — the installable bundle: `alzeena.py` (AGI bridge + event
  worker + AMI status observer), dialplan (`extensions.conf`, generated map in
  `extensions-generated.conf`), PJSIP agent endpoints (`pjsip.conf`, agents
  2001-2017), queue `az-1`, `bridge.json`, `install.sh`, systemd unit.
- `asterisk-backup-20261222-081404/` — snapshot of the live `/etc/asterisk`,
  already cleaned to Alzeena-only (trunk `ks-trunk` points straight at
  `az-incoming`; capacity lock/group are Alzeena's own).
- `pbx-db.5IuUp0/` — Asterisk astdb (registrar) snapshot.
- `pbx-call-data.79Qc7E/` — CDR export (`Master.csv`).

## How calls flow

- Outgoing: agent (WebRTC) -> `az-agents` -> `AGI authorize` (backend checks
  permission, number validated as Bangladeshi mobile) -> capacity lock/group
  -> `Dial(PJSIP/<number>@ks-trunk)`.
- Incoming: KS trunk -> `az-incoming` -> `AGI route` (backend picks agents or
  queue `az-1`) -> `az-member` -> `Dial(PJSIP/az<ext>)`.
- `start`/`answer`/`end` events are spooled to disk by the AGI script and
  delivered to the backend (`POST events`) by the worker; the worker also
  posts AMI status (agent/trunk registration) every 30 seconds. All API calls
  are HMAC-SHA256 signed (`bridge.json` token).

বাংলায় ধারাবাহিক নির্দেশিকা: `docs/STEP_BY_STEP_GUIDE.md`।

## One-click setup (fresh VPS)

Clone this repo on the VPS, add the DNS A record for `pbx.shakiljony.com`
pointing at the VPS (Cloudflare proxy off), then as root:

```bash
sudo bash one-click-setup.sh
```

Defaults are baked in (domain `pbx.shakiljony.com`, panel port `9443`).
If the Laravel CRM backend (`demo.shakiljony.com`) lives on the same VPS,
the wrapper also runs `telephony:export`, deploys the generated bundle,
and enables the incoming DID route. Use `--skip-backend-sync` to skip that,
`--backend-path DIR` if the app lives elsewhere. All other
`setup-vps.sh` flags pass through.

## One-shot VPS setup

On a fresh Ubuntu/Debian VPS, from a checkout of this repo:

    sudo bash setup-vps.sh --domain pbx.shakiljony.com

Installs Asterisk + configs, recording notice, bridge, firewall and the
admin panel below. See `docs/VPS_SETUP.md` for options and manual steps.

## Admin panel

`admin-panel/` is a dependency-free Python web UI to operate the PBX
(health, deploy, reload, backup/restore, logs, live status, optional
provisioning from the backend DB). It runs as user `pbxadmin` behind an
nginx TLS vhost and performs operations only through the allow-listed
root wrapper `alzeena-pbxctl`. See `admin-panel/README.md`.

## Install / update

    sudo bash alzeena/install.sh   # backs up /etc/asterisk, adds #tryinclude lines, never reloads by itself

Then reload dialplan/pjsip/queues/manager and restart `alzeena-bridge` when
ready (see the script's final instructions).

## Note

- `pjsip-generated.conf` (live tree) now contains only the KS provider trunk.
- `http.conf` certificate paths use a placeholder Alzeena PBX hostname —
  point them at the real LetsEncrypt certificate on the server before
  enabling WSS agents (see the TODO comment in that file).
