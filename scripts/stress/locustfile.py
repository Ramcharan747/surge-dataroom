"""Load for the throwaway stress instance (Package L). Pinned: locust==2.47.0. Driven by scripts/stress/run.sh.

STRESS_MODE picks who is simulated:
  read    outside people (LPs) with a copy already made: sign in, open the room, open the quarterly report,
          page through it as the viewer does (every strip of each page at the person's screen width), and
          report the seconds read; then a new visit.
  drop    the same, for LPs who have never opened the report: the statement drop. Every one needs a marked
          copy made for them; the time to their first page is the custom request "first page (drop)".
  upload  Surge staff uploading a mix (PDF, Word, Excel, PowerPoint, images) at once; "upload to ready" is
          the time from the request to the file being ready.
  mix     search and Q&A: LPs search, ask questions and add comments; staff search and answer.
STRESS_DIR holds users.csv and seed.json from seed.py (and mix/ for uploads).
"""
from __future__ import annotations

import csv
import itertools
import json
import os
import random
import time
from pathlib import Path

from gevent.lock import Semaphore
from locust import HttpUser, between, events, task

DIR = Path(os.environ["STRESS_DIR"])
MODE = os.environ.get("STRESS_MODE", "read")
SEED = json.loads((DIR / "seed.json").read_text())
ROWS = list(csv.DictReader((DIR / "users.csv").open()))
H = {"x-requested-with": "dataroom", "sec-fetch-site": "same-origin"}
WIDTHS = [1280, 1536, 1920, 2560]          # common screen widths in device pixels, all on the ladder (768..4864 step 64)
WORDS = ["EBITDA", "Northgate", "capital call", "Willow", "distribution", "Granite", "NAV", "Summit", "Cedar", "revenue"]

_lock = Semaphore()


def _pool(rows):
    it = itertools.cycle(rows)
    def nxt():
        with _lock:
            return next(it)
    return nxt


_warm = _pool([r["email"] for r in ROWS if r["role"] == "lp" and r["warm_copy"] == "yes"])
_cold = _pool([r["email"] for r in ROWS if r["role"] == "lp" and not r["warm_copy"]])
_staff = _pool([r["email"] for r in ROWS if r["role"] == "staff" and r["email"] != "admin@surge.example"])
_mix = sorted((DIR / "mix").glob("*")) if (DIR / "mix").exists() else []


def custom(name: str, ms: float, ok: bool = True, size: int = 0, exc: Exception | None = None) -> None:
    events.request.fire(request_type="FLOW", name=name, response_time=ms, response_length=size,
                        exception=None if ok else (exc or Exception(name + " failed")), context={})


class Base(HttpUser):
    abstract = True

    def sign_in(self, email: str) -> bool:
        self.email = email
        r = self.client.post("/api/auth/start", json={"email": email}, headers=H, name="/api/auth/start")
        code = r.json().get("dev_code") if r.status_code == 200 else None
        if not code:
            return False
        r = self.client.post("/api/auth/verify", json={"email": email, "code": code}, headers=H, name="/api/auth/verify")
        return r.status_code == 200

    def get(self, path, name, **kw):
        return self.client.get(path, headers={**H, **kw.pop("headers", {})}, name=name, **kw)

    def post(self, path, name, **kw):
        return self.client.post(path, headers={**H, **kw.pop("headers", {})}, name=name, **kw)


class Reader(Base):
    """An outside person reading the quarterly report."""
    wait_time = between(5, 15)               # between visits
    weight = 1 if MODE in ("read", "drop") else 0

    def on_start(self):
        self.ok = self.sign_in((_cold if MODE == "drop" else _warm)())
        self.first_page_done = False
        if self.ok:
            self.get("/api/rooms", "/api/rooms")
            self.get(f"/api/rooms/{SEED['room']}", "/api/rooms/{rid}")

    def strip(self, sid, n, w, s, prefetch=False):
        """One strip; on "preparing" (their copy is being made) ask again as the viewer does, after 1.5 s."""
        t0 = time.monotonic()
        while True:
            with self.client.get(f"/api/sessions/{sid}/pages/{n}?w={w}&s={s}", headers={**H, **({"x-prefetch": "1"} if prefetch else {})},
                                 name=f"page strip w={w}" + (" (ahead)" if prefetch else ""), catch_response=True) as r:
                if r.status_code == 202:
                    r.success()
                    if prefetch or time.monotonic() - t0 > 1800:
                        return None
                    time.sleep(1.5)
                    continue
                if r.status_code == 429:
                    r.success()
                    time.sleep(2)
                    continue
                if r.status_code != 200:
                    r.failure(f"{r.status_code}")
                    return None
                return r

    @task
    def visit(self):
        if not self.ok:
            time.sleep(5)
            return
        t0 = time.monotonic()
        r = self.post(f"/api/files/{SEED['files']['report']}/open", "/api/files/{id}/open")
        if r.status_code not in (200, 202):
            return
        o = r.json()
        while r.status_code == 202 or not o.get("session_id"):          # held, or a branch not built: never the case here
            time.sleep(1.5)
            r = self.post(f"/api/files/{SEED['files']['report']}/open", "/api/files/{id}/open")
            o = r.json()
        sid, pages, w = o["session_id"], o["pages"], random.choice(WIDTHS)
        for n in range(1, pages + 1):
            first = self.strip(sid, n, w, 0)
            if first is None:
                return
            if n == 1 and MODE == "drop" and not self.first_page_done:
                self.first_page_done = True
                custom("first page (drop)", (time.monotonic() - t0) * 1000)
            for s in range(1, int(first.headers.get("X-Strips", "1"))):
                self.strip(sid, n, w, s)
            if n < pages:
                self.strip(sid, n + 1, w, 0, prefetch=True)              # the viewer fetches the next page ahead
            read = random.randint(3, 8)
            time.sleep(read)
            self.post(f"/api/sessions/{sid}/pages/{n}/seen", "/api/sessions/{sid}/pages/{n}/seen", json={"seconds": read})
        custom("whole visit", (time.monotonic() - t0) * 1000)


class Uploader(Base):
    """A Surge staff member uploading files, each to ready, at most STRESS_UPLOADS each (the 1 GB cap)."""
    wait_time = between(1, 4)
    weight = 1 if MODE == "upload" else 0

    def on_start(self):
        self.ok = self.sign_in(_staff())
        self.left = int(os.environ.get("STRESS_UPLOADS", "5"))

    @task
    def upload(self):
        if not self.ok or self.left <= 0 or not _mix:
            time.sleep(10)
            return
        self.left -= 1
        f = random.choice(_mix)
        t0 = time.monotonic()
        r = self.client.post(f"/api/folders/{SEED['folders']['Financials']}/files", headers=H, name="upload (request)",
                             files={"file": (f"{f.stem} {random.randint(0, 10**6)}{f.suffix}", f.read_bytes())})
        if r.status_code != 200:
            return
        up = r.json()["upload_id"]
        while time.monotonic() - t0 < 900:
            u = self.get(f"/api/uploads/{up}", "/api/uploads/{id}").json()
            if u["stage"] in ("ready", "held", "failed", "cancelled"):
                custom(f"upload to {u['stage']} ({f.suffix[1:]})", (time.monotonic() - t0) * 1000, u["stage"] == "ready", f.stat().st_size)
                return
            time.sleep(1)
        custom(f"upload to ready ({f.suffix[1:]})", (time.monotonic() - t0) * 1000, False)


_threads: list[str] = []


class Asker(Base):
    """An outside person searching, asking and commenting."""
    wait_time = between(3, 10)
    weight = 4 if MODE == "mix" else 0

    def on_start(self):
        self.ok = self.sign_in(_warm())

    @task(3)
    def search(self):
        if self.ok:
            self.get(f"/api/search?q={random.choice(WORDS)}&room_id={SEED['room']}", "/api/search (LP)")

    @task(1)
    def ask(self):
        if not self.ok:
            return
        r = self.post(f"/api/rooms/{SEED['room']}/threads", "/api/rooms/{rid}/threads (ask)",
                      json={"body": f"What drove {random.choice(WORDS)} in Q3? Load test question.", "file_id": SEED["files"]["report"], "page_no": 1})
        if r.status_code == 200:
            _threads.append(r.json()["id"])

    @task(1)
    def comment(self):
        if self.ok and _threads:
            self.post(f"/api/threads/{random.choice(_threads[-200:])}/comments", "/api/threads/{tid}/comments (LP)",
                      json={"body": "Following up on this. Load test comment."})

    @task(1)
    def threads(self):
        if self.ok:
            self.get(f"/api/rooms/{SEED['room']}/threads", "/api/rooms/{rid}/threads (list)")


class Answerer(Base):
    """A Surge staff member searching and answering questions."""
    wait_time = between(3, 10)
    weight = 1 if MODE == "mix" else 0

    def on_start(self):
        self.ok = self.sign_in(_staff())

    @task(2)
    def search(self):
        if self.ok:
            self.get(f"/api/search?q={random.choice(WORDS)}", "/api/search (staff, all rooms)")

    @task(1)
    def answer(self):
        if self.ok and _threads:
            self.post(f"/api/threads/{random.choice(_threads[-200:])}/comments", "/api/threads/{tid}/comments (staff)",
                      json={"body": "Answered: see page 2 of the Q3 report. Load test answer."})
