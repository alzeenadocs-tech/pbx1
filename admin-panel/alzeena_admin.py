#!/usr/bin/env python3
"""Alzeena PBX admin panel — single-file, standard-library web UI.

Run behind TLS (nginx reverse proxy to 127.0.0.1:8090, or PANEL_TLS_CERT).
All PBX operations go through the allow-listed root wrapper
`/usr/local/sbin/alzeena-pbxctl` (see alzeena-pbxctl.sh); this process runs
as an unprivileged user and never gets a shell.

CLI:
  python3 alzeena_admin.py set-password   # read password from stdin, store hash
  python3 alzeena_admin.py serve          # start the web UI (default)
Environment:
  PANEL_DATA_DIR, PANEL_BIND (127.0.0.1), PANEL_PORT (8090),
  PANEL_TLS_CERT, PANEL_TLS_KEY (optional direct TLS)
"""
import html
import json
import os
import re
import secrets
import ssl
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import admin_lib as lib  # noqa: E402

SESSION_COOKIE = "pbxadmin_session"
CSRF_COOKIE = "pbxadmin_csrf"
IDLE_TIMEOUT = 1800
CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0f1419;color:#d6deeb;margin:0}
header{background:#16202b;padding:12px 20px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
header b{color:#fff;font-size:18px} nav a{color:#9fb4c8;text-decoration:none;margin-right:14px}
nav a:hover{color:#fff} .wrap{max-width:1100px;margin:20px auto;padding:0 16px}
.card{background:#16202b;border:1px solid #243140;border-radius:10px;padding:16px;margin:12px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px}
.grid .card{min-width:0}
.stat .n{font-size:26px;font-weight:700;color:#fff;overflow-wrap:anywhere}.stat .l{color:#8aa0b4;font-size:13px}
.ok{color:#4ade80}.warn{color:#facc15}.bad{color:#f87171}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #243140;padding:7px 8px;text-align:left;font-size:14px}
pre{background:#0b0f14;border:1px solid #243140;border-radius:8px;padding:12px;overflow:auto;max-height:420px;font-size:12.5px;white-space:pre-wrap}
button,input,select{background:#1d2a38;color:#d6deeb;border:1px solid #33475e;border-radius:7px;padding:8px 11px}
button{background:#24507a;cursor:pointer;font-weight:600}button:hover{background:#2e6499}
button.danger{background:#7a2424}input,select{min-width:220px}
label{display:block;margin:10px 0 4px;color:#8aa0b4;font-size:13px}
.err{background:#3d1717;border:1px solid #7a2424;border-radius:8px;padding:10px;margin:12px 0}
.notice{background:#17263a;border:1px solid #24507a;border-radius:8px;padding:10px;margin:12px 0}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:end}
form.inline{display:inline}
"""


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def page(title, body, active="", csrf=""):
    links = [("dashboard", "/"), ("ops", "/ops"), ("live", "/live"),
             ("provision", "/provision"), ("files", "/files"),
             ("audit", "/audit"), ("settings", "/settings")]
    nav = "".join(
        f'<a href="{href}"{" style=color:#fff;font-weight:700" if key == active else ""}>{label}</a>'
        for key, href, label in
        [(k, h, k.title()) for k, h in links])
    return ("<!doctype html><html><head><meta charset=utf-8>"
            f"<title>{esc(title)} — Alzeena PBX Admin</title>"
            f"<style>{CSS}</style></head><body><header>"
            "<b>Alzeena PBX Admin</b><nav>" + nav + "</nav>"
            + (f'<form method=post action=/logout style="margin-left:auto">'
               f'<input type=hidden name=csrf value="{esc(csrf)}">'
               f'<button>Sign out</button></form>' if csrf else "")
            + "</header>"
            f'<div class=wrap><h1 style="color:#fff">{esc(title)}</h1>{body}</div>'
            "</body></html>")


class Handler(BaseHTTPRequestHandler):
    server_version = "AlzeenaPBXAdmin/1.0"

    # ------------------------------------------------------------- helpers
    def log_message(self, fmt, *args):  # keep journals free of query strings
        sys.stderr.write("%s %s\n" % (self.address_string(), self.path.split("?")[0]))

    def cfg(self):
        return lib.load_config()

    def send_html(self, text, status=200, extra_headers=()):
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in extra_headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, path):
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", path)
        self.end_headers()

    def cookies(self):
        out = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                key, value = part.strip().split("=", 1)
                out[key] = value
        return out

    def cookie_header(self, name, value, max_age=IDLE_TIMEOUT * 4):
        flags = f"{name}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
        if self.headers.get("X-Forwarded-Proto") == "https" or \
                isinstance(self.connection, ssl.SSLSocket):
            flags += "; Secure"
        return flags

    def form(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode(errors="replace") if length else ""
        return {k: v[0] for k, v in parse_qs(raw).items()}

    # ------------------------------------------------------------- sessions
    def current_session(self):
        token = self.cookies().get(SESSION_COOKIE)
        if not token:
            return None, None
        sessions = lib.load_sessions()
        sess = sessions.get(token)
        if not sess:
            return None, None
        if time.time() - sess.get("seen", 0) > IDLE_TIMEOUT:
            sessions.pop(token, None)
            lib.save_sessions(sessions)
            return None, None
        sess["seen"] = time.time()
        lib.save_sessions(sessions)
        return token, sess

    def require_auth(self):
        token, sess = self.current_session()
        if not sess:
            self.redirect("/login")
            return None, None
        return token, sess

    def csrf_ok(self, sess, data) -> bool:
        expected = (sess or {}).get("csrf", "")
        return bool(expected) and hmac_compare(expected, data.get("csrf", ""))

    def csrf_field(self, sess):
        return f'<input type=hidden name=csrf value="{esc(sess["csrf"])}">'

    # ------------------------------------------------------------- login
    def attempts(self):
        path = lib.data_dir() / "login-attempts.json"
        if path.is_file():
            try:
                return json.loads(path.read_text())
            except Exception:
                return {}
        return {}

    def login_locked(self, ip) -> bool:
        rows = [t for t in self.attempts().get(ip, []) if time.time() - t < 600]
        return len(rows) >= 5

    def record_attempt(self, ip, ok):
        data = self.attempts()
        if ok:
            data.pop(ip, None)
        else:
            rows = [t for t in data.get(ip, []) if time.time() - t < 600]
            rows.append(time.time())
            data[ip] = rows
        path = lib.data_dir() / "login-attempts.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def show_login(self, error=""):
        token = self.cookies().get(CSRF_COOKIE)
        headers = []
        if not token:
            token = secrets.token_urlsafe(24)
            headers.append(("Set-Cookie", self.cookie_header(CSRF_COOKIE, token)))
        body = (
            (f'<div class=err>{esc(error)}</div>' if error else "")
            + '<div class=card><form method=post action=/login>'
            + f'<input type=hidden name=csrf value="{esc(token)}">'
            + '<label>Admin password</label>'
            + '<input type=password name=password required autocomplete=current-password>'
            + '<div style="margin-top:14px"><button>Sign in</button></div>'
            + "</form></div>")
        self.send_html(page("Sign in", body), extra_headers=headers)

    def do_login(self, data):
        ip = self.client_address[0]
        if not hmac_compare(self.cookies().get(CSRF_COOKIE, ""), data.get("csrf", "")) \
                or not data.get("csrf"):
            return self.show_login("Invalid request token. Reload the page.")
        if self.login_locked(ip):
            return self.show_login("Too many failed attempts. Wait a few minutes.")
        cfg = self.cfg()
        if not cfg.get("password_hash"):
            return self.show_login("Admin password is not set on this server.")
        if not lib.verify_password(cfg, data.get("password", "")):
            self.record_attempt(ip, False)
            lib.audit("login.failed", ip)
            return self.show_login("Wrong password.")
        self.record_attempt(ip, True)
        lib.audit("login.ok", ip)
        token = secrets.token_urlsafe(32)
        sessions = lib.load_sessions()
        sessions[token] = {"created": time.time(), "seen": time.time(),
                           "csrf": secrets.token_urlsafe(24)}
        lib.save_sessions(sessions)
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", self.cookie_header(SESSION_COOKIE, token))
        self.end_headers()

    # ------------------------------------------------------------- ops runner
    def run_op(self, preset, args=()):
        try:
            code, out = lib.run_wrapper(self.cfg(), preset, args)
        except lib.WrapperError as exc:
            return False, str(exc)
        lib.audit(f"op.{preset}", "args=" + " ".join(str(a) for a in args)[:200]
                  + f" exit={code}")
        return code == 0, out.strip()

    def op_result_html(self, title, ok, out):
        cls = "ok" if ok else "bad"
        return (f'<div class=card><h3 class={cls}>{esc(title)}</h3>'
                f'<pre>{esc(out or "(no output)")}</pre></div>')

    # ------------------------------------------------------------- pages
    def show_dashboard(self, sess):
        cfg = self.cfg()
        cards = []
        checks = []
        for preset, label in [("services", "Services"), ("version", "Asterisk"),
                              ("registrations", "Trunk registration"),
                              ("spool-count", "Queued events"),
                              ("notice-check", "Recording notice")]:
            ok, out = self.run_op(preset)
            checks.append((label, ok, out))
        disk_ok, disk_out = self.run_op("disk")
        cert_line = "not configured"
        if cfg.get("cert_path"):
            cert_ok, cert_out = self.run_op("cert-days", [cfg["cert_path"]])
            cert_line = cert_out.splitlines()[0] if cert_out else "unknown"
        for label, ok, out in checks:
            first = out.splitlines()[0] if out else "—"
            cards.append(
                f'<div class="card stat"><div class=n>{esc(first[:60])}</div>'
                f'<div class=l>{esc(label)} — <span class="{"ok" if ok else "bad"}">'
                f'{"OK" if ok else "check"}</span></div></div>')
        cards.append(f'<div class="card stat"><div class=n style="font-size:16px">{esc(cert_line)}</div>'
                     f'<div class=l>Certificate</div></div>')
        services_pre = "\n\n".join(f"== {label} ==\n{out}" for label, _, out in checks[:3])
        body = ('<div class=grid>' + "".join(cards) + "</div>"
                + '<div class=card><h3>Services detail</h3><pre>'
                + esc(services_pre) + "</pre>"
                + '<form class=inline method=post action=/ops>'
                + self.csrf_field(sess)
                + '<input type=hidden name=preset value=reload-all>'
                + '<button>Reload PBX (dialplan + PJSIP + queues + manager)</button></form> '
                + '<form class=inline method=post action=/ops>'
                + self.csrf_field(sess)
                + '<input type=hidden name=preset value=restart-bridge>'
                + "<button>Restart bridge worker</button></form></div>"
                + '<div class=card><h3>Disk</h3><pre>' + esc(disk_out) + "</pre></div>")
        self.send_html(page("Dashboard", body, "dashboard", sess["csrf"]))

    def show_ops(self, sess, result=""):
        _, backups_out = self.run_op("list-backups")
        options = "".join(
            f'<option value="{esc(name)}">{esc(name)}</option>'
            for name in backups_out.splitlines() if name.strip())
        cfg = self.cfg()
        body = result + f"""
<div class=card><h3>Reload / restart</h3><div class=row>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=reload-all><button>Reload all</button></form>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=restart-bridge><button>Restart bridge</button></form>
 <form method=post action=/ops onsubmit="return confirm('Restart Asterisk? Active calls will drop.')">{self.csrf_field(sess)}<input type=hidden name=preset value=restart-asterisk><button class=danger>Restart Asterisk</button></form>
</div></div>
<div class=card><h3>Backup / restore</h3><div class=row>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=backup><button>Backup /etc/asterisk now</button></form>
 <form method=post action=/ops onsubmit="return confirm('Restore this backup over /etc/asterisk?')">{self.csrf_field(sess)}<input type=hidden name=preset value=restore>
 <select name=arg1>{options or '<option value="">(no backups)</option>'}</select><button class=danger>Restore selected</button></form>
</div><p style="color:#8aa0b4">Backups are stored in <code>/root/asterisk-backup-*</code> by the wrapper.</p></div>
<div class=card><h3>Deploy a backend export bundle</h3>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=deploy-bundle>
 <label>Bundle folder on this server (must contain install.sh)</label>
 <input name=arg1 value="/root/alzeena">
 <button>Deploy bundle + reload</button></form>
 <p style="color:#8aa0b4">Runs the bundle's own install.sh, then reloads Asterisk and restarts the bridge.</p></div>
<div class=card><h3>Logs</h3><div class=row>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=bridge-log>
 <select name=arg1><option>50</option><option selected>200</option><option>500</option></select><button>Bridge log</button></form>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=asterisk-log>
 <select name=arg1><option>50</option><option selected>200</option><option>500</option></select><button>Asterisk log</button></form>
</div></div>
<div class=card><h3>Checks</h3><div class=row>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=spool-count><button>Event spool</button></form>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=notice-check><button>Recording notice</button></form>
 <form method=post action=/ops>{self.csrf_field(sess)}<input type=hidden name=preset value=cert-days><input name=arg1 value="{esc(cfg.get('cert_path', ''))}" placeholder="/etc/letsencrypt/live/.../fullchain.pem"><button>Cert days left</button></form>
</div></div>"""
        self.send_html(page("PBX operations", body, "ops", sess["csrf"]))

    def do_op(self, sess, data):
        preset = data.get("preset", "")
        allowed = {"reload-all", "restart-bridge", "restart-asterisk", "backup",
                   "restore", "deploy-bundle", "bridge-log", "asterisk-log",
                   "spool-count", "notice-check", "cert-days"}
        if preset not in allowed:
            return self.show_ops(sess, '<div class=err>Unknown operation.</div>')
        args = []
        if preset in ("restore", "deploy-bundle", "cert-days"):
            args = [data.get("arg1", "")]
        elif preset in ("bridge-log", "asterisk-log"):
            args = [data.get("arg1", "200")]
        ok, out = self.run_op(preset, args)
        title = ("Done: " if ok else "Failed: ") + preset
        self.show_ops(sess, self.op_result_html(title, ok, out))

    def show_live(self, sess):
        sections = []
        for preset, label in [("registrations", "Outbound registrations (trunk)"),
                              ("queue-show", "Queues"),
                              ("channels", "Active channels"),
                              ("endpoints", "PJSIP endpoints")]:
            ok, out = self.run_op(preset)
            sections.append(
                f'<div class=card><h3>{esc(label)} {"<span class=bad>(error)</span>" if not ok else ""}</h3>'
                f"<pre>{esc(out[:20000] or '(no output)')}</pre></div>")
        self.send_html(page("Live PBX status", "".join(sections), "live", sess["csrf"]))

    # ------------------------------------------------------------- provision
    def db_fields(self, cfg):
        db = cfg.get("db") or {}
        return f"""
<label>DB host</label><input name=db_host value="{esc(db.get('host', '127.0.0.1'))}">
<label>DB port</label><input name=db_port value="{esc(db.get('port', 3306))}">
<label>Database</label><input name=db_name value="{esc(db.get('name', ''))}">
<label>DB user</label><input name=db_user value="{esc(db.get('user', ''))}">
<label>DB password</label><input type=password name=db_password placeholder="(blank = keep saved)">
<label>Laravel APP_KEY</label><input type=password name=db_app_key placeholder="(blank = keep saved)">
<label>Backend .env path (reads APP_KEY if above blank)</label>
<input name=db_env_path value="{esc(db.get('env_path', ''))}" placeholder="/var/www/alzeena/.env">"""

    def save_db_settings(self, cfg, data):
        db = cfg.setdefault("db", {})
        for form_key, cfg_key in [("db_host", "host"), ("db_name", "name"),
                                  ("db_user", "user"), ("db_env_path", "env_path")]:
            if form_key in data:
                db[cfg_key] = data[form_key].strip()
        if data.get("db_port"):
            try:
                db["port"] = int(data["db_port"])
            except ValueError:
                pass
        if data.get("db_password"):
            db["password"] = data["db_password"]
        if data.get("db_app_key"):
            db["app_key"] = data["db_app_key"]
        lib.save_config(cfg)

    def provision_compute(self, cfg):
        """Returns (files, report) or raises RuntimeError/ValueError."""
        agents, routes = lib.fetch_backend_db(cfg)
        app_key = lib.resolve_app_key(cfg)
        if not app_key:
            raise RuntimeError("Laravel APP_KEY is not set (field or .env path)")
        etc = cfg.get("etc_path") or "/etc/asterisk/alzeena"
        installed_pjsip = lib.read_installed(etc, "pjsip.conf")
        installed_extgen = lib.read_installed(etc, "extensions-generated.conf")
        try:
            installed_map = json.loads(lib.read_installed(etc, "agent-map.json"))
        except Exception:
            installed_map = {}
        return lib.build_provision_files(agents, routes, installed_pjsip,
                                         installed_extgen, installed_map, app_key)

    def show_provision(self, sess, result=""):
        cfg = self.cfg()
        body = result + f"""
<div class=notice>Provisioning regenerates PBX agent endpoints, the agent map,
extensions map and queues <b>from the Laravel backend database</b>, then reloads
Asterisk. Trunk sections are preserved. This is an alternative to
<code>telephony:export</code> — use one path consistently for these files.</div>
<div class=card><h3>Backend database</h3>
<form method=post action=/provision>{self.csrf_field(sess)}
{self.db_fields(cfg)}
<div class=row style="margin-top:14px">
 <button name=action value=test>Save + test connection</button>
 <button name=action value=preview>Preview changes</button>
</div></form></div>
<div class=card><h3>Apply provisioning</h3>
<form method=post action=/provision onsubmit="return confirm('Rewrite PBX agent/queue files from the backend DB and reload?')">{self.csrf_field(sess)}
<input type=hidden name=action value=apply>
<label><input type=checkbox name=confirm value=1 required style="min-width:auto"> I understand this rewrites /etc/asterisk/alzeena agent files (backup is taken first)</label>
<div style="margin-top:10px"><button class=danger>Provision to Asterisk now</button></div>
</form></div>"""
        self.send_html(page("Provision from backend DB", body, "provision", sess["csrf"]))

    def do_provision(self, sess, data):
        cfg = self.cfg()
        self.save_db_settings(cfg, data)
        action = data.get("action", "test")
        if action == "test":
            try:
                agents, routes = lib.fetch_backend_db(cfg)
                out = (f"Connected. Agents in DB: {len(agents)} "
                       f"(active: {sum(1 for a in agents if a['active'])}), "
                       f"routes: {len(routes)}")
                lib.audit("provision.test", out[:200])
                return self.show_provision(
                    sess, self.op_result_html("Connection OK", True, out))
            except Exception as exc:
                lib.audit("provision.test_failed", str(exc)[:200])
                return self.show_provision(
                    sess, self.op_result_html("Connection failed", False, str(exc)))
        if action == "preview":
            try:
                _, report = self.provision_compute(cfg)
                rows = "".join(
                    f"<tr><td>{esc(k)}</td><td>{esc(', '.join(v) if isinstance(v, list) else v)}</td></tr>"
                    for k, v in report.items())
                out = (f'<div class=card><h3>Preview</h3><table>'
                       f'<tr><th>Item</th><th>Value</th></tr>{rows}</table>'
                       f'<p style="color:#8aa0b4">Warnings = agents skipped because '
                       f'their SIP password could not be decrypted (check APP_KEY). '
                       f'No passwords are shown.</p></div>')
                lib.audit("provision.preview", json.dumps(report)[:200])
                return self.show_provision(sess, out)
            except Exception as exc:
                return self.show_provision(
                    sess, self.op_result_html("Preview failed", False, str(exc)))
        if action == "apply":
            if data.get("confirm") != "1":
                return self.show_provision(
                    sess, '<div class=err>Please tick the confirmation box.</div>')
            try:
                files, report = self.provision_compute(cfg)
            except Exception as exc:
                return self.show_provision(
                    sess, self.op_result_html("Provisioning failed", False, str(exc)))
            staging = lib.data_dir() / "staging" / time.strftime("%Y%m%d%H%M%S")
            staging.mkdir(mode=0o700, parents=True, exist_ok=True)
            for name, content in files.items():
                target = staging / name
                target.write_text(content)
                os.chmod(target, 0o600)
            ok, out = self.run_op("provision", [str(staging)])
            lib.audit("provision.apply", json.dumps(report)[:200])
            return self.show_provision(
                sess, self.op_result_html(
                    "Provisioning done" if ok else "Provisioning failed", ok,
                    out + "\n\nReport: " + json.dumps(report, indent=2)))
        return self.show_provision(sess, '<div class=err>Unknown action.</div>')

    # ------------------------------------------------------------- files/settings/audit
    def show_files(self, sess, name=""):
        cfg = self.cfg()
        rows = ""
        for f in lib.installed_files(cfg.get("etc_path")):
            rows += (f'<tr><td><a style="color:#7db3e8" href="/files?name={esc(f["name"])}">'
                     f'{esc(f["name"])}</a></td><td>{f["size"]}</td><td>{esc(f["mtime"])}</td></tr>')
        body = f'<div class=card><table><tr><th>File</th><th>Bytes</th><th>Modified</th></tr>{rows}</table></div>'
        if name:
            try:
                content = lib.mask_secrets(lib.read_installed(cfg.get("etc_path"), name))
                body += (f'<div class=card><h3>{esc(name)} (secrets masked)</h3>'
                         f'<pre>{esc(content[:60000])}</pre></div>')
            except Exception as exc:
                body += f'<div class=err>{esc(exc)}</div>'
        self.send_html(page("Installed files", body, "files", sess["csrf"]))

    def show_audit(self, sess):
        rows = ""
        for entry in reversed(lib.audit_tail(200)):
            rows += ("<tr><td>" + esc(entry.get("ts", "")) + "</td><td>"
                     + esc(entry.get("action", entry.get("raw", ""))) + "</td><td>"
                     + esc(entry.get("detail", "")) + "</td></tr>")
        body = (f'<div class=card><table><tr><th>Time</th><th>Action</th>'
                f'<th>Detail</th></tr>{rows}</table></div>')
        self.send_html(page("Audit log", body, "audit", sess["csrf"]))

    def show_settings(self, sess, result=""):
        cfg = self.cfg()
        body = result + f"""
<div class=card><h3>Change admin password</h3>
<form method=post action=/settings>{self.csrf_field(sess)}
<input type=hidden name=action value=password>
<label>Current password</label><input type=password name=current required>
<label>New password (min. 10 chars)</label><input type=password name=new required>
<label>Repeat new password</label><input type=password name=confirm required>
<div style="margin-top:12px"><button>Change password</button></div></form></div>
<div class=card><h3>Paths</h3>
<form method=post action=/settings>{self.csrf_field(sess)}
<input type=hidden name=action value=paths>
<label>Certificate fullchain path (for expiry check)</label>
<input name=cert_path value="{esc(cfg.get('cert_path', ''))}" placeholder="/etc/letsencrypt/live/pbx.shakiljony.com/fullchain.pem">
<label>Installed config dir</label><input name=etc_path value="{esc(cfg.get('etc_path', ''))}">
<div style="margin-top:12px"><button>Save paths</button></div></form>
<p style="color:#8aa0b4">Wrapper: <code>{esc(cfg.get('wrapper', ''))}</code> (sudo: {'on' if cfg.get('wrapper_sudo') else 'off'})</p></div>"""
        self.send_html(page("Settings", body, "settings", sess["csrf"]))

    def do_settings(self, sess, data):
        cfg = self.cfg()
        if data.get("action") == "password":
            if not lib.verify_password(cfg, data.get("current", "")):
                return self.show_settings(sess, '<div class=err>Current password is wrong.</div>')
            new = data.get("new", "")
            if len(new) < 10 or new != data.get("confirm", ""):
                return self.show_settings(
                    sess, '<div class=err>New password must be 10+ chars and match.</div>')
            lib.set_password(cfg, new)
            lib.audit("settings.password_changed")
            return self.show_settings(sess, '<div class=notice>Password changed.</div>')
        if data.get("action") == "paths":
            cfg["cert_path"] = data.get("cert_path", "").strip()
            if data.get("etc_path", "").strip():
                cfg["etc_path"] = data["etc_path"].strip()
            lib.save_config(cfg)
            lib.audit("settings.paths_saved")
            return self.show_settings(sess, '<div class=notice>Saved.</div>')
        return self.show_settings(sess, '<div class=err>Unknown action.</div>')

    def do_logout(self, data):
        token, sess = self.current_session()
        if sess and self.csrf_ok(sess, data):
            sessions = lib.load_sessions()
            sessions.pop(token, None)
            lib.save_sessions(sessions)
            lib.audit("logout")
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/login")
        self.send_header("Set-Cookie", self.cookie_header(SESSION_COOKIE, "", 0))
        self.end_headers()

    # ------------------------------------------------------------- routing
    def do_GET(self):
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        if path == "/login":
            return self.show_login()
        token, sess = self.require_auth()
        if not sess:
            return
        if path == "/":
            return self.show_dashboard(sess)
        if path == "/ops":
            return self.show_ops(sess)
        if path == "/live":
            return self.show_live(sess)
        if path == "/provision":
            return self.show_provision(sess)
        if path == "/files":
            return self.show_files(sess, (query.get("name") or [""])[0])
        if path == "/audit":
            return self.show_audit(sess)
        if path == "/settings":
            return self.show_settings(sess)
        self.send_html(page("Not found", '<div class=err>404</div>', csrf=sess["csrf"]),
                       HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        data = self.form()
        if path == "/login":
            return self.do_login(data)
        token, sess = self.require_auth()
        if not sess:
            return
        if not self.csrf_ok(sess, data):
            return self.send_html(
                page("Forbidden", '<div class=err>Invalid CSRF token. Reload and retry.</div>', csrf=sess["csrf"]),
                HTTPStatus.FORBIDDEN)
        if path == "/logout":
            return self.do_logout(data)
        if path == "/ops":
            return self.do_op(sess, data)
        if path == "/provision":
            return self.do_provision(sess, data)
        if path == "/settings":
            return self.do_settings(sess, data)
        self.send_html(page("Not found", '<div class=err>404</div>', csrf=sess["csrf"]),
                       HTTPStatus.NOT_FOUND)


def hmac_compare(a: str, b: str) -> bool:
    import hmac as _hmac
    return bool(a) and bool(b) and _hmac.compare_digest(a, b)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "set-password":
        password = sys.stdin.readline().rstrip("\n")
        if len(password) < 10:
            sys.stderr.write("password too short (min 10 chars)\n")
            raise SystemExit(1)
        lib.set_password(lib.load_config(), password)
        print("admin password stored")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "hash-password":
        password = sys.stdin.readline().rstrip("\n")
        salt, digest = lib.hash_password(password)
        print(json.dumps({"salt": salt, "hash": digest}))
        return
    host = os.environ.get("PANEL_BIND", "127.0.0.1")
    port = int(os.environ.get("PANEL_PORT", "8090"))
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    cert, key = os.environ.get("PANEL_TLS_CERT"), os.environ.get("PANEL_TLS_KEY")
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    print(f"Alzeena PBX admin listening on {host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
