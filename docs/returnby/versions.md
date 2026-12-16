# Return By: versions

| what | version | where |
|---|---|---|
| Rules | `returnby-rules-2026.12.13.2` | `decisionkit/returnby/engine.py` `RULE_VERSION`; every result carries it |
| Evaluation dataset | `returnby-eval-2026.12.13.2`, seed 20261213 | `eval/returnby/gen.py` `DATASET_VERSION`, `SEED` |
| Evaluation policy records | `returnby-eval-policies-2026.12.13` (13 records, 11 fictional merchants plus one with no record) | `eval/returnby/merchants.py` |
| Simulated model | `local-sim-model` `sim-1`, seed 7 | `decisionkit/core/simmodel.py` (shared) |
| Simulated text recognition | `decisionkit/core/simocr.py` (shared) | screenshots in samples and in the evaluation |
| Demo policy records | `decisionkit/shared/demo_policies.json` (shared), e.g. Harbor & Pine 2026-11-15 and 2026-01-10 | the page, CLI, Skill and tests |

## Policy versions in a result

The policy record used for an item is the version in force on the purchase date (`effective_from` <= order
date <= `effective_to`). Without an order date the purchase date is only known to lie in the 60 days before the
earliest delivery (`policies.ORDER_DATE_LOOKBACK_DAYS`): every version in force at some point of that span is a
candidate, the rules compute readings under each candidate version, the earliest date is used and the item is
never confirmed (`items[].policy_versions_considered`, readings labelled `version X: ...`; plan P6.4).
`items[].policy_version` and `data.policy.versions` name the version used. A `policy_version` hint that differs from
the version in force is reported, not used; a hint arrives only through a hand-off the user accepted (P2.6).

Policy records come from Store Policy Book at run time (`decisionkit.policybook.store.catalog(kit=...)`), so a
version published through `POST /policies/review` is visible to Return By without a restart.

When Store Policy Book publishes a new version (outbox event `policy.published` with `merchant_id`,
`version`, `previous_version`, `effective_from`, `changed_fields`), saved orders of that merchant are
re-evaluated: an order bought after `effective_from` moves to the new version and shows what changed and why;
an order bought before keeps its version, with a review line saying so (plan p.5, P5.7).

## Changing the rules

1. Change `engine.py` and bump `RULE_VERSION` (date-stamped).
2. Run `sh eval/returnby/check.sh`. The frozen dataset must regenerate byte for byte; if the generator changes,
   bump `DATASET_VERSION` and say why in this file.
3. Every fix adds a regression test (`tests/test_returnby_*.py`) or a generator template.

## History

- `returnby-rules-2026.12.13.2` (dataset `returnby-eval-2026.12.13.2`): audit fixes. A missing order date with a policy
  change in the 60 days before delivery gives readings under every candidate version and a conservative earliest date
  (P6.4); a delivery time converted without a ship-to region uses the earliest plausible US local date and is never
  confirmed (P6.5); a stated holiday extension with no order date is not confirmed; category words match whole words
  only ("sock" no longer matches "socket", "game" alone is no longer a toy); "ship it back" reads as the ship action;
  Return By reads runtime Policy Book versions. Two generator templates were added for the new cases
  (`mixed-oakhollow-version-no-order-date`, `mixed-maple-row-stamp-no-ship-to`), so the dataset version was bumped.

- `returnby-rules-2026.12.13`: first version. Seller notes on marketplace orders apply only to third-party items
  (found while building the evaluation's mixed class, before the first scored run). Final display guard added:
  a confirmed date or exclusion without a verified rule pauses the capability (`unknown_rule_as_deadline`).
