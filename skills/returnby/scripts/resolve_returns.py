"""Resolve an order: per-item final action, last date and certainty, with the exact policy words.

  python3 skills/returnby/scripts/resolve_returns.py FILE          # pasted text (.txt), .eml or simulated screenshot (.png)
  python3 skills/returnby/scripts/resolve_returns.py -             # read the email text from stdin
  python3 skills/returnby/scripts/resolve_returns.py --sample can-i-return
Options: --today YYYY-MM-DD (evaluate as of a date), --membership TIER, --note "seller return note" (repeatable).
"""
from __future__ import annotations

import argparse
import base64
import sys

from _client import brief, call, client, emit

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?")
    ap.add_argument("--sample")
    ap.add_argument("--today")
    ap.add_argument("--membership")
    ap.add_argument("--note", action="append", default=[])
    a = ap.parse_args()
    from decisionkit.core.ids import pin_clock
    if a.today:
        pin_clock(f"{a.today}T20:00:00Z")
    if a.sample:
        payload = {"sample": a.sample}
    elif a.file == "-":
        payload = {"source": {"kind": "paste", "text": sys.stdin.read()}}
    elif a.file:
        if a.file.lower().endswith(".png"):
            payload = {"source": {"kind": "screenshot", "data_base64": base64.b64encode(open(a.file, "rb").read()).decode()}}
        else:
            payload = {"source": {"kind": "eml" if a.file.lower().endswith(".eml") else "paste",
                                  "text": open(a.file, encoding="utf-8", errors="replace").read()}}
    else:
        ap.error("give a FILE, - or --sample NAME")
    if a.membership:
        payload["membership"] = a.membership
    if a.note:
        payload["terms"] = a.note
    try:
        emit(brief(call(client(), "POST", "/returns/resolve", payload)))
    except (ValueError, PermissionError) as exc:
        emit({"error": str(exc)})
        sys.exit(2)
