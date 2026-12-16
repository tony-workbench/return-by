"""Policy access for Return By: the versioned lookup treated as a data source named "policybook" (plan p.6, p.8).

Prefers decisionkit.policybook.store.catalog(kit): every published record, including versions published at run time
through Policy Book's review step for this toolkit, so a newly published version re-evaluates saved orders (plan P5.7).
Falls back to the fictional demo merchants in decisionkit.shared when Policy Book is not installed. The source counts as down when the switch "source:policybook" is off, when the lookup raises, or
when a test or drill marks it down for one toolkit.
"""
from __future__ import annotations

import inspect
from datetime import date, timedelta

from ..core import controls
from ..shared.policies import PolicyIndex, load_demo

SOURCE = "policybook"
_REGISTRY: dict = {}   # database path -> {"kit": Toolkit, "index": PolicyIndex | None, "down": bool}


class PolicyServiceDown(RuntimeError):
    pass


def register(kit):
    _REGISTRY.setdefault(kit.db.path, {"index": None, "down": False})["kit"] = kit


def kit_for(db):
    entry = _REGISTRY.get(db.path)
    return entry.get("kit") if entry else None


def set_index(kit, index: PolicyIndex | None):
    """Use a specific index for this toolkit (tests, evaluation). None restores the default lookup."""
    _REGISTRY.setdefault(kit.db.path, {"down": False})["index"] = index


def set_down(kit, down: bool):
    """Simulate the policy data service being unavailable for this toolkit (drills and tests)."""
    _REGISTRY.setdefault(kit.db.path, {"index": None})["down"] = bool(down)


def _default_index(kit=None) -> PolicyIndex:
    """Every published record from Store Policy Book, including versions published at run time through its review step
    (POST /policies/review) for this toolkit; the shared demo records when Policy Book is not installed."""
    try:
        from decisionkit.policybook.store import catalog  # built by Store Policy Book
    except ImportError:
        return PolicyIndex(load_demo())
    params = inspect.signature(catalog).parameters
    if "kit" in params:
        got = catalog(kit=kit)
    elif params and not [p for p in params.values() if p.default is inspect.Parameter.empty]:
        got = catalog(kit)
    else:
        got = catalog()
    if got is None:
        return PolicyIndex(load_demo())
    if isinstance(got, PolicyIndex) or hasattr(got, "lookup"):
        return got
    return PolicyIndex(list(got))


def index_for(kit) -> PolicyIndex:
    """The policy index for this toolkit. Raises PolicyServiceDown when the source is off or failing."""
    entry = _REGISTRY.get(kit.db.path, {})
    if entry.get("down") or not controls.enabled(kit.db, f"source:{SOURCE}"):
        raise PolicyServiceDown("the policy data service is unavailable")
    if entry.get("index") is not None:
        return entry["index"]
    try:
        return _default_index(kit)
    except Exception as exc:  # noqa: BLE001 - any lookup failure is an outage, never a guess
        raise PolicyServiceDown(f"the policy data service failed: {exc}") from exc


ORDER_DATE_LOOKBACK_DAYS = 60   # without an order date, the purchase may have happened up to this many days before delivery


def pick(index, merchant_id: str, order_date: str | None, delivered: list, region: str, channel: str, seller: str,
         pinned: str | None = None) -> dict:
    """The record in force at purchase time.

    Without an order date the purchase date is unknown: it lies between ORDER_DATE_LOOKBACK_DAYS before the earliest
    delivery and that delivery. Every version in force at some point of that span is a candidate. The version in force
    on the delivery date is the primary record; the others are returned in "alternates" so the rules compute readings
    under each candidate version and never confirm a date under a guessed version (plan P6.4)."""
    note = None
    on = order_date
    alternates = []
    if not on:
        ds = sorted(d for d in delivered if d)
        if not ds:
            return {"status": "no_date", "record": None, "pinned": pinned}
        on = ds[0]
        start = (date.fromisoformat(on) - timedelta(days=ORDER_DATE_LOOKBACK_DAYS)).isoformat()
        probe = {start}
        for r in getattr(index, "records", []):
            if r.get("merchant_id") == merchant_id and r.get("effective_from") and start <= r["effective_from"] <= on:
                probe.add(r["effective_from"])
            if r.get("merchant_id") == merchant_id and r.get("effective_to") and start <= r["effective_to"] < on:
                probe.add(r["effective_to"])
        cur = index.lookup(merchant_id, on, region, channel, seller)
        seen = {cur["record"]["version"]} if cur.get("record") else set()
        for d in sorted(probe):
            alt = index.lookup(merchant_id, d, region, channel, seller)
            rec = alt.get("record")
            if rec and rec["version"] not in seen:
                seen.add(rec["version"])
                alternates.append(rec)
        if alternates and cur.get("record"):
            note = (f"the order date is missing and the policy changed in the {ORDER_DATE_LOOKBACK_DAYS} days before delivery (versions "
                    f"{', '.join(sorted(seen))}); readings under every candidate version are computed and the earliest date is used")
    found = index.lookup(merchant_id, on, region, channel, seller)
    found = dict(found)
    found["pinned"] = pinned
    found["on_date"] = on
    if note:
        found["version_note"] = note
        found["alternates"] = alternates
    return found
