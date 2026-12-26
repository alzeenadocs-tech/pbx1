#!/usr/bin/env bash
# Installs the files written by `php artisan telephony:export` on the live Rong PBX.
#   bash install.sh [folder]            check and show the differences, change nothing
#   bash install.sh --apply [folder]    the same checks, then back up and install
# Default folder: /root/telephony-rong. Never reloads Asterisk by itself.
# ks-trunk also carries another application's calls, so a change to any ks-* section is
# refused unless ALLOW_TRUNK_CHANGE=1 is set.
set -euo pipefail

ETC=${ETC:-/etc/asterisk}
BACKUP_ROOT=${BACKUP_ROOT:-/root}
APPLY=0
if [ "${1:-}" = --apply ]; then APPLY=1; shift; fi
SRC=${1:-/root/telephony-rong}
fail() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "run as root"
for f in pjsip-generated.conf extensions-agents.conf agent-map.json; do
    [ -s "$SRC/$f" ] || fail "$SRC/$f is missing or empty"
done
[ -f "$ETC/rong-bridge.json" ] || fail "$ETC/rong-bridge.json not found"

# Prints the one installed file with this name; another application's folder is ignored.
locate() {
    local found
    found=$(find "$ETC" -path "$ETC/alzeena" -prune -o -type f -name "$1" -print)
    [ -n "$found" ] || fail "$1 not found under $ETC"
    [ "$(printf '%s\n' "$found" | wc -l)" = 1 ] || fail "more than one $1 under $ETC: $found"
    printf '%s\n' "$found"
}
PJSIP=$(locate pjsip-generated.conf)
DIALPLAN=$(locate extensions-agents.conf)
MAP=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["agent_map"])' "$ETC/rong-bridge.json")
[ -f "$MAP" ] || fail "agent map $MAP not found"

NAMES=(pjsip-generated.conf extensions-agents.conf agent-map.json)
TARGETS=("$PJSIP" "$DIALPLAN" "$MAP")
if [ -s "$SRC/queues-generated.conf" ]; then
    QUEUES=$(locate queues-generated.conf)
    NAMES+=(queues-generated.conf)
    TARGETS+=("$QUEUES")
fi

python3 - "$ETC" "$SRC" "$PJSIP" "$MAP" "${ALLOW_TRUNK_CHANGE:-0}" <<'PY' || fail "checks failed, nothing was changed"
import json, re, sys
from pathlib import Path

etc, src, live_pjsip, live_map, allow_trunk = sys.argv[1:]
problems = []

def sections(path):
    result = []
    for line in Path(path).read_text().splitlines():
        line = line.split(';', 1)[0].strip()
        header = re.match(r'\[([^\]]+)\]', line)
        if header:
            result.append((header.group(1), []))
        elif line and result:
            result[-1][1].append(line)
    return result

def trunk(items):
    return sorted((name, sorted(lines)) for name, lines in items if name.startswith('ks-'))

def agents(mapping):
    return {name for user in mapping for name in (user, user + '-auth')}

def mask(line):
    return re.sub(r'^(password\s*=).*', r'\1***', line)

old, new = sections(live_pjsip), sections(Path(src) / 'pjsip-generated.conf')
old_map = json.loads(Path(live_map).read_text()) or {}
new_map = json.loads((Path(src) / 'agent-map.json').read_text()) or {}

if not new_map:
    problems.append('the export contains no active agent')
if 'ks-trunk' not in {name for name, _ in new}:
    problems.append('the export contains no [ks-trunk]')
if agents(new_map) != {name for name, _ in new if not name.startswith('ks-')}:
    problems.append('agent-map.json and pjsip-generated.conf do not belong to the same export')

if trunk(old) != trunk(new):
    print('Trunk differences (- live, + export):')
    flat = lambda items: {f'[{n}] {l}' for n, lines in trunk(items) for l in ['', *lines]}
    show = lambda sign, rows: [print(' ', sign, r.split('] ', 1)[0] + ']', mask(r.split('] ', 1)[1])) for r in sorted(rows)]
    show('-', flat(old) - flat(new))
    show('+', flat(new) - flat(old))
    if allow_trunk != '1':
        problems.append('the provider trunk would change, which affects every application on this PBX. '
                        'If that is intended, rerun with ALLOW_TRUNK_CHANGE=1')

unknown = sorted({name for name, _ in old if not name.startswith('ks-')} - agents(old_map))
if unknown:
    problems.append('sections added by hand would be lost: ' + ', '.join(unknown))

other = set()
for path in Path(etc).rglob('*.conf'):
    if path != Path(live_pjsip) and (path.name.startswith('pjsip') or path.parent.name == 'alzeena'):
        other |= {name for name, _ in sections(path)}
clash = sorted(agents(new_map) & other)
if clash:
    problems.append('names already used elsewhere on this PBX: ' + ', '.join(clash))

prefix = Path(src) / 'dial-prefix.txt'
live_prefix = json.loads((Path(etc) / 'rong-bridge.json').read_text()).get('dial_prefix')
if prefix.exists() and prefix.read_text().strip() != live_prefix:
    print(f'WARNING: dial prefix is {prefix.read_text().strip()} in the app but {live_prefix} in rong-bridge.json; this script does not change it.')

print('Agents added:  ', ', '.join(sorted(set(new_map) - set(old_map))) or '-')
print('Agents removed:', ', '.join(sorted(set(old_map) - set(new_map))) or '-')
for problem in problems:
    print('ERROR: ' + problem, file=sys.stderr)
sys.exit(1 if problems else 0)
PY

CHANGED=0
for i in "${!NAMES[@]}"; do
    cmp -s "${TARGETS[$i]}" "$SRC/${NAMES[$i]}" && continue
    CHANGED=1
    echo; echo "--- ${TARGETS[$i]}"
    { diff "${TARGETS[$i]}" "$SRC/${NAMES[$i]}" || true; } | sed -E 's/(password *=).*/\1***/'
done
if [ "$CHANGED" = 0 ]; then echo "Nothing to change."; exit 0; fi
if [ "$APPLY" = 0 ]; then
    echo; echo "Checks passed, nothing was changed. To install, run again with --apply"
    exit 0
fi

BACKUP=$BACKUP_ROOT/asterisk-backup-$(date +%Y%m%d-%H%M%S)
[ ! -e "$BACKUP" ] || fail "$BACKUP already exists; try again"
cp -a "$ETC" "$BACKUP"
for i in "${!NAMES[@]}"; do
    # Writing into the existing file keeps its owner and permissions.
    cat "$SRC/${NAMES[$i]}" > "${TARGETS[$i]}"
done

cat <<EOF

Installed. Backup: $BACKUP
Nothing is active yet. At a quiet moment:
  asterisk -rx "dialplan reload"
  asterisk -rx "pjsip reload"
To undo:
  rm -rf $ETC && cp -a $BACKUP $ETC     # then the same two reloads
EOF
