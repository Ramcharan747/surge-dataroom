import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
# Tests start their own document service on a throwaway spool. Never fall back to the live one.
os.environ["VDR_CONVERT_DIR"] = "/nonexistent/vdr-test-spool"
# Tests talk to a stand-in for clamd (tests/fake_clamd.py), never to a real one.
_SCRATCH = Path(tempfile.mkdtemp(prefix="vdr-test-"))
os.environ["VDR_CLAMD_SOCKET"] = str(_SCRATCH / "clamd.ctl")
# Every version read for search in other tests is read without OCR (index jobs only), so a picture-only
# test PDF never waits on Tesseract. test_search and test_textindex pass their OCR (a double, or the
# real one) explicitly.
os.environ.setdefault("VDR_OCR", "0")
# Firm icons (orgicon.py) are never fetched from the internet in tests: every firm a test adds queues an
# icon job, and the worker then does nothing. test_orgicon passes its own stand-in for the network.
os.environ["VDR_ICONS"] = "0"


@pytest.fixture(scope="session", autouse=True)
def services():
    """One fake clamd and one document service for the whole run. Modules that start their own
    document service (with soffice) keep using theirs; everything else, including the worker's
    stages, uses this one."""
    from dataroom import convert
    from fake_clamd import FakeClamd
    clamd = FakeClamd(Path(os.environ["VDR_CLAMD_SOCKET"])).start()
    spool = _SCRATCH / "spool"
    spool.mkdir()
    stop = threading.Event()
    t = threading.Thread(target=convert.serve, args=(spool, 2, stop), daemon=True)
    t.start()
    for _ in range(100):
        if (spool / ".alive").exists():
            break
        time.sleep(0.05)
    old = convert.SPOOL
    convert.SPOOL = spool
    yield {"clamd": clamd, "spool": spool}
    convert.SPOOL = old
    stop.set()
    t.join(timeout=30)
    clamd.stop()
    shutil.rmtree(_SCRATCH, ignore_errors=True)
