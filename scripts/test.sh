#!/usr/bin/env bash
# Run the whole test suite on the server, as the dataroom user, against the throwaway test database.
set -euo pipefail
cd "$(dirname "$0")/../backend"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt -r requirements-mark.txt
.venv/bin/pip install -q --disable-pip-version-check --no-deps -r requirements-scan.txt
set -a; . ../.env; set +a
VDR_OWNER_DSN=$VDR_TEST_OWNER_DSN VDR_APP_DSN=$VDR_TEST_APP_DSN VDR_WORKER_DSN="${VDR_WORKER_DSN%/dataroom}/dataroom_test" .venv/bin/python -m pytest "$@"
