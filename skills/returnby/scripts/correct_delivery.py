"""Correct a delivery date and show what changed (dates recomputed, old reminders replaced).

  python3 skills/returnby/scripts/correct_delivery.py --sample can-i-return --line trail-running-shoes --date 2026-12-03
Without --line the date applies to every item. Runs signed in (a demo handle) so reminders exist to be replaced.
"""
from __future__ import annotations

import argparse

from _client import brief, call, client, emit

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", default="can-i-return")
    ap.add_argument("--line")
    ap.add_argument("--date", required=True)
    ap.add_argument("--today", default="2026-12-02")
    a = ap.parse_args()
    from decisionkit.core.ids import pin_clock
    pin_clock(f"{a.today}T18:00:00Z")
    c = client()
    c.sign_in("skill-demo")
    first = call(c, "POST", "/returns/resolve", {"sample": a.sample, "remind": True})
    key = f"overrides.items.{a.line}.delivered_on" if a.line else "overrides.delivered_on"
    fixed = c.kit.correct(c.token, first["result_id"], {key: a.date}, reason="delivery date corrected")
    emit({"before": brief(first), "after": brief(fixed["result"])})
