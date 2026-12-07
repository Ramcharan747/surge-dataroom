"""Would a local language model (spaCy's small English model) find names better than the rules?

Run in a throwaway venv that has spaCy and en_core_web_sm (never the app's venv):
    cd backend && /tmp/vdr-redactsuggest-ner/bin/python ../scripts/suggest_ner_bench.py
Prints load time and memory, names precision and recall on both synthetic sets for rules alone,
the model alone and both, and the model's time on the 100-page document.
"""
import resource
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import suggest_eval as ev  # noqa: E402
from suggest_eval import rc, suggest  # noqa: E402

rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
t = time.perf_counter()
import spacy  # noqa: E402
nlp = spacy.load("en_core_web_sm", exclude=["parser", "lemmatizer", "tagger", "attribute_ruler", "senter"])
load = time.perf_counter() - t
rss1 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def ner(text):
    return [(e.start_char, e.end_char) for e in nlp(text).ents if e.label_ == "PERSON"]


print(f"spaCy {spacy.__version__}, en_core_web_sm: load {load:.2f} s, memory +{(rss1 - rss0) / 1024:.0f} MB")
for name, docs in (("tuning set", rc.corpus()), ("held-out set", rc.holdout())):
    for label, kw in (("rules", {}), ("model only", {"ner": ner, "name_rules": False}), ("rules + model", {"ner": ner})):
        st, _, _ = ev.evaluate(docs, **kw)
        n = st["name"]
        print(f"{name:<13} {label:<14} names: planted {n['planted']}, found {n['found']} ({n['found'] / n['planted']:.1%}), "
              f"suggested {n['suggested']}, right {n['right']} ({n['right'] / max(1, n['suggested']):.1%})")
d = rc.long_doc(100)
with tempfile.TemporaryDirectory() as tmp:
    pages = ev.pages_of(rc.build(d, Path(tmp) / "long.pdf"))
t = time.perf_counter()
for p in pages:
    ner(p.body)
print(f"model on 100 pages ({sum(len(p.words) for p in pages)} words): {time.perf_counter() - t:.2f} s; "
      f"peak memory {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB")
