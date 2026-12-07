# Virus signatures: keeping freshclam healthy

ClamAV is only as good as its signatures. `freshclam` downloads them; `clamd` (which the data room talks to over
its socket) reloads them. This page says how the data room knows they are fresh, what happens when they are not,
and what to check on the server. Nothing here changes `/etc`; the commands only read.

## What the data room does with the signatures' age

- clamd's version line names its signature database and when it was built, for example
  `ClamAV 1.5.4/28191/Sun Nov 22 07:27:13 2026` (read on the server, 23 Nov 2026, 02:26 UTC: 19 hours old).
  `dataroom/scan.py` reads the number and the date from it on every scan.
- **Setting:** *Oldest virus signatures allowed* (`app_settings.sig_max_age_hours`, default 48, 1 to 720, admins
  only, in Settings, Security). Uploads and rescans use the setting. Versions made inside a request (an edit, a
  redaction) use the environment variable `VDR_SIG_MAX_HOURS`, default 48, so keep the two the same if either
  changes (see "Left open" in SCANNER.md).
- **Older than the setting:** a clean answer from ClamAV is recorded as **not scanned**, with the reason "the
  virus signatures are N hours old (the limit is M)". The file goes on through the other checks and staff can
  work with it, but people outside Surge cannot open it while the `scan_hold` setting is on (the default), as
  when clamd is down. A find is still a find: an infected answer holds the file whatever the age.
- **Staff are told:** every minute the worker reads the version line and records it (`scanner_state`, shown by
  `GET /api/scanner` and in Settings). While the signatures are too old, active admins get one email every 12
  hours and Activity gets `scanner.signatures_old`.
- **When freshclam catches up:** the files recorded as not scanned are rescanned by the worker's chores
  (`gate_unscanned`, as before), and every stored file scanned with an older signature number is rescanned at
  low priority (`gate_rescan_due`, at most once per `rescan_min_hours`, default 24). A new find holds the file for
  everyone and emails the admins.

## What healthy looks like on this server (read 23 Nov 2026)

| Check | Command | Healthy |
| --- | --- | --- |
| Services up | `systemctl is-active clamav-freshclam clamav-daemon` | `active` twice (both were; freshclam up since 14 Nov, 0 restarts) |
| How often it checks | `grep ^Checks /etc/clamav/freshclam.conf` | `Checks 12` (every 2 hours; this is the Ubuntu default and is what the server has) |
| clamd reloads after an update | `grep ^NotifyClamd /etc/clamav/freshclam.conf` | `NotifyClamd /etc/clamav/clamd.conf` (set) |
| Database files | `ls -la /var/lib/clamav` | `daily.cld` changed within the last day (it was 22 Nov 10:00 CET) |
| What clamd has loaded | the version line, or the data room's `GET /api/scanner` | date within the setting (48 hours) |
| Recent runs | `sudo tail -20 /var/log/clamav/freshclam.log` | "daily.cld updated" or "daily.cld database is up-to-date" every 2 hours |

Signature updates are published several times a day, so with `Checks 12` the database is rarely more than a few
hours behind. 48 hours leaves room for a day of mirror trouble before uploads wait.

## When the signatures are old

1. `systemctl status clamav-freshclam`: if it is not running, `sudo systemctl restart clamav-freshclam`.
2. `sudo tail -50 /var/log/clamav/freshclam.log`. Common causes:
   - *"Can't query current.cvd.clamav.net"* or timeouts: DNS or outbound network. `getent hosts database.clamav.net`.
   - *"You are on cool-down until ..."*: the mirror rate-limited this IP (HTTP 429). Wait until the time it gives;
     do not run freshclam by hand in a loop, which extends the cool-down.
   - *"Can't create temporary directory"* or a full disk: `df -h /var/lib/clamav`. The database needs about
     180 MB plus the same again while an update downloads. The root disk had 7.7 GB free on 23 Nov.
3. After freshclam succeeds, clamd reloads by itself (`NotifyClamd`). To be sure: `sudo systemctl reload clamav-daemon`.
4. Within a minute the worker sees the new version line; the alert stops and rescans are queued.

## Changing the limit

Settings, Security, *Oldest virus signatures allowed*. Raising it lets uploads through with older signatures;
lowering it below the update interval (2 hours) would make files wait as not scanned between updates.
