# Email from the data room: provider and DNS records

Package Z, 23 Nov 2026. The data room sends sign-in codes, invitations and security notices. Until Ram sets
up a provider it writes them to a log file (`VDR_MAIL_MODE=log`, the default), so nothing reaches anyone.
This page lists what to set when real email is switched on. The provider is not chosen yet (see "Ram decides"
at the end).

## 1. What the app needs (.env on the server)

```
VDR_MAIL_MODE=smtp
VDR_SMTP_HOST=smtp.provider.example      # from the provider
VDR_SMTP_PORT=587                        # 587 = STARTTLS (required); 465 = TLS from the start
VDR_SMTP_USER=...                        # from the provider
VDR_SMTP_PASSWORD=...                    # from the provider; keep it only in .env (mode 600)
VDR_SMTP_FROM=Surge data room <rooms@mail.surgepe.com>
VDR_SMTP_REPLY_TO=dealteam@surgepe.com   # optional: where replies go
```

With `smtp` set, every message goes into the database outbox (`mail_outbox`, body encrypted) and the
`send_mail` job hands it to the provider. Sign-in codes go first (priority 10, others 100). A failed send is
tried again after 1, 2, 5, 15, 30, 60 and 120 minutes, then marked failed. The app refuses to start in
`smtp` mode without `VDR_SMTP_HOST` and `VDR_SMTP_FROM`, and it never sends a password over a connection
without TLS.

Restart order after changing .env: the worker (`dataroom-worker`), then the API.

## 2. Use a subdomain for sending

Send from a subdomain such as `mail.surgepe.com` (From: `rooms@mail.surgepe.com`), not from `surgepe.com`
itself. Surge's own mailboxes then keep their reputation and records, and the data room's records can be
changed without touching the company email. The examples below use `mail.surgepe.com`; swap in the real name.

## 3. DNS records

All three are TXT records (DKIM is sometimes a CNAME, as the provider says). They are added where
surgepe.com's DNS is hosted.

### SPF: who may send for the subdomain

```
Name:  mail.surgepe.com
Type:  TXT
Value: v=spf1 include:<provider's SPF domain> -all
```

Examples of the include: Amazon SES `include:amazonses.com`, Postmark `include:spf.mtasv.net`,
Mailgun `include:mailgun.org`, SendGrid `include:sendgrid.net`, Microsoft 365 `include:spf.protection.outlook.com`,
Google Workspace `include:_spf.google.com`. `-all` means everything else fails. A name may have only one SPF
record; with two providers, put both includes in one record.

### DKIM: a signature on every message

The provider makes the key and shows the record. It usually looks like one of these:

```
Name:  <selector>._domainkey.mail.surgepe.com
Type:  TXT
Value: v=DKIM1; k=rsa; p=<public key from the provider>

or

Name:  <selector>._domainkey.mail.surgepe.com
Type:  CNAME
Value: <selector>.dkim.<provider domain>
```

Use a 2048-bit key where the provider offers a choice.

### DMARC: what receivers do when a message fails SPF and DKIM

Start in report-only mode, then tighten it once the reports show only the provider sending:

```
Name:  _dmarc.mail.surgepe.com
Type:  TXT
Value: v=DMARC1; p=none; rua=mailto:dmarc@surgepe.com; adkim=s; aspf=s
```

After two to four weeks of clean reports: `p=quarantine`, then `p=reject`. If `surgepe.com` already has a
DMARC record with `sp=` set, that also covers the subdomain unless the subdomain has its own, as above.

### Return path (bounce domain)

Most providers also ask for an MX or CNAME on a bounce subdomain (for example `bounce.mail.surgepe.com`), so
SPF lines up with the From domain. Add it as they say.

## 4. Check before switching on

1. In the provider's console, all records show as verified.
2. Send one test message to a Gmail and an Outlook address. In "Show original", SPF, DKIM and DMARC are each `PASS`.
3. Set `VDR_MAIL_MODE=smtp`, restart the worker and the API, and sign in once with a real invitation.
   Then `select status, attempts, last_error from vdr.mail_outbox order by created_at desc limit 5` shows
   `sent` and no error.

## 5. Ram decides

- **Which provider.** Any one with SMTP on 587 and DKIM works. For a few hundred messages a month with good
  delivery: Postmark (transactional only, fast code delivery) or Amazon SES (cheapest; needs a request to
  leave its sandbox). Surge's own Microsoft 365 or Google Workspace also works, at a low daily limit, and ties
  the data room to one person's mailbox.
- **The sending address and name** (for example `Surge data room <rooms@mail.surgepe.com>`).
- **Where replies go** (`VDR_SMTP_REPLY_TO`), and the address that gets the DMARC reports.
