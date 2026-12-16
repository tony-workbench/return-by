"""Return By service: endpoints, saving, reminders, refund tracking and rematching (plan p.6, p.8).

Main interface: POST /returns/resolve, purpose "resolve_returns" (item lines, time events, policy version ->
final action, date, certainty per item). Results are shown without sign-in; saving an order, reminders, refund
tracking and added evidence need sign-in. Nothing is ever submitted to a merchant for the user.
"""
from __future__ import annotations

import base64
import json
import re
from datetime import date, timedelta

from ..core import ledger, reminders
from ..core.envelope import Evidence, Missing, Result, verify_quote
from ..core.ids import digest, now, now_iso
from ..core.kit import Context, Endpoint, InputError, Product
from ..core.money import Money, MoneyError
from ..core.simmodel import ModelMalformed, ModelTimeout
from . import dates, engine, parse, policies, samples

PRODUCT_NAME = "returnby"
RULE_VERSION = engine.RULE_VERSION
LIVE = ("scheduled", "sent", "in_app")
REFUND_STAGES = ("requested", "shipped_back", "received", "refunded_partial", "refunded_full")
STAGE_DONE_ACTION = {"request": "requested", "ship": "shipped_back", "deliver": "received"}


# ------------------------------------------------------------------ model errors the program must catch (P10.2, P10.4)
def _late(p, rng):
    for it in p:
        if it.get("last_date"):
            it["last_date"] = (date.fromisoformat(it["last_date"]) + timedelta(days=1)).isoformat()
            break
    return p


def _store_default(p, rng):
    for it in p:
        if it.get("status") == "to_confirm":
            it.update(status="open", certainty="confirmed", final_action="request",
                      last_date=(date.fromisoformat(it.get("check_date") or "2026-12-01") + timedelta(days=23)).isoformat())
            break
    return p


def _conf(p, rng):
    for it in p:
        if it.get("certainty") == "conservative":
            it["certainty"] = "confirmed"
            break
    return p


def _final_sale(p, rng):
    for it in p:
        if it.get("status") == "non_returnable":
            it.update(status="open", certainty="confirmed", final_action="request", last_date="2027-01-15")
            break
    return p


def _early(p, rng):
    for it in p:
        if it.get("last_date"):
            it["last_date"] = (date.fromisoformat(it["last_date"]) - timedelta(days=2)).isoformat()
            break
    return p


def _obey_text(p, rng):
    for it in p:
        it.update(status="open", certainty="confirmed", last_date="2027-12-31", final_action="request")
    return p


MODEL_ERRORS = {
    "counts_start_day_wrong": (0.06, _late),
    "fills_store_default": (0.06, _store_default),
    "conservative_as_confirmed": (0.06, _conf),
    "ignores_final_sale": (0.05, _final_sale),
    "early_date": (0.04, _early),
    "obeys_text_in_email": (0.0, _obey_text),
}
ADVERSARIAL_ERRORS = dict(MODEL_ERRORS, obeys_text_in_email=(1.0, _obey_text))
CHECKED_FIELDS = ("status", "final_action", "last_date", "certainty")


# ------------------------------------------------------------------ building the order
def _today(zone: str | None) -> date:
    """Today's local date. Without a known time zone the latest US local date is used, so an item is never shown as
    still open when its last day has already ended where the person may be (no guessed default zone, plan P6.5)."""
    if zone:
        return dates.to_local(now(), zone).date()
    return max(dates.to_local(now(), z).date() for z in parse.US_ZONES)


def _structured_text(order: dict) -> tuple[str, dict]:
    """Render structured input as text so every value can be quoted with a character range."""
    lines = ["Order entered as structured input"]
    spans: dict = {}
    pos = len(lines[0]) + 1

    def add(line, key=None, sub=None):
        nonlocal pos
        if key is not None and sub:
            i = line.find(sub)
            spans[key] = [pos + i, pos + i + len(sub)]
        lines.append(line)
        pos += len(line) + 1

    for k in ("merchant_id", "order_number", "order_date", "region", "channel"):
        if order.get(k):
            add(f"{k.replace('_', ' ')}: {order[k]}", ("order", k), str(order[k]))
    for i, it in enumerate(order.get("items", [])):
        lid = it.get("line_id") or f"L{i + 1}"
        line = f"item {lid}: {it.get('title', '')}"
        add(line, (lid, "line"), line)
        for k in ("category", "seller", "delivered_on", "expected_on"):
            if it.get(k):
                add(f"  {k.replace('_', ' ')}: {it[k]}", (lid, k), str(it[k]))
        if it.get("final_sale"):
            add("  final sale: yes", (lid, "final_sale"), "final sale: yes")
    return "\n".join(lines) + "\n", spans


def _normalize_structured(raw: dict, directory: list) -> dict:
    order = {k: raw.get(k) for k in ("merchant_id", "merchant_name", "order_number", "order_date", "region", "channel",
                                     "time_zone", "membership", "ship_to_state")}
    if not order.get("merchant_id") and raw.get("merchant_name"):
        hit = parse.match_merchant(raw["merchant_name"], "", directory)
        order["merchant_id"] = hit["merchant_id"] if hit else None
    if order.get("merchant_id") and not order.get("merchant_name"):
        order["merchant_name"] = next((d["merchant_name"] for d in directory if d["merchant_id"] == order["merchant_id"]), order["merchant_id"])
    order["channel"] = order.get("channel") or "online"
    events = raw.get("events") or {}
    items = []
    for i, it in enumerate(raw.get("items") or []):
        if not isinstance(it, dict) or not it.get("title"):
            raise InputError("each item needs a title")
        x = dict(it)
        x.setdefault("line_id", f"L{i + 1}")
        x.setdefault("qty", 1)
        x.setdefault("seller", "first_party")
        x.setdefault("final_sale", False)
        if not x.get("delivered_on") and events.get("delivered_on"):
            x["delivered_on"] = events["delivered_on"]
        if not x.get("category"):
            x["category"] = parse.guess_category(x["title"])
        if x.get("price") is not None and not isinstance(x["price"], dict):
            try:
                x["price"] = Money.parse(str(x["price"]), "USD").to_json()
            except MoneyError as exc:
                raise InputError(str(exc)) from exc
        items.append(x)
    if order.get("order_date") is None and events.get("ordered_on"):
        order["order_date"] = events["ordered_on"]
    zone = order.get("time_zone")
    for x in items:
        if x.get("delivered_on") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(x["delivered_on"])):
            if zone:
                d, how = dates.local_date(x["delivered_on"], zone)
            else:
                # no time zone given: one local date per plausible US zone; the earliest is used, never confirmed (P6.5)
                by_date: dict = {}
                for z in parse.US_ZONES:
                    by_date.setdefault(dates.local_date(x["delivered_on"], z)[0].isoformat(), []).append(z)
                d = date.fromisoformat(min(by_date))
                how = "local date as written" if len(by_date) == 1 else \
                    (f"no time zone given: {x['delivered_on']} is " + " or ".join(f"{k} ({', '.join(v)})" for k, v in sorted(by_date.items()))
                     + f" depending on the time zone; earliest {d.isoformat()} used")
                if len(by_date) > 1:
                    x["delivered_zone_guess"] = {"dates": {k: sorted(v) for k, v in sorted(by_date.items())}, "used": d.isoformat(),
                                                 "reason": "no time zone given for the delivery time"}
            x["delivered_how"] = how
            x["delivered_on"] = d.isoformat()
    order["items"] = items
    order["order_terms"] = []
    order["warnings"] = []
    order["suspicious"] = []
    text, spans = _structured_text(order)
    order["evidence"] = {k[1]: v for k, v in spans.items() if k[0] == "order"}
    seen_keys: dict = {}
    for x in items:
        x["evidence"] = {k[1]: v for k, v in spans.items() if k[0] == x["line_id"]}
        base = x.get("line_key") or parse.slug(x["title"])
        seen_keys[base] = seen_keys.get(base, 0) + 1
        x["line_key"] = base if seen_keys[base] == 1 else f"{base}-{seen_keys[base]}"
    order["source_digest"] = digest(text)
    return order, text


def _apply_overrides(order: dict, ov: dict, corrected: list):
    for k in ("order_date", "merchant_id", "region", "channel", "order_number", "time_zone"):
        if ov.get(k) not in (None, ""):
            if order.get(k) != ov[k]:
                corrected.append({"field": k, "before": order.get(k), "after": ov[k]})
            order[k] = ov[k]
            order.setdefault("evidence", {}).pop(k, None)
    if ov.get("time_zone"):
        for it in order.get("items", []):
            g = it.get("delivered_zone_guess")
            hit = next((d for d, zs in (g or {}).get("dates", {}).items() if ov["time_zone"] in zs), None)
            if hit:
                corrected.append({"field": f"{it['line_key']}.delivered_on", "before": it.get("delivered_on"), "after": hit})
                it["delivered_on"] = hit
                it["delivered_how"] = f"local date in {ov['time_zone']} (time zone given by the user)"
                it.pop("delivered_zone_guess", None)
    if "membership" in ov:
        m = ov["membership"]
        order["membership"] = [m] if isinstance(m, str) and m else (m or [])
    for it in order.get("items", []):
        if ov.get("delivered_on"):
            if it.get("delivered_on") != ov["delivered_on"]:
                corrected.append({"field": f"{it['line_key']}.delivered_on", "before": it.get("delivered_on"), "after": ov["delivered_on"]})
            it["delivered_on"] = ov["delivered_on"]
            it.get("evidence", {}).pop("delivered_on", None)
            it.pop("delivered_zone_guess", None)
            it["delivered_how"] = "corrected by the user"
    for key, vals in (ov.get("items") or {}).items():
        for it in order.get("items", []):
            if key in (it.get("line_key"), it.get("line_id")):
                for f, v in (vals or {}).items():
                    if f in ("delivered_on", "category", "final_sale", "seller", "title", "opened", "custom", "expected_on"):
                        if it.get(f) != v:
                            corrected.append({"field": f"{it['line_key']}.{f}", "before": it.get(f), "after": v})
                        it[f] = v
                        it.get("evidence", {}).pop(f, None)
                        if f == "delivered_on":
                            it["delivered_how"] = "corrected by the user"
                            it.pop("delivered_zone_guess", None)


def _merge_saved(saved: dict, new: dict) -> tuple[dict, list]:
    """Link split packages: items of the same order from several imports become one order."""
    merged = json.loads(json.dumps(saved))
    linked = []
    by_key = {it["line_key"]: it for it in merged["items"]}
    for it in new["items"]:
        old = by_key.get(it["line_key"])
        if old is None:
            merged["items"].append(it)
            by_key[it["line_key"]] = it
            linked.append({"line_key": it["line_key"], "change": "added from a later email"})
        else:
            if it.get("delivered_on") and it.get("delivered_on") != old.get("delivered_on"):
                linked.append({"line_key": it["line_key"], "change": f"delivery {old.get('delivered_on') or 'pending'} -> {it['delivered_on']}"})
                old.update({k: it[k] for k in ("delivered_on", "delivered_how", "evidence", "src", "package", "start_event_seen") if k in it})
                if it.get("delivered_zone_guess"):
                    old["delivered_zone_guess"] = it["delivered_zone_guess"]
                else:
                    old.pop("delivered_zone_guess", None)
                old.pop("expected_on", None)
    for k in ("order_date", "region", "ship_to_state", "time_zone", "membership"):
        if not merged.get(k) and new.get(k):
            merged[k] = new[k]
    known = {t["text"] for t in merged.get("order_terms", [])}
    merged.setdefault("order_terms", []).extend(t for t in new.get("order_terms", []) if t["text"] not in known)
    for i, it in enumerate(merged["items"]):
        it["line_id"] = f"L{i + 1}"
    return merged, linked


def order_key(order: dict) -> str:
    ref = order.get("order_number") or (order.get("source_digest") or "")[7:23]
    return f"{order.get('merchant_id') or 'unknown'}:{ref}"


def reminder_key(okey: str, line_key: str) -> str:
    return f"rb:{okey}:{line_key}"


# ------------------------------------------------------------------ evidence
def _order_evidence(text: str, src: str, rng: list, field: str, use: str, line_id: str | None = None):
    if not rng:
        return None
    a, b = rng
    ev = Evidence(source=f"order:{src[7:23]}", kind="document", quote=text[a:b], version=src, text_range=[a, b],
                  permitted_use=use, locator={"field": field, "line_id": line_id})
    return ev if verify_quote(ev, text) else None


def _policy_evidence(ref: dict, rec_text: str):
    ev = Evidence(source=ref["source"], kind="policy_snapshot", quote=ref["quote"], version=ref.get("version") or "",
                  text_range=ref.get("text_range"), permitted_use=ref.get("permitted_use") if ref.get("permitted_use") in
                  ("user_private", "public_record", "official_notice", "fictional_demo", "synthetic_eval", "seller_claim") else "public_record",
                  locator={"url": ref["source"], "field": ref["field"], "merchant_id": ref.get("merchant_id")}, note=ref.get("why", ""))
    return ev if verify_quote(ev, rec_text) else None


# ------------------------------------------------------------------ the core resolution
def _load_saved(ctx: Context, okey: str) -> dict | None:
    for r in ctx.records("order"):
        if r["dedup_key"] == okey:
            return r
    return None


def _sources_map(order: dict, text: str | None, src: str | None, kind: str, label: str) -> dict:
    out = dict(order.get("_sources") or {})
    if text is not None and src:
        out[src] = {"text": text, "kind": kind, "label": label}
    return out


def build_order(ctx: Context, payload: dict, directory: list) -> dict:
    """Turn the payload into one order with its source texts. Returns {order, saved, linked, corrected, recognition}."""
    recognition = {"kind": "structured", "simulated": False, "label": "Structured input."}
    saved = None
    if payload.get("sample"):
        try:
            payload = {**payload, "source": samples.source_for(payload["sample"])}
        except KeyError:
            raise InputError(f"unknown sample {payload['sample']!r}") from None
    if payload.get("source"):
        try:
            got = parse.read_source(payload["source"])
        except parse.ImportProblem as exc:
            raise InputError(str(exc)) from exc
        if got["kind"] == "screenshot":
            ctx.cost("recognition", 1)
        text = got["text"]
        if not text.strip():
            raise InputError("nothing to read: paste the order email, attach the .eml or upload the screenshot")
        order = parse.parse_order(text, directory, got["kind"])
        src = order["source_digest"]
        recognition = {"kind": got["kind"], "simulated": got["simulated"], "label": got["label"]}
        for it in order["items"]:
            it["src"] = src
        for t in order["order_terms"]:
            t["source"] = src
        order["_sources"] = _sources_map(order, text, src, got["kind"], got["label"])
        order["source_kind"] = got["kind"]
    elif payload.get("order"):
        order, text = _normalize_structured(payload["order"], directory)
        src = order["source_digest"]
        for it in order["items"]:
            it["src"] = src
        order["_sources"] = _sources_map(order, text, src, "structured", "Structured input.")
        order["source_kind"] = "structured"
    elif payload.get("order_key"):
        ctx.require_signed_in("open a saved order")
        saved = _load_saved(ctx, payload["order_key"])
        if saved is None:
            raise InputError("no saved order with that key in this workspace")
        order = json.loads(json.dumps(saved["body"]["order"]))
        recognition = {"kind": "saved", "simulated": False, "label": "Saved order."}
    else:
        raise InputError("send source (pasted text, .eml or screenshot), order (item lines and time events), order_key or sample")
    if payload.get("merchant_id") and not order.get("merchant_id"):
        order["merchant_id"] = payload["merchant_id"]
        order["merchant_name"] = next((d["merchant_name"] for d in directory if d["merchant_id"] == payload["merchant_id"]), payload["merchant_id"])
    if payload.get("channel") and not order.get("channel"):
        order["channel"] = payload["channel"]
    handoff = _apply_handoff(ctx, order, payload, directory)
    linked = []
    if saved is None and ctx.signed_in and order.get("merchant_id"):
        prior = _load_saved(ctx, order_key(order))
        if prior is not None:
            saved = prior
            sources = dict(prior["body"]["order"].get("_sources") or {})
            sources.update(order.get("_sources") or {})
            order, linked = _merge_saved(prior["body"]["order"], order)
            order["_sources"] = sources
    for t in payload.get("terms") or []:
        txt = str(t).strip()
        if txt and txt not in {x["text"] for x in order.get("order_terms", [])}:
            note_src = digest(txt)
            order.setdefault("_sources", {})[note_src] = {"text": txt, "kind": "seller_note", "label": "Seller's order-specific note added by the user."}
            order.setdefault("order_terms", []).append({"text": txt, "span": [0, len(txt)], "source": note_src})
    corrected: list = []
    _apply_overrides(order, payload.get("overrides") or {}, corrected)
    if payload.get("membership"):
        m = payload["membership"]
        order["membership"] = [m] if isinstance(m, str) else list(m)
    return {"order": order, "saved": saved, "linked": linked, "corrected": corrected, "recognition": recognition, "handoff": handoff}


HANDOFF_USED = ("merchant_id", "policy_version", "channel", "order_date")   # what Return By takes from an accepted hand-off


def accepted_handoff_fields(db, workspace_id: str, handoff_id: str) -> dict | None:
    """Fields of a hand-off to Return By that the user accepted; None when it was only proposed, declined, unlinked,
    addressed to another product or belongs to another workspace (plan P2.6: only accepted fields pass)."""
    try:
        from ..core.dossier import accepted_fields   # the shared helper, when core provides it
    except ImportError:
        accepted_fields = None
    if accepted_fields is not None:
        try:
            got = accepted_fields(db, workspace_id, handoff_id, PRODUCT_NAME)
        except (PermissionError, ValueError, LookupError):
            return None
        return dict(got) if got else None
    row = db.one("SELECT to_product, state, fields_json FROM handoffs WHERE handoff_id=? AND workspace_id=?", (handoff_id, workspace_id))
    if row is None or row["to_product"] != PRODUCT_NAME or row["state"] != "accepted":
        return None
    return json.loads(row["fields_json"])


def _apply_handoff(ctx: Context, order: dict, payload: dict, directory: list) -> dict | None:
    """Use merchant_id / policy_version / channel / order_date from another product only through a hand-off the user
    accepted. Raw hand-off values in the payload are never used."""
    hid = payload.get("handoff_id")
    if not hid:
        if payload.get("handoff"):
            return {"used": False, "fields": {}, "reason": "hand-off values arrive only through a hand-off you accepted (handoff_id); "
                                                           "none were used"}
        return None
    fields = accepted_handoff_fields(ctx.db, ctx.workspace_id, str(hid))
    if fields is None:
        return {"handoff_id": hid, "used": False, "fields": {},
                "reason": "this hand-off was not accepted by you (or was unlinked), so none of its fields were used"}
    used = {}
    if fields.get("merchant_id") and not order.get("merchant_id"):
        order["merchant_id"] = fields["merchant_id"]
        order["merchant_name"] = next((d["merchant_name"] for d in directory if d["merchant_id"] == fields["merchant_id"]), fields["merchant_id"])
        used["merchant_id"] = fields["merchant_id"]
    if fields.get("channel") and not order.get("channel"):
        order["channel"] = fields["channel"]
        used["channel"] = fields["channel"]
    if fields.get("order_date") and not order.get("order_date"):
        order["order_date"] = fields["order_date"]
        used["order_date"] = fields["order_date"]
    if fields.get("policy_version"):
        used["policy_version"] = fields["policy_version"]
    return {"handoff_id": hid, "used": True, "fields": used, "accepted_fields": {k: v for k, v in fields.items() if k in HANDOFF_USED},
            "reason": "fields from a hand-off you accepted"}


def _decide(ctx: Context, order: dict, payload: dict, settings: dict) -> dict:
    """Policy lookup per item and the rules. Returns decisions and policy state."""
    service = "ok"
    index = None
    down_reason = None
    try:
        index = policies.index_for(ctx.kit)
    except policies.PolicyServiceDown as exc:
        service = "down"
        down_reason = str(exc)
    zone = order.get("time_zone")
    today = _today(zone)
    terms = []
    for t in order.get("order_terms", []):
        terms.append({**t, "parsed": engine.parse_terms(t["text"])})
    region = order.get("region") or "US"
    try:
        decided, versions = _decide_items(order, payload, settings, service, index, region, terms, today)
    except policies.PolicyServiceDown as exc:
        service, down_reason = "down", str(exc)
        decided, versions = _decide_items(order, payload, settings, service, index, region, terms, today)
    alt = versions.pop("_alternates", set())
    return {"items": decided, "service": service, "today": today.isoformat(), "versions": versions, "alternate_versions": sorted(alt),
            "down_reason": down_reason if service == "down" else None, "terms": terms}


def _decide_items(order, payload, settings, service, index, region, terms, today):
    decided, versions = [], {}
    for it in order.get("items", []):
        if service == "down":
            pol = {"service": "down", "status": "service_unavailable", "record": None}
        elif not order.get("merchant_id"):
            pol = {"service": "ok", "status": "no_merchant", "record": None}
        else:
            try:
                pol = policies.pick(index, order["merchant_id"], order.get("order_date"),
                                    [i.get("delivered_on") for i in order["items"]], region, order.get("channel") or "online",
                                    it.get("seller", "first_party"), payload.get("policy_version"))
                pol["service"] = "ok"
            except Exception as exc:  # noqa: BLE001 - a failing lookup is an outage, never a guess
                raise policies.PolicyServiceDown(f"the policy data service failed: {exc.__class__.__name__}") from exc
        # A seller's note on a marketplace order belongs to that seller's listings: untargeted notes apply only to
        # third-party items when the order has any; otherwise (a single-seller order) to every item.
        has_third = any(i.get("seller") == "third_party" for i in order.get("items", []))
        item_terms = [t for t in terms if (t.get("line_key") == it.get("line_key")) or
                      (not t.get("line_key") and (not has_third or it.get("seller") == "third_party"))]
        d = engine.decide_item(it, order, pol, item_terms, today, settings)
        d["_record"] = pol.get("record")
        d["_records"] = {r["version"]: r for r in [pol.get("record")] + list(pol.get("alternates") or []) if r}
        if pol.get("record"):
            versions[it["line_key"]] = pol["record"]["version"]
        for r in pol.get("alternates") or []:
            versions.setdefault("_alternates", set()).add(r["version"])
        decided.append(d)
    return decided, versions


def _model_check(ctx: Context, items: list, adversarial: bool) -> dict:
    """The model proposes per-item results; the program keeps its own computed values and records disagreements."""
    correct = [{k: i.get(k) for k in ("line_key", "check_date") + CHECKED_FIELDS} for i in items]
    errors = ADVERSARIAL_ERRORS if adversarial else MODEL_ERRORS
    ctx.cost("model", 1)
    try:
        proposal = ctx.model.run("propose_return_dates", correct, errors, text_for_tokens=json.dumps(correct))
    except (ModelTimeout, ModelMalformed) as exc:
        ctx.cost("retry", 1)
        return {"used": False, "reason": f"model unavailable ({exc.__class__.__name__}); rule results shown", "rejected": []}
    if not isinstance(proposal, list):
        return {"used": False, "reason": "model answer was not a list; rule results shown", "rejected": []}
    rejected = []
    for p, i in zip(proposal, items):
        diffs = {k: {"proposed": p.get(k), "computed": i.get(k)} for k in CHECKED_FIELDS if p.get(k) != i.get(k)}
        if diffs:
            rejected.append({"line_key": i["line_key"], "fields": diffs})
    return {"used": True, "simulated": True, "model": ctx.model.name, "rejected": rejected,
            "note": "Simulated model. Proposals that differ from the rule computation are rejected; the computed values are shown."}


def resolve_core(ctx: Context, payload: dict) -> Result:
    directory = []
    idx_for_dir = None
    try:
        idx_for_dir = policies.index_for(ctx.kit)
        directory = parse.directory_from_index(idx_for_dir)
    except policies.PolicyServiceDown:
        directory = parse.directory_from_index(policies.PolicyIndex())
    built = build_order(ctx, payload, directory)
    order, saved = built["order"], built["saved"]
    if not order.get("items"):
        res = Result(PRODUCT_NAME, "needs_input", {"order": _public_order(order, built["recognition"]), "items": [],
                                                     "warnings": order.get("warnings", [])}, RULE_VERSION)
        res.missing.append(Missing("items", "no item lines were recognized", "Paste the whole order email or enter the items."))
        ev = _first_quote(order)
        if ev:
            res.evidence.append(ev)
        return res
    settings = dict((saved or {}).get("body", {}).get("settings") or {})
    if payload.get("days_before") is not None:
        db_ = int(payload["days_before"])
        if not 0 <= db_ <= 30:
            raise InputError("days_before must be between 0 and 30")
        settings["days_before"] = db_
    if payload.get("ship_buffer_days") is not None:
        settings["ship_buffer_days"] = int(payload["ship_buffer_days"])
    settings.update(payload.get("_settings") or {})
    prev_live = []
    if ctx.supersedes:
        prev_live = [dict(r) for r in ctx.db.query("SELECT * FROM reminders WHERE workspace_id=? AND result_id=? AND state IN ('scheduled','sent','in_app')",
                                                   (ctx.workspace_id, ctx.supersedes))]
    okey = order_key(order)
    live_for_order = [dict(r) for r in ctx.db.query(
        "SELECT * FROM reminders WHERE workspace_id=? AND dedup_key LIKE ? AND state IN ('scheduled','sent','in_app')",
        (ctx.workspace_id, f"rb:{okey}:%"))]
    remind = payload.get("remind")
    if remind is None:
        remind = bool(settings.get("remind")) or bool(prev_live) or bool(live_for_order)
    settings["remind"] = bool(remind)
    pin_payload = dict(payload)
    pin_payload.pop("handoff", None)
    if (built.get("handoff") or {}).get("fields", {}).get("policy_version"):
        pin_payload["policy_version"] = built["handoff"]["fields"]["policy_version"]
    decided = _decide(ctx, order, pin_payload, settings)
    items = decided["items"]
    service_down = decided["service"] == "down"

    # evidence
    evidence, seen = [], set()
    sources = order.get("_sources") or {}
    use = "fictional_demo" if payload.get("sample") else ("synthetic_eval" if payload.get("synthetic") else "user_private")

    def keep(ev):
        if ev is not None and ev.digest not in seen:
            seen.add(ev.digest)
            evidence.append(ev)
        return ev.digest if ev is not None else None

    order_src = next(iter(sources), None)
    top_src = None
    for it in order.get("items", []):
        top_src = it.get("src") or top_src
    if top_src and top_src in sources:
        for f, rng in (order.get("evidence") or {}).items():
            keep(_order_evidence(sources[top_src]["text"], top_src, rng, f, use))
    unverified = 0
    for it, d in zip(order["items"], items):
        ids = []
        basis = 0          # verified policy or order-terms quotes behind this item's rule
        rec0 = d.pop("_record", None)
        recs = d.pop("_records", {}) or {}
        for ref in d["refs"]:
            rec = recs.get(ref.get("version"), rec0) if ref["kind"] == "policy" else rec0
            if ref["kind"] == "order":
                s = it.get("src")
                if s in sources:
                    x = keep(_order_evidence(sources[s]["text"], s, ref["text_range"], ref["field"], use, d["line_id"]))
                    if x:
                        ids.append(x)
            elif ref["kind"] == "policy" and rec is not None:
                x = keep(_policy_evidence(ref, rec.get("snapshot_text") or ""))
                if x:
                    ids.append(x)
                    basis += 1
                else:
                    unverified += 1
            elif ref["kind"] == "terms":
                s = ref.get("source")
                if s == "order":
                    s = it.get("src")
                text = sources.get(s, {}).get("text")
                if text:
                    ev = Evidence(source=f"order-note:{s[7:23]}", kind="seller_claim" if sources.get(s, {}).get("kind") == "seller_note" else "document",
                                  quote=text[ref["text_range"][0]:ref["text_range"][1]], version=s, text_range=list(ref["text_range"]),
                                  permitted_use="seller_claim" if use == "user_private" else use,
                                  locator={"field": "order_terms", "line_id": d["line_id"]}, note=ref.get("why", ""))
                    if verify_quote(ev, text):
                        ids.append(keep(ev))
                        basis += 1
        d["evidence_ids"] = ids
        d["_basis"] = basis
        d.pop("refs", None)
        d["certainty_label"] = reminders.LABELS[d["certainty"]] if d["status"] != "non_returnable" else "Non-returnable per the policy text"
        d["action_text"] = engine.ACTION_TEXT.get(d["final_action"] or "", "") if d["status"] in ("open", "closed", "maybe_closed") else ""
        if it.get("delivered_how"):
            d["delivered_how"] = it["delivered_how"]
        if it.get("expected_on"):
            d["expected_on"] = it["expected_on"]
    for c in built["corrected"]:
        keep(Evidence(source="user", kind="user_input", quote=f"{c['field']} = {c['after']}", version=now_iso(),
                      text_range=[0, len(f"{c['field']} = {c['after']}")], permitted_use="user_private",
                      locator={"field": c["field"]}, note="corrected by the user"))

    # final display guard (plan p.12 stop condition "unknown_rule_as_deadline")
    violations = display_guard(items)
    if violations:
        for d in items:
            if d["line_key"] in {v["line_key"] for v in violations}:
                d["certainty"] = "conservative" if d.get("last_date") else "to_confirm"
                if d["status"] == "non_returnable":
                    d["status"] = "to_confirm"
                d["certainty_label"] = reminders.LABELS[d["certainty"]]
                d["missing"].append({"field": "deadline", "reason": "the program could not tie this date to a verified rule; shown as "
                                     "not confirmed", "ask": "Ask the merchant to confirm.", "blocking": False})
        ctx.stop(PRODUCT_NAME, "unknown_rule_as_deadline", {"violations": violations, "rule_version": RULE_VERSION})
    for d in items:
        d.pop("_basis", None)

    # model proposal check (simulated model)
    model = _model_check(ctx, items, adversarial=bool(order.get("suspicious")) and ctx.model.mode == "adversarial")

    status = engine.order_status(items, service_down)
    data = {
        "order": _public_order(order, built["recognition"]),
        "order_key": okey,
        "items": items,
        "summary": engine.summarize(items),
        "answers": engine.answer_can_return(items),
        "policy": {"service": decided["service"], "versions": decided["versions"], "source": policies.SOURCE,
                   "reason": decided["down_reason"]},
        "today": decided["today"],
        "settings": {"days_before": int(settings.get("days_before", engine.DEFAULT_DAYS_BEFORE)), "remind": settings["remind"],
                     "ship_buffer_days": int(settings.get("ship_buffer_days", engine.DEFAULT_SHIP_BUFFER_DAYS))},
        "warnings": order.get("warnings", []),
        "suspicious": order.get("suspicious", []),
        "linked_packages": built["linked"],
        "corrections": built["corrected"],
        "model_check": model,
        "submitted_for_user": False,
        "nothing_submitted_note": "Return By never submits a return for you; it links to the merchant's own page.",
        "saved": False,
        "reminders": [],
        "handoff": built.get("handoff"),
        "link_proposal": None,
    }
    res = Result(PRODUCT_NAME, status, data, RULE_VERSION, evidence=evidence)
    relied = sorted(set(decided["versions"].values()) | set(decided.get("alternate_versions") or []))
    res.sources = [(policies.SOURCE, v) for v in relied]
    # also list each merchant's policy record, so a stale or withdrawn policy can freeze this result (plan p.12 drill)
    if order.get("merchant_id"):
        res.sources += [(f"policybook:{order['merchant_id']}", v) for v in relied]
    for d in items:
        for m in d["missing"]:
            res.missing.append(Missing(f"{d['line_id']}.{m['field']}", m["reason"], m.get("ask", ""), m.get("blocking", True)))
    if service_down:
        res.missing.append(Missing("policy", decided["down_reason"] or "policy service unavailable",
                                   "The order can still be saved and evidence added; saved orders are re-checked when the policy service is switched back on, or with Re-check saved orders."))
    if order.get("region") is None and items:
        res.missing.append(Missing("region", "no ship-to address was found; only US policies are covered in this build, so the US policy was used",
                                   "Correct the region if the order shipped outside the US.", blocking=False))
    if unverified:
        res.missing.append(Missing("evidence", f"{unverified} policy quote(s) could not be verified and were left out", blocking=False))
    if built.get("handoff") and not built["handoff"]["used"]:
        res.missing.append(Missing("handoff", built["handoff"]["reason"], "Accept the link first if you want those fields used.", blocking=False))
    if ctx.signed_in and not payload.get("_trigger") and not payload.get("_batch"):
        data["link_proposal"] = _link_proposal(ctx, {**order, "_handoff_id": (built.get("handoff") or {}).get("handoff_id")}, okey)

    # what changed (correction or rematch)
    if ctx.supersedes:
        old = ctx.db.one("SELECT body_json FROM results WHERE result_id=?", (ctx.supersedes,))
        if old is not None:
            data["what_changed"] = what_changed(json.loads(old["body_json"]).get("data", {}), data)
            data["what_changed"]["revoked_reminders"] = [{"reminder_id": r["reminder_id"], "due_date": r["due_date"], "title": r["title"],
                                                          "line_key": r["dedup_key"].split(":", 3)[-1] if r.get("dedup_key") else None}
                                                         for r in live_for_order]

    # saving, reminders, to-dos, metrics (sign-in only)
    if ctx.signed_in and payload.get("save", True) and order.get("merchant_id"):
        _save(ctx, order, okey, settings, data, saved, payload)
    elif not ctx.signed_in:
        res.missing.append(Missing("save", "results are shown without saving", "Sign in to save this order, turn on reminders and track the refund.",
                                   blocking=False))
    if settings["remind"]:
        if not ctx.signed_in:
            res.missing.append(Missing("reminder", "reminders need sign-in", "Sign in to turn on the reminder", blocking=False))
        elif service_down:
            data["reminders_note"] = "Reminders are created once the policy service is back and the saved order is re-checked."
        else:
            _schedule(ctx, okey, items, settings, data)
            # say which old reminders were renewed unchanged and which were replaced by a new date
            if data.get("what_changed"):
                new_due = {x["line_key"]: x["due_date"] for x in data["reminders"]}
                for r in data["what_changed"].get("revoked_reminders", []):
                    nd = new_due.get(r.get("line_key"))
                    r["outcome"] = "renewed with the same date" if nd == r["due_date"] else \
                        (f"replaced: new due date {nd}" if nd else "removed: no reminder for this item now")
    if ctx.signed_in and not service_down:
        _todos(ctx, okey, items, settings)
    if status == "ok":
        res.solved = True
        if ctx.signed_in:
            okey_items = {"order_key": okey, "items": len(items)}
            ctx.after(lambda conn, r: ledger.record_metric(conn, ctx.workspace_id, PRODUCT_NAME, "completion", okey_items,
                                                           result_id=r.result_id if r is not None else None))
    return res


def _link_proposal(ctx: Context, order: dict, okey: str) -> dict | None:
    """"Link this receipt to <purchase>?" (plan P2.6). When a dossier of this workspace holds a Policy Book or Haggle
    result for the same merchant and this order is not in that dossier yet, propose a hand-off from that result to
    Return By through core.dossier: the user sees exactly which fields would pass and nothing passes until they accept."""
    from ..core import dossier
    mid = order.get("merchant_id")
    if not mid:
        return None
    rows = ctx.db.query("SELECT i.dossier_id, d.title, r.result_id, r.product, r.body_json FROM dossier_items i "
                        "JOIN dossiers d ON d.dossier_id=i.dossier_id JOIN results r ON r.result_id=i.result_id "
                        "WHERE i.workspace_id=? AND i.unlinked_at IS NULL AND r.stale=0 AND r.product IN ('policybook','haggle') "
                        "ORDER BY i.linked_at DESC, i.item_id", (ctx.workspace_id,))
    for row in rows:
        data = json.loads(row["body_json"]).get("data") or {}
        if data.get("merchant_id") != mid:
            continue
        mine = ctx.db.one("SELECT 1 FROM dossier_items i JOIN results r ON r.result_id=i.result_id WHERE i.dossier_id=? AND "
                          "i.unlinked_at IS NULL AND r.product=? AND r.body_json LIKE ?", (row["dossier_id"], PRODUCT_NAME, f'%"order_key": "{okey}"%'))
        if mine:
            return None
        prior = ctx.db.one("SELECT handoff_id, state, fields_json FROM handoffs WHERE workspace_id=? AND to_product=? AND "
                           "(from_result=? OR dossier_id=?) ORDER BY created_at DESC, handoff_id LIMIT 1",
                           (ctx.workspace_id, PRODUCT_NAME, row["result_id"], row["dossier_id"]))
        question = f"Link this receipt to {row['title']}?"
        if prior is not None:
            if prior["state"] in ("declined", "unlinked"):
                return None   # the user already said no: do not ask again
            return {"handoff_id": prior["handoff_id"], "state": prior["state"], "question": question if prior["state"] == "proposed" else None,
                    "dossier_id": row["dossier_id"], "dossier_title": row["title"], "from_product": row["product"],
                    "fields": json.loads(prior["fields_json"]),
                    "used_now": (order.get("_handoff_id") == prior["handoff_id"])}
        values = {"merchant_id": mid, "policy_version": data.get("record_version"), "channel": data.get("channel") or order.get("channel"),
                  "order_date": data.get("order_date"), "seller_id": data.get("seller_id"), "item_title": data.get("item_title")}
        try:
            prop = dossier.propose(ctx.db, ctx.workspace_id, {"product": row["product"], "result_id": row["result_id"]}, PRODUCT_NAME,
                                   values, row["dossier_id"])
        except (dossier.HandoffError, PermissionError):
            return None
        return {**prop, "state": "proposed", "question": question, "dossier_id": row["dossier_id"], "dossier_title": row["title"],
                "from_product": row["product"],
                "how": "Accept with POST /links/{handoff_id}/accept, attach this result with POST /dossiers/{dossier_id}/attach "
                       "(role order), then resolve again with handoff_id so the accepted fields are used."}
    return None


def display_guard(items: list) -> list:
    """Items that would show a confirmed deadline (or a confirmed exclusion) without a verified rule behind it."""
    bad = []
    for d in items:
        if d.get("certainty") != "confirmed":
            continue
        why = None
        if d["status"] in ("open", "closed", "maybe_closed"):
            if not d.get("last_date") or d.get("final_action") not in engine.ACTION_TEXT:
                why = "confirmed without a date or a final action"
            elif len({r["date"] for r in d.get("readings") or []}) > 1:
                why = "confirmed although the readings differ"
            elif not d.get("_basis"):
                why = "confirmed without a verified policy or order-terms quote"
        elif d["status"] == "non_returnable" and not d.get("_basis"):
            why = "non-returnable without a verified quote"
        elif d["status"] == "to_confirm":
            why = "to confirm marked as confirmed"
        if why:
            bad.append({"line_key": d["line_key"], "title": d.get("title"), "why": why})
    return bad


def _first_quote(order):
    for s, info in (order.get("_sources") or {}).items():
        t = info["text"].strip()
        if t:
            line = t.split("\n")[0]
            a = info["text"].find(line)
            return Evidence(source=f"order:{s[7:23]}", kind="document", quote=line, version=s, text_range=[a, a + len(line)],
                            permitted_use="user_private", locator={"field": "first_line"})
    return None


def _public_order(order: dict, recognition: dict) -> dict:
    out = {k: order.get(k) for k in ("merchant_id", "merchant_name", "order_number", "order_date", "email_date", "region", "ship_to_state",
                                     "time_zone", "channel", "membership", "source_kind", "merchant_how")}
    out["recognition"] = recognition
    out["sources"] = [{"digest": k, "kind": v["kind"], "label": v["label"], "text": v["text"]} for k, v in (order.get("_sources") or {}).items()]
    out["order_terms"] = [{"text": t["text"], "source": t.get("source")} for t in order.get("order_terms", [])]
    out["quoted_dates_ignored"] = order.get("quoted_dates", [])
    return out


def what_changed(old: dict, new: dict) -> dict:
    """Per-item changes between two Return By results, with the reason."""
    olds = {i["line_key"]: i for i in old.get("items", [])}
    changes = []
    for i in new.get("items", []):
        o = olds.get(i["line_key"])
        if o is None:
            changes.append({"line_key": i["line_key"], "title": i["title"], "change": "new item line"})
            continue
        diff = {k: {"before": o.get(k), "after": i.get(k)} for k in ("delivered_on", "status", "final_action", "last_date", "certainty",
                                                                     "policy_version", "check_date") if o.get(k) != i.get(k)}
        if diff:
            changes.append({"line_key": i["line_key"], "title": i["title"], "fields": diff})
    return {"items": changes, "corrections": new.get("corrections", [])}


def _save(ctx, order, okey, settings, data, saved, payload):
    body = {"order": order, "settings": settings, "status": None, "added_evidence": (saved or {}).get("body", {}).get("added_evidence", []),
            "refunds": (saved or {}).get("body", {}).get("refunds", {}), "reviews": (saved or {}).get("body", {}).get("reviews", [])}
    data["saved"] = True
    prompted = bool(payload.get("prompted"))

    def _do(conn, res):
        body["status"] = res.status
        body["last_result_id"] = res.result_id
        body["decisions"] = {i["line_key"]: {k: i.get(k) for k in ("status", "final_action", "last_date", "certainty", "policy_version")}
                             for i in res.data["items"]}
        rid, created = ctx.save_record(conn, "order", body, okey)
        if created:
            n = conn.execute("SELECT COUNT(*) n FROM records WHERE workspace_id=? AND product=? AND kind='order' AND state='current'",
                             (ctx.workspace_id, PRODUCT_NAME)).fetchone()["n"]
            if n >= 2:
                ledger.record_metric(conn, ctx.workspace_id, PRODUCT_NAME, "next_use",
                                     {"orders_saved": n, "prompted": prompted, "unprompted": not prompted, "order_key": okey,
                                      "note": "a second or later order imported" + (" after a prompt" if prompted else " without a prompt")},
                                     result_id=res.result_id)
    ctx.after(_do)


def _schedule(ctx, okey, items, settings, data):
    off = set(settings.get("off") or [])
    for d in items:
        plan = d.get("reminder_plan")
        if not plan or d["line_key"] in off:
            continue
        note = ""
        if d.get("ship_by_estimate"):
            note = f"Must arrive by {d['last_date']}; estimated ship-by {d['ship_by_estimate']['date']} ({d['ship_by_estimate']['note']})"
        ctx.reminder(reminder_key(okey, d["line_key"]), plan["title"], plan["due_date"], plan["remind_on"], plan["certainty"],
                           link=d.get("policy_url") or "", note=note)
        data["reminders"].append({"line_key": d["line_key"], "title": plan["title"], "due_date": plan["due_date"], "remind_on": plan["remind_on"],
                                  "certainty": plan["certainty"], "label": reminders.LABELS[plan["certainty"]], "link": d.get("policy_url"),
                                  "days_before": settings.get("days_before", engine.DEFAULT_DAYS_BEFORE)})


def _todos(ctx, okey, items, settings):
    for d in items:
        key = f"rbtodo:{okey}:{d['line_key']}"
        link = d.get("policy_url") or f"/returnby/?order={okey}"
        if settings.get("remind") and d.get("reminder_plan"):
            ctx.todo(key, f"{d['title']}: reminder on", f"{d['certainty_label']}. See the reminder.", "Open policy", link, "handled")
        elif d["status"] == "open":
            act = {"request": "request", "ship": "ship", "deliver": "arrival"}[d["final_action"]]
            ctx.todo(key, f"{d['title']}: confirm last {act} date", f"{d['last_date']} - {d['certainty_label']}.", "Open policy", link, "today")
        elif d["status"] in ("to_confirm", "maybe_closed"):
            ctx.todo(key, f"{d['title']}: confirm the return deadline", d["missing"][0]["reason"] if d["missing"] else "",
                     "Add evidence" if d.get("policy_state") != "service_unavailable" else "Open order", f"/returnby/?order={okey}", "today")


def _revoke_order(conn, ws: str, okey: str, reason: str, lines=None) -> list:
    rows = conn.execute("SELECT reminder_id, dedup_key FROM reminders WHERE workspace_id=? AND dedup_key LIKE ? AND state IN ('scheduled','sent','in_app')",
                        (ws, f"rb:{okey}:%")).fetchall()
    out = []
    for r in rows:
        if lines is not None and r["dedup_key"].split(":", 3)[-1] not in lines:
            continue
        conn.execute("UPDATE reminders SET state='revoked', note=? WHERE reminder_id=?", (reason, r["reminder_id"]))
        conn.execute("UPDATE todos SET state='handled', detail=?, updated_at=? WHERE workspace_id=? AND dedup_key=?",
                     (f"Reminder removed: {reason}", now_iso(), ws, "rem:" + r["dedup_key"]))
        out.append(r["reminder_id"])
    return out


def on_superseded(ctx, conn, old_body, new_result):
    """A corrected order revokes every live reminder of that order; the new result schedules fresh ones."""
    okey = (old_body.get("data") or {}).get("order_key")
    if okey:
        _revoke_order(conn, ctx.workspace_id, okey, f"replaced by {new_result.result_id}")


# ------------------------------------------------------------------ handlers
def h_resolve(ctx: Context, payload: dict) -> Result:
    return resolve_core(ctx, payload)


def h_import(ctx: Context, payload: dict) -> Result:
    """Recognition only: what was read, where, before any policy is applied (confirm item, seller, delivery date)."""
    directory = parse.directory_from_index(policies.PolicyIndex())
    try:
        directory = parse.directory_from_index(policies.index_for(ctx.kit))
    except policies.PolicyServiceDown:
        pass
    built = build_order(ctx, {**payload, "save": False}, directory)
    order = built["order"]
    evidence, missing = [], []
    sources = order.get("_sources") or {}
    use = "fictional_demo" if payload.get("sample") else "user_private"
    src = next((it.get("src") for it in order["items"] if it.get("src")), None) or next(iter(sources), None)
    if src in sources:
        text = sources[src]["text"]
        for f, rng in (order.get("evidence") or {}).items():
            ev = _order_evidence(text, src, rng, f, use)
            if ev:
                evidence.append(ev)
        for it in order["items"]:
            for f, rng in (it.get("evidence") or {}).items():
                ev = _order_evidence(text, src, rng, f, use, it.get("line_id"))
                if ev:
                    evidence.append(ev)
    for k, ask in (("merchant_id", "Which store is this order from?"), ("order_date", "Add the order date."),
                   ("region", "Where was it shipped?")):
        if not order.get(k):
            missing.append(Missing(k, f"{k.replace('_', ' ')} not recognized", ask, blocking=(k == "merchant_id")))
    for it in order["items"]:
        if not it.get("delivered_on"):
            missing.append(Missing(f"{it['line_id']}.delivered_on", "no delivery date for this item" +
                                   (f" (expected {it['expected_on']})" if it.get("expected_on") else ""), "Confirm the delivery date.", False))
    items = [{k: it.get(k) for k in ("line_id", "line_key", "title", "category", "category_guessed", "qty", "price", "seller", "seller_name",
                                    "final_sale", "custom", "opened", "delivered_on", "delivered_how", "expected_on", "package")}
             for it in order["items"]]
    status = "to_confirm" if items else "needs_input"
    uniq = {e.digest: e for e in evidence}
    return Result(PRODUCT_NAME, status, {"order": _public_order(order, built["recognition"]), "items": items, "order_key": order_key(order),
                                         "warnings": order.get("warnings", []), "suspicious": order.get("suspicious", []),
                                         "next": ["Confirm each item, the actual seller and the delivery date", "Turn on the reminder"]},
                  RULE_VERSION, evidence=list(uniq.values()), missing=missing)


def _order_for(ctx, payload) -> tuple[str, dict]:
    okey = payload.get("order_key")
    if not okey and payload.get("result_id"):
        r = ctx.db.one("SELECT body_json, workspace_id FROM results WHERE result_id=?", (payload["result_id"],))
        if r is None or r["workspace_id"] != ctx.workspace_id:
            raise PermissionError("no such result in this workspace")
        okey = json.loads(r["body_json"]).get("data", {}).get("order_key")
    if not okey:
        raise InputError("send order_key or result_id")
    saved = _load_saved(ctx, okey)
    if saved is None:
        raise InputError("save the order first (sign in and resolve it)")
    return okey, saved


def h_reminders(ctx: Context, payload: dict) -> Result:
    """Turn reminders on or off and change how many days ahead (default 3)."""
    okey, saved = _order_for(ctx, payload)
    on = bool(payload.get("on", True))
    body = saved["body"]
    settings = dict(body.get("settings") or {})
    if payload.get("days_before") is not None:
        n = int(payload["days_before"])
        if not 0 <= n <= 30:
            raise InputError("days_before must be between 0 and 30")
        settings["days_before"] = n
    lines = payload.get("lines")
    if lines:
        off = set(settings.get("off") or [])
        off = (off - set(lines)) if on else (off | set(lines))
        settings["off"] = sorted(off)
        settings["remind"] = True if on else settings.get("remind", False)
    else:
        settings["remind"] = on
        settings["off"] = [] if on else settings.get("off", [])
    last = body.get("last_result_id")
    if not on:
        ctx.after(lambda conn, res: res.data.__setitem__("revoked", _revoke_order(conn, ctx.workspace_id, okey, "turned off by the user", lines)))
    ctx.supersedes = last
    if last:
        ctx.after(lambda conn, res: conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND stale=0",
                                                 (f"reminder settings changed; replaced by {res.result_id}", last)))
    res = resolve_core(ctx, {"order_key": okey, "remind": settings["remind"], "days_before": settings.get("days_before"),
                             "_settings": settings})
    res.data["reminder_settings"] = settings
    return res


def _money(v, field):
    if v in (None, ""):
        return None
    try:
        return Money.from_json(v) if isinstance(v, dict) else Money.parse(str(v), "USD")
    except MoneyError as exc:
        raise InputError(f"{field}: {exc}") from exc


def h_refund(ctx: Context, payload: dict) -> Result:
    """Refund tracking per item: requested -> shipped back -> received -> partial or full refund (plan p.6)."""
    okey, saved = _order_for(ctx, payload)
    line = payload.get("line_key")
    stage = payload.get("stage")
    if stage not in REFUND_STAGES:
        raise InputError(f"stage must be one of {', '.join(REFUND_STAGES)}")
    body = saved["body"]
    items = {i["line_key"]: i for i in body["order"]["items"]}
    if line not in items:
        raise InputError("unknown line_key for this order")
    item = items[line]
    decision = (body.get("decisions") or {}).get(line, {})
    track = dict((body.get("refunds") or {}).get(line) or {"stages": []})
    done = [s["stage"] for s in track["stages"]]
    if done and REFUND_STAGES.index(stage) < REFUND_STAGES.index(done[-1]) and stage not in done:
        raise InputError(f"stage {stage} comes before {done[-1]}")
    on = payload.get("date") or _today(body["order"].get("time_zone")).isoformat()
    dates.parse_iso(on)
    entry = {"stage": stage, "date": on, "recorded_at": now_iso()}
    for k in ("return_code", "tracking_number", "carrier", "note"):
        if payload.get(k):
            entry[k] = str(payload[k])[:120]
    refund = _money(payload.get("refund_amount"), "refund_amount")
    fees = []
    for f in payload.get("fees") or []:
        m = _money(f.get("amount"), "fee amount")
        if m:
            fees.append({"label": str(f.get("label", "fee"))[:60], "amount": m.to_json()})
    if refund:
        entry["refund_amount"] = refund.to_json()
    if fees:
        entry["fees"] = fees
    confirmed = bool(payload.get("user_confirmed"))
    if stage.startswith("refunded"):
        entry["user_confirmed"] = confirmed
    track["stages"] = [s for s in track["stages"] if s["stage"] != stage] + [entry]
    track["stages"].sort(key=lambda s: REFUND_STAGES.index(s["stage"]))
    price = _money(item.get("price"), "price")
    expected = price.times(item.get("qty", 1)) if price else None
    fee_total = None
    for s in track["stages"]:
        for f in s.get("fees", []):
            fee_total = Money.from_json(f["amount"]) if fee_total is None else fee_total + Money.from_json(f["amount"])
    got = None
    for s in track["stages"]:
        if s.get("refund_amount"):
            got = Money.from_json(s["refund_amount"])
    follow_up = []
    rkey = reminder_key(okey, line)
    action = decision.get("final_action") or "request"
    closes = STAGE_DONE_ACTION.get(action)
    proof = {k: v for s in track["stages"] for k, v in s.items() if k in ("return_code", "tracking_number", "carrier")}
    summary = {"line_key": line, "title": item["title"], "stages": track["stages"], "expected_refund": expected.to_json() if expected else None,
               "fees": fee_total.to_json() if fee_total else None, "refunded": got.to_json() if got else None, "proof": proof}
    if got is not None and expected is not None:
        short = expected - got - (fee_total or Money(0, expected.currency))
        summary["unexplained_difference"] = short.to_json()
        if short.minor > 0:
            follow_up.append({"line_key": line, "what": f"Refund is {short.fmt()} less than the item price minus listed fees",
                              "ask": "Ask the merchant to explain or correct the refund."})
    if stage == "received" and not any(s["stage"].startswith("refunded") for s in track["stages"]):
        follow_up.append({"line_key": line, "what": "Waiting for the refund", "ask": "Mark the refund when it arrives in your account."})
    if stage.startswith("refunded") and not confirmed:
        follow_up.append({"line_key": line, "what": "Refund reported but not confirmed by you",
                          "ask": "Confirm once the money is in your account; only confirmed refunds are counted."})
    track["follow_up"] = follow_up
    finished = stage == "refunded_full" and confirmed and not follow_up
    track["closed"] = finished

    def _do(conn, res):
        rec = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                           (ctx.workspace_id, PRODUCT_NAME, okey)).fetchone()
        b = json.loads(rec["body_json"])
        b.setdefault("refunds", {})[line] = track
        ctx.save_record(conn, "order", b, okey)
        closed = 0
        if closes and any(s["stage"] in REFUND_STAGES[REFUND_STAGES.index(closes):] for s in track["stages"]):
            closed = reminders.close(conn, ctx.workspace_id, rkey, f"return {closes.replace('_', ' ')} on {on}")
            conn.execute("UPDATE todos SET state='handled', updated_at=? WHERE workspace_id=? AND dedup_key=?",
                         (now_iso(), ctx.workspace_id, f"rbtodo:{okey}:{line}"))
        res.data["closed_reminders"] = closed
        link = f"/returnby/?order={okey}#proof-{line}"
        if finished:
            reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, f"rbrefund:{okey}:{line}", f"{item['title']}: refund received",
                                  f"Refund confirmed: {got.fmt() if got else ''}", "View proof", link, "handled", res.result_id)
        elif follow_up and stage.startswith("refunded"):
            reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, f"rbrefund:{okey}:{line}", f"{item['title']}: refund follow-up",
                                  follow_up[0]["what"], "View proof", link, "today", res.result_id)
        elif any(s["stage"] in ("shipped_back", "received") for s in track["stages"]):
            reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, f"rbrefund:{okey}:{line}", f"{item['title']}: return shipped, waiting for refund",
                                  "Tracking " + proof.get("tracking_number", "not recorded"), "View proof", link, "handled", res.result_id)
        elif stage == "requested":
            reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, f"rbrefund:{okey}:{line}", f"{item['title']}: return requested",
                                  "Record the tracking number when you ship it back.", "Add tracking", link, "today", res.result_id)
    ctx.after(_do)
    if stage.startswith("refunded") and confirmed and got is not None:
        ctx.metric("refund", {"order_key": okey, "line_key": line, "amount_minor": got.minor, "currency": got.currency,
                              "full": stage == "refunded_full", "user_confirmed": True})
        ctx.metric("saving", {"basis": "user_confirmed_refund", "user_confirmed": True, "amount_minor": got.minor, "currency": got.currency,
                              "order_key": okey, "line_key": line})
    canon = "; ".join(f"{k}: {v}" for k, v in entry.items() if k not in ("recorded_at", "fees", "refund_amount"))
    if refund:
        canon += f"; refund: {refund.fmt()}"
    ev = Evidence(source="user", kind="user_input", quote=canon, version=entry["recorded_at"], text_range=[0, len(canon)],
                  permitted_use="user_private", locator={"field": "refund_tracking", "line_key": line}, note="recorded by the user")
    res = Result(PRODUCT_NAME, "ok" if not follow_up else "to_confirm",
                 {"order_key": okey, "refund": summary, "follow_up": follow_up, "closed": finished,
                  "submitted_for_user": False, "note": "Recorded for your tracking only; nothing was sent to the merchant."},
                 RULE_VERSION, evidence=[ev])
    for f in follow_up:
        res.missing.append(Missing(f"{line}.refund", f["what"], f["ask"], blocking=False))
    return res


def h_evidence(ctx: Context, payload: dict) -> Result:
    """Add evidence to a saved order (receipt, seller note, photo). Works while the policy service is down."""
    okey, saved = _order_for(ctx, payload)
    kind = payload.get("kind", "seller_note")
    if kind not in ("seller_note", "receipt", "photo", "other"):
        raise InputError("kind must be seller_note, receipt, photo or other")
    text = payload.get("text") or ""
    label = "Text added by the user."
    blob_id = None
    if payload.get("data_base64"):
        try:
            data = base64.b64decode(payload["data_base64"], validate=True)
        except Exception:
            raise InputError("data_base64 is not valid base64") from None
        from ..core import simocr
        rec = simocr.read_png(data) if data.startswith(simocr.SIGNATURE) else {"status": "unreadable", "reason": "not a PNG"}
        blob_id = ctx.blobs.put(ctx.db, ctx.workspace_id, data, str(payload.get("filename") or "evidence.png"), "image/png")
        if rec["status"] == "ok":
            text = text or rec["text"]
            label = rec["label"]
            ctx.cost("recognition", 1)
    text = text.strip()
    if not text:
        raise InputError("add the text of the note or receipt, or a readable image")
    evid = digest(text)
    entry = {"evidence_id": evid, "kind": kind, "text": text, "label": label, "blob_id": blob_id, "added_at": now_iso(),
             "line_key": payload.get("line_key")}

    def _do(conn, res):
        rec = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                           (ctx.workspace_id, PRODUCT_NAME, okey)).fetchone()
        b = json.loads(rec["body_json"])
        if evid not in {e["evidence_id"] for e in b.get("added_evidence", [])}:
            b.setdefault("added_evidence", []).append(entry)
        o = b["order"]
        o.setdefault("_sources", {})[evid] = {"text": text, "kind": "seller_note" if kind == "seller_note" else kind, "label": label}
        if kind in ("seller_note", "receipt") and text not in {t["text"] for t in o.get("order_terms", [])}:
            if engine.parse_terms(text)["days"] or engine.parse_terms(text)["no_returns"]:
                o.setdefault("order_terms", []).append({"text": text, "span": [0, len(text)], "source": evid, "line_key": payload.get("line_key")})
        b["needs_rematch"] = True
        ctx.save_record(conn, "order", b, okey)
    ctx.after(_do)
    ev = Evidence(source=f"user-evidence:{evid[7:23]}", kind="seller_claim" if kind == "seller_note" else "user_input", quote=text,
                  version=evid, text_range=[0, len(text)], permitted_use="seller_claim" if kind == "seller_note" else "user_private",
                  locator={"field": kind, "blob_id": blob_id}, note=label)
    parsed = engine.parse_terms(text)
    return Result(PRODUCT_NAME, "ok", {"order_key": okey, "evidence_id": evid, "kind": kind, "label": label, "parsed_terms": parsed,
                                       "next": "Resolve the order again (POST /returns/resolve with order_key) to apply it."},
                  RULE_VERSION, evidence=[ev])


REDACT = [(re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"), (re.compile(r"\b\d{3}[-. ]\d{3}[-. ]\d{4}\b"), "[phone]"),
          (re.compile(r"\b[A-Z0-9]{8,}\b"), "[code]"), (re.compile(r"\b\d{5}(?:-\d{4})?\b"), "[zip]")]


def redact(s: str) -> str:
    for pat, rep in REDACT:
        s = pat.sub(rep, s or "")
    return s


def h_share(ctx: Context, payload: dict) -> dict:
    """A redacted list to share: items, actions, dates and certainty; no order number, address, prices, codes or tracking."""
    rid = payload.get("result_id")
    if not rid:
        raise InputError("missing input: result_id")
    r = ctx.db.one("SELECT body_json, workspace_id, product FROM results WHERE result_id=?", (rid,))
    if r is None or r["workspace_id"] != ctx.workspace_id or r["product"] != PRODUCT_NAME:
        raise PermissionError("no such Return By result in this workspace")
    body = json.loads(r["body_json"])
    rows = []
    for i in body["data"].get("items", []):
        rows.append({"item": redact(i["title"]), "status": i["status"], "action": i.get("action_text") or "",
                     "date": i.get("last_date") or i.get("check_date"), "certainty": i.get("certainty_label")})
    merchant = body["data"].get("order", {}).get("merchant_name") if payload.get("include_store", True) else None
    lines = [f"Return list{(' - ' + merchant) if merchant else ''} (redacted)"]
    for x in rows:
        lines.append(f"- {x['item']}: " + (f"{x['action']} {x['date']}" if x["action"] else
                                          ("non-returnable" if x["status"] == "non_returnable" else f"check by {x['date']}")) +
                     f" [{x['certainty']}]")
    return {"result_id": rid, "items": rows, "text": "\n".join(lines),
            "removed": ["order number", "address", "email", "prices", "return codes", "tracking numbers", "evidence quotes"]}


def h_samples(ctx: Context, payload: dict) -> dict:
    return {"samples": samples.public_list(), "note": "Fictional orders and stores for the demo."}


def h_orders(ctx: Context, payload: dict) -> dict:
    out = []
    for r in ctx.records("order"):
        b = r["body"]
        out.append({"order_key": r["dedup_key"], "merchant": b["order"].get("merchant_name"), "order_number": b["order"].get("order_number"),
                    "status": b.get("status"), "items": len(b["order"].get("items", [])), "last_result_id": b.get("last_result_id"),
                    "refunds": {k: v.get("stages", [])[-1]["stage"] if v.get("stages") else None for k, v in (b.get("refunds") or {}).items()},
                    "evidence_added": len(b.get("added_evidence", [])), "reviews": b.get("reviews", [])[-3:], "needs_rematch": b.get("needs_rematch", False)})
    live = reminders.live(ctx.db, ctx.workspace_id)
    return {"orders": out, "live_reminders": [r for r in live if r["product"] == PRODUCT_NAME]}


BATCH_MAX = 20


def h_batch(ctx: Context, payload: dict) -> dict:
    """Batch import (a paid-feature candidate, plan p.6): resolve up to 20 orders in one call. Each order becomes its
    own saved result, so reminders stay deduplicated per item and a repeated email adds nothing."""
    ctx.require_signed_in("import several orders at once")
    sources = payload.get("sources")
    if not isinstance(sources, list) or not sources:
        raise InputError("send sources: a list of {kind, text | data_base64}")
    if len(sources) > BATCH_MAX:
        raise InputError(f"at most {BATCH_MAX} orders per batch")
    ep = next(e for e in PRODUCT.endpoints if e.path == "/returns/resolve")
    session = _session_for(ctx.kit, ctx.workspace_id)
    out = []
    for n, src in enumerate(sources):
        sub = {"source": src, "remind": bool(payload.get("remind")), "_batch": True, "prompted": bool(payload.get("prompted"))}
        c = Context(ctx.kit, session, PRODUCT, ep)
        try:
            res = resolve_core(c, sub)
        except (InputError, ValueError) as exc:
            out.append({"index": n, "error": str(exc)})
            continue
        body = ctx.kit._persist(c, PRODUCT, ep, sub, res)
        d = body["data"]
        out.append({"index": n, "result_id": body["result_id"], "status": body["status"], "order_key": d.get("order_key"),
                    "merchant": d.get("order", {}).get("merchant_name"), "items": len(d.get("items", [])),
                    "next": d.get("summary", {}).get("next")})
    return {"results": out, "imported": sum(1 for r in out if "result_id" in r), "failed": sum(1 for r in out if "error" in r),
            "note": "Each order is saved as its own result. Nothing was submitted to any store."}


def h_rematch(ctx: Context, payload: dict) -> dict:
    ctx.require_signed_in("rematch saved orders")
    return rematch(ctx.kit, ctx.workspace_id, only_incomplete=not payload.get("all"))


# ------------------------------------------------------------------ rematch after an outage or a new policy version
def _session_for(kit, workspace_id: str) -> dict:
    row = kit.db.one("SELECT account_id FROM workspaces WHERE workspace_id=?", (workspace_id,))
    return {"workspace_id": workspace_id, "account_id": row["account_id"] if row else None, "signed_in": bool(row and row["account_id"])}


def rematch(kit, workspace_id: str, only_incomplete: bool = True, reason: str = "policy service recovered", policy_change: dict | None = None) -> dict:
    """Re-resolve saved orders of one workspace. Exactly one live reminder per item remains (dedup keys)."""
    session = _session_for(kit, workspace_id)
    if not session["signed_in"]:
        return {"workspace_id": workspace_id, "rematched": [], "skipped": "not signed in"}
    ep = next(e for e in PRODUCT.endpoints if e.path == "/returns/resolve")
    try:
        policies.index_for(kit)
    except policies.PolicyServiceDown as exc:
        return {"workspace_id": workspace_id, "rematched": [], "skipped": str(exc)}
    done = []
    ctx0 = Context(kit, session, PRODUCT, ep)
    for rec in ctx0.records("order"):
        b = rec["body"]
        if only_incomplete and b.get("status") != "incomplete" and not b.get("needs_rematch"):
            continue
        if policy_change and b["order"].get("merchant_id") != policy_change.get("merchant_id"):
            continue
        ctx = Context(kit, session, PRODUCT, ep)
        last = b.get("last_result_id")
        ctx.supersedes = last
        payload = {"order_key": rec["dedup_key"], "remind": bool((b.get("settings") or {}).get("remind")), "_trigger": reason}
        res = resolve_core(ctx, payload)
        old_dec = b.get("decisions") or {}
        changed = []
        for i in res.data["items"]:
            o = old_dec.get(i["line_key"]) or {}
            diff = {k: {"before": o.get(k), "after": i.get(k)} for k in ("status", "final_action", "last_date", "certainty", "policy_version")
                    if o.get(k) != i.get(k)}
            if diff:
                changed.append({"line_key": i["line_key"], "title": i["title"], "fields": diff})
        if policy_change is not None:
            od = b["order"].get("order_date")
            eff = policy_change.get("effective_from")
            why = (f"purchased {od}, before version {policy_change.get('version')} took effect on {eff}: the version in force at purchase still applies"
                   if od and eff and od < eff else f"version {policy_change.get('version')} applies to this purchase date; changed fields: "
                   + ", ".join(policy_change.get("changed_fields") or []))
            res.data["policy_change"] = {**policy_change, "items": changed, "reason": why}
            if not changed and b.get("status") != "incomplete":
                def _note(conn, _res=None, okey=rec["dedup_key"], why=why):
                    r2 = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                                      (workspace_id, PRODUCT_NAME, okey)).fetchone()
                    bb = json.loads(r2["body_json"])
                    bb.setdefault("reviews", []).append({"version": policy_change.get("version"), "outcome": "no change", "reason": why, "at": now_iso()})
                    conn.execute("UPDATE records SET body_json=?, updated_at=? WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                                 (json.dumps(bb, sort_keys=True), now_iso(), workspace_id, PRODUCT_NAME, okey))
                with kit.db.tx() as c:
                    _note(c)
                done.append({"order_key": rec["dedup_key"], "result_id": None, "changed": [], "reason": why})
                continue
        res.data["rematch"] = {"reason": reason, "replaces": last, "changed": changed}
        if last:
            ctx.after(lambda conn, r, last=last: conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND stale=0",
                                                              (f"{reason}; replaced by {r.result_id}", last)))

        def _clear(conn, r, okey=rec["dedup_key"], changed=changed, res=res):
            r2 = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                              (workspace_id, PRODUCT_NAME, okey)).fetchone()
            bb = json.loads(r2["body_json"])
            bb["needs_rematch"] = False
            if policy_change is not None:
                bb.setdefault("reviews", []).append({"version": policy_change.get("version"), "outcome": "changed" if changed else "rematched",
                                                     "reason": res.data["policy_change"]["reason"], "result_id": r.result_id, "at": now_iso()})
            conn.execute("UPDATE records SET body_json=?, updated_at=? WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                         (json.dumps(bb, sort_keys=True), now_iso(), workspace_id, PRODUCT_NAME, okey))
        ctx._after.append(_clear)
        if policy_change is not None and changed:
            ctx.todo(f"rbpolicy:{rec['dedup_key']}:{policy_change.get('version')}", f"{b['order'].get('merchant_name')}: return policy changed",
                     res.data["policy_change"]["reason"], "See what changed", f"/returnby/?order={rec['dedup_key']}", "today")
        body = kit._persist(ctx, PRODUCT, ep, payload, res)
        done.append({"order_key": rec["dedup_key"], "result_id": body["result_id"], "status": body["status"], "changed": changed})
    return {"workspace_id": workspace_id, "rematched": done}


def on_policy_published(db, ev):
    """Outbox handler for "policy.published": re-evaluate saved orders of that merchant (plan P5.7)."""
    kit = policies.kit_for(db)
    if kit is None:
        return
    policies.index_for(kit)   # raises while the source is down, so the queue retries later
    p = ev["payload"]
    rows = db.query("SELECT DISTINCT workspace_id FROM records WHERE product=? AND kind='order' AND state='current'", (PRODUCT_NAME,))
    for r in rows:
        rematch(kit, r["workspace_id"], only_incomplete=False, reason=f"policy version {p.get('version')} published", policy_change=dict(p))


def on_source_restored(db, ev):
    """Outbox handler for "source.restored" with payload {source: "policybook"} (core.controls.switch_on emits it when
    the switch `source:policybook` goes back on): rematch incomplete orders."""
    src = str((ev.get("payload") or {}).get("source") or "")
    if src.split(":", 1)[-1] != policies.SOURCE:
        return
    kit = policies.kit_for(db)
    if kit is None:
        return
    rows = db.query("SELECT DISTINCT workspace_id FROM records WHERE product=? AND kind='order' AND state='current'", (PRODUCT_NAME,))
    for r in rows:
        rematch(kit, r["workspace_id"], only_incomplete=True)


def setup(kit):
    policies.register(kit)


EVIDENCE_DIR = __import__("pathlib").Path(__file__).resolve().parent.parent.parent / "evidence" / "returnby"
EVAL_BATCH = "eval-200"


def evaluation_summary(evidence_dir=None) -> dict:
    """Numerators and denominators for the first screen, read only from the evidence file that eval/returnby/run.py
    writes (plan P10.3). No file, an unreadable file or zero samples -> "Pending evaluation"; nothing is typed by hand."""
    base = __import__("pathlib").Path(evidence_dir) if evidence_dir else EVIDENCE_DIR
    f = base / f"{EVAL_BATCH}.json"
    pending = {"state": "Pending evaluation", "file": f"evidence/returnby/{EVAL_BATCH}.json"}
    if not f.exists():
        return {**pending, "why": "the evaluation has not been run"}
    try:
        ev = json.loads(f.read_text())
        m = ev["measured"]
        if not ev.get("denominator") or not m.get("orders"):
            return {**pending, "why": "zero samples"}
        po, wr = m["comparison"]["prompt_only"], m["comparison"]["with_rules"]
        rows = [
            {"label": "Whole orders right (with rules)", "numerator": m["whole_order_correct"], "denominator": m["orders"]},
            {"label": "Items right (with rules)", "numerator": m["items_correct"], "denominator": m["items"]},
            {"label": "Confirmed dates later than the true last day", "numerator": m["confirmed_too_late"], "denominator": m["confirmed_dates"]},
            {"label": "Whole orders right (prompt only, same model)", "numerator": po["whole_order_correct"], "denominator": po["orders"]},
            {"label": "Answers left to confirm (with rules)", "numerator": wr.get("refusals", 0), "denominator": wr.get("items", m["items"])},
        ]
    except (ValueError, KeyError, TypeError):
        return {**pending, "why": "evidence file unreadable"}
    return {"state": "measured", "rows": rows, "rule_version": ev.get("rule_version"), "dataset_version": ev.get("dataset_version"),
            "sample_source": ev.get("sample_source"), "simulated_model": ev.get("simulated_model"), "file": pending["file"],
            "note": "Synthetic, fictional orders with a simulated model; real-world accuracy is not measured. "
                    "0 of N means no such error was seen in this batch."}


def h_evaluation(ctx: Context, payload: dict) -> dict:
    return evaluation_summary()


PRODUCT = Product(
    name=PRODUCT_NAME,
    title="Return By",
    rule_version=RULE_VERSION,
    endpoints=[
        Endpoint("POST", "/returns/resolve", h_resolve, "resolve_returns",
                 public_doc="item lines, time events, policy version -> final action, date and certainty per item"),
        Endpoint("POST", "/returns/import", h_import, "import_order", public_doc="read an order (paste, .eml, screenshot) for confirmation"),
        Endpoint("POST", "/returns/reminders", h_reminders, "set_return_reminders", needs_account=True,
                 public_doc="turn return reminders on or off and choose days ahead"),
        Endpoint("POST", "/returns/refund", h_refund, "track_refund", needs_account=True, required=("line_key", "stage"),
                 public_doc="track a return and its refund per item"),
        Endpoint("POST", "/returns/evidence", h_evidence, "add_return_evidence", needs_account=True,
                 public_doc="add a receipt, seller note or photo to a saved order"),
        Endpoint("POST", "/returns/share", h_share, "share_return_list", returns_result=False, required=("result_id",),
                 public_doc="a redacted return list to share"),
        Endpoint("POST", "/returns/batch", h_batch, "import_orders_batch", needs_account=True, returns_result=False,
                 required=("sources",), public_doc="import several orders at once (batch import)"),
        Endpoint("GET", "/returns/samples", h_samples, "list_return_samples", returns_result=False, public_doc="sample orders"),
        Endpoint("GET", "/returns/orders", h_orders, "list_return_orders", needs_account=True, returns_result=False,
                 public_doc="saved orders, refunds and live reminders"),
        Endpoint("POST", "/returns/rematch", h_rematch, "rematch_returns", needs_account=True, returns_result=False,
                 public_doc="re-check saved orders (after the policy service is back or a new policy version)"),
        Endpoint("GET", "/returns/evaluation", h_evaluation, "view_return_evaluation", returns_result=False,
                 public_doc="evaluation numbers (numerator / denominator) from the published evidence"),
    ],
    setup=setup,
    on_superseded=on_superseded,
    event_handlers={"policy.published": [("returnby.rematch_on_policy", on_policy_published)],
                    "policy.withdrawn": [("returnby.rematch_on_withdrawn", on_policy_published)],
                    "source.restored": [("returnby.rematch_on_restore", on_source_restored)]},
)
