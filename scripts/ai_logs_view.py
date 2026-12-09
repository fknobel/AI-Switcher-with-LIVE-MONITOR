#!/usr/bin/env python3
import os, json
from ai_config import load_config

cfg = load_config()
idx_path = os.path.join(cfg["logging"]["log_dir"], "ai_logs_index.json")
if not os.path.exists(idx_path):
    print(f"No index file found at: {idx_path}")
    raise SystemExit(0)

data = json.load(open(idx_path, encoding="utf-8")).get("files", {})
print(f"{'File':46s} | {'Req':>4s} | {'In Tok':>8s} | {'Out Tok':>8s} | {'TG Min/Avg/Max':>18s} | {'PP Avg':>7s}")
print("-" * 105)
for fn, r in data.items():
    tg, pp, tk = r.get("tg_tok_s", {}), r.get("pp_tok_s", {}), r.get("tokens", {})
    tg_s = f"{tg.get('min') or 0:.0f}/{tg.get('avg') or 0:.1f}/{tg.get('max') or 0:.0f}"
    print(f"{fn[:46]:46s} | {r.get('requests',0):4d} | {tk.get('in_total',0):8d} | {tk.get('out_total',0):8d} | {tg_s:>18s} | {pp.get('avg') or 0:7.0f}")
