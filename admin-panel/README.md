# Alzeena PBX admin panel

A small, dependency-free (Python 3.11+ stdlib) web panel to operate the
Alzeena Asterisk PBX from the browser. It complements — does not replace —
the Laravel CRM dashboard (agents/routes/call history live there).

## What it can do

- **Dashboard** — service states, Asterisk version, trunk registration,
  event-spool backlog, recording-notice check, certificate expiry, disk.
- **PBX operations** — reload dialplan/PJSIP/queues/manager, restart the
  bridge (or Asterisk), backup `/etc/asterisk` now, restore a backup,
  deploy a backend export bundle (`install.sh` + reload), view bridge /
  Asterisk logs.
- **Live status** — outbound registrations, queues, active channels,
  endpoints (`asterisk -rx` output via the wrapper).
- **Provision from backend DB** (optional, needs PyMySQL) — read `sip_agents`
  / `sip_routes` from the Laravel database, decrypt SIP passwords
  (Laravel `encrypted` cast, via the `openssl` CLI), regenerate agent
  endpoints + agent map + queue members (trunk sections preserved), preview
  the diff, then apply with backup + reload.
- **Files** — view installed configs in `/etc/asterisk/alzeena/` with
  secrets masked. **Audit log** — every panel action, timestamped.
  **Settings** — admin password, cert/config paths.

## Security model

- The panel process runs as unprivileged user `pbxadmin` and **never gets a
  shell**. All operations go through the root-owned allow-list wrapper
  `alzeena-pbxctl` (presets only, validated arguments, no free-form
  commands). Sudoers grants that one script, nothing else:

  ```
  pbxadmin ALL=(root) NOPASSWD: /usr/local/sbin/alzeena-pbxctl
  ```

- Passwords: PBKDF2-HMAC-SHA256 hashes, login rate-limiting, server-side
  sessions with idle timeout, CSRF on every POST, `Cache-Control: no-store`.
- It binds to loopback; expose it only via an HTTPS nginx reverse proxy
  (the VPS setup script creates one on port 8443).
- Provisioning writes files with the previous state backed up first.

## Install

Easiest: from the repo root on a fresh VPS —

```bash
sudo bash setup-vps.sh --domain demo.shakiljony.com
```

Manual install:

```bash
sudo useradd --system --home /var/lib/alzeena-pbx-admin --shell /usr/sbin/nologin pbxadmin
sudo usermod -aG asterisk pbxadmin
sudo install -d -m 0755 /opt/alzeena-pbx-admin
sudo install -m 0755 admin-panel/alzeena_admin.py admin-panel/admin_lib.py /opt/alzeena-pbx-admin/
python3 -m venv /opt/alzeena-pbx-admin/venv
sudo /opt/alzeena-pbx-admin/venv/bin/pip install -r admin-panel/requirements.txt
sudo install -d -m 0700 -o pbxadmin /var/lib/alzeena-pbx-admin
printf '%s' 'your-strong-password' | sudo env PANEL_DATA_DIR=/var/lib/alzeena-pbx-admin \
  /opt/alzeena-pbx-admin/venv/bin/python /opt/alzeena-pbx-admin/alzeena_admin.py set-password
sudo install -m 0755 admin-panel/alzeena-pbxctl.sh /usr/local/sbin/alzeena-pbxctl
echo 'pbxadmin ALL=(root) NOPASSWD: /usr/local/sbin/alzeena-pbxctl' \
  | sudo tee /etc/sudoers.d/alzeena-pbxctl && sudo chmod 0440 /etc/sudoers.d/alzeena-pbxctl
# render alzeena-pbx-admin.service (__PANEL_DIR__/__PYTHON__/__DATA_DIR__), enable it,
# and put an nginx TLS vhost (8443 -> 127.0.0.1:8090) in front. See ../docs/VPS_SETUP.md.
```

## One management path for generated files

Backend `telephony:export` and this panel's provisioning both write agent
endpoint files. Pick one as the source for those files (the panel's
provisioning preserves trunk sections either way). Mixing them can overwrite
each other's agent changes — the panel preview shows added/removed agents
before applying.

## Tests

```bash
cd admin-panel && python3 -m unittest test_admin -v
```
