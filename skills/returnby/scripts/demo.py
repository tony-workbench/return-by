"""The plan's worked example (p.6): Harbor & Pine order delivered Dec 1, 2026 (fictional store, version 2026-11-15).
Exits 0 when headphones = ship by 2026-12-16, shoes = request by 2026-12-31 and the final-sale coat is non-returnable."""
from __future__ import annotations

import sys

from _client import brief, call, client, emit

if __name__ == "__main__":
    from decisionkit.core.ids import pin_clock
    pin_clock("2026-12-02T18:00:00Z")
    out = brief(call(client(), "POST", "/returns/resolve", {"sample": "can-i-return"}))
    emit(out)
    got = {i["title"]: (i["status"], i["final_action"], i["last_date"]) for i in out["items"]}
    ok = got.get("Studio wireless headphones") == ("open", "ship", "2026-12-16") and \
        got.get("Trail running shoes") == ("open", "request", "2026-12-31") and got.get("Wool coat", ("",))[0] == "non_returnable"
    sys.exit(0 if ok else 1)
