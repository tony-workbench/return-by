"""Fictional sample orders for the page, the CLI demo, the Skill and the tests.

Every store, seller, person and address is made up. Store policies come from decisionkit/shared/demo_policies.json
(fictional demo merchants). Addresses are partial on purpose (city, state, ZIP only).
"""
from __future__ import annotations

from ..core import simocr

HARBOR_ORDER = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Wed, 02 Dec 2026 09:14:00 -0800
Subject: Your order HP-20461 has been delivered

Harbor & Pine Home Goods
Order #HP-20461
Order date: November 20, 2026
Ship to: Oakland, CA 94607, United States

Package 1 of 2 - Delivered Monday, December 1, 2026
  1 x Studio wireless headphones (electronics) - $89.00
  1 x Trail running shoes (shoes) - $120.00
Package 2 of 2 - Delivered December 1, 2026
  1 x Wool coat - Final sale (clearance outerwear) - $60.00
"""

HARBOR_OLD_VERSION_ORDER = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Wed, 02 Dec 2026 10:02:00 -0800
Subject: Your order HP-19877 has been delivered

Harbor & Pine Home Goods
Order #HP-19877
Order date: November 10, 2026
Ship to: Oakland, CA 94607, United States

Delivered Monday, December 1, 2026
  1 x Studio wireless headphones (electronics) - $89.00
"""

SPLIT_FIRST = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Fri, 04 Dec 2026 18:20:00 -0800
Subject: Part of your order HP-20990 has arrived

Harbor & Pine Home Goods
Order #HP-20990
Order date: November 28, 2026
Ship to: Portland, OR 97205, United States

Package 1 of 2 - Delivered Friday, December 4, 2026
  1 x Linen pillow covers (home) - $34.00
Package 2 of 2 - Estimated delivery December 9, 2026
  1 x Bluetooth speaker (electronics) - $59.00
"""

SPLIT_SECOND = """From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Wed, 09 Dec 2026 16:05:00 -0800
Subject: The rest of your order HP-20990 has arrived

Harbor & Pine Home Goods
Order #HP-20990
Order date: November 28, 2026
Ship to: Portland, OR 97205, United States

Package 2 of 2 - Delivered Wednesday, December 9, 2026
  1 x Bluetooth speaker (electronics) - $59.00
"""

LOOP_THIRD_PARTY = """From: Loop Market <no-reply@loop-market.example>
Date: Sat, 05 Dec 2026 12:00:00 -0800
Subject: Delivered: order LM-55102

Loop Market
Order #LM-55102
Order placed: November 27, 2026
Ship to: Sacramento, CA 95814, United States

Delivered Friday, December 4, 2026
  1 x Brewlane CM-4410 coffee machine with 2-year service plan (appliances) - Sold by Brightwater Resale (independent seller) - $29.00
"""

from ..shared.case_a import CASE_A_SELLER_NOTE  # noqa: E402  (one copy, shared with Store Policy Book)

LOOP_WITH_NOTE = LOOP_THIRD_PARTY + "\nSeller return note: " + CASE_A_SELLER_NOTE + "\n"

COBALT_HOLIDAY = """From: Cobalt Outfitters <orders@cobalt-outfitters.example>
Date: Mon, 21 Dec 2026 08:30:00 -0800
Subject: Your Cobalt order C-7781 has shipped

Cobalt Outfitters
Order #C-7781
Order date: December 18, 2026
Membership: Cobalt Club
Ship to: Denver, CO 80202, United States

Delivered December 20, 2026
  1 x Merino crew sweater (apparel) - $78.00
  1 x Custom-embroidered cap - Custom - $32.00
"""

FORWARDED_QUOTED = """From: A. Customer <a.customer@mail.example>
Date: Fri, 04 Dec 2026 07:45:00 -0800
Subject: Fwd: Delivered: your Harbor & Pine order HP-21004

---------- Forwarded message ---------
From: Harbor & Pine Orders <orders@harbor-and-pine.example>
Date: Thu, 03 Dec 2026 15:10:00 -0800
Subject: Delivered: your Harbor & Pine order HP-21004

Harbor & Pine Home Goods
Order #HP-21004
Order date: November 24, 2026
Ship to: San Jose, CA 95113, United States

Delivered Thursday, December 3, 2026
  1 x Ceramic table lamp (home) - $64.00

On Nov 25, 2026, Harbor & Pine Orders wrote:
> Your order HP-20311 was delivered.
> Delivered Tuesday, November 25, 2026
>   1 x Ceramic table lamp (home) - $64.00
"""

FORWARDED_EML = """From: A. Customer <a.customer@mail.example>
To: orders-import@returnby.example
Date: Fri, 04 Dec 2026 07:45:00 -0800
Subject: Fwd: Delivered: your Harbor & Pine order HP-21004
Content-Type: text/plain; charset=utf-8

""" + FORWARDED_QUOTED.split("\n\n", 1)[1]

SCREENSHOT_TEXT = """Harbor & Pine Home Goods
Order #HP-20577
Order date: November 21, 2026
Ship to: Fresno, CA 93721, United States
Delivered December 2, 2026
1 x Over-ear headphones (electronics) - $129.00
"""

SAMPLES = {
    "can-i-return": {"title": "Can I still return my order?", "kind": "paste", "text": HARBOR_ORDER,
                     "note": "Fictional store Harbor & Pine (policy version 2026-11-15): headphones, shoes and a final-sale coat delivered Dec 1."},
    "older-version": {"title": "Bought before the policy changed", "kind": "paste", "text": HARBOR_OLD_VERSION_ORDER,
                      "note": "Purchased Nov 10, before version 2026-11-15: the older version (30 days for electronics) applies."},
    "split-1": {"title": "Split packages, first email", "kind": "paste", "text": SPLIT_FIRST,
                "note": "One package delivered, one still on its way."},
    "split-2": {"title": "Split packages, second email", "kind": "paste", "text": SPLIT_SECOND,
                "note": "Import after split-1: the packages are linked and reminders are not duplicated."},
    "third-party": {"title": "Marketplace order from an independent seller", "kind": "paste", "text": LOOP_THIRD_PARTY,
                    "note": "The marketplace says the seller's own terms govern; the date stays to confirm until the seller's note is added."},
    "third-party-note": {"title": "Same order with the seller's return note", "kind": "paste", "text": LOOP_WITH_NOTE,
                         "note": "Request within 15 calendar days counted from the day after receipt."},
    "holiday": {"title": "Holiday purchase with a membership", "kind": "paste", "text": COBALT_HOLIDAY,
                "note": "Holiday deadline and member days: the policy does not say whether they stack, so both readings are shown."},
    "forwarded": {"title": "Forwarded email with an older quoted message", "kind": "eml", "text": FORWARDED_EML,
                  "note": "The quoted older delivery line is ignored."},
    "screenshot": {"title": "Order screenshot (simulated recognition)", "kind": "screenshot", "text": SCREENSHOT_TEXT,
                   "note": "A demo PNG; its text is embedded in the image and read by the simulated recognizer."},
}


def source_for(name: str) -> dict:
    s = SAMPLES.get(name)
    if s is None:
        raise KeyError(name)
    if s["kind"] == "screenshot":
        import base64
        return {"kind": "screenshot", "data_base64": base64.b64encode(simocr.make_png(s["text"])).decode()}
    return {"kind": s["kind"], "text": s["text"]}


def public_list() -> list[dict]:
    return [{"name": k, "title": v["title"], "kind": v["kind"], "note": v["note"],
             "text": v["text"] if v["kind"] != "screenshot" else None} for k, v in SAMPLES.items()]
