# Contributing

1. Create a focused branch and keep each change reviewable.
2. Add or update pytest coverage for matching and accounting behavior.
3. Run `python -m pytest` before opening a pull request.
4. Update docs when changing an assumption that affects fills or results.
5. If a change moves a published number, run `python scripts/regen_reports.py`
   and commit the updated `reports/` artifacts. CI regenerates them and runs
   `python scripts/check_reports.py`, which fails when a text artifact differs
   from what is committed (environment fields in each report's `code` block
   are excluded).
6. If the drift gate reports an intended number change, run
   `python scripts/check_metric_drift.py --accept "<why>"` and commit the
   updated `baseline/published_metrics.json` with the reports. The reason is
   recorded in the baseline history.

Do not include live-market credentials, brokerage access, or claims of
profitability based only on simulator results.
