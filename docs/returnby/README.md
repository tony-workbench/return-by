# Return By

Order and return-deadline assistant (plan p.6). Paste an order email, attach the `.eml` or upload a screenshot;
Return By splits the order into item lines and tells you, per item, the final action (request the return, ship
it back, or have it arrive at the store), the last day, and how sure that day is, in words:

- **Deadline from the policy text** (`confirmed`): every reading of the policy gives the same date and action.
- **Conservative reminder, not a confirmed deadline** (`conservative`): the text allows several readings; the
  earliest is used and every reading is listed.
- **To confirm** (`to_confirm`): something is missing; a suggested check date is given, which is not a deadline.

It uses the store policy version in force on the purchase date, checks exclusions (final sale, opened, custom,
excluded categories) first, applies category, membership and holiday rules only as written, shows a marketplace
seller's order-specific terms side by side with the general policy, quotes the exact words it relied on and links
the store's own policy page. **It never submits anything for you.**

Stores, sellers and orders in every sample are fictional (`.example` domains). The model that proposes results is
**simulated** (`core.simmodel`) and every proposal is checked by the program; screenshots are read by **simulated**
text recognition (`core.simocr`).

## Worked example (plan p.6)

Fictional store Harbor & Pine, policy version 2026-11-15, delivered Dec 1, 2026 (the day after delivery is day 1):

```console
$ python3 -m decisionkit.returnby demo
  - Studio wireless headphones: Ship it back by 2026-12-16 [Deadline from the policy text]
  - Trail running shoes: Request the return by 2026-12-31 [Deadline from the policy text]
  - Wool coat: Not returnable [Non-returnable per the policy text]
```

A purchase made before Nov 15 uses the older version (2026-01-10). Correcting the shoes' delivery to Dec 3
recomputes the date (Jan 2, 2027), replaces the old reminder and shows what changed.

## Use it

| where | how |
|---|---|
| Web | `python3 -m decisionkit serve`, then `/returnby/`; `/returnby/?sample=can-i-return` opens the no-sign-in sample. Results come first; signing in saves the order, turns on reminders (3 days before by default, changeable) and the refund tracker. |
| CLI | `python3 -m decisionkit.returnby --help` (`demo`, `resolve FILE`, `samples`, `sample NAME`, `case-a`, `interruption`) |
| Skill | `skills/returnby/SKILL.md`; scripts print JSON (`demo.py`, `resolve_returns.py`, `correct_delivery.py`, `track_refund.py`) |
| API | `POST /api/returns/resolve` with `X-Purpose: resolve_returns`; all routes in `data-dictionary.md` |
| Python | `decisionkit.sdk.Client().resolve_returns({...})`; the integrator's step 04 is `decisionkit.returnby.cases.case_a_step04` |

## What it does (plan p.6)

- **Import**: pasted text, `.eml` (forwarded emails: the newest message counts; quoted older dates are ignored),
  simulated screenshots, structured input, batch import (`/returns/batch`). Recognizes each item line, the actual
  seller, region, channel, order and delivery dates (time stamps converted to the ship-to time zone; with no ship-to
  region the earliest plausible US local date is used and the item is not confirmed; a missing year inferred from the
  email date). Split packages join the same saved order; repeated imports never duplicate
  a reminder.
- **Policy matching**: version in force at purchase, read from Store Policy Book at run time (a version published
  through `POST /policies/review` re-evaluates saved orders); without an order date and with a policy change in the 60
  days before delivery, readings under every candidate version and the earliest date, conservative; category, membership and holiday exceptions; stacking only if
  the text says so; order-specific terms against the general rule shown side by side, earlier date used.
- **Dates**: calendar or business days, time zone, start event, final action; never a guessed store default.
- **Reminders and doing it**: 3 days before by default; for "must arrive" windows an estimated ship-by buffer is
  listed separately; link to the store's own page; return code and tracking recorded; nothing submitted.
- **Refunds**: requested, shipped back, received, partial or full refund, per item with amounts and fees
  (`core.money`); a shortfall becomes a follow-up; finishing the final action closes the reminder.
- **Exceptions**: a corrected delivery date recomputes, revokes old reminders and shows the difference; a failed
  notification stays in the app; an uncovered policy asks for the receipt or the store; a conservative reminder is
  never written as a confirmed deadline (a final display guard pauses the product if it ever would be).
- **Outage**: if the policy service is down, the order is saved, evidence can be added, the result is `incomplete`
  and no reminder is guessed. When the operator switches `source:policybook` back on (core emits `source.restored`)
  incomplete saved orders are re-checked with exactly one reminder per item; the page also has a **Re-check saved
  orders** button (`POST /returns/rematch`). A new policy version re-evaluates saved orders and explains the change.
- **Linking**: when a purchase record (dossier) holds a Policy Book or Haggle result for the same store, the result asks
  "Link this receipt to <purchase>?" and lists the fields that would pass; merchant, policy version, channel or order
  date from another product are used only through a hand-off the user accepted (`handoff_id`). `?result=<id>` opens a
  saved result; batch import takes several files or pasted emails.

## Evaluation (plan p.10)

`sh eval/returnby/check.sh` regenerates the frozen synthetic dataset, runs the unit tests, a sensitivity check and
the 200-email evaluation, and exits non-zero on any unmet target. Batch `eval-200` (synthetic, fictional, seed
20261213; numbers from `evidence/returnby/eval-200.json`, all listed in `evidence/returnby/claims.json`):

| class | n | whole order correct |
|---|---|---|
| plain | 50 | 50 |
| category | 40 | 40 |
| holiday | 40 | 40 |
| non-returnable | 30 | 30 |
| mixed | 40 | 40 |

Confirmed dates too late: 0; too early: 0 of 229 confirmed dates. Date coverage of decidable items: 252 of 252. <!-- claim:returnby#23 value:229 -->
Same inputs with the simulated model's proposals used directly (no rule checks): 176 of 200 whole orders correct, <!-- claim:returnby#50 value:176 --> <!-- claim:returnby#18 value:200 -->
14 confirmed dates too late, 9 too early. Refusals (items answered "to confirm", no date): 22 prompt only, 23 with
rules, none of them where the truth has a date. Every failed order of both arms (24 prompt only, 0 with rules) has a
five-stage trace in `evidence/returnby/eval-200-traces.json`. With the start-day rule broken on purpose the harness
reports 140 failed orders of 200. Details, slices, failure examples and retry cost: `test-report.md` (generated).
Wall-clock timings are printed by each run and not published, so the published files are byte-for-byte reproducible
(two `check.sh` runs leave them unchanged). The page's first screen shows these numerators and denominators from
`GET /returns/evaluation`, or "Pending evaluation" when the evidence file is missing.

What these numbers do **not** show: accuracy on real emails, real screenshots or real store pages (not measured:
none are available in this build), and whether people import a second order unprompted or see their refunds arrive
(not measured: needs real users; the product records `completion`, `next_use` with `prompted`/`unprompted`, and
user-confirmed `refund` metrics through `core.ledger.record_metric` for when it has them). The generator, the labeling spec and the product were written in the same build;
see `failures.md`.

## Files

`decisionkit/returnby/` (engine, parser, dates, policies, service, samples, cases, CLI), `site/returnby/`,
`skills/returnby/`, `eval/returnby/` (merchants, spec, gen, run, run_tests, check.sh), `tests/test_returnby_*.py`,
`evidence/returnby/`, and in this folder: `data-dictionary.md`, `versions.md`, `test-report.md`, `failures.md`,
`runbook.md`.
