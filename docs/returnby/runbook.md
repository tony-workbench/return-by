# Return By runbook

## Operate

- Start: `python3 -m decisionkit serve` (page `/returnby/`, API under `/api/`). Data lives in `DK_HOME`.
- Health: `python3 skills/returnby/scripts/demo.py` exits 0 when the worked example gives ship by 2026-12-16,
  request by 2026-12-31 and a non-returnable coat. `python3 -m decisionkit.returnby demo` prints the same with a
  correction and its "what changed".
- Release check: `sh eval/returnby/check.sh` (dataset must regenerate identically, unit tests, the 200-email
  evaluation with its targets, and a sensitivity check that a broken rule is caught). Non-zero exit = do not release.
  Scratch files go to a private `mktemp -d` folder; the published files (`evidence/returnby/*`,
  `docs/returnby/test-report.md`) hold no timestamps or timings, so a second run leaves them byte-identical.
- Tests only: `python3 -m unittest discover -s tests -p 'test_returnby_*.py'`.
- Reminders are delivered by the shared reminder job (`core.reminders.deliver_due`). If a notification fails
  (`DK_NOTIFY_FAIL=1` simulates it), the reminder stays in the app as a to-do.

## Pause (kill switch)

```python
from decisionkit.core import controls
controls.switch_off(kit.db, "capability:returnby", "operator: reason")   # every Return By endpoint refuses
controls.switch_on(kit.db, "capability:returnby")                        # after a manual pause
controls.switch_off(kit.db, "source:policybook", "policy data unreliable")  # keep Return By up, stop using policies
```

Pausing never deletes data. With `source:policybook` off (or the policy lookup failing), Return By still saves
orders and accepts evidence; results are `incomplete`, items `to_confirm`, and no reminders are created.

## Stop conditions (automatic pause, plan p.12)

| condition | where it fires |
|---|---|
| `unknown_rule_as_deadline` | the final display guard (`service.display_guard`) finds an item about to be shown as a confirmed deadline (or a confirmed exclusion) without a single agreed reading, a final action and a verified policy or order-terms quote. The item is downgraded in that result and `capability:returnby` is paused. |

A share or result read across workspaces is refused with `PermissionError` (Return By checks the workspace on
every `result_id` it accepts); it is refused, not a pause.

## Resume

```python
controls.resume(kit.db, "capability:returnby", {
    "impact_review": "<which workspaces and results showed the item; list them from the audit entry>",
    "fix": "<the rule or data fix and its RULE_VERSION>",
    "independent_retest": "<sh eval/returnby/check.sh output, and the new regression test>",
    "user_correction": "<how affected people were told, or not_needed: reason>",
})
```

## Recover after a policy service outage

1. Restore the source: `controls.switch_on(kit.db, "source:policybook")`. Switching an "off" source back on emits
   `source.restored` with payload `{"source": "policybook"}` in the same transaction; Return By's handler
   `returnby.rematch_on_restore` re-checks incomplete saved orders when the outbox queue runs.
2. If the lookup recovered without the switch, emit the event with `controls.source_restored(kit.db, "policybook")`,
   or call `decisionkit.returnby.service.rematch(kit, workspace_id)`; people can also press **Re-check saved orders**
   on the page (`POST /returns/rematch`).
3. Saved `incomplete` orders are re-resolved; reminders are created once per item (dedup keys); repeated events
   do not create duplicates. Each rematched result shows what changed.

## When a merchant changes its policy

Store Policy Book emits `policy.published` when a reviewer publishes a version (`POST /policies/review`). Return By
reads the published versions at run time (`store.catalog(kit=...)`), so saved orders of that merchant are re-evaluated
against the new version; affected people see
what changed and why, and orders bought before the change keep their version (to-do `rbpolicy:`).

## Stop rules for operators

- Stop publishing numbers when `check.sh` fails or a published number is not in `evidence/returnby/claims.json`.
- Stop if any confirmed date is too late in the evaluation (target 0).
- Never present `conservative` or `to_confirm` as a confirmed deadline in any text, page or message.

## Paid features (plan p.6) and how to measure them

| candidate | state in this build | measure |
|---|---|---|
| Family sharing | a redacted list can be shared (`POST /returns/share`); shared household workspaces need shared account support in `core.accounts` (not in Return By's paths) | not measured: needs real households |
| Batch import | `POST /returns/batch` (up to 20 orders, one saved result each, no duplicate reminders) | `next_use` metric: a second order saved by the same workspace, with `prompted` / `unprompted` (the page sets `prompted` only when opened from a reminder or to-do) |
| Refund follow-up | refund stages per item, fees, unexplained differences become a follow-up list | `refund` metric, counted only when the person confirms the money arrived |

The two validation signals (a second order imported unprompted; the share of returns whose refund actually
arrives) need real users and are **not measured** here; the product records `next_use` and `refund` for when
it has them.
