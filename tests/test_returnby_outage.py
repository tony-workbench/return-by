"""P8.3 interruption and P5.7 re-evaluation after a policy version change."""
from __future__ import annotations

import copy
import shutil
import tempfile
import unittest

import decisionkit.returnby.service as svc
from decisionkit.core import controls, outbox, reminders
from decisionkit.core.ids import pin_clock
from decisionkit.core.kit import Toolkit
from decisionkit.returnby import cases, policies, samples
from decisionkit.shared.policies import PolicyIndex


class Base(unittest.TestCase):
    clock = "2026-12-06T18:00:00Z"

    def setUp(self):
        pin_clock(self.clock)
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        self.kit.register(svc.PRODUCT)
        self.tok = self.kit.sign_in(self.kit.anonymous()["token"], "family")["token"]
        self.ws = self.kit.session(self.tok)["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        policies.set_index(self.kit, None)
        policies.set_down(self.kit, False)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def live(self):
        return [r for r in reminders.live(self.kit.db, self.ws) if r["product"] == "returnby"]


class Interruption(Base):
    def test_switch_off_source_save_add_evidence_then_one_reminder(self):
        controls.switch_off(self.kit.db, "source:policybook", "drill: policy data service down")
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": {"kind": "paste", "text": samples.LOOP_THIRD_PARTY}, "remind": True},
                          purpose="resolve_returns")
        self.assertEqual(r["status"], "incomplete")
        self.assertTrue(r["data"]["saved"])
        self.assertTrue(any(m["field"] == "policy" for m in r["missing"]))
        self.assertEqual(self.live(), [])                      # no guessed reminder during the outage
        k = r["data"]["order_key"]
        ev = self.kit.call(self.tok, "POST", "/returns/evidence", {"order_key": k, "kind": "seller_note", "text": samples.CASE_A_SELLER_NOTE},
                           purpose="add_return_evidence")
        self.assertEqual(ev["status"], "ok")
        self.assertEqual(svc.rematch(self.kit, self.ws)["rematched"], [])   # still down: nothing rematched
        controls.switch_on(self.kit.db, "source:policybook")
        first = svc.rematch(self.kit, self.ws)
        self.assertEqual(len(first["rematched"]), 1)
        self.assertEqual(first["rematched"][0]["status"], "ok")
        svc.rematch(self.kit, self.ws)
        svc.rematch(self.kit, self.ws, only_incomplete=False)
        live = self.live()
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["due_date"], "2026-12-19")
        self.assertTrue(self.kit.result(self.tok, r["result_id"])["stale"])

    def test_restored_event_rematches_once(self):
        policies.set_down(self.kit, True)
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"sample": "third-party-note", "remind": True}, purpose="resolve_returns")
        self.assertEqual(r["status"], "incomplete")
        policies.set_down(self.kit, False)
        with self.kit.db.tx() as c:
            outbox.emit(c, None, "source.restored", {"source": "policybook"}, event_id="evt_restore_1")
            outbox.emit(c, None, "source.restored", {"source": "policybook"}, event_id="evt_restore_1")
        self.kit.run_queue()
        self.kit.run_queue()
        self.assertEqual(len(self.live()), 1)

    def test_helper_and_recall_independence(self):
        out = cases.interruption(self.kit, self.tok)
        self.assertEqual(out["during_outage"]["status"], "incomplete")
        self.assertTrue(out["during_outage"]["saved"])
        self.assertEqual(len(out["live_reminders"]), 1)
        okey = out["order_key"]
        # a recall remedy to-do from Recall Check, for the same coffee machine
        with self.kit.db.tx() as c:
            reminders.upsert_todo(c, self.ws, "recallcheck", "recall:coffee-machine", "Coffee machine: follow the official remedy",
                                  "Model verified", "View notice", "/recallcheck/", "today")
        # finishing the normal return does not close the recall to-do
        line = out["after_recovery"]["rematched"][0]["result_id"]
        self.assertTrue(line)
        lk = "brewlane-cm-4410-coffee-machine-with-2-year-service-plan"
        for stage, extra in (("requested", {}), ("shipped_back", {"tracking_number": "TRK123456789"}), ("received", {}),
                             ("refunded_full", {"refund_amount": "$29.00", "user_confirmed": True})):
            self.kit.call(self.tok, "POST", "/returns/refund", {"order_key": okey, "line_key": lk, "stage": stage, **extra}, purpose="track_refund")
        todos = self.kit.todos(self.tok)
        self.assertTrue(any(t["dedup_key"] == "recall:coffee-machine" for t in todos["today"]))
        # finishing the recall never closes a return reminder of another order
        r2 = self.kit.call(self.tok, "POST", "/returns/resolve", {"sample": "can-i-return", "remind": True}, purpose="resolve_returns")
        before = len(self.live())
        with self.kit.db.tx() as c:
            reminders.upsert_todo(c, self.ws, "recallcheck", "recall:coffee-machine", "Coffee machine: remedy done", "", "View notice",
                                  "/recallcheck/", "handled")
        self.assertEqual(len(self.live()), before)
        self.assertGreater(before, 0)
        self.assertTrue(r2["data"]["saved"])

    def test_lookup_exception_counts_as_outage(self):
        class Broken:
            records = PolicyIndex().records

            def lookup(self, *a, **k):
                raise RuntimeError("timeout")
        policies.set_index(self.kit, Broken())
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"sample": "can-i-return", "remind": True}, purpose="resolve_returns")
        self.assertEqual(r["status"], "incomplete")
        self.assertTrue(r["data"]["saved"])
        self.assertEqual(self.live(), [])


class PolicyChange(Base):
    clock = "2026-12-02T18:00:00Z"

    def test_policy_published_reevaluates_with_reason(self):
        recs = copy.deepcopy(PolicyIndex().records)
        policies.set_index(self.kit, PolicyIndex(recs))
        early = self.kit.call(self.tok, "POST", "/returns/resolve", {"sample": "older-version", "remind": True}, purpose="resolve_returns")
        late = self.kit.call(self.tok, "POST", "/returns/resolve", {"sample": "can-i-return", "remind": True}, purpose="resolve_returns")
        # a new Harbor & Pine version from Dec 1: shoes 20 days
        cur = next(r for r in recs if r["merchant_id"] == "harbor-and-pine" and r["version"] == "2026-11-15")
        new = copy.deepcopy(cur)
        new.update(version="2026-11-18", effective_from="2026-11-18")
        new["fields"]["return_window"]["value"]["days"] = 20
        cur["effective_to"] = "2026-11-17"
        with self.kit.db.tx() as c:
            outbox.emit(c, None, "policy.published", {"merchant_id": "harbor-and-pine", "version": "2026-11-18", "previous_version": "2026-11-15",
                                                     "effective_from": "2026-11-18", "changed_fields": ["return_window.days"]})
        policies.set_index(self.kit, PolicyIndex(recs + [new]))
        stats = self.kit.run_queue()
        self.assertEqual(stats["dead"] + stats["retried"], 0)
        results = self.kit.results(self.tok, "returnby")
        changed = [r for r in results if r["data"].get("policy_change")]
        self.assertEqual(len(changed), 1)
        pc = changed[0]["data"]["policy_change"]
        self.assertIn("return_window.days", pc["reason"])
        shoes = [c for c in pc["items"] if c["line_key"] == "trail-running-shoes"][0]
        self.assertEqual(shoes["fields"]["last_date"], {"before": "2026-12-31", "after": "2026-12-21"})
        self.assertTrue(self.kit.result(self.tok, late["result_id"])["stale"])
        self.assertFalse(self.kit.result(self.tok, early["result_id"])["stale"])
        orders = self.kit.call(self.tok, "GET", "/returns/orders", {}, purpose="list_return_orders")
        rev = [o for o in orders["orders"] if o["order_key"].endswith("HP-19877")][0]["reviews"]
        self.assertIn("before version 2026-11-18 took effect", rev[-1]["reason"])
        due = {r["title"]: r["due_date"] for r in self.live()}
        self.assertEqual(due["Trail running shoes: request by 2026-12-21"], "2026-12-21")
        self.assertEqual(len([t for t in due if t.startswith("Trail running shoes")]), 1)


if __name__ == "__main__":
    unittest.main()
