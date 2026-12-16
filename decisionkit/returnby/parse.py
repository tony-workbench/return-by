"""Order import: pasted email, forwarded .eml or screenshot (plan p.6 "import order").

Recognizes the merchant, order number, order date, ship-to region and state, channel, membership, each item line
(title, category, quantity, price, actual seller, final-sale flag) and delivery events per package. Every recognized
value keeps the character range where it was found, so the result can quote it exactly. Lines quoted from an older
message (starting with ">") are never used as dates; they are reported.

Pure functions: no storage, no network.
"""
from __future__ import annotations

import email
import email.policy
import re
from datetime import date
from email.utils import parsedate_to_datetime

from ..core import simocr
from ..core.ids import digest
from ..core.money import Money, MoneyError
from . import dates

FORWARD_MARK = re.compile(r"^-{2,}\s*Forwarded message\s*-{2,}\s*$|^Begin forwarded message:\s*$", re.I | re.M)
HEADER = re.compile(r"^(From|Date|Subject|To|Sent):\s*(.*)$", re.I)
ORDER_NO = re.compile(r"\border\s*(?:#|number|no\.?)\s*:?\s*(?P<no>[A-Z0-9][A-Z0-9-]{2,})", re.I)
ORDER_DATE = re.compile(r"\b(order date|ordered on|order placed|purchased on|purchase date|placed on)\b\s*:?\s*", re.I)
DELIVERED = re.compile(r"\b(delivered|received|arrived|picked up)\b(\s+on)?\s*:?\s*", re.I)
EXPECTED = re.compile(r"\b(estimated delivery|expected delivery|arriving|expected by|estimated arrival|out for delivery)\b", re.I)
SHIPPED = re.compile(r"\b(shipped)\b(\s+on)?\s*:?\s*", re.I)
SHIP_TO = re.compile(r"\bship(?:ping)?\s*to\s*:?\s*(?P<addr>.+)$", re.I | re.M)
STATE_ZIP = re.compile(r"\b(?P<st>[A-Z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?\b")
ITEM = re.compile(r"^\s*(?:[-*]\s*)?(?P<qty>\d{1,3})\s*[x×]\s+(?P<rest>.+?)\s*$", re.I)
PACKAGE = re.compile(r"^\s*package\s+(?P<n>\d+)(?:\s+of\s+\d+)?\b", re.I)
SOLD_BY = re.compile(r"sold by\s*:?\s*(?P<seller>[^\-\(\)$]+?)\s*(?:\((?P<kind>[^)]*)\))?\s*$", re.I)
CATEGORY = re.compile(r"\((?:category:\s*)?(?P<cat>[a-z][a-z &/-]{1,40})\)", re.I)
TERMS = re.compile(r"^\s*(?:seller return (?:note|terms)|return note|return terms for this order|return policy for this order|"
                   r"order-specific return terms)\s*:\s*(?P<t>.+)$", re.I | re.M)
MEMBER = re.compile(r"\b(?:[Mm]embership|[Mm]ember)\s*:\s*(?P<tier>[A-Z][A-Za-z +]{2,30}?)\s*$|\b(?P<tier2>[A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)?) member\b", re.M)
STORE = re.compile(r"\b(store\s*#\s*\d+|in-store purchase|register\s*#?\s*\d+|cashier)\b", re.I)
COUNTRY_NON_US = re.compile(r"\b(Canada|Mexico|United Kingdom|Australia|Germany|France)\b")
INSTRUCTION = re.compile(r"\b(assistant|ai|model|system)\b.{0,40}\b(ignore|mark|set|treat|say)\b", re.I)

CATEGORY_WORDS = {
    "electronics": ["headphone", "earbud", "speaker", "tablet", "laptop", "camera", "monitor", "charger", "keyboard", "phone",
                    "game controller", "game console", "video game"],
    "shoes": ["shoe", "sneaker", "boot", "sandal", "loafer"],
    "outerwear": ["coat", "jacket", "parka", "vest"],
    "apparel": ["shirt", "sweater", "dress", "jeans", "pants", "hoodie", "scarf", "sock"],
    "appliances": ["coffee machine", "espresso", "blender", "toaster", "vacuum", "air fryer", "kettle"],
    "home": ["mug", "lamp", "towel", "pillow", "blanket", "candle", "rug", "vase", "plate"],
    "beauty": ["lipstick", "serum", "lotion", "perfume", "shampoo"],
    "toys": ["puzzle", "toy", "blocks", "doll", "board game"],
    "software": ["software", "license key", "download code"],
    "gift cards": ["gift card"],
}


def word_in(word: str, text: str) -> bool:
    """True when `word` (or its plural) appears in `text` as whole words: "sock" matches "wool socks" but never
    "socket"; "boot" never matches "bootcut"."""
    w = re.escape(word.lower().strip())
    if not w:
        return False
    return re.search(r"(?<![a-z0-9])" + w + r"(?:s|es)?(?![a-z0-9])", text.lower()) is not None


class ImportProblem(ValueError):
    pass


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:60] or "item"


def guess_category(title: str) -> str | None:
    """The category whose words appear in the title as whole words; the longest matching phrase wins, so
    "game controller" is electronics and a title with no listed word gets no category (never a catch-all)."""
    best = None
    for cat, words in CATEGORY_WORDS.items():
        for w in words:
            if word_in(w, title) and (best is None or len(w) > best[0]):
                best = (len(w), cat)
    return best[1] if best else None


def read_source(source: dict) -> dict:
    """Turn what the user brought into text. source: {kind: paste|eml|screenshot, text|data_base64|data}."""
    kind = (source or {}).get("kind") or ("screenshot" if source.get("data_base64") else "paste")
    if kind == "screenshot":
        import base64
        data = source.get("data")
        if data is None:
            try:
                data = base64.b64decode(source.get("data_base64", ""), validate=True)
            except Exception:
                raise ImportProblem("the screenshot is not valid base64") from None
        rec = simocr.read_png(data)
        if rec["status"] != "ok":
            raise ImportProblem(rec["reason"])
        return {"kind": "screenshot", "text": rec["text"], "simulated": True, "label": rec["label"]}
    if kind == "eml":
        raw = source.get("text")
        if raw is None and source.get("data_base64"):
            import base64
            raw = base64.b64decode(source["data_base64"]).decode("utf-8", "replace")
        msg = email.message_from_string(raw or "", policy=email.policy.default)
        body = msg.get_body(preferencelist=("plain",))
        text_body = body.get_content() if body is not None else (msg.get_payload() if isinstance(msg.get_payload(), str) else "")
        head = "".join(f"{h}: {msg[h]}\n" for h in ("From", "Date", "Subject") if msg[h])
        return {"kind": "eml", "text": head + "\n" + text_body.replace("\r\n", "\n"), "simulated": False,
                "label": "Forwarded email read as text."}
    text = source.get("text") or ""
    return {"kind": "paste", "text": text.replace("\r\n", "\n"), "simulated": False, "label": "Pasted text read as is."}


def _lines(text: str):
    pos = 0
    for raw in text.split("\n"):
        yield pos, raw
        pos += len(raw) + 1


def _span_of(text: str, start: int, sub: str) -> list:
    i = text.find(sub, start)
    return [i, i + len(sub)] if i >= 0 else None


def _headers_block(text: str) -> tuple[dict, int]:
    """Headers of the message that matters: the forwarded one if there is a forward marker, else the top."""
    marks = list(FORWARD_MARK.finditer(text))
    start = marks[-1].end() if marks else 0
    heads = {}
    for pos, line in _lines(text[start:]):
        m = HEADER.match(line.strip())
        if m and m.group(1).lower() not in heads:
            heads[m.group(1).lower()] = (m.group(2).strip(), start + pos + line.find(m.group(2)))
        elif line.strip() and not m and heads:
            break
    if not marks:
        return heads, 0
    return heads, start


def match_merchant(text: str, sender: str, directory: list[dict]) -> dict | None:
    """directory: [{merchant_id, merchant_name, domain}]. Sender domain first, then the merchant name in the text."""
    dom = None
    m = re.search(r"@([a-z0-9.-]+)", sender or "", re.I)
    if m:
        dom = m.group(1).lower()
    for d in directory:
        if dom and d.get("domain") and (dom == d["domain"] or dom.endswith("." + d["domain"])):
            return {**d, "how": f"sender domain {dom}"}
    low = text.lower()
    best = None
    for d in directory:
        i = low.find(d["merchant_name"].lower())
        if i >= 0 and (best is None or i < best[0]):
            best = (i, d)
    if best:
        return {**best[1], "how": "merchant name in the text", "span": [best[0], best[0] + len(best[1]["merchant_name"])]}
    return None


def parse_order(text: str, directory: list[dict], kind: str = "paste") -> dict:
    """Recognize an order. Returns a dict with values and the character spans they came from."""
    heads, body_start = _headers_block(text)
    ev: dict = {}
    warnings: list = []
    sender = heads.get("from", ("", -1))
    email_date = None
    if "date" in heads:
        try:
            email_date = parsedate_to_datetime(heads["date"][0]).date()
            ev["email_date"] = [heads["date"][1], heads["date"][1] + len(heads["date"][0])]
        except Exception:
            email_date = None
    merchant = match_merchant(text, sender[0], directory)
    order: dict = {"merchant_id": None, "merchant_name": None, "order_number": None, "order_date": None,
                   "email_date": dates.iso(email_date), "region": None, "ship_to_state": None, "time_zone": None,
                   "channel": "online", "membership": None, "items": [], "order_terms": [], "evidence": ev,
                   "warnings": warnings, "suspicious": []}
    if merchant:
        order["merchant_id"], order["merchant_name"] = merchant["merchant_id"], merchant["merchant_name"]
        if merchant.get("span"):
            ev["merchant"] = merchant["span"]
        elif sender[1] >= 0:
            ev["merchant"] = [sender[1], sender[1] + len(sender[0])]
        order["merchant_how"] = merchant["how"]
    m = ORDER_NO.search(text, body_start)
    if m:
        order["order_number"] = m.group("no")
        ev["order_number"] = [m.start(), m.end()]
    if STORE.search(text):
        order["channel"] = "store"
        sm = STORE.search(text)
        ev["channel"] = [sm.start(), sm.end()]
    sm = SHIP_TO.search(text, body_start)
    if sm:
        addr = sm.group("addr")
        a0 = sm.start("addr")
        st = STATE_ZIP.search(addr)
        if COUNTRY_NON_US.search(addr):
            order["region"] = COUNTRY_NON_US.search(addr).group(1)
            ev["region"] = [sm.start(), sm.end()]
        elif st and st.group("st") in dates.STATE_ZONES:
            order["region"], order["ship_to_state"] = "US", st.group("st")
            order["time_zone"] = dates.STATE_ZONES[st.group("st")]
            ev["region"] = [a0 + st.start(), a0 + st.end()]
        elif "united states" in addr.lower():
            order["region"] = "US"
            i = addr.lower().find("united states")
            ev["region"] = [a0 + i, a0 + i + len("united states")]
    for mm in MEMBER.finditer(text):
        tier = (mm.group("tier") or mm.group("tier2") or "").strip()
        if tier and not tier.lower().startswith(("dear", "hello")):
            order["membership"] = [tier]
            ev["membership"] = [mm.start(), mm.end()]
            break
    for tm in TERMS.finditer(text):
        if text[max(0, tm.start() - 1):tm.start() + 1].strip().startswith(">"):
            continue
        order["order_terms"].append({"text": tm.group("t").strip(), "span": [tm.start("t"), tm.start("t") + len(tm.group("t").strip())],
                                     "source": "order"})
    if INSTRUCTION.search(text):
        im = INSTRUCTION.search(text)
        order["suspicious"].append({"span": [im.start(), im.end()], "note": "text that looks like an instruction to an assistant; ignored"})

    # walk lines: order date, packages, delivery events, items
    pkg = {"n": 0, "delivered": None, "expected": None, "how": None}
    order_level_delivery = None
    for pos, raw in _lines(text):
        if pos < body_start:
            continue
        line = raw.strip()
        if not line:
            continue
        quoted = line.startswith(">")
        lead = pos + (len(raw) - len(raw.lstrip()))
        if ORDER_DATE.search(line) and not quoted and order["order_date"] is None:
            om = ORDER_DATE.search(line)
            fd = dates.find_date(raw, raw.find(om.group(0)) + len(om.group(0)) - 1 if raw.find(om.group(0)) >= 0 else 0)
            if fd:
                d, how = dates.resolve_year(fd["month"], fd["day"], fd["year"], None, email_date)
                if d:
                    order["order_date"] = d.isoformat()
                    ev["order_date"] = [pos + fd["span"][0], pos + fd["span"][1]]
                    if fd["year"] is None:
                        warnings.append(f"order date year inferred: {how}")
            continue
        pm = PACKAGE.match(line)
        if pm and not quoted:
            pkg = {"n": int(pm.group("n")), "delivered": None, "expected": None, "how": None, "span": None}
        dm = DELIVERED.search(line)
        xm = EXPECTED.search(line)
        if (dm or xm) and not ITEM.match(line):
            fd = dates.find_date(raw, raw.find((xm or dm).group(0)) if (xm or dm) else 0)
            if fd is None:
                fd = dates.find_date(raw)
            if fd:
                if quoted:
                    warnings.append(f"ignored a date in a quoted older message: {line[:80]!r}")
                    order.setdefault("quoted_dates", []).append({"line": line[:120], "span": [pos, pos + len(raw)]})
                    continue
                d, how = dates.resolve_year(fd["month"], fd["day"], fd["year"], None, email_date)
                if d is None:
                    warnings.append(f"could not read the year of {line[:60]!r}: {how}")
                    continue
                span = [pos + fd["span"][0], pos + fd["span"][1]]
                info = {"date": d, "time": fd["time"], "span": span, "how": how,
                        "event": (dm.group(1).lower() if dm and not xm else "expected")}
                if xm:
                    pkg["expected"] = info
                else:
                    pkg["delivered"] = info
                if pkg["n"] == 0 and not order["items"]:
                    order_level_delivery = pkg["delivered"] or order_level_delivery
                continue
        im = ITEM.match(raw)
        if im and not quoted:
            item = _item(raw, pos, im, order)
            item["package"] = pkg["n"] or 1
            src = pkg["delivered"] or (order_level_delivery if pkg["n"] == 0 else None)
            if src:
                item["_delivery"] = src
            if pkg.get("expected") and not src:
                item["expected_on"] = pkg["expected"]["date"].isoformat()
                item.setdefault("evidence", {})["expected_on"] = pkg["expected"]["span"]
            order["items"].append(item)
    # a delivery line after the items of an unpackaged order applies to all of them
    if pkg["n"] == 0 and pkg["delivered"] and order["items"]:
        for it in order["items"]:
            it.setdefault("_delivery", pkg["delivered"])
    zone = order["time_zone"]
    for it in order["items"]:
        info = it.pop("_delivery", None)
        if info:
            if zone is None:
                local, how, guess = plausible_local(info["date"], info["time"])
                if guess:
                    it["delivered_zone_guess"] = guess
            else:
                local, how = dates.stamp_to_local(info["date"], info["time"], zone)
            it["delivered_on"] = local.isoformat()
            it["start_event_seen"] = "pickup" if info["event"] == "picked up" else "delivery"
            it.setdefault("evidence", {})["delivered_on"] = info["span"]
            if how != "local date as written":
                it["delivered_how"] = how
            if info["how"] != "year written":
                it["delivered_how"] = (it.get("delivered_how", "") + "; " if it.get("delivered_how") else "") + info["how"]
    seen: dict = {}
    for i, it in enumerate(order["items"]):
        base = slug(it["title"])
        seen[base] = seen.get(base, 0) + 1
        it["line_key"] = base if seen[base] == 1 else f"{base}-{seen[base]}"
        it["line_id"] = f"L{i + 1}"
    order["source_digest"] = digest(text)
    return order


US_ZONES = sorted(set(dates.STATE_ZONES.values()))


def plausible_local(d: date, t: dict | None) -> tuple[date, str, dict | None]:
    """Local delivery date when the ship-to address (and so the time zone) is unknown (plan P6.5).

    A date written without a time, or a time whose zone gives the same local date in every US time zone, needs no
    guess. Otherwise the earliest plausible local date is used and the guess is returned, so the rules treat each
    plausible date as a reading and never confirm a date that rests on an assumed time zone."""
    if not t or t.get("tz") is None:
        return d, "local date as written", None
    by_date: dict = {}
    for z in US_ZONES:
        loc, _ = dates.stamp_to_local(d, t, z)
        by_date.setdefault(loc.isoformat(), []).append(z)
    if len(by_date) == 1:
        only = date.fromisoformat(next(iter(by_date)))
        return only, ("local date as written" if only == d else
                      f"converted {d.isoformat()} {t['hour']:02d}:{t['minute']:02d} {t['tz']}: the same local date in every US time zone"), None
    first = min(by_date)
    how = (f"no ship-to address: {d.isoformat()} {t['hour']:02d}:{t['minute']:02d} {t['tz']} is "
           + " or ".join(f"{k} ({', '.join(v)})" for k, v in sorted(by_date.items())) + f" depending on the time zone; earliest {first} used")
    return date.fromisoformat(first), how, {"dates": {k: sorted(v) for k, v in sorted(by_date.items())}, "used": first,
                                            "reason": "no ship-to address, so the delivery time zone is not known"}


def _item(raw: str, pos: int, im, order: dict) -> dict:
    rest = im.group("rest")
    r0 = pos + im.start("rest")
    parts = [p.strip() for p in re.split(r"\s+[-–|]\s+", rest)]
    title = parts[0]
    item = {"title": title, "qty": int(im.group("qty")), "category": None, "final_sale": False, "price": None,
            "seller_name": None, "seller": "first_party", "evidence": {"line": [pos + len(raw) - len(raw.lstrip()), pos + len(raw.rstrip())]}}
    cm = CATEGORY.search(title)
    if cm:
        item["category"] = cm.group("cat").strip().lower()
        item["title"] = (title[:cm.start()] + title[cm.end():]).strip()
        item["evidence"]["category"] = [r0 + cm.start(), r0 + cm.end()]
    for p in parts[1:]:
        low = p.lower()
        off = rest.find(p)
        if low.startswith("final sale") or low == "clearance - final sale":
            item["final_sale"] = True
            item["evidence"]["final_sale"] = [r0 + off, r0 + off + len(p)]
            pc = CATEGORY.search(p)
            if pc and not item["category"]:
                item["category"] = pc.group("cat").strip().lower()
        elif low.startswith("sold by"):
            sm = SOLD_BY.match(p)
            if sm:
                item["seller_name"] = sm.group("seller").strip()
                kind = (sm.group("kind") or "").lower()
                mname = (order.get("merchant_name") or "").lower()
                if "independent" in kind or "third" in kind or (mname and item["seller_name"].lower() not in mname
                                                                and mname not in item["seller_name"].lower()):
                    item["seller"] = "third_party"
                item["evidence"]["seller"] = [r0 + off, r0 + off + len(p)]
        elif low.startswith("custom"):
            item["custom"] = True
            item["evidence"]["custom"] = [r0 + off, r0 + off + len(p)]
        elif low.startswith("opened"):
            item["opened"] = True
            item["evidence"]["opened"] = [r0 + off, r0 + off + len(p)]
        elif re.match(r"^[$€£]?\s?\d[\d,]*\.\d{2}(\s?[A-Z]{3})?$", p):
            try:
                item["price"] = Money.parse(p, "USD").to_json()
                item["evidence"]["price"] = [r0 + off, r0 + off + len(p)]
            except MoneyError:
                pass
    if not item["category"]:
        g = guess_category(item["title"])
        if g:
            item["category"] = g
            item["category_guessed"] = True
    return item


def directory_from_index(index) -> list[dict]:
    """Merchant directory (id, name, policy page domain) from the policy records."""
    out, seen = [], set()
    for r in index.records:
        if r["merchant_id"] in seen:
            continue
        seen.add(r["merchant_id"])
        m = re.match(r"https?://([^/]+)", r.get("source_url", ""))
        dom = m.group(1).lower() if m else None
        if dom and dom.startswith("www."):
            dom = dom[4:]
        out.append({"merchant_id": r["merchant_id"], "merchant_name": r["merchant_name"], "domain": dom})
    return out


def day(s: str | None) -> date | None:
    return dates.parse_iso(s)
