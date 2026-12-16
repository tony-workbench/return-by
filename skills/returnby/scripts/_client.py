"""Shared helper: an in-process client. Uses decisionkit.sdk.Client when every product imports; otherwise a toolkit
with Return By alone. Data goes to DK_HOME or a temporary folder. Nothing leaves the machine."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

PURPOSES = {"/returns/resolve": "resolve_returns", "/returns/reminders": "set_return_reminders", "/returns/refund": "track_refund",
            "/returns/share": "share_return_list", "/returns/samples": "list_return_samples", "/returns/import": "import_order",
            "/returns/evidence": "add_return_evidence", "/returns/orders": "list_return_orders", "/returns/batch": "import_orders_batch"}


def client():
    home = os.environ.get("DK_HOME") or tempfile.mkdtemp(prefix="dk-returnby-skill-")
    try:
        from decisionkit.sdk import Client
        c = Client(home=home)
    except Exception:  # noqa: BLE001 - another product is not importable here; Return By alone still works
        from decisionkit.core.kit import Toolkit
        from decisionkit.returnby.service import PRODUCT

        class Local:
            def __init__(self):
                self.kit = Toolkit(home)
                self.kit.register(PRODUCT)
                self.token = self.kit.anonymous()["token"]

            def sign_in(self, handle):
                out = self.kit.sign_in(self.token, handle)
                self.token = out["token"]
                return out
        c = Local()
    return c


def call(c, method: str, path: str, payload: dict) -> dict:
    """Every Return By route, in-process, with its declared purpose."""
    return c.kit.call(c.token, method, path, payload, purpose=PURPOSES[path])


def brief(r: dict) -> dict:
    d = r.get("data", {})
    items = []
    for i in d.get("items", []):
        ids = set(i.get("evidence_ids") or [])
        items.append({"title": i["title"], "line_key": i["line_key"], "status": i["status"], "final_action": i.get("final_action"),
                      "last_date": i.get("last_date"), "certainty": i["certainty"], "certainty_label": i.get("certainty_label"),
                      "check_date": i.get("check_date") if i["status"] == "to_confirm" else None,
                      "ship_by_estimate": i.get("ship_by_estimate"), "policy_url": i.get("policy_url"),
                      "policy_version": i.get("policy_version"),
                      "policy_quotes": [e["quote"] for e in r.get("evidence", []) if e.get("digest") in ids and e.get("kind") == "policy_snapshot"],
                      "missing": i.get("missing")})
    return {"result_id": r.get("result_id"), "status": r.get("status"), "order": {k: d.get("order", {}).get(k) for k in
                                                                                  ("merchant_id", "merchant_name", "order_number", "order_date")},
            "answers": d.get("answers"), "items": items, "what_changed": d.get("what_changed"),
            "reminders": d.get("reminders"), "missing": r.get("missing"), "rule_version": r.get("rule_version"),
            "submitted_for_user": d.get("submitted_for_user", False), "model": "simulated (SimModel); checked by the program"}


def emit(obj) -> None:
    print(json.dumps(obj, indent=1, default=str))
