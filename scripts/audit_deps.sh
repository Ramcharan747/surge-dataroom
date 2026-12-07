#!/usr/bin/env bash
# Weekly dependency and supply-chain audit for the data room. Read-only: it installs nothing into the app,
# changes no package, and touches no database. See docs/SBOM.md ("Weekly audit") for how to read the output.
#
# Usage:
#   scripts/audit_deps.sh                      # on the server, from the repo root (/srv/dataroom)
#   VDR_SSH=<user>@<your-server> scripts/audit_deps.sh  # from a laptop checkout: server facts are read over ssh
#
# Environment:
#   VDR_SSH     ssh host of the server; empty means "this machine is the server"
#   VDR_VENV    the live venv (default /srv/dataroom/backend/.venv)
#   AUDIT_TOOLS where pip-audit is kept if it is not on PATH (default ~/.cache/vdr-audit-tools)
#   AUDIT_OUT   folder for the raw outputs (default a new folder under ${TMPDIR:-/tmp})
#
# Exit status: 0 nothing found, 1 findings to read, 2 a check could not run.
set -uo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
VENV=${VDR_VENV:-/srv/dataroom/backend/.venv}
TOOLS=${AUDIT_TOOLS:-$HOME/.cache/vdr-audit-tools}
OUT=${AUDIT_OUT:-$(mktemp -d "${TMPDIR:-/tmp}/vdr-audit.XXXXXX")}
mkdir -p "$OUT"
FOUND=0; BROKEN=0
say() { printf '\n== %s\n' "$*"; }
srv() { if [ -n "${VDR_SSH:-}" ]; then ssh -o BatchMode=yes "$VDR_SSH" "$@"; else bash -c "$*"; fi; }

# pip-audit: use the one on PATH, else a private copy in $TOOLS (never the app's venv).
PIP_AUDIT=$(command -v pip-audit || true)
if [ -z "$PIP_AUDIT" ]; then
  if [ ! -x "$TOOLS/bin/pip-audit" ]; then
    python3 -m venv "$TOOLS" && "$TOOLS/bin/pip" install -q --disable-pip-version-check pip-audit==2.10.1 \
      || { echo "cannot set up pip-audit in $TOOLS"; BROKEN=1; }
  fi
  PIP_AUDIT=$TOOLS/bin/pip-audit
fi

audit_py() {  # $1 label, $2 pinned requirements file
  local f="$OUT/$1.req"
  grep -E '^[A-Za-z0-9]' "$2" | sed 's/+cpu//; s/ *;.*//' > "$f"
  "$PIP_AUDIT" -r "$f" --no-deps --disable-pip -s osv --aliases on --desc off > "$OUT/$1.txt" 2> "$OUT/$1.err"
  case $? in
    0) echo "$1: no known vulnerabilities" ;;
    1) echo "$1: FINDINGS"; sed -n '1,40p' "$OUT/$1.txt"; FOUND=1 ;;
    *) echo "$1: pip-audit failed, see $OUT/$1.err"; BROKEN=1 ;;
  esac
}

say "Python, pinned requirement files"
for r in requirements requirements-mark requirements-ocr; do
  [ -f "$ROOT/backend/$r.txt" ] && audit_py "$r" "$ROOT/backend/$r.txt"
done

say "Python, what is really installed in the live venv ($VENV)"
if srv "$VENV/bin/pip freeze --all" > "$OUT/live-venv.freeze" 2> "$OUT/live-venv.err"; then
  audit_py live-venv "$OUT/live-venv.freeze"
  # Drift: installed versions that differ from the pins (a deploy that did not finish, or a hand install).
  python3 - "$OUT/live-venv.freeze" "$ROOT/backend/requirements.txt" "$ROOT/backend/requirements-mark.txt" <<'PY'
import re, sys
norm = lambda n: re.sub(r'[-_.]+', '-', n).lower()
def read(p):
    out = {}
    for line in open(p):
        m = re.match(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)', line)
        if m: out[norm(m[1])] = m[2]
    return out
live = read(sys.argv[1]); pins = {}
for p in sys.argv[2:]: pins.update(read(p))
drift = [(n, v, live.get(n)) for n, v in sorted(pins.items()) if n in live and live[n] != v]
missing = [n for n in pins if n not in live and n not in ('colorama', 'tzdata')]
print('drift from pins: ' + (', '.join(f'{n} pinned {v} installed {l}' for n, v, l in drift) or 'none'))
if missing: print('pinned but not installed: ' + ', '.join(sorted(missing)))
PY
else
  echo "could not read the live venv, see $OUT/live-venv.err"; BROKEN=1
fi

say "Python, pins behind the latest release on PyPI"
python3 - "$ROOT"/backend/requirements*.txt <<'PY'
import json, re, sys, urllib.request
seen = {}
for p in sys.argv[1:]:
    for line in open(p):
        m = re.match(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;+]+)', line)
        if m: seen[m[1]] = m[2]
def key(v): return [int(x) for x in re.findall(r'\d+', v)[:3]]
for name, pinned in sorted(seen.items(), key=lambda x: x[0].lower()):
    try:
        latest = json.load(urllib.request.urlopen(f'https://pypi.org/pypi/{name}/json', timeout=20))['info']['version']
    except Exception as e:
        print(f'{name}: could not ask PyPI ({e})'); continue
    if latest == pinned: continue
    a, b = key(pinned), key(latest)
    level = 'major' if a[:1] != b[:1] else 'minor' if a[:2] != b[:2] else 'patch'
    print(f'{name:28} {pinned:14} -> {latest:14} {level}')
PY

say "JavaScript, frontend/package-lock.json"
if command -v npm >/dev/null; then
  (cd "$ROOT/frontend" && npm audit --package-lock-only --omit=optional) > "$OUT/npm-audit.txt" 2>&1
  if [ $? -eq 0 ]; then echo "npm audit: no known vulnerabilities"; else echo "npm audit: FINDINGS"; tail -40 "$OUT/npm-audit.txt"; FOUND=1; fi
  (cd "$ROOT/frontend" && npm outdated --package-lock-only 2>/dev/null) > "$OUT/npm-outdated.txt"
  [ -s "$OUT/npm-outdated.txt" ] && { echo "behind the latest release:"; cat "$OUT/npm-outdated.txt"; }
else
  echo "npm not found"; BROKEN=1
fi
if command -v osv-scanner >/dev/null; then
  osv-scanner scan source -L "$ROOT/frontend/package-lock.json" > "$OUT/osv.txt" 2>&1
  case $? in 0) echo "osv-scanner: no issues";; 1) echo "osv-scanner: FINDINGS"; tail -30 "$OUT/osv.txt"; FOUND=1;; *) echo "osv-scanner failed"; BROKEN=1;; esac
else
  echo "osv-scanner not installed (optional second opinion; npm audit above is the main check)"
fi

say "Vendored code, frontend/public/vendor"
for d in "$ROOT"/frontend/public/vendor/pdfjs-*; do
  [ -d "$d" ] || continue
  v=${d##*/pdfjs-}
  latest=$(npm view pdfjs-dist version 2>/dev/null || echo unknown)
  osv=$(curl -s https://api.osv.dev/v1/query -d "{\"package\":{\"name\":\"pdfjs-dist\",\"ecosystem\":\"npm\"},\"version\":\"$v\"}")
  ids=$(printf '%s' "$osv" | python3 -c 'import json,sys; print(" ".join(v["id"] for v in json.load(sys.stdin).get("vulns", [])))' 2>/dev/null)
  echo "PDF.js $v (latest $latest): ${ids:-no known vulnerabilities}"
  [ -n "$ids" ] && FOUND=1
  [ -f "$d/build/pdf.sandbox.mjs" ] && echo "  note: pdf.sandbox.mjs is present, so PDF scripting could run; we ship without it"
done

say "System packages on the server"
PKGS='libreoffice-core|clamav|clamav-daemon|libclamav12|tesseract-ocr|libtesseract5|libpoppler134|poppler-utils|coolwsd|collaboraoffice|postgresql-16|libpq5|nodejs|python3|python3.12|ocrmypdf|ghostscript|libgs10|qpdf|openssl|libssl3t64|nginx|libxml2|libtiff6|libpng16-16t64|libjpeg-turbo8|libfreetype6'
srv "apt list --installed 2>/dev/null" | grep -E "^($PKGS)/" | sed 's/ \[.*//' > "$OUT/apt-installed.txt"
cat "$OUT/apt-installed.txt"
srv "apt list --upgradable 2>/dev/null" | grep -v '^Listing' > "$OUT/apt-upgradable.txt"
echo "apt package lists last refreshed: $(srv "stat -c %y /var/lib/apt/lists/security.ubuntu.com_ubuntu_dists_noble-security_InRelease 2>/dev/null | cut -d. -f1")"
if [ -s "$OUT/apt-upgradable.txt" ]; then
  echo "upgradable:"; cat "$OUT/apt-upgradable.txt"
  grep -vqE '^linux-' "$OUT/apt-upgradable.txt" && FOUND=1
else
  echo "upgradable: none"
fi
srv "test -f /var/run/reboot-required && echo 'reboot required for:' && cat /var/run/reboot-required.pkgs; echo running kernel \$(uname -r)"
srv "$VENV/bin/python -c 'import pypdfium2.version as v; print(\"PDFium (bundled in pypdfium2):\", v.PDFIUM_INFO)'"
srv "freshclam --version 2>/dev/null" | sed 's/^/virus signatures: /'

say "Summary"
echo "raw outputs in $OUT"
if [ $BROKEN -ne 0 ]; then echo "some checks could not run"; exit 2; fi
if [ $FOUND -ne 0 ]; then echo "findings to read above"; exit 1; fi
echo "nothing found"; exit 0
