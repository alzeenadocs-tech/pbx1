"""Core library for the Alzeena PBX admin panel.

Standard library only (PyMySQL is imported lazily, only for the optional
"provision from backend DB" feature). No shell is ever invoked with panel
input: operations go through the allow-listed root wrapper
`alzeena-pbxctl` with fixed argv arrays.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

LOCK = threading.Lock()
ALLOWED_FILES = [
    "pjsip.conf", "extensions.conf", "extensions-generated.conf", "queues.conf",
    "manager.conf", "agent-map.json", "bridge.json", "incoming.conf",
]
PBKDF2_ITERATIONS = 210_000


# --------------------------------------------------------------------------
# Paths / config
# --------------------------------------------------------------------------

def data_dir() -> Path:
    env = os.environ.get("PANEL_DATA_DIR")
    if env:
        path = Path(env)
    elif Path("/var/lib/alzeena-pbx-admin").is_dir():
        path = Path("/var/lib/alzeena-pbx-admin")
    else:
        path = Path(__file__).resolve().parent / "data"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def default_config() -> dict:
    return {
        "password_hash": "",
        "salt": "",
        "iterations": PBKDF2_ITERATIONS,
        "wrapper": "/usr/local/sbin/alzeena-pbxctl",
        "wrapper_sudo": True,
        "etc_path": "/etc/asterisk/alzeena",
        "spool_dir": "/var/spool/asterisk/alzeena-events",
        "notice_wav": "/var/lib/asterisk/sounds/custom/alzeena-recording-notice.wav",
        "cert_path": "",
        "db": {"host": "127.0.0.1", "port": 3306, "name": "", "user": "",
               "password": "", "app_key": "", "env_path": ""},
    }


def load_config() -> dict:
    cfg = default_config()
    path = data_dir() / "config.json"
    if path.is_file():
        try:
            stored = json.loads(path.read_text())
            for key, value in stored.items():
                if key == "db" and isinstance(value, dict):
                    cfg["db"].update(value)
                else:
                    cfg[key] = value
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    path = data_dir() / "config.json"
    tmp = path.with_suffix(".json.tmp")
    with LOCK:
        tmp.write_text(json.dumps(cfg, indent=2))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)


# --------------------------------------------------------------------------
# Passwords / sessions / audit
# --------------------------------------------------------------------------

def hash_password(password: str) -> tuple:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return salt.hex(), digest.hex()


def set_password(cfg: dict, password: str) -> None:
    salt, digest = hash_password(password)
    cfg["salt"], cfg["password_hash"] = salt, digest
    cfg["iterations"] = PBKDF2_ITERATIONS
    save_config(cfg)


def verify_password(cfg: dict, password: str) -> bool:
    if not cfg.get("password_hash") or not cfg.get("salt"):
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(cfg["salt"]),
        int(cfg.get("iterations") or PBKDF2_ITERATIONS))
    return hmac.compare_digest(digest.hex(), cfg["password_hash"])


def _sessions_path() -> Path:
    return data_dir() / "sessions.json"


def load_sessions() -> dict:
    path = _sessions_path()
    if path.is_file():
        try:
            return json.loads(path.read_text())
        except Exception:
            return {}
    return {}


def save_sessions(sessions: dict) -> None:
    path = _sessions_path()
    tmp = path.with_suffix(".json.tmp")
    with LOCK:
        tmp.write_text(json.dumps(sessions))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)


def audit(action: str, detail: str = "") -> None:
    path = data_dir() / "audit.log"
    try:
        with LOCK:
            if path.is_file() and path.stat().st_size > 1_000_000:
                path.replace(path.with_suffix(".log.1"))
            with path.open("a") as fh:
                fh.write(json.dumps({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "action": action, "detail": str(detail)[:500],
                }) + "\n")
    except OSError:
        pass


def audit_tail(lines: int = 100) -> list:
    path = data_dir() / "audit.log"
    if not path.is_file():
        return []
    rows = path.read_text(errors="replace").splitlines()[-lines:]
    out = []
    for row in rows:
        try:
            out.append(json.loads(row))
        except Exception:
            out.append({"raw": row})
    return out


# --------------------------------------------------------------------------
# Secret masking (for viewing config files in the browser)
# --------------------------------------------------------------------------

def mask_secrets(text: str) -> str:
    text = re.sub(r"(?im)^(\s*password\s*=).*$", r"\1***", text)
    text = re.sub(r"(?im)^(\s*secret\s*=).*$", r"\1***", text)
    text = re.sub(r'(?i)("(?:token|ami_secret|password)"\s*:\s*")[^"]*(")',
                  r"\1***\2", text)
    return text


# --------------------------------------------------------------------------
# Root wrapper execution (allow-listed presets only, argv arrays, no shell)
# --------------------------------------------------------------------------

class WrapperError(RuntimeError):
    pass


def run_wrapper(cfg: dict, preset: str, args=(), timeout: int = 180):
    """Run one preset of alzeena-pbxctl. Returns (exit_code, combined_output)."""
    argv = []
    if cfg.get("wrapper_sudo", True):
        argv.append("/usr/bin/sudo")
        argv.append("-n")
    argv.append(cfg.get("wrapper") or "/usr/local/sbin/alzeena-pbxctl")
    argv.append(preset)
    argv.extend(str(a) for a in args)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout)
    except FileNotFoundError as exc:
        raise WrapperError(
            f"wrapper not found: {argv[-2] if len(argv) > 1 else argv}") from exc
    except subprocess.TimeoutExpired as exc:
        raise WrapperError(f"wrapper timed out after {timeout}s") from exc
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out[-200_000:]


# --------------------------------------------------------------------------
# Installed-file helpers
# --------------------------------------------------------------------------

def installed_files(etc_path: str) -> list:
    root = Path(etc_path)
    result = []
    for name in ALLOWED_FILES:
        f = root / name
        if f.is_file():
            st = f.stat()
            result.append({"name": name, "size": st.st_size,
                           "mtime": time.strftime("%Y-%m-%d %H:%M",
                                                   time.localtime(st.st_mtime))})
    return result


def read_installed(etc_path: str, name: str) -> str:
    if name not in ALLOWED_FILES:
        raise ValueError("file not allowed")
    return (Path(etc_path) / name).read_text(errors="replace")


def spool_count(spool_dir: str):
    root = Path(spool_dir)
    if not root.is_dir():
        return None
    return len(list(root.glob("*.json")))


# --------------------------------------------------------------------------
# PJSIP / dialplan generation (mirrors backend ExportTelephony, simplified)
# --------------------------------------------------------------------------

def agent_sections(agents: list) -> str:
    """agents: dicts with sip_username, extension, password (plaintext)."""
    text = ""
    for a in agents:
        u = a["sip_username"]
        text += (
            f"\n[{u}]\ntype=endpoint\ntransport=transport-wss\ncontext=az-agents\n"
            f"disallow=all\nallow=opus,ulaw,alaw\nauth={u}-auth\naors={u}\n"
            f"webrtc=yes\ndtls_auto_generate_cert=yes\nmedia_use_received_transport=yes\n"
            f"rtp_symmetric=yes\nforce_rport=yes\nrewrite_contact=yes\ndirect_media=no\n"
            f"allow_transfer=no\nset_var=CC_AGENT={a['extension']}\n"
            f"\n[{u}-auth]\ntype=auth\nauth_type=userpass\nusername={u}\n"
            f"password={a['password']}\n"
            f"\n[{u}]\ntype=aor\nmax_contacts=1\nremove_existing=no\n"
            f"qualify_frequency=30\n"
        )
    return text


def parse_sections(text: str):
    """Return (preamble, [(section_name, [lines...]), ...]) preserving order."""
    preamble, sections, current = [], [], None
    for line in text.splitlines(keepends=True):
        m = re.match(r"\[([^\]]+)\]", line)
        if m:
            current = (m.group(1), [line])
            sections.append(current)
        elif current is None:
            preamble.append(line)
        else:
            current[1].append(line)
    return "".join(preamble), sections


def strip_agent_sections(text: str, usernames) -> str:
    drop = set()
    for u in usernames:
        drop.add(u)
        drop.add(u + "-auth")
    preamble, sections = parse_sections(text)
    out = [preamble]
    for name, lines in sections:
        if name not in drop:
            out.extend(lines)
    return "".join(out)


def build_pjsip(installed: str, agents: list, previous_usernames) -> str:
    names = set(previous_usernames or []) | {a["sip_username"] for a in agents}
    stripped = strip_agent_sections(installed, names)
    return stripped.rstrip() + "\n" + agent_sections(agents)


def build_extensions_generated(installed: str, agents: list) -> str:
    marker = "[az-agent-endpoints]"
    idx = installed.find(marker)
    if idx < 0:
        raise ValueError("installed extensions-generated.conf has no "
                         "[az-agent-endpoints] section; refusing to overwrite")
    head = installed[:idx].rstrip() + "\n\n"
    body = marker + "\n"
    for a in agents:
        body += (f"exten => {a['extension']},1,Set(CC_ENDPOINT={a['sip_username']})\n"
                 f" same => n,Return()\n")
    return head + body


def build_agent_map(agents: list) -> str:
    mapping = {a["sip_username"]: a["extension"] for a in agents}
    return json.dumps(mapping, indent=4) + "\n"


def build_queues(routes: list, agents_by_id: dict) -> str:
    """routes: DB rows; agents_by_id: id -> agent dict (incl. flags)."""
    text = "; Generated by admin panel (provision from backend DB)\n"
    for route in routes:
        if route.get("mode") != "queue":
            continue
        text += (f"\n[az-{route['id']}]\nstrategy=rrmemory\ntimeout=15\nretry=2\n"
                 f"ringinuse=no\njoinempty=no\nleavewhenempty=yes\nmaxlen=20\n")
        for agent_id in route.get("agent_ids") or []:
            a = agents_by_id.get(agent_id)
            if not a or not a.get("active") or not a.get("can_receive"):
                continue
            text += (f"member => Local/{a['extension']}@az-member/n,0,"
                     f"Agent {a['extension']},PJSIP/{a['sip_username']}\n")
    return text


def preview_diff(installed_map: dict, db_agents_active: list) -> dict:
    new_names = {a["sip_username"] for a in db_agents_active}
    old_names = set((installed_map or {}).keys())
    return {
        "added": sorted(new_names - old_names),
        "removed": sorted(old_names - new_names),
        "kept": len(new_names & old_names),
    }


def build_provision_files(db_agents, db_routes, installed_pjsip,
                          installed_extgen, installed_map, app_key):
    """Returns (files_dict, report). Agents with undecryptable passwords are
    skipped and reported by username (passwords are never put in reports)."""
    active = [a for a in db_agents if a.get("active")]
    agents, warnings = [], []
    for a in active:
        try:
            plain = laravel_decrypt(a.get("password") or "", app_key)
        except ValueError:
            plain = None
        if plain is None:
            warnings.append(a.get("sip_username") or "?")
            continue
        agents.append({"sip_username": a["sip_username"],
                       "extension": a["extension"], "password": plain})
    agents_by_id = {}
    for a in db_agents:
        agents_by_id[a["id"]] = {
            "extension": a["extension"], "sip_username": a["sip_username"],
            "active": bool(a.get("active")),
            "can_receive": bool(a.get("can_receive")),
        }
    files = {
        "pjsip.conf": build_pjsip(installed_pjsip, agents,
                                  (installed_map or {}).keys()),
        "extensions-generated.conf": build_extensions_generated(
            installed_extgen, agents),
        "agent-map.json": build_agent_map(agents),
        "queues.conf": build_queues(db_routes, agents_by_id),
    }
    report = preview_diff(installed_map or {}, agents)
    report["warnings"] = warnings
    report["agent_count"] = len(agents)
    return files, report


# --------------------------------------------------------------------------
# Laravel encrypted-cast decryption (AES-256-CBC via the openssl CLI)
# --------------------------------------------------------------------------

def _laravel_key(app_key: str) -> bytes:
    raw = app_key.encode()
    if app_key.startswith("base64:"):
        raw = base64.b64decode(app_key[len("base64:"):])
    if len(raw) != 32:
        raw = hashlib.sha256(raw).digest()
    return raw


def laravel_decrypt(payload_b64: str, app_key: str):
    """Decrypt a Laravel `encrypted` cast value. Returns plaintext or None.
    Raises ValueError on MAC mismatch / malformed payload."""
    if not payload_b64 or not app_key:
        return None
    try:
        data = json.loads(base64.b64decode(payload_b64))
        iv_b64, value_b64, mac = data["iv"], data["value"], data["mac"]
    except Exception as exc:
        raise ValueError("malformed encrypted payload") from exc
    key = _laravel_key(app_key)
    expected = hmac.new(key, (iv_b64 + value_b64).encode(),
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, mac):
        raise ValueError("MAC mismatch")
    proc = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-K", key.hex(),
         "-iv", base64.b64decode(iv_b64).hex()],
        input=base64.b64decode(value_b64), capture_output=True)
    if proc.returncode != 0:
        raise ValueError("openssl decrypt failed")
    return proc.stdout.decode()


def resolve_app_key(cfg: dict) -> str:
    db = cfg.get("db") or {}
    if db.get("app_key"):
        return db["app_key"]
    env_path = db.get("env_path") or ""
    if env_path and Path(env_path).is_file():
        for line in Path(env_path).read_text(errors="replace").splitlines():
            if line.startswith("APP_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


# --------------------------------------------------------------------------
# Optional: read agents/routes from the Laravel backend database (read-only)
# --------------------------------------------------------------------------

def fetch_backend_db(cfg: dict):
    """Returns (agents, routes). Requires PyMySQL; raises RuntimeError with a
    readable message on any configuration/connection problem."""
    try:
        import pymysql  # noqa: F401  (optional dependency)
    except ImportError as exc:
        raise RuntimeError(
            "PyMySQL is not installed on this server (panel venv). "
            "Provisioning from the backend DB is unavailable; "
            "ops/deploy features still work.") from exc
    db = cfg.get("db") or {}
    if not db.get("name") or not db.get("user"):
        raise RuntimeError("backend DB is not configured in panel settings")
    conn = pymysql.connect(
        host=db.get("host") or "127.0.0.1", port=int(db.get("port") or 3306),
        user=db["user"], password=db.get("password") or "",
        database=db["name"], connect_timeout=5, cursorclass=pymysql.cursors.DictCursor)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, extension, sip_username, password, active, "
                "can_receive FROM sip_agents ORDER BY id")
            agents = cur.fetchall()
            cur.execute(
                "SELECT id, did, mode, agent_ids, timeout, enabled "
                "FROM sip_routes ORDER BY id")
            routes = cur.fetchall()
    finally:
        conn.close()
    for route in routes:
        raw = route.get("agent_ids")
        if isinstance(raw, str):
            try:
                route["agent_ids"] = json.loads(raw)
            except Exception:
                route["agent_ids"] = []
        elif raw is None:
            route["agent_ids"] = []
    for agent in agents:
        agent["active"] = bool(agent["active"])
        agent["can_receive"] = bool(agent["can_receive"])
    return agents, routes
