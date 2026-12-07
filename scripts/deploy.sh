#!/usr/bin/env bash
# Run on the server after a push: update the working copy, install, migrate, build the web app, restart.
set -euo pipefail
APP=/srv/dataroom
# Code pushed to a bare repo on the server (GIT_DIR) is checked out here; a plain clone in $APP
# (updated with git pull) has no bare repo and skips this step.
GIT_DIR_BARE=${GIT_DIR_BARE:-/srv/git/dataroom.git}
if git --git-dir="$GIT_DIR_BARE" rev-parse -q --verify main >/dev/null 2>&1; then
  git --git-dir="$GIT_DIR_BARE" --work-tree=$APP checkout -q -f main
fi
chown -R dataroom:dataroom $APP
# The document service (deploy/dataroom-convert.service) runs as its own user. It shares only the
# spool with the API: the folder belongs to its group, which the API's user is also in.
id dataroom-convert >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin dataroom-convert
id -nG dataroom | grep -qw dataroom-convert || usermod -aG dataroom-convert dataroom
install -d -o dataroom-convert -g dataroom-convert -m 2770 $APP/var/convert
chown -R dataroom-convert:dataroom-convert $APP/var/convert     # undo the chown -R above for the spool
install -m 644 $APP/deploy/dataroom-convert.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q dataroom-convert
# pip itself is pinned: 24.0 (from python3.12-venv) has six advisories, fixed by 26.2 (docs/SBOM.md).
sudo -u dataroom -H bash -c "cd $APP/backend && .venv/bin/pip install -q --disable-pip-version-check pip==26.3 && .venv/bin/pip install -q --disable-pip-version-check -r requirements.txt -r requirements-mark.txt"
sudo -u dataroom -H bash -c "cd $APP/backend && .venv/bin/pip install -q --disable-pip-version-check --no-deps -r requirements-scan.txt"   # the scanner (docs/SCANNER.md)
sudo -u dataroom -H bash -c "cd $APP/backend && .venv/bin/pip install -q --disable-pip-version-check --no-deps -r requirements-s3.txt"     # object storage, used with VDR_STORE=s3 (docs/CAPACITY.md)
sudo -u dataroom -H bash $APP/scripts/migrate.sh
sudo -u dataroom -H bash -c "cd $APP/frontend && npm install --no-audit --no-fund --silent && npm run build --silent && find dist -type f \\( -name '*.js' -o -name '*.css' -o -name '*.html' -o -name '*.svg' -o -name '*.webmanifest' \\) -exec gzip -kf9 {} +"
systemctl restart dataroom-convert dataroom-api dataroom-worker
sleep 3
systemctl is-active dataroom-convert dataroom-api dataroom-worker
