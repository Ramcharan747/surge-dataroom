"""Outgoing email.

Every sender has one method, send(to, subject, text, html=None, kind="notice", priority=NORMAL). What it does
depends on VDR_MAIL_MODE (mailer_from_env):

  log   (the default) LogMailer: each message is written to a log file, exactly as before Package Z. Nothing is
        sent. The live server stays like this until Ram sets up a mail provider.
  smtp  OutboxMailer: each message becomes a row in the durable outbox (db/migrations/054_mail_outbox.sql) and a
        send_mail job; the worker (dataroom/mail_jobs.py) hands it to SmtpSender, with retries and backoff. The
        request that queued it never waits for the mail server and never fails because of it. Sign-in codes go
        first (priority URGENT).

The text and HTML of a queued message are encrypted with the master key before they reach the database, and
wiped once the message is sent or failed for good. Nothing here logs a message's body.

Settings (.env): VDR_MAIL_MODE, VDR_SMTP_HOST, VDR_SMTP_PORT (587: STARTTLS; 465: TLS from the start),
VDR_SMTP_USER, VDR_SMTP_PASSWORD, VDR_SMTP_FROM, VDR_SMTP_REPLY_TO, VDR_MAIL_LOG (the log file in log mode).
"""
from __future__ import annotations

import html as _html
import json
import os
import smtplib
import ssl
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
import re

# Control characters (CR and LF above all) in an address or subject would start a new header line
# (Bcc: ...) in a real sender and a forged entry in the log. Names and file names come from people.
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")


def header_safe(value: str) -> str:
    """One line: every run of control characters becomes one space."""
    return _CONTROL.sub(" ", str(value)).strip()[:900]

URGENT, NORMAL = 10, 100
FOOTER = ("Surge Private Equity, Dallas, Texas. You get this email because Surge gave this address access to a data room. "
          "No file is ever attached.")


# ------------------------------------------------------------------------------------------- templates
def html_page(title: str, paragraphs: list[str], code: str | None = None, button: tuple[str, str] | None = None,
              after: list[str] | None = None) -> str:
    """Simple HTML in Surge colours, inline styles only (mail programs drop style sheets). Paragraphs are plain
    text and are escaped here. Never a document's content: only what the caller passes."""
    e = _html.escape
    body = "".join(f'<p style="margin:0 0 16px;font-size:15px;line-height:22px;color:#2a3552">{e(p)}</p>' for p in paragraphs)
    if code:
        body += (f'<p style="margin:0 0 16px;font-family:Menlo,Consolas,monospace;font-size:28px;line-height:34px;letter-spacing:4px;'
                 f'color:#08142f">{e(code)}</p>')
    if button:
        body += (f'<p style="margin:4px 0 20px"><a href="{e(button[1], quote=True)}" style="display:inline-block;background:#08142f;color:#ffffff;'
                 f'text-decoration:none;border-radius:6px;padding:10px 18px;font-size:14px;font-weight:600">{e(button[0])}</a></p>')
    body += "".join(f'<p style="margin:0 0 16px;font-size:13px;line-height:20px;color:#5b6580">{e(p)}</p>' for p in after or [])
    return ('<!doctype html><html><body style="margin:0;padding:32px 16px;background:#f4f5f8;font-family:\'Noto Sans\',Arial,sans-serif">'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">'
            '<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;'
            'border:1px solid #e2e5ec;border-radius:8px"><tr><td style="padding:28px 32px">'
            '<p style="margin:0 0 20px;font-size:13px;color:#5b6580"><b style="color:#091b43;letter-spacing:2px">SURGE</b>'
            '&nbsp;&nbsp;Data rooms</p>'
            f'<h1 style="margin:0 0 16px;font-size:22px;line-height:28px;font-weight:600;color:#08142f">{e(title)}</h1>{body}'
            f'<p style="margin:8px 0 0;font-size:12px;line-height:18px;color:#5b6580">{e(FOOTER)}</p>'
            '</td></tr></table></td></tr></table></body></html>')


def plain_html(subject: str, text: str) -> str:
    """Any message without its own template: its text, paragraph by paragraph, in the same frame."""
    return html_page(subject, [p.strip() for p in text.split("\n\n") if p.strip()])


@dataclass(frozen=True)
class Mail:
    subject: str
    text: str
    html: str
    kind: str
    priority: int = NORMAL


def code_mail(code: str, minutes: int, link: bool = False) -> Mail:
    why = ("Someone at Surge Private Equity shared a link with you. If you did not open it, ignore this email."
           if link else "If you did not ask for it, ignore this email. Nobody can sign in without it.")
    text = f"Your code is {code}. It works for {minutes} minutes.\n\n{why}"
    return Mail("Your sign-in code", text,
                html_page("Your sign-in code", [f"Enter this code where you asked for it. It works for {minutes} minutes."], code=code, after=[why]),
                "code", URGENT)


def invitation_mail(room: str, text: str, url: str | None) -> Mail:
    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    return Mail(f"You have been given access to {room}", text,
                html_page(room, paras, button=("Open the data room", url) if url else None), "invitation")


def locked_mail(email: str, when: str, device: str, admin: bool, hours: int) -> Mail:
    wait = f"wait {hours} hours or ask" if hours else "ask"
    if admin:
        paras = [f"Sign-in for {email} was paused at {when} after six wrong codes or code requests in a row, from {device}.",
                 "The address is locked, and the network address and the device are banned. "
                 "Unlock or lift them in Settings, Security and sign-in, if you know it was the person."]
        return Mail(f"Sign-in paused for {email}", "\n\n".join(paras), html_page("Sign-in was paused", paras), "locked")
    paras = [f"Someone entered six wrong codes or asked for six codes in a row for {email} at {when}, from {device}.",
             f"If it was you, {wait} your Surge contact to unlock it. If it was not you, nothing was opened: "
             "a code was never right. You do not need to do anything."]
    return Mail("Sign-in to the Surge data room was paused", "\n\n".join(paras), html_page("Sign-in was paused", paras), "locked")


def unlocked_mail(email: str, by: str) -> Mail:
    paras = [f"{by} at Surge unlocked sign-in for {email}. You can sign in again with a code sent to this address."]
    return Mail("You can sign in to the Surge data room again", paras[0], html_page("Sign-in is open again", paras), "unlocked")


def new_device_mail(device: str, place: str, when: str, url: str | None) -> Mail:
    paras = [f"You signed in to the Surge data room from {device}{f', {place}' if place else ''}, at {when}.",
             "If this was you, there is nothing to do. If not, open Your account and choose Sign out everywhere, "
             "then tell your Surge contact."]
    return Mail("Signed in on a new device", "\n\n".join(paras),
                html_page("Signed in on a new device", paras, button=("Open Your account", url) if url else None), "new_device")


# ------------------------------------------------------------------------------------------- senders
class LogMailer:
    """Log mode: the message is written to a file. Same lines as before Package Z."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, to: str, subject: str, body: str, html: str | None = None, kind: str = "notice", priority: int = NORMAL) -> None:
        to, subject = header_safe(to), header_safe(subject)
        with open(os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as f:
            f.write(f"--- {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} UTC\nTo: {to}\nSubject: {subject}\n\n{body}\n\n")


class MemoryMailer:
    """Used by the tests. `sent` keeps (to, subject, text) as it always did; `full` keeps everything."""

    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []
        self.full: list[dict] = []

    def send(self, to: str, subject: str, body: str, html: str | None = None, kind: str = "notice", priority: int = NORMAL) -> None:
        to, subject = header_safe(to), header_safe(subject)
        self.sent.append((to, subject, body))
        self.full.append({"to": to, "subject": subject, "text": body, "html": html, "kind": kind, "priority": priority})


@dataclass
class SmtpConfig:
    host: str
    port: int = 587
    user: str | None = None
    password: str | None = None
    sender: str = "Surge data room <dataroom@localhost>"
    reply_to: str | None = None
    timeout: float = 20.0
    tls: bool = True               # tests against a local fake server turn this off

    @classmethod
    def from_env(cls) -> "SmtpConfig":
        e = os.environ
        if not e.get("VDR_SMTP_HOST") or not e.get("VDR_SMTP_FROM"):
            raise RuntimeError("VDR_MAIL_MODE=smtp needs VDR_SMTP_HOST and VDR_SMTP_FROM")
        return cls(e["VDR_SMTP_HOST"], int(e.get("VDR_SMTP_PORT") or 587), e.get("VDR_SMTP_USER") or None,
                   e.get("VDR_SMTP_PASSWORD") or None, e["VDR_SMTP_FROM"], e.get("VDR_SMTP_REPLY_TO") or None,
                   tls=e.get("VDR_SMTP_TLS", "1") != "0")


class SmtpSender:
    """Hands one message to the mail provider. Port 465: TLS from the start; any other port: STARTTLS, required
    (a server that does not offer it is refused, so a password never crosses the network in the clear)."""

    def __init__(self, cfg: SmtpConfig):
        self.cfg = cfg

    def message(self, to: str, subject: str, text: str, html: str | None) -> EmailMessage:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = self.cfg.sender, to, subject
        m["Date"], m["Message-ID"] = formatdate(localtime=False, usegmt=True), make_msgid(domain=self.cfg.sender.rsplit("@", 1)[-1].strip("> "))
        if self.cfg.reply_to:
            m["Reply-To"] = self.cfg.reply_to
        m["Auto-Submitted"] = "auto-generated"
        m.set_content(text)
        m.add_alternative(html or plain_html(subject, text), subtype="html")
        return m

    def send(self, to: str, subject: str, text: str, html: str | None = None) -> None:
        to, subject = header_safe(to), header_safe(subject)
        c, ctx = self.cfg, ssl.create_default_context()
        if c.port == 465 and c.tls:
            s = smtplib.SMTP_SSL(c.host, c.port, timeout=c.timeout, context=ctx)
        else:
            s = smtplib.SMTP(c.host, c.port, timeout=c.timeout)
        try:
            s.ehlo()
            if c.tls and c.port != 465:
                if not s.has_extn("starttls"):
                    raise smtplib.SMTPException("the mail server does not offer STARTTLS")
                s.starttls(context=ctx)
                s.ehlo()
            if c.user:
                s.login(c.user, c.password or "")
            s.send_message(self.message(to, subject, text, html))
        finally:
            try:
                s.quit()
            except Exception:  # noqa: BLE001 - the message is already accepted or the error is already raised
                s.close()


class OutboxMailer:
    """SMTP mode: a message becomes an encrypted outbox row plus a send_mail job, in one short transaction of its
    own. If even that fails (the database away for a moment), the request goes on; the error is printed without
    the message."""

    def __init__(self, dsn: str, master):
        self.dsn, self.master, self._pool = dsn, master, None

    def _conn(self):
        if self._pool is None:
            from psycopg_pool import ConnectionPool
            self._pool = ConnectionPool(self.dsn, min_size=1, max_size=3, open=True,
                                        configure=lambda c: (c.execute("set search_path = vdr, public"), c.commit()))
        return self._pool.connection()

    def seal(self, mid: str, text: str, html: str | None) -> bytes:
        return self.master.wrap(json.dumps({"text": text, "html": html}).encode(), f"mail|{mid}")

    def send(self, to: str, subject: str, body: str, html: str | None = None, kind: str = "notice", priority: int = NORMAL) -> None:
        to, subject = header_safe(to), header_safe(subject)
        mid = str(uuid.uuid4())
        try:
            with self._conn() as c, c.transaction():
                c.execute("select vdr.mail_queue(%s, %s, %s, %s, %s, %s)",
                          (mid, to, subject, self.seal(mid, body, html or plain_html(subject, body)), kind, priority))
        except Exception as e:  # noqa: BLE001 - never fail the request that sent it
            print(f"mail: could not queue a {kind} message: {type(e).__name__}", file=sys.stderr, flush=True)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()


def open_sealed(master, mid: str, blob: bytes) -> dict:
    return json.loads(master.unwrap(bytes(blob), f"mail|{mid}"))


def mail_mode() -> str:
    m = (os.environ.get("VDR_MAIL_MODE") or "log").strip().lower()
    if m not in ("log", "smtp"):
        raise RuntimeError("VDR_MAIL_MODE must be log or smtp")
    return m


def mailer_from_env(dsn: str, master, log_path: str):
    """The sender for this process: LogMailer unless VDR_MAIL_MODE=smtp. In smtp mode the settings are checked
    at start, so a missing host stops the service at once instead of losing mail later."""
    if mail_mode() == "smtp":
        SmtpConfig.from_env()
        return OutboxMailer(dsn, master)
    return LogMailer(log_path)
