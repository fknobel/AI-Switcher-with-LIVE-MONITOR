#!/usr/bin/env python3
"""Diff the last parity run's log dirs entry by entry."""
import json, os, re

BASE = "/tmp/p1_parity"


def norm(e):
    e = dict(e)
    e.pop("timestamp", None)
    e.pop("duration_sec", None)
    return e


def load(d):
    out = {}
    for fn in sorted(os.listdir(d)):
        if fn.startswith("ai_log_") and fn.endswith(".jsonl"):
            m = re.match(r"ai_log_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_(.+)\.jsonl", fn)
            key = m.group(1)
            with open(os.path.join(d, fn)) as f:
                out.setdefault(key, []).extend(norm(json.loads(l)) for l in f if l.strip())
    return out


a = load(f"{BASE}/logs_py")
b = load(f"{BASE}/logs_rs")
print("keys py:", sorted(a))
print("keys rs:", sorted(b))
for k in sorted(set(a) | set(b)):
    ea, eb = a.get(k, []), b.get(k, [])
    if len(ea) != len(eb):
        print(f"\n{k}: COUNT py={len(ea)} rs={len(eb)}")
    for i in range(max(len(ea), len(eb))):
        x = ea[i] if i < len(ea) else None
        y = eb[i] if i < len(eb) else None
        if x != y:
            print(f"\n{k}[{i}] DIFF:")
            if x is None:
                print("  py: MISSING"); print("  rs:", json.dumps(y, ensure_ascii=False)[:400]); continue
            if y is None:
                print("  rs: MISSING"); print("  py:", json.dumps(x, ensure_ascii=False)[:400]); continue
            for f in sorted(set(x) | set(y)):
                if x.get(f) != y.get(f):
                    print(f"  field {f}:\n    py={json.dumps(x.get(f), ensure_ascii=False)[:300]}\n    rs={json.dumps(y.get(f), ensure_ascii=False)[:300]}")

# index diff
ia = json.load(open(f"{BASE}/logs_py/ai_logs_index.json"))["files"]
ib = json.load(open(f"{BASE}/logs_rs/ai_logs_index.json"))["files"]
def key2(fn):
    return re.match(r"ai_log_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_(.+)\.jsonl", fn).group(1)
da = {key2(k): v for k, v in ia.items()}
db = {key2(k): v for k, v in ib.items()}
for k in sorted(set(da) | set(db)):
    x, y = da.get(k), db.get(k)
    if x != y:
        print(f"\nINDEX {k} DIFF:")
        if x is None or y is None:
            print("  py=", x, " rs=", y); continue
        for f in ("tokens", "tg_tok_s", "pp_tok_s", "_tg_ms", "_pp_ms"):
            if x.get(f) != y.get(f):
                print(f"  {f}: py={x.get(f)} rs={y.get(f)}")