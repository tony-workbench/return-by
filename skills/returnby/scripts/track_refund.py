"""Record return and refund stages for one item (requested, shipped_back, received, refunded_partial, refunded_full).

  python3 skills/returnby/scripts/track_refund.py --line studio-wireless-headphones --stage shipped_back --tracking 1Z999EXAMPLE
  python3 skills/returnby/scripts/track_refund.py --line studio-wireless-headphones --stage refunded_full --amount 89.00 --confirmed
Recording is for the person's own tracking: nothing is sent to the merchant. Only refunds the person confirms are counted.
"""
from __future__ import annotations

import argparse

from _client import call, client, emit

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", default="can-i-return")
    ap.add_argument("--line", required=True)
    ap.add_argument("--stage", required=True)
    ap.add_argument("--tracking")
    ap.add_argument("--code")
    ap.add_argument("--amount")
    ap.add_argument("--fee")
    ap.add_argument("--confirmed", action="store_true")
    ap.add_argument("--today", default="2026-12-05")
    a = ap.parse_args()
    from decisionkit.core.ids import pin_clock
    pin_clock(f"{a.today}T18:00:00Z")
    c = client()
    c.sign_in("skill-demo")
    r = call(c, "POST", "/returns/resolve", {"sample": a.sample})
    p = {"order_key": r["data"]["order_key"], "line_key": a.line, "stage": a.stage, "user_confirmed": a.confirmed}
    if a.tracking:
        p["tracking_number"] = a.tracking
    if a.code:
        p["return_code"] = a.code
    if a.amount:
        p["refund_amount"] = a.amount
    if a.fee:
        p["fees"] = [{"label": "fee", "amount": a.fee}]
    out = call(c, "POST", "/returns/refund", p)
    emit({"status": out["status"], "refund": out["data"]["refund"], "follow_up": out["data"]["follow_up"], "note": out["data"]["note"],
          "missing": out["missing"], "rule_version": out["rule_version"]})
