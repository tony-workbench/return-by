/* Return By page: import an order, show per-item return dates with certainty in words, reminders, refund tracking,
   delivery-date correction with "what changed", redacted share. Uses the shared kit (window.DK). */
(function () {
  "use strict";
  const { el } = DK;
  const out = document.getElementById("out");
  const form = document.getElementById("import-form");
  const fileNote = document.getElementById("file-note");
  let fileSource = null;          // {kind, text | data_base64}
  let last = null;                // last result envelope
  let lastPayload = null;         // what was sent for it (to resolve again with an accepted hand-off)
  const query = new URLSearchParams(location.search);
  // a second import counts as "prompted" only when the user came from a reminder or a to-do (plan p.11)
  const prompted = ["reminder", "todo"].includes(query.get("from"));

  const ITEM_STATUS = {
    open: ["ok", "Open"], closed: ["off", "Closed"], maybe_closed: ["warn", "Maybe closed"],
    non_returnable: ["bad", "Not returnable"], to_confirm: ["warn", "To confirm"],
  };
  const CERTAINTY_TONE = { confirmed: "ok", conservative: "warn", to_confirm: "warn" };
  const REFUND_STAGES = [["requested", "Return requested"], ["shipped_back", "Shipped back"], ["received", "Received by the store"],
    ["refunded_partial", "Partial refund"], ["refunded_full", "Full refund"]];

  function tone(cls, text) { return el("span", { class: "badge " + cls, role: "status" }, text); }

  DK.header("returnby");
  DK.footer();
  DK.drafts.bind("returnby", form);

  /* ---------- samples ---------- */
  async function loadSamples() {
    try {
      const s = await DK.api("GET", "/returns/samples", null, "list_return_samples");
      const box = document.getElementById("sample-buttons");
      box.replaceChildren(...s.samples.filter((x) => x.name !== "can-i-return").map((x) => el("button", { type: "button", class: "secondary", "data-sample": x.name,
        title: x.note || null, onclick: () => run({ sample: x.name }) }, x.title || x.name)));
    } catch (e) { /* the static sample button stays */ }
  }
  document.querySelectorAll("[data-sample]").forEach((b) => b.addEventListener("click", () => run({ sample: b.dataset.sample })));

  /* ---------- import ---------- */
  document.getElementById("file").addEventListener("change", async (ev) => {
    const f = ev.target.files[0];
    fileSource = null;
    fileNote.textContent = "";
    if (!f) return;
    if (/\.png$/i.test(f.name) || f.type === "image/png") {
      const buf = new Uint8Array(await f.arrayBuffer());
      let bin = ""; for (let i = 0; i < buf.length; i++) bin += String.fromCharCode(buf[i]);
      fileSource = { kind: "screenshot", data_base64: btoa(bin) };
      fileNote.textContent = "Screenshot attached: it will be read by simulated text recognition.";
    } else {
      fileSource = { kind: /\.eml$/i.test(f.name) ? "eml" : "paste", text: await f.text() };
      fileNote.textContent = (fileSource.kind === "eml" ? "Email file" : "Text file") + " attached: " + f.name;
    }
  });
  document.getElementById("clear").addEventListener("click", () => {
    form.reset(); DK.drafts.clear("returnby"); fileSource = null; fileNote.textContent = ""; out.replaceChildren();
  });
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const text = form.elements.text.value.trim();
    const source = fileSource || (text ? { kind: "paste", text } : null);
    if (!source) { DK.showError(out, new Error("Paste the order email, attach the .eml or upload a screenshot first.")); return; }
    const payload = { source, prompted };
    if (form.elements.membership.value.trim()) payload.membership = form.elements.membership.value.trim();
    if (form.elements.note.value.trim()) payload.terms = [form.elements.note.value.trim()];
    run(payload);
  });

  async function run(payload) {
    out.replaceChildren(el("p", { class: "muted" }, "Checking..."));
    lastPayload = payload;
    try {
      const r = await DK.api("POST", "/returns/resolve", payload, "resolve_returns");
      render(r);
    } catch (e) { DK.showError(out, e); }
  }

  /* ---------- result ---------- */
  function itemQuotes(r, item) {
    const ids = new Set(item.evidence_ids || []);
    return (r.evidence || []).filter((e) => ids.has(e.digest) && e.kind === "policy_snapshot").map((e) => e.quote);
  }

  function dateCell(i) {
    if (i.status === "non_returnable") return el("span", {}, "No return");
    if (i.status === "to_confirm") return el("span", {}, "Check by ", el("span", { class: "date" }, i.check_date || "?"),
      el("div", { class: "muted small" }, "A suggested check date, not a deadline."));
    return el("span", {}, (i.action_text || "") + " ", el("span", { class: "date" }, i.last_date),
      i.ship_by_estimate ? el("div", { class: "muted small" }, "Ship by about " + i.ship_by_estimate.date + ": " + i.ship_by_estimate.note) : null);
  }

  function itemRow(r, i) {
    const [st, stText] = ITEM_STATUS[i.status] || ["info", i.status];
    const quotes = [...new Set(itemQuotes(r, i))];
    return el("tr", {},
      el("td", { "data-label": "Item" }, el("strong", {}, i.title), i.seller === "third_party" ? el("div", { class: "muted small" }, "Sold by " + (i.seller_name || "an independent seller")) : null,
        i.delivered_on ? el("div", { class: "muted small" }, "Delivered ", el("span", { class: "nowrap" }, i.delivered_on)) : null),
      el("td", { "data-label": "Status" }, tone(st, stText)),
      el("td", { "data-label": "Last day" }, dateCell(i)),
      el("td", { "data-label": "Certainty" }, tone(CERTAINTY_TONE[i.certainty] || "info", i.certainty_label || i.certainty)),
      el("td", { "data-label": "Evidence" },
        quotes.length ? quotes.slice(-2).map((q) => el("div", { class: "quote" }, "“" + q + "”")) : el("span", { class: "muted small" }, "No policy quote"),
        (i.readings && i.readings.length > 1) ? el("details", {}, el("summary", {}, "Every reading the text allows (" + i.readings.length + ")"),
          el("ul", { class: "readings" }, i.readings.map((x) => el("li", {}, x.date + " - " + x.label)))) : null,
        (i.conflicts && i.conflicts.length) ? el("div", { class: "notice warn small" }, i.conflicts.map((c) => c.note || "Two rules disagree; the earlier date is used.")) : null,
        i.missing && i.missing.length ? el("ul", { class: "small" }, i.missing.map((m) => el("li", {}, m.reason + (m.ask ? " - " + m.ask : "")))) : null),
      el("td", { "data-label": "Store policy" }, i.policy_url ? el("a", { href: i.policy_url, rel: "noopener", target: "_blank" }, "Open policy") : el("span", { class: "muted small" }, "None found"),
        i.policy_version ? el("div", { class: "muted small" }, "Version " + i.policy_version) : null));
  }

  function render(r) {
    last = r;
    const d = r.data || {};
    const o = d.order || {};
    const parts = [];
    parts.push(el("div", { class: "row" }, DK.badge(r.status), el("strong", {}, (o.merchant_name || "Store not recognized") + (o.order_number ? " · order " + o.order_number : ""))));
    if (o.recognition && o.recognition.simulated) parts.push(el("p", { class: "small" }, el("span", { class: "sim" }, "Simulated"), " " + o.recognition.label));
    if (r.status === "incomplete") parts.push(el("div", { class: "notice warn" }, "The store policy service is unavailable right now. Your order is ",
      d.saved ? "saved" : "not saved (sign in to keep it)", ". You can still add evidence. Saved orders are re-checked when the policy service is switched back on, or press Re-check saved orders."));
    if ((d.answers || []).length) {
      parts.push(el("ul", { class: "answers" }, d.answers.map((a) => el("li", { class: /^No\b/.test(a.answer) ? "no" : /^Yes\b/.test(a.answer) ? "yes" : "ask" },
        el("strong", {}, a.title), el("span", {}, a.answer)))));
    }
    if ((d.items || []).length) {
      parts.push(el("details", { open: (d.answers || []).length ? null : true }, el("summary", {}, "The exact words behind each date"), el("div", { style: "overflow-x:auto" }, el("table", { class: "items" },
        el("thead", {}, el("tr", {}, ["Item", "Status", "Last day", "Certainty", "Evidence", "Store policy"].map((h) => el("th", { scope: "col" }, h)))),
        el("tbody", {}, d.items.map((i) => itemRow(r, i)))))));
    }
    if (d.link_proposal) parts.push(linkBox(r, d.link_proposal));
    if (d.handoff && d.handoff.reason) parts.push(el("p", { class: "small muted" }, "Linked purchase: " + d.handoff.reason + "."));
    if (d.what_changed) parts.push(changesBox(d.what_changed));
    if ((o.quoted_dates_ignored || []).length) parts.push(el("div", { class: "notice info small" }, "Ignored " + o.quoted_dates_ignored.length +
      " date(s) in quoted older messages: only the newest message's dates are used."));
    if ((d.suspicious || []).length) parts.push(el("div", { class: "notice warn small" }, "The email contains text that looks like an instruction to an assistant. It was ignored; dates come from the store policy."));
    if (d.model_check && d.model_check.used && d.model_check.rejected.length) parts.push(el("p", { class: "small" }, el("span", { class: "sim" }, "Simulated model"),
      " " + d.model_check.rejected.length + " proposal(s) differed from the rule computation and were rejected; the computed values are shown."));
    const miss = DK.missingList((r.missing || []).filter((m) => !["save", "reminder"].includes(m.field)));
    if (miss) parts.push(miss);
    // results first, then the invitation to save (no sign-in needed to see the answer)
    if (!DK.session.signedIn) {
      parts.push(el("div", { class: "notice info" }, el("strong", {}, "Want a reminder before the last day? "),
        "Sign in to save this order, turn on reminders and track the refund. ",
        el("button", { type: "button", class: "secondary", onclick: async () => { const h = window.prompt("Choose a name for your account (no password needed):"); if (h) { await DK.signIn(h.trim()); if (d.order && d.order.sources && d.order.sources[0]) run({ source: { kind: "paste", text: d.order.sources[0].text } }); } } }, "Sign in to save")));
    } else if (d.saved) {
      parts.push(remindersBox(r));
      parts.push(refundBox(r));
    }
    if ((d.items || []).length) parts.push(correctionBox(r));
    if (DK.session.signedIn && d.order_key && r.status === "incomplete") { parts.push(evidenceBox(r)); parts.push(recheckButton()); }
    parts.push(shareBox(r));
    parts.push(el("details", {}, el("summary", {}, "All evidence (" + (r.evidence || []).length + ")"), DK.evidenceList(r.evidence)));
    parts.push(DK.envelopeFooter(r));
    out.replaceChildren(el("section", { class: "panel", "aria-labelledby": "result-h" }, el("h2", { id: "result-h", class: "hidden" }, "Result"), ...parts));
  }

  /* ---------- "Link this receipt to <purchase>?" (hand-off; nothing passes until you accept) ---------- */
  function linkBox(r, lp) {
    const msg = el("div", { "aria-live": "polite" });
    const fields = Object.entries(lp.fields || {}).map(([k, v]) => k.replace(/_/g, " ") + ": " + v).join("; ");
    const rerun = () => run(Object.assign({}, lastPayload || {}, { handoff_id: lp.handoff_id }));
    async function decide(accept) {
      try {
        await DK.ensureSession();
        await DK.raw("POST", "/links/" + lp.handoff_id + (accept ? "/accept" : "/decline"), {});
        if (!accept) { msg.replaceChildren(el("p", { class: "small" }, "Not linked. You will not be asked again for this purchase.")); return; }
        if (r.result_id && lp.dossier_id) await DK.raw("POST", "/dossiers/" + lp.dossier_id + "/attach", { result_id: r.result_id, role: "order" });
        rerun();
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    if (lp.state === "accepted") {
      return el("div", { class: "notice info" }, el("strong", {}, "Linked to " + lp.dossier_title + ". "),
        lp.used_now ? "Fields you accepted were used: " + fields + "." : el("button", { type: "button", class: "secondary", onclick: rerun }, "Use the linked fields"), msg);
    }
    return el("div", { class: "notice info" }, el("strong", {}, lp.question), " ",
      el("p", { class: "small" }, "From your " + (lp.from_product === "haggle" ? "Haggle" : "Policy Book") + " result. Would pass: " + (fields || "nothing") +
        ((lp.not_carried || []).length ? ". Not passed: " + lp.not_carried.join(", ").replace(/_/g, " ") : "") + "."),
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: () => decide(true) }, "Link"),
        el("button", { type: "button", class: "secondary", onclick: () => decide(false) }, "Not this one")), msg);
  }

  /* ---------- re-check saved orders (POST /returns/rematch) ---------- */
  function recheckButton() {
    const msg = el("span", { class: "small muted", "aria-live": "polite" });
    async function go() {
      msg.textContent = "Re-checking...";
      try {
        const res = await DK.api("POST", "/returns/rematch", { all: true }, "rematch_returns");
        const n = (res.rematched || []).length;
        msg.textContent = res.skipped ? res.skipped : (n + " saved order(s) re-checked against the current store policies.");
        refreshOrders();
      } catch (e) { msg.textContent = e.message; }
    }
    return el("div", { class: "row" }, el("button", { type: "button", class: "secondary", onclick: go }, "Re-check saved orders"), msg);
  }

  function changesBox(wc) {
    const rows = [];
    (wc.items || []).forEach((c) => {
      if (c.change) rows.push(el("li", {}, c.title + ": " + c.change));
      Object.entries(c.fields || {}).forEach(([k, v]) => rows.push(el("li", {}, c.title + ": " + k.replace(/_/g, " ") + " " + (v.before ?? "none") + " → " + (v.after ?? "none"))));
    });
    (wc.revoked_reminders || []).forEach((x) => rows.push(el("li", {}, "Reminder “" + x.title + "”: " + (x.outcome || "revoked"))));
    if (wc.reason) rows.unshift(el("li", {}, "Why: " + wc.reason));
    return el("div", { class: "notice info" }, el("strong", {}, "What changed"), rows.length ? el("ul", { class: "changes" }, rows) : el("p", {}, "No date changed."));
  }

  function remindersBox(r) {
    const d = r.data;
    const on = (d.reminders || []).length > 0;
    const days = el("input", { type: "number", min: "0", max: "30", value: String((d.settings && d.settings.days_before) ?? 3), id: "rb-days", style: "width:5em" });
    const msg = el("p", { class: "small muted" });
    async function set(onFlag) {
      try {
        const res = await DK.api("POST", "/returns/reminders", { order_key: d.order_key, on: onFlag, days_before: Number(days.value) }, "set_return_reminders");
        render(res);
      } catch (e) { msg.textContent = e.message; }
    }
    return el("div", { class: "card" }, el("h3", {}, "Reminders"),
      el("p", { class: "small" }, on ? (d.reminders.length + " reminder(s) on: ") : "Reminders are off.",
        on ? el("span", {}, d.reminders.map((x) => x.title + " on " + x.remind_on + " (" + x.label + ")").join("; ")) : null),
      el("div", { class: "row" }, el("label", { for: "rb-days" }, "Days before"), days,
        el("button", { type: "button", onclick: () => set(true) }, on ? "Update reminders" : "Turn reminders on"),
        on ? el("button", { type: "button", class: "secondary", onclick: () => set(false) }, "Turn reminders off") : null),
      el("p", { class: "muted small" }, "If a notification cannot be delivered, the reminder stays in your to-do list in the app."), msg);
  }

  function refundBox(r) {
    const d = r.data;
    const items = (d.items || []).filter((i) => i.status !== "non_returnable");
    if (!items.length) return null;
    const line = el("select", { id: "rf-line" }, items.map((i) => el("option", { value: i.line_key }, i.title)));
    const stage = el("select", { id: "rf-stage" }, REFUND_STAGES.map(([k, t]) => el("option", { value: k }, t)));
    const code = el("input", { type: "text", id: "rf-code", placeholder: "Return code or tracking number" });
    const amount = el("input", { type: "text", id: "rf-amount", placeholder: "Refund amount, e.g. 89.00" });
    const fee = el("input", { type: "text", id: "rf-fee", placeholder: "Fee charged, e.g. 6.00" });
    const confirm = el("input", { type: "checkbox", id: "rf-confirm" });
    const msg = el("div", { "aria-live": "polite" });
    async function save() {
      const p = { order_key: d.order_key, line_key: line.value, stage: stage.value };
      if (code.value.trim()) p[/^[A-Z0-9]{10,}$/i.test(code.value.trim()) ? "tracking_number" : "return_code"] = code.value.trim();
      if (amount.value.trim()) p.refund_amount = amount.value.trim();
      if (fee.value.trim()) p.fees = [{ label: "fee", amount: fee.value.trim() }];
      if (stage.value.startsWith("refunded")) p.user_confirmed = confirm.checked;
      try {
        const res = await DK.api("POST", "/returns/refund", p, "track_refund");
        const s = res.data.refund;
        msg.replaceChildren(el("div", { class: "notice " + (res.status === "ok" ? "ok" : "warn") },
          el("strong", {}, s.title + ": "), s.stages.map((x) => (REFUND_STAGES.find((y) => y[0] === x.stage) || [0, x.stage])[1] + " " + x.date).join(" → "),
          s.refunded ? el("div", {}, "Refunded " + DK.money(s.refunded) + (s.expected_refund ? " of " + DK.money(s.expected_refund) : "") + (s.fees ? ", fees " + DK.money(s.fees) : "")) : null,
          (res.data.follow_up || []).map((f) => el("div", {}, f.what + " - " + f.ask)),
          el("div", { class: "muted small" }, res.data.note)));
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("div", { class: "card" }, el("h3", {}, "Track the return and refund"),
      el("div", { class: "side" },
        el("div", {}, el("label", { for: "rf-line" }, "Item"), line), el("div", {}, el("label", { for: "rf-stage" }, "Stage"), stage),
        el("div", {}, el("label", { for: "rf-code" }, "Return code or tracking"), code), el("div", {}, el("label", { for: "rf-amount" }, "Refund received"), amount),
        el("div", {}, el("label", { for: "rf-fee" }, "Fee charged"), fee)),
      el("p", {}, el("label", { for: "rf-confirm", style: "display:inline" }, confirm, " I confirm the refund is in my account (only confirmed refunds are counted)")),
      el("button", { type: "button", onclick: save }, "Record"), msg);
  }

  function correctionBox(r) {
    const items = (r.data.items || []);
    const line = el("select", { id: "fix-line" }, el("option", { value: "" }, "All items in the order"), items.map((i) => el("option", { value: i.line_key }, i.title)));
    const dt = el("input", { type: "date", id: "fix-date" });
    const msg = el("div", { "aria-live": "polite" });
    async function fix() {
      if (!dt.value) { msg.replaceChildren(el("div", { class: "notice warn" }, "Pick the date it was actually delivered.")); return; }
      const key = line.value ? "overrides.items." + line.value + ".delivered_on" : "overrides.delivered_on";
      try {
        await DK.ensureSession();
        const res = await DK.raw("POST", "/results/" + r.result_id + "/correct", { corrections: { [key]: dt.value }, reason: "delivery date corrected by the user" });
        render(res.result);
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("div", { class: "card" }, el("h3", {}, "Correct the delivery date"),
      el("p", { class: "small muted" }, "Dates are recomputed, old reminders are replaced, and you see what changed."),
      el("div", { class: "side" }, el("div", {}, el("label", { for: "fix-line" }, "Item"), line), el("div", {}, el("label", { for: "fix-date" }, "Delivered on"), dt)),
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: fix }, "Recompute")), msg);
  }

  function evidenceBox(r) {
    const t = el("textarea", { id: "ev-text", placeholder: "Paste the seller's note or the receipt text", style: "min-height:80px" });
    const msg = el("div", { "aria-live": "polite" });
    async function add() {
      try {
        const res = await DK.api("POST", "/returns/evidence", { order_key: r.data.order_key, kind: "seller_note", text: t.value }, "add_return_evidence");
        msg.replaceChildren(el("div", { class: "notice ok" }, "Evidence saved. " + (res.data.needs_rematch ? "It is used when the order is rematched." : "")));
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("div", { class: "card" }, el("h3", {}, "Add evidence while the service is down"), el("label", { for: "ev-text" }, "Note or receipt text"), t,
      el("div", { class: "btnrow" }, el("button", { type: "button", onclick: add }, "Save evidence")), msg);
  }

  function shareBox(r) {
    const msg = el("div", { "aria-live": "polite" });
    async function share() {
      try {
        const s = await DK.api("POST", "/returns/share", { result_id: r.result_id }, "share_return_list");
        const text = el("div", { class: "pre", tabindex: "0" }, s.text);
        msg.replaceChildren(text, el("p", { class: "muted small" }, "Removed: " + s.removed.join(", ") + "."),
          el("button", { type: "button", class: "secondary", onclick: () => navigator.clipboard && navigator.clipboard.writeText(s.text) }, "Copy"));
      } catch (e) { msg.replaceChildren(el("div", { class: "notice bad", role: "alert" }, e.message)); }
    }
    return el("div", { class: "card" }, el("h3", {}, "Share"), el("p", { class: "small muted" }, "A redacted list: items, actions, dates and certainty, without order number, address, prices, codes or tracking."),
      el("button", { type: "button", class: "secondary", onclick: share }, "Make a redacted list"), msg);
  }

  async function loadOrders() {
    if (!DK.session.signedIn) return;
    try {
      const r = await DK.api("GET", "/returns/orders", null, "list_return_orders");
      if (!r.orders || !r.orders.length) return;
      const sec = el("section", { class: "panel", id: "orders", "aria-labelledby": "orders-h" }, el("h2", { id: "orders-h" }, "Your saved orders"),
        el("p", { class: "small muted" }, "Saved orders are re-checked when a new store policy version is published or the policy service is " +
          "switched back on. You can also re-check them now."),
        recheckButton(),
        el("ul", { class: "plain" }, r.orders.map((o) => el("li", { class: "todo" },
          el("span", {}, DK.badge(o.status), " ", o.merchant + (o.order_number ? " · " + o.order_number : "") + " · " + o.items + " item(s)",
            (o.reviews || []).length ? el("span", { class: "muted small" }, " · last change: " + o.reviews[o.reviews.length - 1].reason) : null),
          el("button", { type: "button", class: "secondary", onclick: () => run({ order_key: o.order_key }) }, "Open")))));
      const old = document.getElementById("orders");
      if (old) old.replaceWith(sec); else document.getElementById("main").insertBefore(sec, out);
    } catch (e) { /* the list is optional */ }
  }
  function refreshOrders() { loadOrders(); }

  /* ---------- open a saved result by id (?result=<id>) ---------- */
  async function openResult(id) {
    out.replaceChildren(el("p", { class: "muted" }, "Opening the saved result..."));
    try {
      await DK.ensureSession();
      const r = await DK.raw("GET", "/results/" + encodeURIComponent(id));
      if (r.product && r.product !== "returnby") throw new Error("That result belongs to another product.");
      lastPayload = r.data && r.data.order_key ? { order_key: r.data.order_key } : null;
      render(r);
    } catch (e) { DK.showError(out, e); }
  }

  /* ---------- batch import (POST /returns/batch) ---------- */
  const batchOut = document.getElementById("batch-out");
  document.getElementById("batch-go").addEventListener("click", async () => {
    const sources = [];
    for (const f of Array.from(document.getElementById("batch-files").files || [])) {
      sources.push({ kind: /\.eml$/i.test(f.name) ? "eml" : "paste", text: await f.text() });
    }
    document.getElementById("batch-text").value.split(/^\s*---\s*$/m).map((t) => t.trim()).filter(Boolean)
      .forEach((t) => sources.push({ kind: "paste", text: t }));
    if (!sources.length) { batchOut.replaceChildren(el("div", { class: "notice warn" }, "Attach files or paste emails first.")); return; }
    if (!DK.session.signedIn) { batchOut.replaceChildren(el("div", { class: "notice info" }, "Sign in first: each imported order is saved to your account.")); return; }
    batchOut.replaceChildren(el("p", { class: "muted" }, "Importing " + sources.length + " order(s)..."));
    try {
      const res = await DK.api("POST", "/returns/batch", { sources, remind: document.getElementById("batch-remind").checked, prompted }, "import_orders_batch");
      batchOut.replaceChildren(el("p", {}, res.imported + " imported, " + res.failed + " not read."),
        el("ul", { class: "plain" }, res.results.map((x) => el("li", { class: "todo" },
          x.error ? el("span", {}, "Order " + (x.index + 1) + ": " + x.error)
            : el("span", {}, DK.badge(x.status), " ", (x.merchant || "Store not recognized") + " · " + x.items + " item(s)" + (x.next ? " · " + x.next : "")),
          x.result_id ? el("button", { type: "button", class: "secondary", onclick: () => openResult(x.result_id) }, "Open") : null))),
        el("p", { class: "muted small" }, res.note));
      refreshOrders();
    } catch (e) { DK.showError(batchOut, e); }
  });

  /* ---------- evaluation numbers on the first screen (from evidence, or Pending evaluation) ---------- */
  async function evalBox() {
    const box = document.getElementById("evalbox");
    const pending = (why) => box.replaceChildren(el("p", {}, el("span", { class: "badge warn" }, "Pending evaluation"), " " + (why || "")));
    try {
      const s = await DK.api("GET", "/returns/evaluation", null, "view_return_evaluation");
      if (s.state !== "measured") { pending(s.why || ""); return; }
      box.replaceChildren(el("table", { class: "evaltable" }, el("tbody", {}, s.rows.map((x) =>
        el("tr", {}, el("td", {}, x.label), el("td", { class: "date" }, x.numerator + " of " + x.denominator))))),
        el("p", { class: "small muted" }, s.note + " Dataset " + s.dataset_version + ", rules " + s.rule_version + ". Source: " + s.file +
          ", produced by eval/returnby/run.py."));
    } catch (e) { pending("The evaluation numbers could not be loaded."); }
  }

  /* ---------- start ---------- */
  loadSamples();
  loadOrders();
  evalBox();
  const q = query;
  if (q.get("result")) openResult(q.get("result"));
  else if (q.get("sample")) run({ sample: q.get("sample") });
  else if (q.get("from") === "home") {
    try {
      const h = JSON.parse(sessionStorage.getItem("dk.handoff") || "null");
      if (h && h.text) { form.elements.text.value = h.text; sessionStorage.removeItem("dk.handoff"); run({ source: { kind: "paste", text: h.text }, prompted }); }
    } catch (e) { /* nothing handed over */ }
  } else if (q.get("order") && DK.session.signedIn) run({ order_key: q.get("order") });
})();
