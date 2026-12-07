"""Package X: what base to make Office deltas against, and what they cost (docs/DECISIONS.md, "Office deltas").

Generated files only (no room documents are read): a text-only Word file, a text-only spreadsheet of about
5 MB, a Word file and a deck with photos of about 5 MB, and a deck of about 100 MB. Each is edited three
times the way Collabora does it (one small change in the XML, then opened and saved by LibreOffice
headless, the engine Collabora runs), each edit made on the file the previous edit saved:

    orig -> e1 -> e2 -> e3

and the delta of every edit is measured against each base we could keep:
    orig   the uploaded original (always kept, immutable)
    norm   the original saved once by LibreOffice with no change (would have to be made and kept)
    e1     the first edit, when it was kept whole (a LibreOffice-saved file we already have)
Then the chosen delta is rebuilt and proved, timed (median of 5).

usage: nice -n 19 ionice -c3 taskset -c 4,5 python measure_ozdelta.py WORKDIR [--big]
"""
import base64
import io
import json
import re
import shutil
import statistics
import subprocess
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from dataroom import ozdelta as oz  # noqa: E402

work = Path(sys.argv[1]).resolve()
big = "--big" in sys.argv or "--only-big" in sys.argv
small = "--only-big" not in sys.argv
work.mkdir(parents=True, exist_ok=True)
PROFILE = f"file://{work}/lo-profile"
FILTER = {"docx": "docx:MS Word 2007 XML", "xlsx": "xlsx:Calc MS Excel 2007 XML", "pptx": "pptx:Impress MS PowerPoint 2007 XML"}


def lo(src: Path, to: str, outdir: Path) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    t = time.perf_counter()
    r = subprocess.run(["soffice", f"-env:UserInstallation={PROFILE}", "--headless", "--norestore", "--nolockcheck",
                        "--convert-to", FILTER.get(to, to), "--outdir", str(outdir), str(src)], capture_output=True, timeout=1200)
    out = outdir / (src.stem + "." + to)
    if r.returncode or not out.exists():
        raise RuntimeError(r.stderr.decode()[-300:])
    lo.last = time.perf_counter() - t
    return out


def photo(seed: int, w: int = 1600, h: int = 1200) -> bytes:
    from PIL import Image
    import numpy as np
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w]
    base = (np.sin(x / (40 + seed)) * 60 + np.cos(y / (55 + seed)) * 60 + 128)[..., None] + rng.normal(0, 25, (h, w, 3))
    b = io.BytesIO()
    Image.fromarray(np.clip(base, 0, 255).astype(np.uint8)).save(b, "JPEG", quality=88)
    return b.getvalue()


NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
      'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
      'xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0" '
      'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" office:version="1.3"')
WORDS = "revenue margin customer contract renewal pricing churn backlog supplier facility headcount forecast".split()


def para(i: int) -> str:
    return " ".join(WORDS[(i * 7 + k) % len(WORDS)] for k in range(40)) + f" ({i})."


def fodt(n_par: int, pics: list[bytes]) -> str:
    body = "".join(f"<text:p>{para(i)}</text:p>" for i in range(n_par))
    for k, p in enumerate(pics):
        body += (f'<text:p><draw:frame draw:name="f{k}" text:anchor-type="as-char" svg:width="15cm" svg:height="11.25cm"><draw:image>'
                 f'<office:binary-data>{base64.b64encode(p).decode()}</office:binary-data></draw:image></draw:frame></text:p>')
    return f'<?xml version="1.0"?><office:document {NS} office:mimetype="application/vnd.oasis.opendocument.text"><office:body><office:text>{body}</office:text></office:body></office:document>'


def fodp(pics: list[bytes]) -> str:
    pages = ""
    for k, p in enumerate(pics):
        pages += (f'<draw:page draw:name="s{k}"><draw:frame svg:x="1cm" svg:y="3cm" svg:width="20cm" svg:height="15cm"><draw:text-box>'
                  f'<text:p>Slide {k} {para(k)[:60]}</text:p></draw:text-box></draw:frame>'
                  f'<draw:frame svg:x="1cm" svg:y="5cm" svg:width="12cm" svg:height="9cm"><draw:image><office:binary-data>'
                  f'{base64.b64encode(p).decode()}</office:binary-data></draw:image></draw:frame></draw:page>')
    return f'<?xml version="1.0"?><office:document {NS} office:mimetype="application/vnd.oasis.opendocument.presentation"><office:body><office:presentation>{pages}</office:presentation></office:body></office:document>'


def csv(rows: int) -> str:
    return "\n".join(",".join([f"r{r}", *(str((r * 31 + c * 17) % 100003 / 7) for c in range(10))]) for r in range(rows))


def edit(src: Path, kind: str, dst: Path, k: int) -> None:
    """One small change in the package XML (as a person typing one thing)."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        done = False
        for info in zin.infolist():
            data = zin.read(info)
            if not done and kind == "docx" and info.filename == "word/document.xml":
                data, n = re.subn(rb"(<w:t(?: [^>]*)?>)([^<]+)(</w:t>)", rb"\1\2 Edit " + str(k).encode() + rb".\3", data, count=1)
                done = n > 0
            elif not done and kind == "xlsx" and re.fullmatch(r"xl/worksheets/sheet\d+\.xml", info.filename):
                data, n = re.subn(rb"<v>(\d+)(\.\d+)?</v>", lambda m: b"<v>" + str(int(m.group(1)) + 7 + k).encode() + b"</v>", data, count=1)
                done = n > 0
            elif not done and kind == "pptx" and re.fullmatch(r"ppt/slides/slide\d+\.xml", info.filename):
                data, n = re.subn(rb"(<a:t>)([^<]+)(</a:t>)", rb"\1\2 (edit " + str(k).encode() + rb")\3", data, count=1)
                done = n > 0
            zout.writestr(info, data)
    if not done:
        raise RuntimeError("nothing to edit")


def foreign(src: Path, dst: Path) -> None:
    """Make a LibreOffice-made file look made by another program, as uploads are (Word, Excel, PowerPoint):
    every XML part's bytes differ (a newline after the declaration; same meaning) and the zip is deflated at
    another level. Pictures keep their bytes, as they do when an Office file is saved by LibreOffice."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        # pictures named as another program names them (LibreOffice names them its own way on save)
        media = [i.filename for i in zin.infolist() if "/media/" in i.filename]
        for info in zin.infolist():
            data = zin.read(info)
            name = info.filename
            if name.endswith((".xml", ".rels")):
                data = data.replace(b"?>", b"?>\r\n", 1)
                for m in media:
                    base = m.rsplit("/", 1)[1].encode()
                    data = data.replace(b"media/" + base, b"media/upload_" + base)
            if name in media:
                d, b = name.rsplit("/", 1)
                name = f"{d}/upload_{b}"
            zout.writestr(zipfile.ZipInfo(name, info.date_time), data, compress_type=zipfile.ZIP_DEFLATED)


def med(fn, n=5):
    ts = []
    for _ in range(n):
        t = time.perf_counter(); r = fn(); ts.append(time.perf_counter() - t)
    return statistics.median(ts) * 1000, r


def case(label: str, src: Path, kind: str) -> dict:
    d = work / label
    d.mkdir(exist_ok=True)
    orig = d / f"orig.{kind}"
    foreign(src, orig)
    norm = lo(orig, kind, d / "norm")
    files = {"orig": orig.read_bytes(), "norm": norm.read_bytes()}
    prev, lo_s = orig, []
    for k in (1, 2, 3):
        ed = d / f"edit{k}" / f"in.{kind}"
        ed.parent.mkdir(exist_ok=True)
        edit(prev, kind, ed, k)
        prev = lo(ed, kind, d / f"e{k}")
        lo_s.append(round(lo.last, 2))
        files[f"e{k}"] = prev.read_bytes()
    res = {"kind": kind, "orig_bytes": len(files["orig"]), "lo_save_s": lo_s, "edits": {}}
    for k in (1, 2, 3):
        saved = files[f"e{k}"]
        row = {"whole": len(saved)}
        for b in ("orig", "norm", "e1"):
            if b == "e1" and k == 1:
                continue
            m = oz.make(files[b], saved)
            row[f"vs_{b}"] = {"delta": len(m.delta), "share": round(len(m.delta) / len(saved), 4), "changed": m.changed,
                              "renamed": m.renamed, "same": m.from_base, "removed": m.removed, "parts": m.parts}
        bases = [files["orig"]] + ([files["e1"]] if k > 1 else [])
        t_dec, o = med(lambda: oz.decide(bases, saved, min_bytes=0), 3)
        row["decide"] = {"form": o.form, "base": ["orig", "e1"][o.base] if o.base is not None else None, "reason": o.reason,
                         "ms_median": round(t_dec, 1), **o.stats}
        if o.form == "delta":
            t_app, rebuilt = med(lambda: oz.apply(bases[o.base], o.delta))
            oz.prove(saved, rebuilt)
            row["apply_ms_median"] = round(t_app, 1)
            # the slow way, for comparison: inflate every part and deflate it again
            def rezip():
                zs = zipfile.ZipFile(io.BytesIO(saved))
                b = io.BytesIO()
                with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                    for i in zs.infolist():
                        z.writestr(i.filename, zs.read(i))
                return b.getvalue()
            row["rezip_ms_median"] = round(med(rezip, 3)[0], 1)
        res["edits"][f"e{k}"] = row
    shutil.rmtree(d)
    print(label, json.dumps(res), flush=True)
    return res


out = {}
src = work / "src"
src.mkdir(exist_ok=True)


def run_small():
    (src / "word_text.fodt").write_text(fodt(60, []))
    out["word_text_small"] = case("word_text_small", lo(src / "word_text.fodt", "docx", src), "docx")
    (src / "word_long.fodt").write_text(fodt(4000, []))
    out["word_text_long"] = case("word_text_long", lo(src / "word_long.fodt", "docx", src), "docx")
    (src / "sheet_big.csv").write_text(csv(60000))
    out["sheet_text_big"] = case("sheet_text_big", lo(src / "sheet_big.csv", "xlsx", src), "xlsx")
    (src / "word_pics.fodt").write_text(fodt(60, [photo(k) for k in range(5)]))
    out["word_photos_5MB"] = case("word_photos_5MB", lo(src / "word_pics.fodt", "docx", src), "docx")
    (src / "deck_pics.fodp").write_text(fodp([photo(k + 10) for k in range(5)]))
    out["deck_photos_5MB"] = case("deck_photos_5MB", lo(src / "deck_pics.fodp", "pptx", src), "pptx")


if small:
    run_small()
if big:
    (src / "deck_big.fodp").write_text(fodp([photo(k + 100) for k in range(104)]))
    out["deck_photos_100MB"] = case("deck_photos_100MB", lo(src / "deck_big.fodp", "pptx", src), "pptx")
shutil.rmtree(src)
shutil.rmtree(work / "lo-profile", ignore_errors=True)
(work / "result.json").write_text(json.dumps(out, indent=1))
