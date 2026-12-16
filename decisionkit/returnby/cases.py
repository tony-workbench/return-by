"""Return By's parts of the linked cases (plan p.8). Called by the integrator and by tests.

Case A step 04: a coffee machine with a service plan bought from an independent seller on a marketplace (fictional
Loop Market, seller Brightwater Resale). Store Policy Book has separated first-party from third-party terms; the
third-party policy lacks a start event, so the user adds the seller's order-specific return note. Return By confirms
"request within 15 days, counted from the day after receipt", keeps the evidence and the deadline, the user turns on
the reminder and has not decided whether to return.

Interruption (P8.3): at step 3 the policy data service is down. The order can still be saved and evidence added;
after recovery it is rematched and exactly one reminder exists per item. A recall remedy and a normal return stay
independent: finishing one never closes the other's to-do.
"""
from __future__ import annotations

import json

from ..core import reminders
from . import policies, samples, service

STEP04_FIELDS_IN = ("merchant_id", "policy_version", "channel")   # what Policy Book may hand over (core.dossier.HANDOFF_FIELDS)


def _accepted_handoff_id(kit, token: str, fields: dict) -> str | None:
    """The newest hand-off to Return By that this user accepted with exactly these fields."""
    ws = kit.session(token)["workspace_id"]
    for r in kit.db.query("SELECT handoff_id, fields_json FROM handoffs WHERE workspace_id=? AND to_product='returnby' AND state='accepted' "
                          "ORDER BY created_at DESC", (ws,)):
        if json.loads(r["fields_json"]) == fields:
            return r["handoff_id"]
    return None


def case_a_step04(kit, token: str, handoff: dict | None = None, note: str | None = None, order_text: str | None = None,
                  remind: bool = True, handoff_id: str | None = None) -> dict:
    """Run step 04. `handoff` holds the fields accepted from Policy Book (merchant_id, policy_version, channel); Return By
    uses them only through the accepted hand-off record (`handoff_id`, looked up when not given), never as raw values."""
    handoff = {k: v for k, v in (handoff or {}).items() if k in STEP04_FIELDS_IN}
    payload = {"source": {"kind": "paste", "text": order_text or samples.LOOP_THIRD_PARTY},
               "terms": [note or samples.CASE_A_SELLER_NOTE], "remind": remind}
    hid = handoff_id or (_accepted_handoff_id(kit, token, handoff) if handoff else None)
    if hid:
        payload["handoff_id"] = hid
    res = kit.call(token, "POST", "/returns/resolve", payload, purpose="resolve_returns")
    item = res["data"]["items"][0]
    return {
        "step": "04 Return By",
        "fields_received": handoff,
        "handoff_id": hid,
        "handoff_used": (res["data"].get("handoff") or {}).get("used", False),
        "fields_used": {"merchant_id": res["data"]["order"]["merchant_id"], "seller": item["seller"], "seller_name": item["seller_name"],
                        "delivered_on": item["delivered_on"], "policy_version": item["policy_version"]},
        "result": res,
        "deadline": {"final_action": item["final_action"], "last_date": item["last_date"], "certainty": item["certainty"],
                     "label": item["certainty_label"]},
        "evidence_kept": [e["quote"] for e in res["evidence"]],
        "reminder_on": bool(res["data"]["reminders"]),
        "reminder_needs_sign_in": any(m["field"] == "reminder" for m in res["missing"]),
        "user_decision": "undecided: the user has not decided whether to return",
        "user_can": ["pause", "add evidence", "leave"],
        "fields_for_recall_check": {"item_title": item["title"]},
    }


def interruption(kit, token: str, today_note: str = "") -> dict:
    """P8.3 with Return By's side only: outage at step 3, save and add evidence, recover, rematch, count reminders."""
    sess = kit.session(token)
    ws = sess["workspace_id"]
    policies.set_down(kit, True)
    try:
        down = kit.call(token, "POST", "/returns/resolve",
                        {"source": {"kind": "paste", "text": samples.LOOP_THIRD_PARTY}, "remind": True}, purpose="resolve_returns")
        okey = down["data"]["order_key"]
        added = kit.call(token, "POST", "/returns/evidence", {"order_key": okey, "kind": "seller_note", "text": samples.CASE_A_SELLER_NOTE},
                         purpose="add_return_evidence")
    finally:
        policies.set_down(kit, False)
    first = service.rematch(kit, ws)
    second = service.rematch(kit, ws)
    live = [r for r in reminders.live(kit.db, ws) if r["product"] == "returnby" and r["dedup_key"].startswith(f"rb:{okey}:")]
    return {"during_outage": {"status": down["status"], "saved": down["data"]["saved"], "evidence_added": added["status"]},
            "after_recovery": first, "second_rematch": second, "live_reminders": live, "order_key": okey}
