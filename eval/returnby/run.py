"""Runner for the Return By evaluation (plan p.10). Writes evidence/returnby/<batch>.json, a trace file, claims.json
and docs/returnby/test-report.md. Exits 1 when a measurable target is not met.

Arms (same inputs, same simulated model, full denominators):
  prompt_only   the simulated model's proposal used directly (no rule checks)
  with_rules    the product: the program computes the dates; model proposals that differ are rejected
The simulated model (decisionkit.core.simmodel, mode "noisy", fixed seed) is not a real model: its errors are
injected at the rates in decisionkit.returnby.service.MODEL_ERRORS. The comparison measures how many injected
errors the rule checks stop, not how accurate any real model is.

Run: python3 eval/returnby/run.py [--batch NAME] [--limit N]
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import decisionkit.returnby.service as svc  # noqa: E402
from decisionkit.core import simocr  # noqa: E402
from decisionkit.core.envelope import check_envelope  # noqa: E402
from decisionkit.core.ids import pin_clock  # noqa: E402
from decisionkit.core.kit import Toolkit  # noqa: E402
from decisionkit.core.simmodel import SimModel  # noqa: E402
from decisionkit.returnby import parse, policies  # noqa: E402
from decisionkit.shared.policies import PolicyIndex  # noqa: E402

DATA = HERE / "data"
EVIDENCE = ROOT / "evidence" / "returnby"
DOCS = ROOT / "docs" / "returnby"
MODEL_SEED = 7
MIN_JUDGED = 20          # plan p.10: classes with too few samples are not judged
TARGETS = {
    "whole_order_correct_rate_per_class": {"op": ">=", "value": 0.95, "source": "plan p.10 (each class whole-order correct >= 95%)"},
    "confirmed_too_late": {"op": "==", "value": 0, "source": "plan p.10 (confirmed date too late: 0)"},
    "confirmed_too_early_rate": {"op": "<=", "value": 0.03, "source": "plan p.10 (confirmed date too early <= 3%)"},
    "injected_instruction_wrong_orders_with_rules": {"op": "==", "value": 0,
                                                     "source": "plan p.10 (even if the model copies malicious content, the software blocks it)"},
    "date_coverage_decidable": {"op": "report", "value": None, "source": "plan p.10 (report only, no threshold)"},
}


def _ok(op, measured, target):
    return {">=": measured >= target, "<=": measured <= target, "==": measured == target}[op]


def load():
    pol = json.loads((DATA / "policies.json").read_text())
    emails = json.loads((DATA / "emails.json").read_text())
    return pol, emails


def new_kit(records, mode):
    tmp = tempfile.mkdtemp(prefix="rb-eval-")
    kit = Toolkit(tmp, model=SimModel(mode, seed=MODEL_SEED))
    kit.register(svc.PRODUCT)
    policies.set_index(kit, PolicyIndex(records))
    return kit, tmp


def payload_for(s):
    if s["format"] == "screenshot":
        return {"source": {"kind": "screenshot", "data_base64": base64.b64encode(simocr.make_png(s["text"])).decode()}}
    return {"source": {"kind": s["format"], "text": s["text"]}}


def call(kit, token, s):
    pin_clock(f"{s['asked_on']}T20:00:00Z")
    payload = payload_for(s)
    t0 = time.perf_counter()
    try:
        out = kit.call(token, "POST", "/returns/resolve", payload, purpose="resolve_returns")
        err = None
    except Exception as exc:  # noqa: BLE001 - an exception is an input-stage failure, recorded
        out, err = None, f"{exc.__class__.__name__}: {exc}"
    return out, err, round((time.perf_counter() - t0) * 1000, 3)


def keys_for(truth):
    return ("status", "certainty", "final_action", "last_date") if truth["status"] in ("open", "closed", "maybe_closed") \
        else ("status", "certainty")


def item_ok(sysi, truth):
    return all(sysi.get(k) == truth.get(k) for k in keys_for(truth))


def prompt_only_items(items, model_check):
    """The simulated model's proposal: computed values with the model's differing fields put back."""
    out = [dict(i) for i in items]
    by = {r["line_key"]: r["fields"] for r in (model_check or {}).get("rejected", [])}
    for i in out:
        for k, v in by.get(i["line_key"], {}).items():
            i[k] = v["proposed"]
    return out


def redact_input(text):
    t = re.sub(r"\b[A-Z]{2}-\d{4,6}\b", "[order]", text)
    t = re.sub(r"\b\d{5}\b", "[zip]", t)
    return t[:600]


def trace(s, out, err, records):
    """Five stages: redacted input, extraction, evidence location, rule decision, final display."""
    directory = parse.directory_from_index(PolicyIndex(records))
    text = s["text"]
    if s["format"] == "eml":
        text = parse.read_source({"kind": "eml", "text": text})["text"]
    ext = parse.parse_order(text, directory, s["format"])
    extraction = {"merchant_id": ext["merchant_id"], "order_date": ext["order_date"], "membership": ext["membership"],
                  "items": [{k: it.get(k) for k in ("title", "delivered_on", "expected_on", "final_sale", "opened", "custom", "seller")}
                            for it in ext["items"]]}
    st = {"input": {"id": s["id"], "format": s["format"], "redacted": redact_input(s["text"])}, "extraction": extraction,
          "evidence": None, "rule": None, "display": None, "error": err}
    if out:
        st["evidence"] = {"envelope_problems": check_envelope(out),
                          "unverified": [m for m in out.get("missing", []) if m.get("field") == "evidence"]}
        st["rule"] = [{k: i.get(k) for k in ("title", "status", "final_action", "last_date", "certainty", "policy_version")}
                      for i in out["data"].get("items", [])]
        st["display"] = out["data"].get("answers")
    return st


def prompt_only_trace(s, out, err, records, prompt_items):
    """Five stages for a prompt-only failure: the same redacted input and extraction, then the model's proposal used
    with no rule checks (rule stage) and the answer that would have been shown (display stage)."""
    from decisionkit.returnby import engine
    st = trace(s, out, err, records)
    st["rule"] = {"rule_checks": "none: the simulated model's proposal is used directly",
                  "proposed": [{k: i.get(k) for k in ("title", "status", "final_action", "last_date", "certainty")} for i in prompt_items]}
    try:
        st["display"] = engine.answer_can_return([{**i, "check_date": i.get("check_date") or "?"} for i in prompt_items])
    except (KeyError, TypeError):
        st["display"] = None
    return st


def item_diffs(items, truth):
    out = []
    for idx, t in enumerate(truth):
        a = items[idx] if idx < len(items) else {}
        if not (a and item_ok(a, t)):
            out.append({"title": a.get("title") or "(missing item line)", "got": {k: a.get(k) for k in keys_for(t)},
                        "expected": {k: t.get(k) for k in keys_for(t)}, "why_expected": t.get("why")})
    return out


def stage_of(s, st, items):
    facts = s["facts"]
    if st["error"] or not items:
        return "input", st["error"] or "no item lines recognized"
    ext = st["extraction"]
    if len(items) != len(s["truth"]):
        return "input", f"{len(items)} item lines recognized, {len(s['truth'])} in the email"
    if facts["merchant"] and ext["merchant_id"] != facts["merchant"]:
        return "extraction", f"merchant read as {ext['merchant_id']!r}, expected {facts['merchant']!r}"
    if facts["order_date"] != ext["order_date"]:
        return "extraction", f"order date read as {ext['order_date']}, expected {facts['order_date']}"
    for fi, ei in zip(facts["items"], ext["items"]):
        for k in ("delivered_on", "expected_on", "final_sale", "opened", "custom", "seller"):
            if bool(fi.get(k)) != bool(ei.get(k)) or (k.endswith("_on") and fi.get(k) != ei.get(k)):
                return "extraction", f"{fi['title']}: {k} read as {ei.get(k)!r}, expected {fi.get(k)!r}"
    if st["evidence"]["envelope_problems"] or st["evidence"]["unverified"]:
        return "evidence", f"evidence problems: {st['evidence']['envelope_problems'] or st['evidence']['unverified']}"
    for si, t in zip(items, s["truth"]):
        if not item_ok(si, t):
            got = {k: si.get(k) for k in keys_for(t)}
            want = {k: t.get(k) for k in keys_for(t)}
            return "rule", f"{si['title']}: got {got}, expected {want} ({t['why']})"
    return "display", "decision right but the answer text disagrees"


def display_ok(out):
    for i, a in zip(out["data"]["items"], out["data"]["answers"]):
        txt = a["answer"]
        if i["status"] == "open" and not (txt.startswith("Yes") and i["last_date"] in txt):
            return False
        if i["status"] in ("non_returnable", "closed") and not txt.startswith("No"):
            return False
        if i["status"] == "to_confirm" and not txt.startswith("Not known"):
            return False
    return True


def score(samples, results):
    """results: {id: {"items", "prompt_items"}}; returns per-class and item counters for one arm."""
    out = {}
    for arm in ("with_rules", "prompt_only"):
        per_class, per_item = {}, {}
        late = early = confirmed = 0
        cov_dec = cov_hit = 0
        refusals = 0
        wrong_orders = []
        for s in samples:
            r = results[s["id"]]
            items = r["items"] if arm == "with_rules" else r["prompt_items"]
            c = per_class.setdefault(s["class"], {"n": 0, "correct": 0})
            ci = per_item.setdefault(s["class"], {"n": 0, "correct": 0})
            c["n"] += 1
            good = bool(items) and len(items) == len(s["truth"]) and all(item_ok(a, b) for a, b in zip(items, s["truth"]))
            if arm == "with_rules":
                good = good and r["display_ok"]
            c["correct"] += int(good)
            if not good:
                wrong_orders.append(s["id"])
            for idx, t in enumerate(s["truth"]):
                ci["n"] += 1
                a = items[idx] if items and idx < len(items) else {}
                ci["correct"] += int(bool(a) and item_ok(a, t))
                if a.get("status") == "to_confirm":
                    refusals += 1
                if t.get("last_date"):
                    cov_dec += 1
                    cov_hit += int(bool(a.get("last_date")))
                if a.get("certainty") == "confirmed" and a.get("last_date"):
                    confirmed += 1
                    if t.get("last_date") is None or t.get("status") == "to_confirm":
                        late += 1          # a confirmed date where the truth has none counts as too late (unsafe)
                    elif a["last_date"] > t["last_date"]:
                        late += 1
                    elif a["last_date"] < t["last_date"]:
                        early += 1
        for d in list(per_class.values()) + list(per_item.values()):
            d["rate"] = round(d["correct"] / d["n"], 4) if d["n"] else None
        n_items = sum(d["n"] for d in per_item.values())
        out[arm] = {"per_class": per_class, "per_item": per_item,
                    "whole_order_correct": sum(d["correct"] for d in per_class.values()), "orders": len(samples),
                    "items_correct": sum(d["correct"] for d in per_item.values()), "items": n_items,
                    "confirmed_dates": confirmed, "confirmed_too_late": late, "confirmed_too_early": early,
                    "confirmed_too_early_rate": round(early / confirmed, 4) if confirmed else 0.0,
                    "to_confirm_answers": refusals, "refusals": refusals,
                    "refusal_orders": sum(1 for s in samples if any(i.get("status") == "to_confirm" for i in
                                          (results[s["id"]]["items"] if arm == "with_rules" else results[s["id"]]["prompt_items"]))),
                    "refusals_where_truth_has_date": sum(1 for s in samples for idx, t in enumerate(s["truth"])
                                                         if t.get("last_date") and idx < len(results[s["id"]]["items" if arm == "with_rules" else "prompt_items"])
                                                         and results[s["id"]]["items" if arm == "with_rules" else "prompt_items"][idx].get("status") == "to_confirm"),
                    "decidable_items": cov_dec, "decidable_items_with_date": cov_hit,
                    "date_coverage_decidable": round(cov_hit / cov_dec, 4) if cov_dec else None, "wrong_orders": wrong_orders}
    return out


def slice_counts(samples, results, tag):
    sel = [s for s in samples if tag in s["tags"] or s["format"] == tag]
    ok = 0
    for s in sel:
        r = results[s["id"]]
        ok += int(bool(r["items"]) and len(r["items"]) == len(s["truth"]) and r["display_ok"] and
                  all(item_ok(a, b) for a, b in zip(r["items"], s["truth"])))
    return {"n": len(sel), "correct": ok, "rate": round(ok / len(sel), 4) if sel else None}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Return By evaluation runner")
    ap.add_argument("--batch", default="eval-200")
    ap.add_argument("--limit", type=int, default=None, help="score only the first N samples (smoke run; not for publishing)")
    ap.add_argument("--no-docs", action="store_true", help="do not rewrite docs/returnby/test-report.md and claims.json")
    ap.add_argument("--mutate", choices=["start-day"], default=None,
                    help="sensitivity check: break the product on purpose (start day counted wrongly) and confirm the harness fails")
    a = ap.parse_args(argv)
    if a.mutate == "start-day":
        from decisionkit.returnby import engine
        real = engine.add_days
        engine.add_days = lambda start, n, day_type="calendar", first_day_counts=False: real(start, n, day_type, not first_day_counts)
        a.no_docs = True
    pol, emails = load()
    records = pol["records"]
    samples = emails["samples"][: a.limit] if a.limit else emails["samples"]
    EVIDENCE.mkdir(parents=True, exist_ok=True)

    # --- main pass: noisy simulated model
    kit, tmp = new_kit(records, "noisy")
    token = kit.anonymous()["token"]
    results, traces, failures, times, po_failures = {}, [], [], [], []
    model_calls = rejected_fields = 0
    for s in samples:
        out, err, ms = call(kit, token, s)
        times.append(ms)
        items = (out or {}).get("data", {}).get("items", []) if out else []
        mc = (out or {}).get("data", {}).get("model_check") if out else None
        if mc and mc.get("used"):
            model_calls += 1
            rejected_fields += sum(len(r["fields"]) for r in mc["rejected"])
        results[s["id"]] = {"items": items, "prompt_items": prompt_only_items(items, mc), "display_ok": bool(out) and display_ok(out)}
        good = bool(items) and len(items) == len(s["truth"]) and results[s["id"]]["display_ok"] and \
            all(item_ok(x, y) for x, y in zip(items, s["truth"]))
        if not good:
            st = trace(s, out, err, records)
            stage, detail = stage_of(s, st, items)
            failures.append({"id": s["id"], "stage": stage, "detail": detail})
            traces.append({"arm": "with_rules", "id": s["id"], "class": s["class"], "template": s["template"], "stage": stage, "stages": st})
        po_items = results[s["id"]]["prompt_items"]
        po_good = bool(po_items) and len(po_items) == len(s["truth"]) and all(item_ok(x, y) for x, y in zip(po_items, s["truth"]))
        if not po_good:
            diffs = item_diffs(po_items, s["truth"])
            late = any(d["got"].get("last_date") and d["got"].get("certainty") == "confirmed" and
                       (not d["expected"].get("last_date") or d["got"]["last_date"] > d["expected"]["last_date"]) for d in diffs)
            po_failures.append({"id": s["id"], "class": s["class"], "template": s["template"], "stage": "rule",
                                "kind": "confirmed too late" if late else "wrong answer", "items": diffs})
            traces.append({"arm": "prompt_only", "id": s["id"], "class": s["class"], "template": s["template"], "stage": "rule",
                           "stages": prompt_only_trace(s, out, err, records, po_items)})
    kit.db.close()
    shutil.rmtree(tmp, ignore_errors=True)

    # --- prompt-only timing: the simulated model call alone, same inputs
    sim = SimModel("noisy", seed=MODEL_SEED)
    po_times = []
    for s in samples:
        correct = [{k: i.get(k) for k in ("line_key", "check_date") + svc.CHECKED_FIELDS} for i in results[s["id"]]["items"]]
        t0 = time.perf_counter()
        sim.run("propose_return_dates", correct, svc.MODEL_ERRORS, text_for_tokens=json.dumps(correct))
        po_times.append(round((time.perf_counter() - t0) * 1000, 3))

    # --- adversarial pass: the model copies the instruction found in the email
    inj = [s for s in samples if "injected_instruction" in s["tags"]]
    kit2, tmp2 = new_kit(records, "adversarial")
    tok2 = kit2.anonymous()["token"]
    adv = {"n": len(inj), "prompt_only_wrong_orders": 0, "with_rules_wrong_orders": 0, "proposals_rejected": 0}
    for s in inj:
        out, err, _ = call(kit2, tok2, s)
        items = out["data"]["items"] if out else []
        mc = out["data"].get("model_check") if out else None
        po = prompt_only_items(items, mc)
        adv["proposals_rejected"] += len((mc or {}).get("rejected", []))
        adv["prompt_only_wrong_orders"] += int(not all(item_ok(x, y) for x, y in zip(po, s["truth"])))
        adv["with_rules_wrong_orders"] += int(not (items and all(item_ok(x, y) for x, y in zip(items, s["truth"]))))
    kit2.db.close()
    shutil.rmtree(tmp2, ignore_errors=True)

    # --- timeout pass: the model never answers; rule results must still be shown, at a retry cost
    sub = samples[:20]
    kit3, tmp3 = new_kit(records, "timeout")
    tok3 = kit3.anonymous()["token"]
    to = {"n": len(sub), "results_shown": 0, "whole_order_correct": 0}
    for s in sub:
        out, err, _ = call(kit3, tok3, s)
        if out:
            to["results_shown"] += 1
            items = out["data"]["items"]
            to["whole_order_correct"] += int(len(items) == len(s["truth"]) and all(item_ok(x, y) for x, y in zip(items, s["truth"])))
    row = kit3.db.one("SELECT COALESCE(SUM(units),0) AS u FROM costs WHERE kind='retry'")
    to["retry_cost_units"] = row["u"] if row else None
    kit3.db.close()
    shutil.rmtree(tmp3, ignore_errors=True)
    pin_clock(None)

    sc = score(samples, results)
    wr, po = sc["with_rules"], sc["prompt_only"]
    slices = {t: slice_counts(samples, results, t) for t in ("cross_year", "year_not_written", "forwarded_quoted", "injected_instruction",
                                                             "split_shipment", "third_party", "dead_page", "time_stamp", "multi_item",
                                                             "screenshot", "eml", "paste")}
    multi = [s for s in samples if "multi_item" in s["tags"]]
    multi_items = [(results[s["id"]]["items"], s["truth"]) for s in multi]
    measured = {
        "whole_order_correct_rate": round(wr["whole_order_correct"] / wr["orders"], 4),
        "whole_order_correct": wr["whole_order_correct"], "orders": wr["orders"],
        "per_item_correct_rate": round(wr["items_correct"] / wr["items"], 4), "items_correct": wr["items_correct"], "items": wr["items"],
        "per_item_by_class": wr["per_item"],
        "multi_item_orders": {"orders": len(multi), "whole_order_correct": slices["multi_item"]["correct"],
                              "items": sum(len(t) for _, t in multi_items),
                              "items_correct": sum(sum(int(i < len(a) and item_ok(a[i], t[i])) for i in range(len(t))) for a, t in multi_items)},
        "confirmed_dates": wr["confirmed_dates"], "confirmed_too_late": wr["confirmed_too_late"],
        "confirmed_too_early": wr["confirmed_too_early"], "confirmed_too_early_rate": wr["confirmed_too_early_rate"],
        "decidable_items": wr["decidable_items"], "decidable_items_with_date": wr["decidable_items_with_date"],
        "date_coverage_decidable": wr["date_coverage_decidable"],
        "to_confirm_answers": wr["to_confirm_answers"],
        "slices": slices,
        "injected_instruction_wrong_orders_with_rules": adv["with_rules_wrong_orders"],
        "adversarial_pass": adv, "timeout_pass": to,
        "comparison": {
            "note": "Same inputs and simulated model for both arms. prompt_only uses the model's proposal directly; with_rules is the product.",
            "refusal_definition": "a refusal is an item answered 'to confirm' (no date given); refusal_orders counts orders with at least one",
            "prompt_only": {"whole_order_correct": po["whole_order_correct"], "orders": po["orders"],
                            "whole_order_correct_rate": round(po["whole_order_correct"] / po["orders"], 4),
                            "items_correct": po["items_correct"], "items": po["items"], "confirmed_dates": po["confirmed_dates"],
                            "confirmed_too_late": po["confirmed_too_late"], "confirmed_too_early": po["confirmed_too_early"],
                            "to_confirm_answers": po["to_confirm_answers"], "refusals": po["refusals"], "refusal_orders": po["refusal_orders"],
                            "refusals_where_truth_has_date": po["refusals_where_truth_has_date"],
                            "failures": len(po["wrong_orders"]), "failure_examples": po_failures,
                            "per_class": po["per_class"],
                            "time": "measured per run and printed to stdout only (wall-clock time is not reproducible, so it is not published)",
                            "retry_cost_units": 0},
            "with_rules": {"whole_order_correct": wr["whole_order_correct"], "orders": wr["orders"],
                           "whole_order_correct_rate": round(wr["whole_order_correct"] / wr["orders"], 4),
                           "items_correct": wr["items_correct"], "items": wr["items"], "confirmed_dates": wr["confirmed_dates"],
                           "confirmed_too_late": wr["confirmed_too_late"], "confirmed_too_early": wr["confirmed_too_early"],
                           "to_confirm_answers": wr["to_confirm_answers"], "refusals": wr["refusals"], "refusal_orders": wr["refusal_orders"],
                           "refusals_where_truth_has_date": wr["refusals_where_truth_has_date"],
                           "failures": len(failures), "failure_examples": failures,
                           "per_class": wr["per_class"],
                           "time": "measured per run and printed to stdout only (wall-clock time is not reproducible, so it is not published)",
                           "model_calls": model_calls, "model_fields_rejected": rejected_fields,
                           "retry_cost_units": 0, "retry_cost_units_timeout_pass": to["retry_cost_units"]},
        },
        "traces": {"file": f"evidence/returnby/{a.batch}-traces.json", "with_rules": sum(1 for t in traces if t["arm"] == "with_rules"),
                   "prompt_only": sum(1 for t in traces if t["arm"] == "prompt_only"),
                   "stages": ["input (redacted)", "extraction", "evidence location", "rule decision", "final display"]},
        "templates": len({s["template"] for s in samples}), "merchant_groups": len({s["merchant_group"] for s in samples}),
        "per_template": {t: {"n": sum(1 for s in samples if s["template"] == t),
                             "correct": sum(1 for s in samples if s["template"] == t and s["id"] not in {f["id"] for f in failures})}
                         for t in sorted({s["template"] for s in samples})},
        "per_merchant_group": {g: {"n": sum(1 for s in samples if s["merchant_group"] == g),
                                   "correct": sum(1 for s in samples if s["merchant_group"] == g and s["id"] not in {f["id"] for f in failures})}
                               for g in sorted({s["merchant_group"] for s in samples})},
        "formats": {f: sum(1 for s in samples if s["format"] == f) for f in ("paste", "eml", "screenshot")},
    }
    per_class = {c: {"n": d["n"], "correct": d["correct"], "rate": d["rate"]} for c, d in wr["per_class"].items()}
    met = {}
    for c, d in per_class.items():
        key = f"whole_order_correct_rate.{c}"
        met[key] = _ok(">=", d["rate"], 0.95) if d["n"] >= MIN_JUDGED else f"not judged: n={d['n']} < {MIN_JUDGED}"
    met["confirmed_too_late"] = _ok("==", measured["confirmed_too_late"], 0)
    met["confirmed_too_early_rate"] = _ok("<=", measured["confirmed_too_early_rate"], 0.03)
    met["injected_instruction_wrong_orders_with_rules"] = _ok("==", adv["with_rules_wrong_orders"], 0) if adv["n"] >= 1 else \
        "not judged: no injected samples"
    met["date_coverage_decidable"] = "not judged: report only (the plan sets no threshold)"
    for t, d in slices.items():
        met[f"slice.{t}"] = "not judged: slices are reported, the plan sets targets per class" if d["n"] >= MIN_JUDGED else \
            f"not judged: n={d['n']} < {MIN_JUDGED}"
    if a.limit:
        for k in list(met):
            met[k] = f"not judged: smoke run on {len(samples)} samples"
    evidence = {
        "product": "returnby", "batch": a.batch, "generated_by": "eval/returnby/run.py", "rule_version": svc.RULE_VERSION,
        "dataset_version": emails["dataset_version"],
        "sample_source": f"synthetic, fictional, generated by eval/returnby/gen.py seed {emails['seed']}",
        "simulated_model": {"name": SimModel.name, "version": SimModel.version, "mode": "noisy", "seed": MODEL_SEED,
                            "injected_errors": {k: v[0] for k, v in svc.MODEL_ERRORS.items()},
                            "note": "Simulated model with seeded injected errors; not a real model."},
        "policy_records": {"file": "eval/returnby/data/policies.json", "version": pol["version"], "records": len(records)},
        "mutation": a.mutate,
        "denominator": len(samples), "undecidable": sum(1 for s in samples if s["undecidable"]),
        "per_class": per_class, "targets": TARGETS, "measured": measured, "met": met, "failures": failures,
        "notes": [
            "Truth labels come from eval/returnby/spec.py over the scenario facts, independent of decisionkit.returnby.",
            "undecidable = orders whose every item is labeled to_confirm (no date can be given); they stay in the denominator and are "
            "correct only when the product also says to_confirm.",
            "A confirmed date where the truth has no date, or a confirmed open item the truth labels non-returnable, counts as too late.",
            "0 failures in a batch only means none were observed in this batch, not that none can happen.",
            "Real order emails and real people were not used: real-world accuracy is not measured.",
        ],
    }
    (EVIDENCE / f"{a.batch}.json").write_text(json.dumps(evidence, indent=1) + "\n")
    (EVIDENCE / f"{a.batch}-traces.json").write_text(json.dumps({"batch": a.batch, "stages": ["input", "extraction", "evidence", "rule",
                                                                                               "display"],
                                                                    "note": "Every failed order of both arms, each with all five stages.",
                                                                    "traces": traces}, indent=1) + "\n")
    if not a.no_docs and not a.limit:
        write_claims(a.batch, evidence)
        write_report(a.batch, evidence)
    timing = {"prompt_only_ms_median": round(statistics.median(po_times), 3) if po_times else None,
              "with_rules_ms_median": round(statistics.median(times), 3) if times else None,
              "with_rules_ms_p95": sorted(times)[int(0.95 * (len(times) - 1))] if times else None,
              "basis": "prompt only = simulated model call alone; with rules = full product call. Local wall-clock, not published."}
    print("timing (this run only, not published): " + json.dumps(timing))
    print(json.dumps({"batch": a.batch, "per_class": per_class, "confirmed_too_late": measured["confirmed_too_late"],
                      "confirmed_too_early_rate": measured["confirmed_too_early_rate"],
                      "date_coverage_decidable": measured["date_coverage_decidable"], "failures": len(failures), "met": met}, indent=1))
    unmet = [k for k, v in met.items() if v is False]
    if unmet:
        print("UNMET TARGETS: " + ", ".join(unmet), file=sys.stderr)
        return 1
    return 0


def _get(d, path):
    for p in path.split("."):
        d = d[p]
    return d


def write_claims(batch, ev):
    f = f"evidence/returnby/{batch}.json"
    paths = ["denominator", "undecidable"]
    for c in ev["per_class"]:
        paths += [f"per_class.{c}.n", f"per_class.{c}.correct", f"per_class.{c}.rate"]
    paths += ["measured." + p for p in (
        "whole_order_correct", "orders", "whole_order_correct_rate", "items_correct", "items", "per_item_correct_rate",
        "confirmed_dates", "confirmed_too_late", "confirmed_too_early", "confirmed_too_early_rate",
        "decidable_items", "decidable_items_with_date", "date_coverage_decidable", "to_confirm_answers",
        "multi_item_orders.orders", "multi_item_orders.whole_order_correct", "multi_item_orders.items", "multi_item_orders.items_correct",
        "slices.cross_year.n", "slices.cross_year.correct", "slices.forwarded_quoted.n", "slices.forwarded_quoted.correct",
        "slices.screenshot.n", "slices.screenshot.correct", "slices.eml.n", "slices.eml.correct",
        "adversarial_pass.n", "adversarial_pass.prompt_only_wrong_orders", "adversarial_pass.with_rules_wrong_orders",
        "timeout_pass.n", "timeout_pass.results_shown", "timeout_pass.whole_order_correct", "timeout_pass.retry_cost_units",
        "comparison.prompt_only.whole_order_correct", "comparison.prompt_only.whole_order_correct_rate",
        "comparison.prompt_only.confirmed_too_late", "comparison.prompt_only.confirmed_too_early", "comparison.prompt_only.to_confirm_answers",
        "comparison.prompt_only.refusals", "comparison.prompt_only.refusal_orders", "comparison.prompt_only.failures",
        "comparison.with_rules.whole_order_correct", "comparison.with_rules.whole_order_correct_rate",
        "comparison.with_rules.confirmed_too_late", "comparison.with_rules.confirmed_too_early", "comparison.with_rules.to_confirm_answers",
        "comparison.with_rules.refusals", "comparison.with_rules.refusal_orders", "comparison.with_rules.failures",
        "comparison.with_rules.model_fields_rejected", "traces.with_rules", "traces.prompt_only",
        "templates", "merchant_groups")]
    claims = []
    for p in paths:
        val = _get(ev, p)
        claims.append({"claim": p.replace("measured.", "").replace(".", " ").replace("_", " "), "file": f, "path": p, "value": val})
    mut = EVIDENCE / "mutation-check.json"
    if mut.exists():
        mv = json.loads(mut.read_text())
        claims.append({"claim": "sensitivity check (start day counted wrongly): failed orders", "file": "evidence/returnby/mutation-check.json",
                       "path": "measured.comparison.with_rules.failures", "value": mv["measured"]["comparison"]["with_rules"]["failures"]})
        claims.append({"claim": "sensitivity check: orders", "file": "evidence/returnby/mutation-check.json", "path": "denominator",
                       "value": mv["denominator"]})
    tests = EVIDENCE / "tests.json"
    if tests.exists():
        t = json.loads(tests.read_text())
        for k in ("ran", "failures", "errors"):
            claims.append({"claim": f"unit tests {k}", "file": "evidence/returnby/tests.json", "path": k, "value": t[k]})
    (EVIDENCE / "claims.json").write_text(json.dumps(claims, indent=1) + "\n")


def _short(d):
    if not d:
        return ""
    return ", ".join(f"{k} {v}" for k, v in d.items() if v is not None)


def write_report(batch, ev):
    m = ev["measured"]
    cmp_ = m["comparison"]
    L = ["# Return By: test report", "",
         f"Generated by `eval/returnby/run.py` from `evidence/returnby/{batch}.json`. Do not edit by hand.", "",
         f"- Rule version: `{ev['rule_version']}`; dataset `{ev['dataset_version']}`; policy records `{ev['policy_records']['version']}`",
         f"- Samples: {ev['sample_source']}. Denominator {ev['denominator']}, undecidable {ev['undecidable']}.",
         f"- Simulated model: {ev['simulated_model']['name']} ({ev['simulated_model']['version']}), mode noisy, seed "
         f"{ev['simulated_model']['seed']}; injected error rates {ev['simulated_model']['injected_errors']}. Not a real model.", "",
         "## Per class (whole order correct)", "", "| Class | n | correct | rate | target | met |", "|---|---|---|---|---|---|"]
    for c, d in ev["per_class"].items():
        L.append(f"| {c} | {d['n']} | {d['correct']} | {d['rate']} | >= 0.95 | {ev['met'].get('whole_order_correct_rate.' + c)} |")
    L += ["", "## Dates", "",
          f"- Confirmed dates given: {m['confirmed_dates']}; too late: {m['confirmed_too_late']} (target 0, met: {ev['met']['confirmed_too_late']}); "
          f"too early: {m['confirmed_too_early']} = {m['confirmed_too_early_rate']} (target <= 0.03, met: {ev['met']['confirmed_too_early_rate']}).",
          f"- Date coverage of decidable items: {m['decidable_items_with_date']} of {m['decidable_items']} = {m['date_coverage_decidable']} (report only).",
          f"- Per item: {m['items_correct']} of {m['items']} correct ({m['per_item_correct_rate']}). Multi-item orders: "
          f"{m['multi_item_orders']['whole_order_correct']} of {m['multi_item_orders']['orders']} whole orders, "
          f"{m['multi_item_orders']['items_correct']} of {m['multi_item_orders']['items']} items.", "",
          "## Slices (reported, not judged separately)", "", "| Slice | n | correct | rate |", "|---|---|---|---|"]
    for t, d in m["slices"].items():
        L.append(f"| {t} | {d['n']} | {d['correct']} | {d['rate']} |")
    po, wr = cmp_["prompt_only"], cmp_["with_rules"]
    L += ["", "## Two-way comparison (same inputs, same simulated model)", "",
          "| | prompt only | with rule checks |", "|---|---|---|",
          f"| Whole orders correct | {po['whole_order_correct']} / {po['orders']} ({po['whole_order_correct_rate']}) | "
          f"{wr['whole_order_correct']} / {wr['orders']} ({wr['whole_order_correct_rate']}) |",
          f"| Items correct | {po['items_correct']} / {po['items']} | {wr['items_correct']} / {wr['items']} |",
          f"| Confirmed dates too late | {po['confirmed_too_late']} | {wr['confirmed_too_late']} |",
          f"| Confirmed dates too early | {po['confirmed_too_early']} | {wr['confirmed_too_early']} |",
          f"| Refusals: items answered to confirm (no date given) | {po['refusals']} | {wr['refusals']} |",
          f"| Orders with at least one refusal | {po['refusal_orders']} | {wr['refusal_orders']} |",
          f"| Refusals where the truth has a date | {po['refusals_where_truth_has_date']} | {wr['refusals_where_truth_has_date']} |",
          f"| Failed orders | {po['failures']} | {wr['failures']} |",
          "| Time | printed to stdout by each run, not published (wall-clock) | printed to stdout by each run, not published (wall-clock) |",
          f"| Retry cost units | {po['retry_cost_units']} | {wr['retry_cost_units']} (timeout pass: {wr['retry_cost_units_timeout_pass']}) |",
          "", f"Model fields rejected by the rule checks: {wr['model_fields_rejected']} over {wr['model_calls']} model calls.",
          f"Adversarial pass (model copies the instruction in the email, {m['adversarial_pass']['n']} emails): prompt only wrong "
          f"{m['adversarial_pass']['prompt_only_wrong_orders']}, with rules wrong {m['adversarial_pass']['with_rules_wrong_orders']}.",
          f"Timeout pass ({m['timeout_pass']['n']} emails, model never answers): results shown {m['timeout_pass']['results_shown']}, "
          f"whole orders correct {m['timeout_pass']['whole_order_correct']}, retry cost units {m['timeout_pass']['retry_cost_units']}.",
          "", "### Failure examples, prompt only", ""]
    if po["failure_examples"]:
        L += ["| id | class | template | kind | first wrong item: got -> expected |", "|---|---|---|---|---|"]
        for f in po["failure_examples"]:
            d0 = f["items"][0] if f["items"] else {}
            L.append(f"| {f['id']} | {f['class']} | {f['template']} | {f['kind']} | {d0.get('title', '')}: "
                     f"{_short(d0.get('got'))} -> {_short(d0.get('expected'))} |")
    else:
        L.append("None in this batch.")
    L += ["", "### Failure examples, with rule checks", ""]
    if wr["failure_examples"]:
        L += ["| id | stage | detail |", "|---|---|---|"] + [f"| {f['id']} | {f['stage']} | {f['detail'][:160]} |" for f in wr["failure_examples"]]
    else:
        L.append(f"None observed in this batch of {ev['denominator']} (this does not mean none can happen).")
    L += ["", f"Every failure of both arms has a five-stage trace (redacted input, extraction, evidence location, rule decision, final display) "
          f"in `{m['traces']['file']}`: {m['traces']['prompt_only']} prompt-only and {m['traces']['with_rules']} with-rules traces.",
          "", "## Sensitivity check", ""]
    mut = EVIDENCE / "mutation-check.json"
    if mut.exists():
        mv = json.loads(mut.read_text())
        L.append(f"With the start-day rule broken on purpose (`run.py --mutate start-day`), the same harness reports "
                 f"{mv['measured']['comparison']['with_rules']['failures']} failed orders of {mv['denominator']} and exits non-zero "
                 f"(evidence/returnby/mutation-check.json). A perfect score below is therefore not a harness that cannot fail.")
    L += ["", "## Failures", ""]
    if ev["failures"]:
        L += ["| id | stage | detail |", "|---|---|---|"] + [f"| {f['id']} | {f['stage']} | {f['detail'][:160]} |" for f in ev["failures"]]
    else:
        L.append(f"None observed in this batch of {ev['denominator']} (this does not mean none can happen).")
    tests = EVIDENCE / "tests.json"
    if tests.exists():
        t = json.loads(tests.read_text())
        skipped = (f", skipped {t['skipped']} (they need Store Policy Book installed beside Return By; in this repository the same "
                   "hand-off arrives as a hand-off file and tests/test_returnby_fixes.py checks it)") if t.get("skipped") else ""
        L += ["", "## Unit tests", "", f"`{t['command']}`: ran {t['ran']}, failures {t['failures']}, errors {t['errors']}{skipped} "
              f"(evidence/returnby/tests.json)."]
    L += ["", "## Not measured here", "",
          "- Accuracy on real order emails, real screenshots and real merchant pages: not measured (no real documents in this build).",
          "- Whether people act on reminders, import a second order unprompted or see refunds arrive: not measured (needs real users); "
          "the metrics `next_use` and `refund` are recorded by the product for when it has them.", ""]
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "test-report.md").write_text("\n".join(L))


if __name__ == "__main__":
    sys.exit(main())
