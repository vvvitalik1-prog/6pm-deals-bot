#!/usr/bin/env python3
"""Merge two bot state files (union of posted items and price cache; newer entries win).
Usage: merge_state.py base.json local.json > merged.json"""
import json
import sys


def load(p):
    try:
        return json.load(open(p))
    except Exception:
        return {"posted": {}, "ua_cache": {}}


a, b = load(sys.argv[1]), load(sys.argv[2])
out = {}
for key in ("posted", "ua_cache", "failed"):
    merged = dict(a.get(key) or {})
    for k, v in (b.get(key) or {}).items():
        tv = v.get("t", 0) if isinstance(v, dict) else v
        tm = (merged[k].get("t", 0) if isinstance(merged[k], dict) else merged[k]) if k in merged else -1
        if k not in merged or tv >= tm:
            merged[k] = v
    out[key] = merged
out["last_run"] = max(a.get("last_run", 0), b.get("last_run", 0))
out["last_loud"] = max(a.get("last_loud", ""), b.get("last_loud", ""))
json.dump(out, sys.stdout, ensure_ascii=False, indent=1)
