#!/usr/bin/env bash
# Queue every file that has no search text yet (files uploaded before migration 025), for the worker
# to read. Safe to run more than once: files already read or already queued are skipped.
#   scripts/search_backfill.sh              files never read, or whose reading failed
#   scripts/search_backfill.sh --retry-ocr  also files whose scanned pages were left unread
#                                           (run this once OCR has been installed)
# Run as the dataroom user on the server: sudo -u dataroom -H scripts/search_backfill.sh
set -euo pipefail
cd "$(dirname "$0")/../backend"
set -a; . ../.env; set +a
exec .venv/bin/python -m dataroom.worker backfill "$@"
