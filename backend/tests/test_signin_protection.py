"""Package Z: sign-in protection, devices, the re-check for risky actions, and real email (23 Nov 2026).

Sign-in is an emailed code for everyone. Five wrong codes or code requests in a row per address, or five
failures from one device across any addresses; the sixth locks the address and bans the network address and
the device, with one plain refusal for all three. A right code before that clears both counts. Against the
TEST database only (the module recreates the schema, as the other API tests do)."""
import os
import re
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from dataroom import mail_jobs, mailer as M
from dataroom.api import create_app
from dataroom.config import Settings
from dataroom.crypto import Master
from dataroom.mailer import MemoryMailer, OutboxMailer, SmtpConfig, SmtpSender

OWNER, APP, WORKER = (os.environ.get(k) for k in ("VDR_OWNER_DSN", "VDR_APP_DSN", "VDR_WORKER_DSN"))
pytestmark = pytest.mark.skipif(not (OWNER and APP and WORKER), reason="set VDR_OWNER_DSN, VDR_APP_DSN and VDR_WORKER_DSN")
BACKEND = Path(__file__).parents[1]
MIGRATIONS = sorted((BACKEND.parent / "db" / "migrations").glob("*.sql"))
HDR = {"x-requested-with": "dataroom"}
REFUSED = "Sign-in is paused here for now. Try again later, or ask your Surge contact to let you back in."
S = {}
TIMINGS = {}


def owner(sql, args=()):
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def ctx(tmp_path_factory):
    assert "dataroom_test" in OWNER
    with psycopg.connect(OWNER, autocommit=True) as c:
        c.execute("drop schema if exists vdr cascade")
        for m in MIGRATIONS:
            c.execute(m.read_text())
    owner("insert into org (id, name, domain) values ('00000000-0000-4000-a000-000000000001', 'Surge Private Equity', 'surge.example')")
    owner("insert into org (name, domain) values ('Northgate', 'northgate.example')")
    owner("""insert into account (email, name, org_id, is_staff, role) values
             ('rita@surge.example', 'Rita Admin', '00000000-0000-4000-a000-000000000001', true, 'admin'),
             ('ana@surge.example', 'Ana Admin', '00000000-0000-4000-a000-000000000001', true, 'admin'),
             ('mo@surge.example', 'Mo Member', '00000000-0000-4000-a000-000000000001', true, 'member')""")
    owner("""insert into account (email, name, org_id) select e, n, (select id from org where domain = 'northgate.example')
             from (values ('jane@northgate.example', 'Jane Okafor'), ('lee@northgate.example', 'Lee Park'), ('sam@northgate.example', 'Sam Diaz'),
                          ('kim@northgate.example', 'Kim Rao'), ('max@northgate.example', 'Max Ito')) v(e, n)""")
    tmp = tmp_path_factory.mktemp("signin")
    settings = Settings(APP, os.urandom(32), b"k" * 32, str(tmp / "store"), cookie_secure=False, config_ttl=0)
    mailer = MemoryMailer()
    app = create_app(settings, mailer)
    x = SimpleNamespace(app=app, mailer=mailer, settings=settings, tmp=tmp,
                        client=lambda ip="testclient", ua="pytest-browser": TestClient(app, headers={**HDR, "user-agent": ua}, client=(ip, 50000)))
    yield x
    app.state.db.close()


def last_code(ctx, email):
    for to, _, body in reversed(ctx.mailer.sent):
        if to == email and "Your code is" in body:
            return re.search(r"\b(\d{6})\b", body).group(1)
    raise AssertionError(f"no code for {email}")


def start(c, email):
    return c.post("/api/auth/start", json={"email": email})


def verify(c, email, code):
    return c.post("/api/auth/verify", json={"email": email, "code": code})


def sign_in(ctx, email, c=None):
    c = c or ctx.client()
    assert start(c, email).json() == {"sent": True}
    assert verify(c, email, last_code(ctx, email)).status_code == 200
    return c


def wrong(code):
    return "000000" if code != "000000" else "111111"


# ---------------------------------------------------------------- the counts
def test_a_right_code_on_the_fifth_try_still_works_and_clears_the_counts(ctx):
    c = ctx.client()
    t0 = time.perf_counter()
    start(c, "jane@northgate.example")                          # try 1: the request
    code = last_code(ctx, "jane@northgate.example")
    for _ in range(3):                                           # tries 2 to 4
        assert verify(c, "jane@northgate.example", wrong(code)).status_code == 401
    assert verify(c, "jane@northgate.example", code).status_code == 200      # the fifth: right, and in
    TIMINGS["email to inside, TestClient"] = time.perf_counter() - t0
    assert c.get("/api/me").json()["account"]["email"] == "jane@northgate.example"
    assert owner("select count(*) from signin_count where email = 'jane@northgate.example'") == [(0,)]
    assert owner("select failures from device d join session s on s.device_id = d.id join account a on a.id = s.account_id "
                 "where a.email = 'jane@northgate.example' and s.revoked_at is null") == [(0,)]
    assert owner("select count(*) from signin_block") == [(0,)]
    # and it really is a clean slate: five more tries in a row are allowed again
    c2 = ctx.client()
    start(c2, "jane@northgate.example")
    code = last_code(ctx, "jane@northgate.example")
    for _ in range(4):
        assert verify(c2, "jane@northgate.example", wrong(code)).status_code == 401
    assert verify(c2, "jane@northgate.example", code).status_code == 200
    S["jane"] = c2


def test_the_sixth_try_locks_the_address_bans_the_network_and_the_device(ctx):
    c = ctx.client(ip="203.0.113.9", ua="Mozilla/5.0 (Windows NT 10.0) Chrome/130.0 Safari/537.36")
    start(c, "lee@northgate.example")
    code = last_code(ctx, "lee@northgate.example")
    for _ in range(4):
        assert verify(c, "lee@northgate.example", wrong(code)).status_code == 401
    sent = len(ctx.mailer.sent)
    r = verify(c, "lee@northgate.example", wrong(code))            # the sixth try in a row
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)
    kinds = {k for (k,) in owner("select kind from signin_block where lifted_at is null")}
    assert kinds == {"email", "ip", "device"}
    assert owner("select ends_at is not null and ends_at > now() + interval '23 hours' from signin_block where kind = 'ip'") == [(True,)]
    # the right code no longer works, and every rule gives the same answer
    r = verify(c, "lee@northgate.example", code)
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)
    other = ctx.client(ip="203.0.113.9")                            # a new browser on the banned network
    r = start(other, "sam@northgate.example")
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)
    elsewhere = ctx.client(ip="198.51.100.7")                       # the locked address from anywhere
    r = start(elsewhere, "lee@northgate.example")
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)
    same_device = TestClient(ctx.app, headers=HDR, client=("198.51.100.8", 50000), cookies={"vdr_d": c.cookies["vdr_d"]})
    r = start(same_device, "sam@northgate.example")                 # the banned device on another network
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)
    # the person and every Admin were told; nobody was told which rule hit
    told = {to: body for to, subj, body in ctx.mailer.sent[sent:]}
    assert set(told) == {"lee@northgate.example", "rita@surge.example", "ana@surge.example"}
    assert "nothing was opened" in told["lee@northgate.example"] and "network" not in told["lee@northgate.example"]
    assert "Unlock or lift" in told["rita@surge.example"]
    assert owner("select count(*) from audit where action = 'signin.locked'") == [(1,)]
    assert owner("select count(*) from login_code where email = 'lee@northgate.example'") == [(0,)]   # the code died with the lock
    S["lee_device"] = c.cookies["vdr_d"]


def test_code_requests_count_too_and_someone_signed_in_is_not_cut_off(ctx):
    jane = S["jane"]
    first = owner("select coalesce(max(id), 0) from signin_block")[0][0]
    c = ctx.client(ip="198.51.100.20")
    for _ in range(5):
        assert start(c, "jane@northgate.example").status_code == 200   # five requests in a row (at most five codes a quarter hour)
    r = start(c, "jane@northgate.example")
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)
    assert jane.get("/api/me").status_code == 200                       # her session from before goes on
    owner("update signin_block set lifted_at = now() where id > %s", (first,))      # this test's lock and bans, so the next tests start clean


def test_one_device_failing_across_addresses_is_banned(ctx):
    c = ctx.client(ip="198.51.100.30")
    for e in ["nobody1@else.example", "nobody2@else.example", "nobody3@else.example", "nobody4@else.example"]:
        assert start(c, e).json() == {"sent": True}                     # addresses that get no code: the same answer, counted on the device
    start(c, "kim@northgate.example")
    code = last_code(ctx, "kim@northgate.example")
    assert verify(c, "kim@northgate.example", wrong(code)).status_code == 401
    r = verify(c, "max@northgate.example", "123456")                    # the sixth failure from this device, on yet another address
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)
    assert owner("select count(*) from signin_block where kind = 'device' and lifted_at is null") == [(2,)]
    # another browser for Kim on another network is fine
    sign_in(ctx, "kim@northgate.example", ctx.client(ip="198.51.100.31"))


def test_localhost_and_the_servers_own_address_are_never_banned(ctx):
    for ip in ("127.0.0.1", "::1"):
        c = ctx.client(ip=ip)
        start(c, "sam@northgate.example")
        code = last_code(ctx, "sam@northgate.example")
        for _ in range(5):
            verify(c, "sam@northgate.example", wrong(code))
        assert owner("select count(*) from signin_block where kind = 'ip' and ip = %s", (ip,)) == [(0,)]
        owner("update signin_block set lifted_at = now() where lifted_at is null and kind in ('email', 'device') and (email = 'sam@northgate.example' or kind = 'device')")
        owner("delete from signin_count")
        owner("update device set failures = 0")
    os.environ["VDR_NEVER_BAN"] = "192.0.2.50"
    from dataroom import signin
    signin.never_ban.cache_clear()
    c = ctx.client(ip="192.0.2.50")
    start(c, "sam@northgate.example")
    code = last_code(ctx, "sam@northgate.example")
    for _ in range(5):
        verify(c, "sam@northgate.example", wrong(code))
    assert owner("select count(*) from signin_block where kind = 'ip' and ip = '192.0.2.50'") == [(0,)]
    assert owner("select count(*) from signin_block where kind = 'email' and email = 'sam@northgate.example' and lifted_at is null") == [(1,)]
    del os.environ["VDR_NEVER_BAN"]
    signin.never_ban.cache_clear()
    owner("update signin_block set lifted_at = now() where lifted_at is null and (kind = 'device' or email = 'sam@northgate.example')")


# ---------------------------------------------------------------- admins: list, re-check, unlock, lift
def test_admins_list_locks_and_unlocking_needs_a_fresh_code(ctx):
    rita = S["rita"] = sign_in(ctx, "rita@surge.example")
    mo = sign_in(ctx, "mo@surge.example")
    b = rita.get("/api/settings/signin-blocks").json()
    live = [x for x in b["blocks"] if x["live"]]
    assert b["can_lift"] and {(x["kind"], x["email"] or str(x["ip"])) for x in live} >= {("email", "lee@northgate.example"), ("ip", "203.0.113.9")}
    assert any(not x["live"] for x in b["blocks"])                                  # lifted ones stay listed for 30 days
    assert mo.get("/api/settings/signin-blocks").json()["can_lift"] is False
    lee = next(x for x in live if x["kind"] == "email" and x["email"] == "lee@northgate.example")
    assert mo.post(f"/api/settings/signin-blocks/{lee['id']}/lift").status_code == 403
    # Rita signed in just now, so it is fresh; make it old and she is asked to confirm it is her
    owner("update session set code_at = now() - interval '11 minutes' where account_id = (select id from account where email = 'rita@surge.example')")
    r = rita.post(f"/api/settings/signin-blocks/{lee['id']}/lift")
    assert (r.status_code, r.json()["detail"]) == (428, "Confirm it is you with a fresh code")
    assert rita.post("/api/auth/recheck/start").json()["email"] == "rita@surge.example"
    code = last_code(ctx, "rita@surge.example")
    assert rita.post("/api/auth/recheck/verify", json={"code": wrong(code)}).status_code == 401
    assert rita.post("/api/auth/recheck/verify", json={"code": code}).status_code == 200
    sent = len(ctx.mailer.sent)
    assert rita.post(f"/api/settings/signin-blocks/{lee['id']}/lift").status_code == 200
    assert [(to, s) for to, s, _ in ctx.mailer.sent[sent:]] == [("lee@northgate.example", "You can sign in to the Surge data room again")]
    assert rita.post(f"/api/settings/signin-blocks/{lee['id']}/lift").status_code == 400                # already ended
    ip = next(x for x in live if x["kind"] == "ip" and str(x["ip"]) == "203.0.113.9")
    assert rita.post(f"/api/settings/signin-blocks/{ip['id']}/lift").status_code == 200
    acts = [a for (a,) in owner("select action from audit where action in ('signin.unlocked', 'signin.lifted', 'account.rechecked') order by id")]
    assert acts == ["account.rechecked", "signin.unlocked", "signin.lifted"]
    hist = rita.get("/api/settings/history").json()
    assert {"signin.unlocked", "signin.lifted", "signin.locked"} <= {h["action"] for h in hist}
    # Lee's device is still banned for a day: Lee signs in from another browser
    sign_in(ctx, "lee@northgate.example", ctx.client(ip="203.0.113.9"))


def test_role_changes_need_a_fresh_code(ctx):
    rita = S["rita"]
    mo_id = owner("select id from account where email = 'mo@surge.example'")[0][0]
    owner("update session set code_at = now() - interval '11 minutes' where account_id = (select id from account where email = 'rita@surge.example')")
    assert rita.patch(f"/api/team/{mo_id}", json={"role": "admin"}).status_code == 428
    assert owner("select role from account where id = %s", (mo_id,)) == [("member",)]
    rita.post("/api/auth/recheck/start")
    assert rita.post("/api/auth/recheck/verify", json={"code": last_code(ctx, "rita@surge.example")}).status_code == 200
    assert rita.patch(f"/api/team/{mo_id}", json={"role": "admin"}).status_code == 200
    assert rita.patch(f"/api/team/{mo_id}", json={"role": "member"}).status_code == 200                # still fresh
    assert rita.patch(f"/api/team/{mo_id}", json={"all_rooms": True}).status_code == 200                # not a role change: never asked


def test_lock_lengths_are_admin_settings(ctx):
    rita = S["rita"]
    v = rita.get("/api/settings").json()
    assert {k: v["values"][k] for k in ("email_lock_hours", "ip_ban_hours", "device_ban_hours")} == {"email_lock_hours": 24, "ip_ban_hours": 24, "device_ban_hours": 24}
    assert v["bounds"]["email_lock_hours"] == {"min": 0, "max": 720}
    assert rita.patch("/api/settings", json={"email_lock_hours": 0, "ip_ban_hours": 2}).status_code == 200
    assert rita.patch("/api/settings", json={"device_ban_hours": 0}).status_code == 400
    c = ctx.client(ip="198.51.100.60")
    for _ in range(5):
        assert start(c, "zed@else.example").json() == {"sent": True}     # an address with no access is counted too
    assert start(c, "zed@else.example").status_code == 423
    assert owner("select ends_at is null from signin_block where kind = 'email' and email = 'zed@else.example' and lifted_at is null") == [(True,)]
    assert owner("select ends_at < now() + interval '2 hours 1 minute' from signin_block where kind = 'ip' and ip = '198.51.100.60'") == [(True,)]
    assert rita.patch("/api/settings", json={"email_lock_hours": 24, "ip_ban_hours": 24}).status_code == 200


# ---------------------------------------------------------------- devices
def test_devices_new_device_email_and_sign_out_everywhere(ctx):
    phone = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1"
    first = ctx.client(ua="Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Chrome/130.0 Safari/537.36")
    sent = len(ctx.mailer.sent)
    sign_in(ctx, "sam@northgate.example", first)                    # Sam's first sign-in: no new-device email
    assert not [s for to, s, _ in ctx.mailer.sent[sent:] if s == "Signed in on a new device"]
    old_token = first.cookies["vdr_s"]
    sign_in(ctx, "sam@northgate.example", first)                    # the same browser again: a fresh session id, the old one ended
    assert first.cookies["vdr_s"] != old_token
    assert owner("select revoked_at is not null from session where token_hash = sha256(%s::bytea)", (old_token.encode(),)) == [(True,)]
    assert not [s for to, s, _ in ctx.mailer.sent[sent:] if s == "Signed in on a new device"]
    second = sign_in(ctx, "sam@northgate.example", ctx.client(ua=phone))
    news = [(to, b) for to, s, b in ctx.mailer.sent[sent:] if s == "Signed in on a new device"]
    assert len(news) == 1 and news[0][0] == "sam@northgate.example" and "Safari on iPhone" in news[0][1]
    full = ctx.mailer.full[-1]
    assert full["kind"] == "new_device" and "<html>" in full["html"] and "Sign out everywhere" in full["html"]
    devs = second.get("/api/account").json()["sessions"]
    assert len(devs) == 2 and [d["current"] for d in devs] == [True, False] and all("id" in d and "place" in d for d in devs)
    mine = devs[0]["id"]
    assert second.post(f"/api/account/sessions/{mine}/end").status_code == 400                       # this device: use Sign out
    assert second.post(f"/api/account/sessions/{devs[1]['id']}/end").status_code == 200
    assert first.get("/api/me").status_code == 401
    third = sign_in(ctx, "sam@northgate.example", ctx.client(ua="Mozilla/5.0 (Windows NT 10.0) Edg/130.0"))
    assert third.post("/api/account/sign-out-everywhere").json()["ended"] == 2
    assert third.get("/api/me").status_code == 401 and second.get("/api/me").status_code == 401
    assert {a for (a,) in owner("select action from audit where actor_id = (select id from account where email = 'sam@northgate.example')")} >= {
        "account.session_ended", "account.signed_out_everywhere"}


def test_more_than_three_devices_in_a_day_is_an_audit_line_in_activity(ctx):
    rita = S["rita"]
    room = rita.post("/api/rooms", json={"name": "Project Willow", "kind": "deal"}).json()["id"]
    g = rita.post(f"/api/rooms/{room}/groups", json={"name": "Lenders", "days": 30}).json()["id"]
    assert rita.post(f"/api/groups/{g}/members", json={"email": "kim@northgate.example"}).status_code == 200
    for k in range(3):                                               # Kim already has one device from above; three more
        sign_in(ctx, "kim@northgate.example", ctx.client(ip=f"198.51.100.{70 + k}"))
    act = rita.get(f"/api/rooms/{room}/activity").json()
    assert [a["detail"]["devices"] for a in act if a["action"] == "account.many_devices"] == [4], (
        owner("select action, room_id, detail from audit where action = 'account.many_devices'"),
        owner("select m.status, g.room_id from membership m join room_group g on g.id = m.group_id join account a on a.id = m.account_id where a.email = 'kim@northgate.example'"),
        owner("select count(*) from account_device ad join account a on a.id = ad.account_id where a.email = 'kim@northgate.example'"), act[:3])
    sign_in(ctx, "kim@northgate.example", ctx.client(ip="198.51.100.80"))
    assert len([a for a in rita.get(f"/api/rooms/{room}/activity").json() if a["action"] == "account.many_devices"]) == 1   # once a day


def test_link_sign_in_is_counted_and_refused_the_same_way(ctx):
    rita = S["rita"]
    owner("delete from signin_count")
    c = ctx.client(ip="198.51.100.90")
    r = c.post("/api/l/" + "A" * 32 + "/start", json={"email": "max@northgate.example"})
    assert (r.status_code, r.json()["detail"]) == (423, REFUSED)      # the address is locked from before: refused before the link is looked at
    assert owner("select count(*) from signin_block where kind = 'email' and email = 'max@northgate.example' and lifted_at is null") == [(1,)]
    assert rita is not None


# ---------------------------------------------------------------- email
class FakeSmtp(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, fail=0):
        self.got, self.fail = [], fail
        super().__init__(("127.0.0.1", 0), _SmtpHandler)


class _SmtpHandler(socketserver.StreamRequestHandler):
    def handle(self):
        w = lambda s: self.wfile.write((s + "\r\n").encode())   # noqa: E731
        w("220 fake ESMTP")
        frm, rcpt = None, []
        while True:
            line = self.rfile.readline().decode(errors="replace").rstrip("\r\n")
            if not line:
                return
            cmd = line.split(" ")[0].upper()
            if cmd in ("EHLO", "HELO"):
                w("250-fake")
                w("250 8BITMIME")
            elif cmd == "MAIL":
                if self.server.fail > 0:
                    self.server.fail -= 1
                    w("451 try again later")
                    continue
                frm = line
                w("250 ok")
            elif cmd == "RCPT":
                rcpt.append(line)
                w("250 ok")
            elif cmd == "DATA":
                w("354 go")
                data = []
                while True:
                    ln = self.rfile.readline().decode(errors="replace")
                    if ln in (".\r\n", ".\n", ""):
                        break
                    data.append(ln)
                self.server.got.append((frm, rcpt, "".join(data)))
                w("250 queued")
            elif cmd == "RSET":
                w("250 ok")
            elif cmd == "QUIT":
                w("221 bye")
                return
            else:
                w("502 no")


@pytest.fixture
def smtp():
    s = FakeSmtp()
    t = threading.Thread(target=s.serve_forever, daemon=True)
    t.start()
    yield s
    s.shutdown()
    s.server_close()


def test_smtp_sender_against_a_local_fake_server(smtp):
    cfg = SmtpConfig("127.0.0.1", smtp.server_address[1], sender="Surge data room <rooms@surgepe.example>", reply_to="help@surgepe.example", tls=False)
    m = M.code_mail("482913", 10)
    SmtpSender(cfg).send("jane@northgate.example", m.subject, m.text, m.html)
    frm, rcpt, data = smtp.got[0]
    assert "rooms@surgepe.example" in frm and "jane@northgate.example" in rcpt[0]
    assert "Subject: Your sign-in code" in data and "Reply-To: help@surgepe.example" in data
    assert "text/plain" in data and "text/html" in data and "multipart/alternative" in data
    # with TLS required, a server that does not offer STARTTLS is refused before any password is sent
    with pytest.raises(Exception, match="STARTTLS"):
        SmtpSender(SmtpConfig("127.0.0.1", smtp.server_address[1], user="u", password="p")).send("x@y.example", "s", "t")


def test_log_mode_is_unchanged_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("VDR_MAIL_MODE", raising=False)
    m = M.mailer_from_env(APP, Master(os.urandom(32)), str(tmp_path / "mail.log"))
    assert type(m) is M.LogMailer
    m.send("a@b.example", "Hello", "Body line")
    text = (tmp_path / "mail.log").read_text()
    assert re.fullmatch(r"--- \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC\nTo: a@b.example\nSubject: Hello\n\nBody line\n\n", text)
    monkeypatch.setenv("VDR_MAIL_MODE", "smtp")
    with pytest.raises(RuntimeError, match="VDR_SMTP_HOST"):
        M.mailer_from_env(APP, Master(os.urandom(32)), str(tmp_path / "mail.log"))       # smtp without a host stops at start
    monkeypatch.setenv("VDR_MAIL_MODE", "carrier pigeon")
    with pytest.raises(RuntimeError):
        M.mailer_from_env(APP, Master(os.urandom(32)), str(tmp_path / "mail.log"))


def test_outbox_is_encrypted_urgent_first_and_retries_with_backoff(ctx):
    owner("delete from job where kind = 'send_mail'")
    master = Master(os.urandom(32))
    ob = OutboxMailer(APP, master)
    m = M.code_mail("482913", 10)
    ob.send("jane@northgate.example", m.subject, m.text, m.html, m.kind, m.priority)
    ob.send("jane@northgate.example", "A notice", "Plain notice", kind="notice")
    rows = owner("select id, body, priority, status from mail_outbox order by created_at")
    assert [(r[2], r[3]) for r in rows] == [(10, "queued"), (100, "queued")]
    assert b"482913" not in bytes(rows[0][1]) and b"Your code" not in bytes(rows[0][1])          # never stored as text
    assert owner("select priority from job where kind = 'send_mail' order by priority, id") == [(10,), (100,)]
    mid = str(rows[0][0])
    calls = []

    def flaky(to, subject, text, html):
        calls.append(subject)
        if len(calls) < 3:
            raise OSError("connection refused")

    with psycopg.connect(WORKER, autocommit=True) as c:
        c.execute("set search_path = vdr, public")
        assert mail_jobs.deliver(c, master, mid, flaky) == "retry"
        assert owner("select attempts, status, next_at > now() + interval '50 seconds', last_error from mail_outbox where id = %s", (mid,)) == [
            (1, "queued", True, "OSError: connection refused")]
        assert mail_jobs.deliver(c, master, mid, flaky) == "skipped"                               # not due yet
        owner("update mail_outbox set next_at = now() where id = %s", (mid,))
        assert mail_jobs.deliver(c, master, mid, flaky) == "retry"
        assert owner("select next_at between now() + interval '110 seconds' and now() + interval '130 seconds' from mail_outbox where id = %s", (mid,)) == [(True,)]
        owner("update mail_outbox set next_at = now() where id = %s", (mid,))
        assert c.execute("select mail_requeue_due()").fetchone()[0] in (0, 1)                     # a job is already waiting for it
        assert mail_jobs.deliver(c, master, mid, flaky) == "sent"
        assert owner("select status, body is null, sent_at is not null, attempts from mail_outbox where id = %s", (mid,)) == [("sent", True, True, 3)]
        other = str(rows[1][0])
        owner("update mail_outbox set attempts = %s where id = %s", (len(mail_jobs.BACKOFF), other))
        assert mail_jobs.deliver(c, master, other, lambda *a: (_ for _ in ()).throw(OSError("no"))) == "failed"
        assert owner("select status, body is null from mail_outbox where id = %s", (other,)) == [("failed", True)]
    ob.close()


def test_send_mail_runs_under_the_real_supervisor(tmp_path, smtp):
    """The job kind starts the way the live unit starts the worker (`python -m dataroom.jobs`), with every
    *_jobs module, in SMTP mode against the fake server. Also measures email-in-the-outbox to accepted-by-SMTP."""
    owner("delete from job where kind = 'send_mail'")
    key = os.urandom(32)
    env = {**os.environ, "VDR_CGROUPS": "0", "VDR_RAM_BUDGET": "4000", "VDR_STORE_DIR": str(tmp_path / "store"),
           "VDR_MAIL_LOG": str(tmp_path / "mail.log"), "PYTHONPATH": str(BACKEND), "VDR_POOLS": "", "VDR_MASTER_KEY": key.hex(),
           "VDR_MAIL_MODE": "smtp", "VDR_SMTP_HOST": "127.0.0.1", "VDR_SMTP_PORT": str(smtp.server_address[1]),
           "VDR_SMTP_FROM": "Surge data room <rooms@surgepe.example>", "VDR_SMTP_TLS": "0"}
    log = open(tmp_path / "supervisor.log", "w")
    sup = subprocess.Popen([sys.executable, "-m", "dataroom.jobs", "mail"], cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        time.sleep(3)                                                 # the supervisor is up and idle, as live
        ob = OutboxMailer(APP, Master(key))
        m = M.code_mail("482913", 10)
        t0 = time.perf_counter()
        ob.send("jane@northgate.example", m.subject, m.text, m.html, m.kind, m.priority)
        deadline = time.monotonic() + 60
        while not smtp.got and time.monotonic() < deadline and sup.poll() is None:
            time.sleep(0.05)
        TIMINGS["code queued to accepted by SMTP, cold mail pool"] = time.perf_counter() - t0
        t1 = time.perf_counter()
        ob.send("jane@northgate.example", m.subject, m.text, m.html, m.kind, m.priority)
        while len(smtp.got) < 2 and time.monotonic() < deadline and sup.poll() is None:
            time.sleep(0.05)
        TIMINGS["code queued to accepted by SMTP, warm mail pool"] = time.perf_counter() - t1
        ob.close()
        text = (tmp_path / "supervisor.log").read_text()
        assert sup.poll() is None, text[-3000:]
        assert "mail 0..2 x 128 MB" in text, text[-3000:]
        assert len(smtp.got) == 2 and "Your sign-in code" in smtp.got[0][2], text[-3000:]
        assert owner("select count(*) from mail_outbox where status = 'sent' and body is null") >= [(2,)]
        assert "Traceback" not in text
    finally:
        sup.send_signal(signal.SIGTERM)                               # by its own PID
        try:
            sup.wait(30)
        except subprocess.TimeoutExpired:
            sup.kill()
            sup.wait(10)
        log.close()
        owner("delete from job where kind = 'send_mail'")


def test_timings(ctx):
    """Sign-in from email to inside, measured here (TestClient, test database, no network)."""
    c = ctx.client(ip="198.51.100.200")
    runs = []
    for _ in range(5):
        t0 = time.perf_counter()
        assert start(c, "jane@northgate.example").status_code == 200
        assert verify(c, "jane@northgate.example", last_code(ctx, "jane@northgate.example")).status_code == 200
        assert c.get("/api/me").status_code == 200
        runs.append(time.perf_counter() - t0)
    TIMINGS["start + verify + /api/me, median of 5"] = sorted(runs)[2]
    print("\nTIMINGS " + "; ".join(f"{k}: {v * 1000:.0f} ms" for k, v in TIMINGS.items()))
