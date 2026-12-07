# Surge data room

Secure document rooms for deals and investors, built to replace ShareFile. Surge staff upload and
organise files; outside people (buyers, lenders, LPs) sign in with a one-time email code and read
watermarked pages in the browser. Every page view is recorded, and a leaked screenshot can be traced
back to the person it was shown to.

What is in this repository:

| Path | What it is |
|---|---|
| `db/migrations/` | the database schema and every access rule (row-level security in PostgreSQL) |
| `backend/dataroom/` | the API, background jobs, watermarks, encryption, upload scanner, document conversion |
| `backend/tests/` | the test suite (about 1,000 tests) |
| `frontend/` | the web app (React and TypeScript, built with Vite) |
| `deploy/` | systemd units and ClamAV settings |
| `scripts/` | setup, deploy, migrate, test and maintenance scripts |
| `prototype/` | a clickable UI prototype on invented data (design reference only) |
| `docs/` | decisions, capacity numbers, scanner, email and dependency notes |

Start with `docs/DECISIONS.md` for how it works and why, and `docs/CAPACITY.md` for sizing.

## Requirements

One Linux server running **Ubuntu 24.04 LTS**. For a first deployment: 8 vCPU, 24 GB RAM and 150 GB
of SSD (see `docs/CAPACITY.md` for what that holds and when to add storage or a second server).

System packages (the exact versions used in testing are in `docs/SBOM.md`, section 6):

- PostgreSQL 16 with the `postgresql-16-rum` extension
- Python 3.12 with `python3.12-venv`
- Node.js 22 (only to build the web app during deploy)
- LibreOffice headless (`libreoffice-core`, writer, calc, impress, draw, nogui)
- ClamAV (`clamav`, `clamav-daemon`)
- Tesseract (`tesseract-ocr`, `tesseract-ocr-eng`) and OCRmyPDF
- Collabora Online CODE (`coolwsd`, `collaboraoffice`) for editing Office files in the browser
- nginx (TLS in front of the app)

Example install (Collabora comes from its own apt repository, Node.js from NodeSource; follow their
instructions for adding those repositories first):

    sudo apt-get update
    sudo apt-get install -y postgresql-16 postgresql-16-rum python3.12-venv git nginx \
        libreoffice-core-nogui libreoffice-writer-nogui libreoffice-calc-nogui \
        libreoffice-impress-nogui libreoffice-draw-nogui \
        clamav clamav-daemon tesseract-ocr tesseract-ocr-eng ocrmypdf \
        nodejs coolwsd collaboraoffice

## First-time setup

Run these on the server. `<your-server>` and `<admin-user>` are placeholders for your own host and login.

1. **Get the code into `/srv/dataroom`.**

       ssh <admin-user>@<your-server>
       sudo git clone <this repository's URL> /srv/dataroom

2. **Create the app's user, database and secrets.** This makes a Linux user `dataroom`, a separate
   PostgreSQL 16 cluster on `127.0.0.1:5433` with the databases `dataroom` and `dataroom_test`, and
   `/srv/dataroom/.env` (mode 600) with freshly generated database passwords and encryption keys.
   It is safe to run again.

       sudo bash /srv/dataroom/scripts/server_setup.sh

3. **Check `.env`.** Compare `/srv/dataroom/.env` with `.env.example`, which explains every setting.
   At least set:
   - `VDR_PUBLIC_URL`: the address outside people use, for example `https://dataroom.example.com`
   - `VDR_DEV_CODES=0` (never show sign-in codes on screen on a real deployment)
   - `VDR_COOKIE_SECURE=1`
   - the email settings (`VDR_MAIL_MODE=smtp` and `VDR_SMTP_*`), see `docs/EMAIL_DNS.md`. Until they
     are set, messages are only written to a log file and nobody receives a sign-in code.

   Keep a copy of `VDR_MASTER_KEY` somewhere safe and offline. Every stored file is encrypted with it;
   without it the files cannot be read, even from a backup.

4. **Harden ClamAV and install the services.**

       sudo bash /srv/dataroom/scripts/apply_gate_units.sh

   See `docs/SCANNER.md` and `docs/FRESHCLAM.md` for what the scanner does and how signatures update.

5. **Set up Collabora** to listen on `127.0.0.1:9980` only, with service root `/office` and no TLS of
   its own (it never leaves the machine; the app proxies it). The settings used are listed in
   `docs/research/editing.md`.

6. **Install, migrate, build and start everything.**

       sudo bash /srv/dataroom/scripts/deploy.sh

   This installs the Python packages into `backend/.venv`, applies new database migrations
   (`scripts/migrate.sh`), builds the web app, and restarts the three services: `dataroom-api`
   (port 8800, this machine only), `dataroom-worker` (background jobs) and `dataroom-convert`
   (document conversion, as its own user).

7. **Put nginx with TLS in front.** The API only listens on `127.0.0.1:8800`. A minimal site, with a
   certificate from Let's Encrypt (certbot) or your own:

       server {
           listen 443 ssl;
           server_name dataroom.example.com;
           ssl_certificate     /etc/letsencrypt/live/dataroom.example.com/fullchain.pem;
           ssl_certificate_key /etc/letsencrypt/live/dataroom.example.com/privkey.pem;
           client_max_body_size 0;                     # uploads arrive in parts; the app sets its own limits
           location / {
               proxy_pass http://127.0.0.1:8800;
               proxy_http_version 1.1;
               proxy_set_header Host $host;
               proxy_set_header X-Forwarded-For $remote_addr;
               proxy_set_header X-Forwarded-Proto https;
               proxy_set_header Upgrade $http_upgrade;  # the Office editor uses a websocket
               proxy_set_header Connection "upgrade";
               proxy_read_timeout 300s;
           }
       }

8. **Create the first Surge admin.** Everyone else is added by an admin in Settings.

       cd /srv/dataroom && sudo -u dataroom -H bash scripts/create_staff.sh admin@example.com "Full Name"

Then open `VDR_PUBLIC_URL` in a browser and sign in with that address.

## Updating

    cd /srv/dataroom && sudo git pull
    sudo bash /srv/dataroom/scripts/deploy.sh

`deploy.sh` is safe to run again; migrations are applied once each, in order. Back up the database
before any update that adds a migration:

    sudo -u postgres pg_dump -p 5433 -Fc dataroom > /root/dataroom-$(date +%Y%m%d).dump

After a deploy, check that the services stayed up:

    systemctl is-active dataroom-api dataroom-worker dataroom-convert
    systemctl show -p NRestarts dataroom-api dataroom-worker dataroom-convert

## Running the tests

The tests use the separate `dataroom_test` database, never the real one.

    cd /srv/dataroom && sudo -u dataroom -H bash scripts/test.sh            # everything (about 45 minutes)
    cd /srv/dataroom && sudo -u dataroom -H bash scripts/test.sh tests/test_scanner.py   # one file

## Where things live on the server

| Path | What |
|---|---|
| `/srv/dataroom` | the code, run by the Linux user `dataroom` |
| `/srv/dataroom/.env` | settings and secrets (mode 600, never committed) |
| `/srv/dataroom/var/store` | encrypted files (originals, page images, marked copies) |
| `/srv/dataroom/var/convert` | the document service's working folder |
| PostgreSQL cluster `16/dataroom`, port 5433 | the database (`dataroom`) and the test database (`dataroom_test`) |
| `journalctl -u dataroom-api` (and `-worker`, `-convert`) | logs |

## Storage and backups

Files are stored encrypted on local disk by default. To keep originals in S3-compatible object storage
(Backblaze B2, Wasabi, Cloudflare R2 and others) with the local disk as a cache, set `VDR_STORE=s3` and
the `VDR_S3_*` settings; `docs/CAPACITY.md` explains the options, costs and how to move an existing store.

Back up both the database (`pg_dump`, above) and `/srv/dataroom/var/store`, and keep `VDR_MASTER_KEY`
apart from both.

## Checking dependencies

`scripts/audit_deps.sh` checks every Python and JavaScript package and the system packages for known
vulnerabilities. It is read-only. Run it on the server, or from a laptop checkout with
`VDR_SSH=<your-server> scripts/audit_deps.sh`. `docs/SBOM.md` lists every component, its licence and
why it is used.
