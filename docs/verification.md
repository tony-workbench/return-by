# Plan verification

One row per plan item in `docs/checklist.md` (52 items: page 6, Return By, and the shared pages 1, 2 and 8 to 13), each checked against the code in this repository.
Statuses:

- **Met**: built, and checked here by reading the code and running the tests or commands named in the row.
- **Simulated**: built and tested against a local stand-in, because the real service needs a key, an account, network
  access, real people or real stores.
- **Not doable here**: the part that is left needs something this environment cannot provide (the reason is given).
- **In another repository**: the item belongs to another of the five tools and is checked in that tool's repository;
  the row says which and how this repository handles its side.
- **Gap**: not met by the current code; the row says what is missing.

Date checked: 2026-12-14.

The plan's numbers are targets, not results. Every measured number below is copied from `evidence/returnby/claims.json` (and the evidence file it points to); where a measured result falls short of a plan target, the row says so.

How it was checked: `./verify.sh` on a fresh copy of this repository (six steps: 184 tests, `eval/returnby/check.sh` rerun with the result compared byte for byte against the committed evidence, `python3 -m decisionkit validate` (76 claims, 5 evidence files, 3 marked doc lines in `docs/returnby/*.md`, 4 markers in `README.md`), the demo, the drills that apply, and an English-only scan), on Python 3.13 and on Python 3.9. Pages in a browser: `scripts/screens.py` opens all 7 pages of this repository at a 1440 x 900 page with the rules listed in the README; the cloud dry run (`tests/mac_dry_run.py`, see `evidence/mac-dry-run.json`) runs `run_on_mac.sh` against a stand-in browser and puts back every kind of fault the earlier real-browser rounds found. Real Chrome on the Mac (round 5, 2026-12-14) passed for this repository: every page, with each screenshot looked at; the repository was made public after it. The fixes since then (price table, simulated parts named per tool) were checked by the cloud dry run and go to the next Mac round.

Page 6 rows are carried over from the five-tool repository, where they were checked on the same code; their tests are in this repository and run in step 1.

**Counts: Met 36, Simulated 12, Not doable here 2, In another repository 2, Gap 0.**

## Page 1 · Portfolio

| ID | Status | Where built | How checked |
|---|---|---|---|
| P1.1 | Met | `decisionkit/returnby/` (`service.py`, `cli.py`, `__main__.py`), page `site/returnby/`, `skills/returnby/SKILL.md`; the other four tools are their own repositories | `python3 -m decisionkit.returnby demo` exits 0 and `test_returnby_service` passes (step 1 of `./verify.sh`); the four other tools are checked in their repositories. |
| P1.2 | Met | `decisionkit/cases.py:case_a`; `core/dossier.py` hand-offs; `core/handoff_file.py`; committed files in `handoffs/`; `site/dossier/` download and open | The five-tool path runs across five repositories through hand-off files: `test_integration.LinkedCases.test_case_a_five_handoffs` checks the part this tool does, that its written files equal the committed ones and that the files it reads are taken; `test_handoff_file` checks export, import, digest and the second yes. |
| P1.3 | Met | Case A step 04 in `decisionkit/cases.py` | `python3 -m decisionkit.cases` prints step 04; the other steps run in their own repositories from the committed hand-off files. |
| P1.4 | Met | Return By: items with action, date and certainty, reminders and refund proof | `test_returnby_service` passes. |
| P1.5 | Met | `site/assets/app.js` (`PRODUCTS`, `header()`), called by every page | Every page script calls `header(...)`; the header names this tool and links the other four to their repositories. |
| P1.6 | Met | This repository holds only Return By plus the shared `core/` and `shared/` packages | `./verify.sh` passes on a fresh copy with no other tool present; `python3 -m decisionkit.returnby demo` exits 0. |
| P1.7 | Met | Footer and `site/status.html` list simulated parts; `decisionkit/validate.py` ties claims to evidence | `test_server` passes; every evidence file names its simulated model and sample source; `python3 -m decisionkit validate` passes. |

## Page 2 · User experience

| ID | Status | Where built | How checked |
|---|---|---|---|
| P2.1 | Met | `site/index.html` ("What do you have?", Take a photo, Choose a file, Paste text), `server.py`, `router.py` | `test_core.Routing` passes; recognition is the simulated `simocr`; input for another tool is routed to that tool's repository (`installed: false`). |
| P2.2 | Met | `core/accounts.py`, `POST /session/open`, `/session/trial` | `test_platform_accounts.DeviceSyncHttp` and `test_core.Workspaces` pass; an anonymous call returns the full result and asks for sign-in only to save. |
| P2.3 | Met | `router.py` and the page hand-off through `sessionStorage` | `test_core.Routing` passes; a route to a tool that is not installed returns its repository address. |
| P2.4 | Met | `site/index.html` ("To handle today", "Already handled"), `core/reminders.py` | `test_core.Jobs` and `test_returnby_service` pass. |
| P2.5 | Met | `core/dossier.py`, `site/dossier/` (attach a saved result, download and open hand-off files) | `test_core.Handoffs` and `test_handoff_file.RoundTrip` pass. |
| P2.6 | Met | `core/dossier.py` (`HANDOFF_FIELDS`, propose, accept), `core/handoff_file.py` (import asks again) | `test_core.Handoffs` and `test_handoff_file.Import` pass: only listed fields, only after yes, declined files pass nothing, changed files refused. |
| P2.7 | Met | `site/assets/app.css` (mobile first, wider grids from 900 px), exports of the tool's results | `scripts/screens.py` rules and `tests/test_screens_layout.py`; the cloud dry run checks every page at 1440 x 900 with a stand-in browser. |
| P2.8 | Met | Badges carry text (`app.js` `badge()`), `:focus-visible`, skip link, `.sr-file` inputs | `tests/test_site_style.py` passes. |
| P2.9 | Met | `site/assets/app.js` `drafts`, bound on home and the tool's page | `tests/test_site_style.py` passes; the error text says the draft is kept. |
| P2.10 | Met | `core/kit.py:Toolkit.correct`; change list on the tool's page | `test_returnby_service` correction tests pass. |

## Page 6 · Return By

| ID | Status | Where built | How checked |
|---|---|---|---|
| P6.1 | Met | `returnby/parse.py` (item lines), `engine.decide_item`, `service.h_refund`, `site/returnby/` | Return By sample over HTTP returns three item lines with per-item action, date and certainty; `test_returnby_service.Refunds` OK. |
| P6.2 | Met | `returnby/samples.py`, `engine.py`, `dates.add_days` | HTTP sample: headphones ship by 2026-12-16, shoes request by 2026-12-31, coat excluded; `test_returnby_engine.Decisions.test_p62_headphones_shoes_coat` OK. |
| P6.3 | Simulated | `parse.read_source`/`parse_order` (paste, .eml, screenshot), seller, region, channel, dates, packages; reminder keys `rb:{order}:{line}` | `test_returnby_engine.Parsing`, `test_returnby_service.test_split_packages_linked_without_duplicate_reminders` OK. Screenshots use simulated recognition; a real forwarding inbox needs a mail account. |
| P6.4 | Met | `returnby/policies.pick`, `engine.decide_item` (exceptions, membership, holiday, stacking only when stated, order terms side by side; no order date across a policy change gives readings under each version, earliest, conservative) | `test_returnby_fixes.MissingOrderDateAndPolicyChange`, `test_returnby_service.HolidayAndMembership`, `test_returnby_engine.test_order_terms_conflict_side_by_side` OK. |
| P6.5 | Met | `engine.py` readings over unstated parameters, `check_date`; `dates.py` business days and time zones; no ship-to address uses the earliest plausible local date, conservative | `test_returnby_fixes.GuessedTimeZone`, `test_returnby_engine.test_missing_delivery_gives_check_date_not_default` OK. |
| P6.6 | Met | `engine.DEFAULT_DAYS_BEFORE=3`, ship buffer estimate, `service._schedule` (merchant link), `h_reminders`, return code and tracking in `h_refund`; nothing submitted | `test_returnby_service.test_reminders_default_three_days_and_no_duplicates`, `test_returnby_engine.test_deliver_action_lists_buffer`, `test_reminder_days_before_default_and_change` OK. |
| P6.7 | Met | `service.h_refund` (stages, per-item amounts and fees, follow-up list, closes reminder) | `test_returnby_service.Refunds.test_refund_tracking_and_metric_only_when_confirmed` OK. |
| P6.8 | Met | `service.what_changed`, `_revoke_order`, `core/reminders.deliver_due` (failure stays in app), `display_guard` | `test_returnby_service.Corrections`, `test_failed_notification_stays_in_app`, `test_conservative_reminder_labeled`, `DisplayGuard` OK. |
| P6.9 | Not doable here | Family sharing through households (`core/household.py`, `site/household/`), batch import (`/returns/batch` with page UI), refund follow-up; `next_use` (with `prompted`) and confirmed-refund metrics | `test_platform_accounts.Households`, `test_returnby_service.BatchImport`, `test_returnby_fixes.Metrics` OK. Measuring unprompted second imports and refunds that arrive needs real users; the metrics are recorded, not measured. Payment is not taken. |

## Page 8 · Linked cases

| ID | Status | Where built | How checked |
|---|---|---|---|
| P8.1 | Met | `decisionkit/cases.py:case_a`, `handoffs/` | `python3 -m decisionkit.cases`: step 04 request by 2026-12-19, reminder on; reads the Store Policy Book file and writes the file for Recall Check; `test_integration.LinkedCases.test_case_a_five_handoffs` passes. The other steps run in their repositories from the same committed files. The model and text recognition are stand-ins inside a fictional case. |
| P8.2 | In another repository | Fine Print (https://github.com/tony-workbench/fine-print) | Case B is a contract on its own; `python3 -m decisionkit.cases` reports it as not this tool's part, with that reason. |
| P8.3 | Met | `returnby/cases.py:interruption`, `core/controls.switch_on`, `returnby/service.on_source_restored` | `test_returnby_outage.Interruption`, `test_returnby_fixes.RestoredEventName` and `test_integration.LinkedCases.test_interruption` pass: one reminder after recovery, a second rematch changes nothing. Recall Check is its own repository, so its remedy cannot change these reminders. |

## Page 9 · Engineering

| ID | Status | Where built | How checked |
|---|---|---|---|
| P9.1 | Met | `core/kit.py` (Toolkit, Product, Endpoint), `decisionkit/returnby/`, shared `core/`, outbox worker in `server.py`, `core/db.py` | `docs/architecture.md` read against the code; `test_core` passes. |
| P9.2 | Met | `Toolkit.call` gateway, `server.py`, `chat.py`, `sdk.py`, `skills/returnby/scripts/_client.py` | `test_core.Workspaces` and `test_server` pass. |
| P9.3 | Met | `POST /returns/resolve` in `decisionkit/returnby/service.py`; the other four interfaces are in their repositories | `test_server` and `test_returnby_service` pass. |
| P9.4 | Met | `core/envelope.py` | `test_core.Envelope` passes. |
| P9.5 | Met | `Toolkit.correct`, `reminders.revoke_for_result`, `on_superseded` handlers | `test_returnby_service` passes. |
| P9.6 | Simulated | `core/db.py` (SQLite for PostgreSQL), `core/blobs.py` (folder for object storage), `core/outbox.py` | `test_core.Jobs` and `test_core.ChatAndSdk` pass. PostgreSQL and a real object store are not used (standard library only). |
| P9.7 | Met | `core/ledger.py` (`record_cost`, `cost_report`); `GET /costs`, `/usage`, `ops costs` | `test_platform_ops.CostsAndMetrics` passes. Unit prices are placeholders for the simulated stand-ins. |

## Page 10 · Quality and evaluation

| ID | Status | Where built | How checked |
|---|---|---|---|
| P10.1 | Simulated | `eval/returnby/`, `evidence/returnby/` (each batch names sample source, dataset version and denominator) | `sh eval/returnby/check.sh` reruns byte for byte (step 2 of `./verify.sh`). Measured on synthetic data with the simulated model: 200 of 200 whole orders right, dates confirmed too late 0 and too early 0. |
| P10.2 | Simulated | Two arms on the same inputs and seeded simulated model | `evidence/returnby/eval-200.json`: prompt only 176 vs 200 of 200 whole orders. The prompt-only arm is a simulated error rate, not a real model. |
| P10.3 | Simulated | Rule and dataset versions per batch; truth specs apart from the product code (`eval/returnby/`); pending-evaluation text on the tool's page | `test_returnby_eval` passes. Truth labels are written apart from the product but by the same builder (an independent labeller needs real people). |
| P10.4 | Simulated | Five-stage traces in the tool's comparison evidence; injected faults | `test_returnby_eval` passes. The model is simulated. |

## Page 11 · Business

| ID | Status | Where built | How checked |
|---|---|---|---|
| P11.1 | Simulated | `core/ledger.py` (`PRICE_PLANS`, `meter`, `quota`), `GET /usage`, `site/help.html` | `test_platform_ops.CostsAndMetrics` passes; failures and replays are not billed. No payment is taken. |
| P11.2 | Met | Sample on the home page (Return By's sample button) and anonymous calls | `test_server` passes; an anonymous call returns the full result with an invitation to save. |
| P11.3 | Simulated | No-key examples: `skills/returnby/`, `python3 -m decisionkit.returnby demo` | `test_returnby_service` passes. Real customer orders and review time need real customers and people. |
| P11.4 | Simulated | `ledger.record_metric`, `metrics_report` at `GET /metrics` and `ops metrics` | `test_returnby_fixes.Metrics` and `test_core.Money` pass. Payments are sandbox only. |
| P11.5 | Simulated | `ledger.contribution`, `contribution_report` at `GET /metrics` | `test_core.Money.test_contribution_formula` passes. Revenue is sandbox only. |

## Page 12 · Delivery route

| ID | Status | Where built | How checked |
|---|---|---|---|
| P12.1 | Not doable here | A: anonymous trial, workspaces, evidence, `/me/delete`, outbox retry, correct and recompute, `samples_only`; B: `decisionkit/returnby/` with its coverage limits; C: `decisionkit/cases.py`; E: `site/help.html`, `/support`, `site/status.html` | `test_platform_ops.SamplesOnlyAndJobs` and `test_server` pass. D (an outside pilot) and E's blind tests need outside people. |
| P12.2 | Met | `decisionkit/drills.py`, `core/lifecycle.py` | `python3 -m decisionkit.drills` runs the drills that apply here: stale source and user exit (concurrent approval is Haggle's); `test_integration.Drills` and `test_platform_ops.RestoreWithTombstones` pass. |
| P12.3 | Met | Delivery pack `docs/returnby/`, `skills/returnby/`, `decisionkit/validate.py`, `README.md` with claim markers | `python3 -m decisionkit validate` returns PASS (76 claims, 5 evidence files, 3 marked doc lines in `docs/returnby/*.md`, 4 markers in `README.md`); `test_integration.Validator` passes. |
| P12.4 | Met | `core/controls.py` (`STOP_CONDITIONS`, `stop`, `resume`), `Toolkit._guard_egress` | `test_core.Controls`, `test_platform_accounts.CrossAccountEgress` and `test_returnby_service` pass. |

## Page 13 · Sources and limits

| ID | Status | Where built | How checked |
|---|---|---|---|
| P13.1 | Simulated | `core/integrations.py` (off by default, consent per request) | `test_platform_ops.Integrations` passes. All are local stand-ins. |
| P13.2 | In another repository | Recall Check (official recall sources) and Store Policy Book (schema.org) | Official sources and the policy schema are used by those two tools; checked in their repositories. |
| P13.3 | Simulated | US-only region and holidays; `site/help.html`; `chat.py`; `decisionkit/agentverse.py` (offline manifest, not registered) | `test_platform_ops.AgentAdapter` and `test_core.ChatAndSdk` pass. Registering on an agent network needs an account. |

## Extras beyond the plan

| Extra | Where |
|---|---|
| Households with owner, member and viewer roles, invite codes, per-result or per-product sharing, shared to-dos | `decisionkit/core/household.py`, `core/accounts.py` (`ROLE_CAN`), `site/household/`, `tests/test_platform_accounts.py` |
| Device trial workspaces kept apart and merged only on a yes | `core/accounts.py`, `POST /session/trial`, `tests/test_platform_accounts.py` |
| Cross-account egress guard as a second check before any row leaves | `core/kit.py:_guard_egress`, `tests/test_platform_accounts.py` (`CrossAccountEgress`) |
| Metrics, usage and cost endpoints | `decisionkit/server.py` (`GET /metrics`, `/usage`, `/costs`), `core/ledger.py` |
| Backup and restore with a tombstone log (restore refuses a home without the log) | `decisionkit/core/lifecycle.py`, `ops backup` / `ops restore`, `tests/test_platform_ops.py` (`RestoreWithTombstones`) |
| Operator commands: status, jobs, retry, costs, metrics, off, on, resume, samples-only mode | `decisionkit/__main__.py` (`_ops`), `docs/runbook.md` |
| Support requests kept per workspace | `decisionkit/server.py` (`/support`), `tests/test_server.py` |
| Return By mutation check (broken start-day rule must fail the harness) | `evidence/returnby/mutation-check.json`, `tests/test_returnby_eval.py` |
| Offline agent manifest and chat-protocol adapter | `decisionkit/agentverse.py`, `GET /agent/manifest`, `POST /agent/chat` |
| Python SDK and structured chat messages on the same gateway | `decisionkit/sdk.py`, `decisionkit/chat.py` |
| Hand-off files between the five repositories, with digest check and a second yes | `decisionkit/core/handoff_file.py`, `GET /links/<id>/export`, `POST /handoffs/import`, `site/dossier/`, `handoffs/`, `tests/test_handoff_file.py` |
