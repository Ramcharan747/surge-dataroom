"""Job kind `send_mail` (Package Z): one outbox message handed to the mail provider (db/migrations/054_mail_outbox.sql).

Queued by mail_queue (OutboxMailer.send, SMTP mode only) and again by the worker's minute chores for a message
whose next try has come (mail_requeue_due). Its own pool: no permanent worker, at most two, small cap; a worker
starts when there is mail and leaves after a minute idle.

A failed send is never retried by the job queue itself (that would retry at once). The row gets its next try
time from BACKOFF and the job is done; after len(BACKOFF) + 1 tries the row is failed for good. Either way the
encrypted body is wiped when the row is finished. Nothing here prints or stores a message's text.
"""
from __future__ import annotations

from . import worker
from .jobs import Pool

BACKOFF = (1, 2, 5, 15, 30, 60, 120)      # minutes before the 2nd, 3rd ... 8th try
MEM_MB = 128                               # a worker idles at about 84 MB (docs/DECISIONS.md, "Job pools"); smtplib adds little


_sender = None


def sender():
    """The real SMTP sender, from .env. Tests replace it with set_sender()."""
    global _sender
    if _sender is None:
        from .mailer import SmtpConfig, SmtpSender
        _sender = SmtpSender(SmtpConfig.from_env())
    return _sender


def set_sender(s) -> None:
    global _sender
    _sender = s


def deliver(c, master, mail_id: str, send=None) -> str:
    """Claim one message and send it. Returns 'sent', 'retry', 'failed' or 'skipped' (someone else has it, or it
    is not due). `c` is an autocommit connection as the worker role."""
    row = c.execute("""update mail_outbox set status = 'sending', locked_at = now(), attempts = attempts + 1
                       where id = %s and status = 'queued' and next_at <= now()
                       returning to_email, subject, body, attempts""", (mail_id,)).fetchone()
    if row is None:
        return "skipped"
    to, subject, body, attempts = row
    try:
        from .mailer import open_sealed
        msg = open_sealed(master, mail_id, body)
        (send or sender().send)(to, subject, msg["text"], msg.get("html"))
    except Exception as e:  # noqa: BLE001 - every failure is a later try, never a lost request
        err = f"{type(e).__name__}: {str(e)[:200]}"
        if attempts > len(BACKOFF):
            c.execute("update mail_outbox set status = 'failed', body = null, last_error = %s, locked_at = null where id = %s", (err, mail_id))
            return "failed"
        c.execute("""update mail_outbox set status = 'queued', last_error = %s, locked_at = null,
                            next_at = now() + make_interval(mins => %s) where id = %s""", (err, BACKOFF[attempts - 1], mail_id))
        return "retry"
    c.execute("update mail_outbox set status = 'sent', body = null, sent_at = now(), locked_at = null, last_error = null where id = %s", (mail_id,))
    return "sent"


def run(c, ctx, job):
    deliver(c, ctx.master, str(job.payload["mail"]))


worker.register_kind("send_mail", run, pool="mail", new_pool=Pool((), 0, 2, MEM_MB, scale=True), lease="2 minutes")
