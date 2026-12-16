"""python3 -m decisionkit.returnby <command>

  demo                    the worked example (plan p.6): Harbor & Pine order delivered Dec 1 -> headphones ship by Dec 16,
                          shoes request by Dec 31, final-sale coat non-returnable; then a delivery-date correction with
                          "what changed" and the 3-day reminders
  resolve FILE|-          resolve an order email: pasted text, a .eml file or a simulated screenshot (.png from simocr)
  samples                 list the fictional sample orders
  sample NAME             resolve one sample (for example: can-i-return, holiday, third-party-note)
  case-a                  run Return By's step 04 of linked case A (plan p.8) and print the hand-off
  interruption            run the policy-service outage drill (plan p.8): save, add evidence, recover, one reminder

Everything runs locally: stores and orders are fictional, the model is simulated, nothing is submitted to any merchant.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile

from ..core.ids import pin_clock
from ..core.kit import Toolkit

DEMO_CLOCK = "2026-12-02T18:00:00Z"     # the demo's "today" (Dec 2, 2026, 10:00 in Los Angeles), so the example is repeatable


def _kit(home=None):
    from .service import PRODUCT
    kit = Toolkit(home or tempfile.mkdtemp(prefix="dk-returnby-"))
    kit.register(PRODUCT)
    return kit


def _print(obj):
    print(json.dumps(obj, indent=2, default=str))


def table(res: dict) -> str:
    """A plain-text view of a resolve result: one line per item, certainty as words."""
    d = res["data"]
    o = d.get("order", {})
    lines = [f"{o.get('merchant_name') or 'Unknown store'}  order {o.get('order_number') or '?'}  status: {res['status']}"]
    for i in d.get("items", []):
        if i["status"] == "non_returnable":
            what = "Not returnable"
        elif i["status"] == "to_confirm":
            what = f"To confirm (check by {i.get('check_date')}; a check date, not a deadline)"
        else:
            what = f"{i.get('action_text', i.get('final_action'))} {i.get('last_date')}"
        lines.append(f"  - {i['title']}: {what} [{i.get('certainty_label', i['certainty'])}]")
        if i.get("ship_by_estimate"):
            lines.append(f"      ship by about {i['ship_by_estimate']['date']} ({i['ship_by_estimate']['note']})")
        quotes = [e["quote"] for e in res.get("evidence", []) if e.get("digest") in set(i.get("evidence_ids") or [])
                  and e.get("kind") == "policy_snapshot"]
        for q in dict.fromkeys(quotes):
            lines.append(f"      policy says: \"{q}\"")
        if i.get("policy_url"):
            lines.append(f"      merchant policy: {i['policy_url']} (version {i.get('policy_version')})")
    for m in res.get("missing", []):
        lines.append(f"  missing: {m['field']}: {m['reason']}" + (f" ({m['ask']})" if m.get("ask") else ""))
    lines.append(f"  rule version {res['rule_version']}; nothing was submitted to the merchant for you.")
    return "\n".join(lines)


def _source_for_file(path: str, kind: str | None) -> dict:
    if path == "-":
        return {"kind": kind or "paste", "text": sys.stdin.read()}
    low = path.lower()
    if kind == "screenshot" or (kind is None and low.endswith(".png")):
        with open(path, "rb") as fh:
            return {"kind": "screenshot", "data_base64": base64.b64encode(fh.read()).decode()}
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    return {"kind": kind or ("eml" if low.endswith(".eml") else "paste"), "text": text}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m decisionkit.returnby",
                                description="Return By: order and return-deadline assistant. Fictional stores, simulated model, "
                                            "nothing submitted for you.")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="run the worked example (plan p.6)")
    d.add_argument("--json", action="store_true", help="print the whole result envelope")
    r = sub.add_parser("resolve", help="resolve an order email from a file or stdin")
    r.add_argument("file")
    r.add_argument("--kind", choices=("paste", "eml", "screenshot"), default=None)
    r.add_argument("--today", default=None, help="evaluate as of this date (YYYY-MM-DD); default: now")
    r.add_argument("--membership", default=None, help="a membership tier you hold, for example 'Cobalt Club'")
    r.add_argument("--note", action="append", default=[], help="a seller's order-specific return note (repeatable)")
    r.add_argument("--home", default=None, help="data folder (default: a fresh temporary folder)")
    r.add_argument("--json", action="store_true")
    sub.add_parser("samples")
    s = sub.add_parser("sample")
    s.add_argument("name")
    s.add_argument("--today", default="2026-12-02")
    s.add_argument("--json", action="store_true")
    sub.add_parser("case-a")
    sub.add_parser("interruption")
    a = p.parse_args(argv)

    if a.cmd == "samples":
        from . import samples
        _print({"samples": samples.public_list(), "note": "Fictional orders and stores."})
        return 0
    if a.cmd == "demo":
        pin_clock(DEMO_CLOCK)
        try:
            kit = _kit()
            tok = kit.sign_in(kit.anonymous()["token"], "demo")["token"]
            res = kit.call(tok, "POST", "/returns/resolve", {"sample": "can-i-return", "remind": True}, purpose="resolve_returns")
            if a.json:
                _print(res)
                return 0
            print("Demo clock: 2026-12-02 (Los Angeles). Fictional store and order.\n")
            print(table(res))
            print("\nReminders (3 days before by default):")
            for x in res["data"].get("reminders", []):
                print(f"  - {x.get('title')}: remind on {x.get('remind_on')} (due {x.get('due_date')}, {x.get('certainty')})")
            key = next(i["line_key"] for i in res["data"]["items"] if i["title"] == "Trail running shoes")
            fixed = kit.correct(tok, res["result_id"], {f"overrides.items.{key}.delivered_on": "2026-12-03"},
                                reason="the shoes actually arrived on Dec 3")
            print("\nCorrection: the shoes arrived on 2026-12-03. What changed:")
            wc = fixed["result"]["data"].get("what_changed", {})
            for c in wc.get("items", []):
                for k, v in (c.get("fields") or {}).items():
                    print(f"  - {c['title']}: {k} {v['before']} -> {v['after']}")
            for x in wc.get("revoked_reminders", []):
                print(f"  old reminder '{x['title']}': {x.get('outcome', 'revoked')}")
            return 0
        finally:
            pin_clock(None)
    if a.cmd in ("resolve", "sample"):
        if a.today:
            pin_clock(f"{a.today}T20:00:00Z")
        try:
            kit = _kit(getattr(a, "home", None))
            tok = kit.anonymous()["token"]
            if a.cmd == "sample":
                payload = {"sample": a.name}
            else:
                payload = {"source": _source_for_file(a.file, a.kind)}
                if a.membership:
                    payload["membership"] = a.membership
                if a.note:
                    payload["terms"] = a.note
            try:
                res = kit.call(tok, "POST", "/returns/resolve", payload, purpose="resolve_returns")
            except (ValueError, PermissionError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            _print(res) if a.json else print(table(res))
            return 0
        finally:
            pin_clock(None)
    if a.cmd == "case-a":
        from .cases import case_a_step04
        pin_clock("2026-12-06T18:00:00Z")
        try:
            kit = _kit()
            tok = kit.sign_in(kit.anonymous()["token"], "case-a")["token"]
            out = case_a_step04(kit, tok, {"merchant_id": "loop-market", "channel": "online"})
            out.pop("result", None)
            _print(out)
            return 0
        finally:
            pin_clock(None)
    if a.cmd == "interruption":
        from .cases import interruption
        pin_clock("2026-12-06T18:00:00Z")
        try:
            kit = _kit()
            tok = kit.sign_in(kit.anonymous()["token"], "drill")["token"]
            _print(interruption(kit, tok))
            return 0
        finally:
            pin_clock(None)
    return 1
