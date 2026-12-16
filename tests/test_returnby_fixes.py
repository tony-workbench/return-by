"""Return By audit fixes: no confirmed date under a guessed policy version or a guessed time zone (P6.4, P6.5), runtime
Policy Book versions (P5.7), accepted hand-offs only and link proposals (P2.6), metrics (P11.4), whole-word category
matching and the ship-back wording, and the evaluation numbers on the first screen (P10.3)."""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import decisionkit.returnby.service as svc
import sample_call
from decisionkit import installed
from decisionkit.core.ids import pin_clock
from decisionkit.core.kit import Toolkit
from decisionkit.core import handoff_file
from decisionkit.returnby import engine, parse, policies, samples
from decisionkit.shared.policies import PolicyIndex
from decisionkit.core import loopback

if installed("policybook"):
    import decisionkit.policybook.service as pb
    from decisionkit.policybook import store
    WITH_POLICY_BOOK = (pb.PRODUCT, svc.PRODUCT)
else:                                   # Return By on its own: Store Policy Book is in its own repository
    pb = store = None
    WITH_POLICY_BOOK = (svc.PRODUCT,)

ROOT = Path(__file__).resolve().parents[1]
UPLAND = "upland-mill-department-store"


class Base(unittest.TestCase):
    clock = "2026-12-02T18:00:00Z"
    products = (svc.PRODUCT,)

    def setUp(self):
        pin_clock(self.clock)
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        for p in self.products:
            self.kit.register(p)
        self.anon = self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def resolve(self, payload, token=None):
        return self.kit.call(token or self.anon, "POST", "/returns/resolve", payload, purpose="resolve_returns")

    def paste(self, text, token=None, **extra):
        return self.resolve({"source": {"kind": "paste", "text": text}, **extra}, token)

    def signed(self, handle="tester"):
        return self.kit.sign_in(self.kit.anonymous()["token"], handle)["token"]


class MissingOrderDateAndPolicyChange(Base):
    """P6.4: without an order date, a policy change in the purchase window gives readings under every candidate version."""

    def setUp(self):
        super().setUp()
        recs = copy.deepcopy(policies._default_index().records)
        for r in recs:   # make the older Harbor & Pine version clearly shorter so the two versions disagree
            if r["merchant_id"] == "harbor-and-pine" and r["version"] == "2026-01-10":
                r["fields"]["return_window"]["value"] = {"days": 7, "start_event": "delivery", "first_day_counts": False,
                                                         "day_type": "calendar", "final_action": "request"}
                r["fields"]["category_exceptions"] = {"status": "not_stated"}
        policies.set_index(self.kit, PolicyIndex(recs))
        self.text = samples.source_for("older-version")["text"]

    def test_with_order_date_the_version_in_force_is_confirmed(self):
        i = self.paste(self.text)["data"]["items"][0]
        self.assertEqual((i["policy_version"], i["last_date"], i["certainty"]), ("2026-01-10", "2026-12-08", "confirmed"))

    def test_without_order_date_the_earliest_version_reading_is_conservative(self):
        r = self.paste(self.text.replace("Order date: November 10, 2026\n", ""))
        i = r["data"]["items"][0]
        self.assertNotEqual(i["certainty"], "confirmed")
        self.assertEqual(i["certainty"], "conservative")
        self.assertEqual(i["last_date"], "2026-12-08")          # earliest across 2026-01-10 (7 days) and 2026-11-15 (15 days)
        self.assertEqual(sorted(i["policy_versions_considered"]), ["2026-01-10", "2026-11-15"])
        labels = " | ".join(x["label"] for x in i["readings"])
        self.assertIn("version 2026-01-10", labels)
        self.assertIn("version 2026-11-15", labels)
        self.assertTrue(any(m["field"].endswith("order_date") for m in r["missing"]))
        self.assertIn("2026-11-15", json.dumps(r["sources"]))   # both candidate versions are listed as sources

    @sample_call.needs("policybook", "returnby")
    def test_without_order_date_and_a_single_version_considers_one_version(self):
        dom = store.versions(UPLAND)[0]["official_domain"]
        text = (f"From: Upland Mill Orders <orders@{dom}>\nDate: Wed, 02 Dec 2026 10:02:00 -0500\nSubject: Delivered UM-1\n\n"
                "Upland Mill Department Store\nOrder #UM-1\nShip to: Boston, MA 02110, United States\n\n"
                "Delivered Tuesday, December 1, 2026\n  1 x Linen bath towel set (home) - $40.00\n")
        i = self.paste(text)["data"]["items"][0]
        self.assertEqual(i["policy_version"], "2026-10-06")
        self.assertIsNone(i.get("policy_versions_considered"))


class GuessedTimeZone(Base):
    """P6.5: a delivery time converted with a guessed zone (no ship-to region) is never confirmed."""
    clock = "2026-12-03T18:00:00Z"
    TEXT = ("From: Harbor & Pine Orders <orders@harbor-and-pine.example>\nDate: Wed, 02 Dec 2026 09:14:00 -0800\n"
            "Subject: Delivered HP-1\n\nHarbor & Pine Home Goods\nOrder #HP-1\nOrder date: November 20, 2026\n{ship}\n"
            "Delivered December 2, 2026 at 1:30 AM EST\n  1 x Trail running shoes (shoes) - $120.00\n")

    def test_no_ship_to_uses_the_earliest_plausible_date_and_is_conservative(self):
        r = self.paste(self.TEXT.format(ship=""))
        i = r["data"]["items"][0]
        self.assertEqual(i["delivered_on"], "2026-12-01")      # 1:30 AM Eastern is still Dec 1 in the western US zones
        self.assertNotEqual(i["certainty"], "confirmed")

    def test_with_ship_to_the_local_date_is_confirmed(self):
        i = self.paste(self.TEXT.format(ship="Ship to: Boston, MA 02110, United States"))["data"]["items"][0]
        self.assertEqual((i["delivered_on"], i["certainty"]), ("2026-12-02", "confirmed"))

    def test_unknown_zone_today_is_the_latest_us_date(self):
        from datetime import date
        pin_clock("2026-12-06T06:30:00Z")      # 1:30 AM Dec 6 in New York, 10:30 PM Dec 5 in Los Angeles
        self.assertEqual(svc._today(None), date(2026, 12, 6))
        self.assertEqual(svc._today("America/Los_Angeles"), date(2026, 12, 5))

    def test_plausible_local_dates(self):
        from datetime import date
        d, how, guess = parse.plausible_local(date(2026, 12, 2), {"hour": 1, "minute": 30, "tz": "EST"})
        self.assertEqual(d.isoformat(), "2026-12-01")
        self.assertEqual(sorted(guess["dates"]), ["2026-12-01", "2026-12-02"])


class CategoryWords(unittest.TestCase):
    def test_whole_words_only(self):
        self.assertNotEqual(parse.guess_category("Wall socket adapter"), "apparel")
        self.assertEqual(parse.guess_category("Wool socks, 3 pack"), "apparel")
        self.assertEqual(parse.guess_category("Wireless game controller"), "electronics")
        self.assertNotEqual(parse.guess_category("Game night snack box"), "toys")
        self.assertEqual(parse.guess_category("Family board game"), "toys")

    def test_word_in(self):
        self.assertTrue(parse.word_in("sock", "red sock"))
        self.assertFalse(parse.word_in("sock", "socket set"))


class TermsWording(unittest.TestCase):
    def test_ship_it_back_is_the_ship_action(self):
        for text in ("Please ship it back within 30 days of delivery.", "You must ship the item back within 30 days of delivery."):
            with self.subTest(text=text):
                t = engine.parse_terms(text)
                self.assertEqual(t["final_action"], "ship")


@sample_call.needs("policybook", "returnby")
class RuntimePolicyVersions(Base):
    """P5.7: a version published through POST /policies/review re-evaluates saved orders, with a reason."""
    clock = "2026-12-13T12:00:00Z"
    products = WITH_POLICY_BOOK

    def order(self):
        dom = store.versions(UPLAND)[0]["official_domain"]
        return (f"From: Upland Mill Orders <orders@{dom}>\nDate: Wed, 09 Dec 2026 10:02:00 -0500\nSubject: Your order UM-5521 was delivered\n\n"
                "Upland Mill Department Store\nOrder #UM-5521\nOrder date: December 6, 2026\nShip to: Boston, MA 02110, United States\n\n"
                "Delivered Wednesday, December 9, 2026\n  1 x Linen bath towel set (home) - $40.00\n")

    def test_published_version_rematches_saved_order(self):
        tok = self.signed("tester")
        first = self.paste(self.order(), tok, remind=True)
        self.assertEqual(first["data"]["items"][0]["policy_version"], "2026-10-06")
        page = (ROOT / "decisionkit" / "policybook" / "data" / "snapshots" / f"{UPLAND}.txt").read_text()
        page = page.replace("Effective October 6, 2026.", "Effective December 1, 2026.").replace("within 14 days of purchase",
                                                                                                    "within 60 days of purchase")
        store.grant_reviewer(self.kit.db, "tester")
        ing = self.kit.call(tok, "POST", "/policies/ingest", {"merchant": UPLAND, "snapshot_text": page, "fetched_at": "2026-12-13T09:00:00Z"},
                            purpose="ingest_policy_snapshot")
        version = ing["drafts"][0]["version"]
        rev = self.kit.call(tok, "POST", "/policies/review", {"merchant": UPLAND, "version": version, "decision": "publish", "reviewer": "Reviewer A"},
                            purpose="review_policy_version")
        self.assertEqual(rev["results"][0]["decision"], "published")
        self.kit.run_queue()
        orders = self.kit.call(tok, "GET", "/returns/orders", {}, purpose="list_return_orders")["orders"]
        o = orders[0]
        self.assertNotEqual(o["last_result_id"], first["result_id"])
        self.assertTrue(o["reviews"])
        self.assertEqual(o["reviews"][-1]["version"], version)
        self.assertIn(version, o["reviews"][-1]["reason"])
        new = self.kit.result(tok, o["last_result_id"])
        item = new["data"]["items"][0]
        self.assertEqual(item["policy_version"], version)
        self.assertTrue(any("60 calendar days" in x["label"] for x in item["readings"]))
        self.assertEqual(new["data"]["what_changed"]["items"][0]["fields"]["policy_version"], {"before": "2026-10-06", "after": version})

    def test_policy_index_reads_the_toolkit(self):
        self.assertIn("kit", policies._default_index.__code__.co_varnames)


class HandOffs(Base):
    """P2.6: values from another product are used only through a hand-off the user accepted; a matching purchase record
    gets a "Link this receipt to ...?" proposal. Where Store Policy Book is not installed, its record arrives as a
    hand-off file the user imported (the way the single-tool repositories pass a record on)."""
    products = WITH_POLICY_BOOK

    def setUp(self):
        super().setUp()
        self.tok = self.signed("tester")
        if pb is not None:
            self.look = self.kit.call(self.tok, "GET", "/policies", {"merchant": "harbor-and-pine", "channel": "online", "seller": "first_party",
                                                                     "date": "2026-11-20"}, purpose="look_up_policy")
            self.did = self.kit.new_dossier(self.tok, "Studio headphones")
            self.kit.attach(self.tok, self.did, self.look["result_id"], "policy")
        else:
            doc = handoff_file.build("policybook", "returnby", {"merchant_id": "harbor-and-pine", "policy_version": "2026-11-15",
                                                                "channel": "online"}, "Studio headphones")
            imp = self.kit.import_handoff(self.tok, doc)
            self.look = {"result_id": imp["imported_result_id"]}
            self.did = imp["dossier_id"]
        self.src = samples.source_for("can-i-return")

    def test_link_proposal_then_declined(self):
        r = self.resolve({"source": self.src}, self.tok)
        lp = r["data"]["link_proposal"]
        self.assertEqual(lp["question"], "Link this receipt to Studio headphones?")
        self.assertEqual(lp["state"], "proposed")
        self.assertEqual(lp["fields"]["merchant_id"], "harbor-and-pine")
        self.kit.decide_link(self.tok, lp["handoff_id"], False)
        self.assertIsNone(self.resolve({"source": self.src}, self.tok)["data"].get("link_proposal"))

    def test_no_proposal_without_a_matching_record(self):
        r = self.resolve({"source": samples.source_for("older-version")}, self.tok)
        self.assertEqual(r["data"]["order"]["merchant_id"], "harbor-and-pine")
        other = self.signed("other")
        self.assertIsNone(self.resolve({"source": self.src}, other)["data"].get("link_proposal"))

    def test_only_accepted_hand_off_fields_are_used(self):
        prop = self.kit.propose_link(self.tok, self.look["result_id"], "returnby",
                                     {"merchant_id": "harbor-and-pine", "policy_version": "2026-01-10"}, self.did)
        r = self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, self.tok)
        self.assertFalse(r["data"]["handoff"]["used"])
        self.assertEqual(r["data"]["handoff"]["fields"], {})
        self.kit.decide_link(self.tok, prop["handoff_id"], True)
        r = self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, self.tok)
        self.assertTrue(r["data"]["handoff"]["used"])
        self.assertEqual(r["data"]["handoff"]["accepted_fields"]["policy_version"], "2026-01-10")
        self.kit.unlink(self.tok, prop["handoff_id"])
        self.assertFalse(self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, self.tok)["data"]["handoff"]["used"])

    def test_raw_hand_off_values_are_ignored(self):
        r = self.resolve({"source": self.src, "handoff": {"merchant_id": "maple-row", "policy_version": "2026-01-10"}}, self.tok)
        self.assertFalse(r["data"]["handoff"]["used"])
        self.assertEqual(r["data"]["order"]["merchant_id"], "harbor-and-pine")

    def test_other_workspace_hand_off_is_refused(self):
        prop = self.kit.propose_link(self.tok, self.look["result_id"], "returnby", {"merchant_id": "harbor-and-pine"}, self.did)
        self.kit.decide_link(self.tok, prop["handoff_id"], True)
        other = self.signed("other")
        self.assertFalse(self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, other)["data"]["handoff"]["used"])


class Metrics(Base):
    """P11.4: completion, next use (with or without a prompt) and user-confirmed refunds are recorded."""

    def rows(self, tok):
        ws = self.kit.session(tok)["workspace_id"]
        return [(r["name"], json.loads(r["value_json"])) for r in
                self.kit.db.query("SELECT name, value_json FROM metrics WHERE workspace_id=? AND product='returnby' ORDER BY metric_id", (ws,))]

    def test_completion_and_unprompted_next_use(self):
        tok = self.signed()
        self.resolve({"sample": "can-i-return"}, tok)
        self.resolve({"sample": "older-version"}, tok)
        names = [n for n, _ in self.rows(tok)]
        self.assertIn("task_completed", names)
        nu = [v for n, v in self.rows(tok) if n == "next_use"]
        self.assertEqual(len(nu), 1)
        self.assertFalse(nu[0]["prompted"])
        self.assertTrue(nu[0]["unprompted"])
        self.assertTrue(nu[0]["result_id"])

    def test_prompted_next_use_through_batch(self):
        tok = self.signed()
        texts = [samples.source_for(s) for s in ("can-i-return", "older-version")]
        out = self.kit.call(tok, "POST", "/returns/batch", {"sources": texts, "prompted": True}, purpose="import_orders_batch")
        self.assertEqual(out["imported"], 2)
        nu = [v for n, v in self.rows(tok) if n == "next_use"]
        self.assertTrue(nu and nu[0]["prompted"])

    def test_anonymous_records_nothing(self):
        self.resolve({"sample": "can-i-return"})
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM metrics")["n"], 0)


class Evaluation(Base):
    """P10.3: the first screen shows numerators and denominators from evidence, or Pending evaluation."""

    def test_pending_without_evidence(self):
        empty = tempfile.mkdtemp()
        try:
            self.assertEqual(svc.evaluation_summary(empty)["state"], "Pending evaluation")
            (Path(empty) / "eval-200.json").write_text(json.dumps({"denominator": 0, "measured": {"orders": 0}}))
            self.assertEqual(svc.evaluation_summary(empty)["state"], "Pending evaluation")
        finally:
            shutil.rmtree(empty, ignore_errors=True)

    def test_measured_numbers_come_from_the_evidence_file(self):
        ev = json.loads((ROOT / "evidence" / "returnby" / "eval-200.json").read_text())
        out = self.kit.call(self.anon, "GET", "/returns/evaluation", {}, purpose="view_return_evaluation")
        self.assertEqual(out["state"], "measured")
        first = out["rows"][0]
        self.assertEqual((first["numerator"], first["denominator"]), (ev["measured"]["whole_order_correct"], ev["measured"]["orders"]))
        self.assertIn("simulated", out["note"])


class WebPage(unittest.TestCase):
    """P2.5, P2.7, P8.3, P10.3: the page opens ?result=<id>, imports a batch, re-checks saved orders on request, shows the
    evaluation numbers, and no longer claims an automatic rematch that the service did not do."""

    def test_page_wiring(self):
        js = (ROOT / "site" / "returnby" / "returnby.js").read_text()
        html = (ROOT / "site" / "returnby" / "index.html").read_text()
        for needle in ('q.get("result")', '"/results/"', '"/returns/batch"', '"/returns/rematch"', "Re-check saved orders",
                       '"/returns/evaluation"', "Pending evaluation", '"/links/"', "prompted"):
            self.assertIn(needle, js, needle)
        self.assertIn('id="evalbox"', html)
        self.assertIn('id="batch-files"', html)
        self.assertIn("multiple", html)
        for text in (js, html, (ROOT / "decisionkit" / "returnby" / "engine.py").read_text(),
                     (ROOT / "decisionkit" / "returnby" / "service.py").read_text()):
            self.assertNotIn("rematched automatically", text)


class WebCallsOverHttp(unittest.TestCase):
    """The calls the page makes, through the real HTTP service: evaluation, batch import, re-check and ?result=<id>."""

    def test_page_calls(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from decisionkit import server
        home = tempfile.mkdtemp(prefix="dk-rb-http-")
        kit, platform = server.build(home)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(kit, platform))
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def req(method, path, body=None, token=None, purpose=None):
            r = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method)
            r.add_header("Content-Type", "application/json")
            if token:
                r.add_header("Authorization", "Bearer " + token)
            if purpose:
                r.add_header("X-Purpose", purpose)
            with loopback.urlopen(r, timeout=30) as resp:
                return json.loads(resp.read())
        try:
            anon = req("POST", "/api/session/anonymous", {})["token"]
            tok = req("POST", "/api/session/sign-in", {"handle": "web"}, anon)["token"]
            ev = req("GET", "/api/returns/evaluation", None, tok, "view_return_evaluation")
            self.assertIn(ev["state"], ("measured", "Pending evaluation"))
            sources = [samples.source_for(n) for n in ("can-i-return", "older-version")]
            b = req("POST", "/api/returns/batch", {"sources": sources}, tok, "import_orders_batch")
            self.assertEqual(b["imported"], 2)
            got = req("GET", "/api/results/" + b["results"][0]["result_id"], None, tok)
            self.assertEqual(got["product"], "returnby")
            re_ = req("POST", "/api/returns/rematch", {"all": True}, tok, "rematch_returns")
            self.assertEqual(len(re_["rematched"]), 2)
        finally:
            httpd.shutdown()
            httpd.server_close()
            kit.db.close()
            shutil.rmtree(home, ignore_errors=True)


class RestoredEventName(Base):
    def test_switch_on_event_triggers_the_rematch_handler(self):
        handlers = dict((n, f) for n, f in svc.PRODUCT.event_handlers["source.restored"])
        self.assertIn("returnby.rematch_on_restore", handlers)
        from decisionkit.core import controls
        tok = self.signed()
        controls.switch_off(self.kit.db, "source:" + policies.SOURCE, "test outage")
        down = self.resolve({"sample": "can-i-return"}, tok)
        self.assertNotEqual(down["status"], "ok")
        controls.switch_on(self.kit.db, "source:" + policies.SOURCE)
        self.kit.run_queue()
        o = self.kit.call(tok, "GET", "/returns/orders", {}, purpose="list_return_orders")["orders"][0]
        self.assertEqual(o["status"], "ok")
        self.assertNotEqual(o["last_result_id"], down["result_id"])


if __name__ == "__main__":
    unittest.main()


class CategoryExceptionExclusions(unittest.TestCase):
    def test_excluded_item_falls_back_to_the_general_window(self):
        from decisionkit.returnby import engine
        exc = {"category": "electronics", "examples": [], "days": 15, "exclusions": ["drones"]}
        self.assertEqual(engine._excluded_by({"title": "Skyline X2 camera drone", "category": "electronics"}, exc), "drones")
        self.assertIsNone(engine._excluded_by({"title": "Bluetooth speaker", "category": "electronics"}, exc))
        self.assertIsNone(engine._excluded_by({"title": "Drone", "category": "toys"}, {"category": "toys"}))
