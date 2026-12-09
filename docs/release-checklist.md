# Release checklist

- [ ] Run `python -m pytest` on Python 3.11 and 3.12.
- [ ] Run the three quickstart/comparison examples from a clean editable
  install; install optional extras only for the features being exercised.
- [ ] Run `python scripts/regen_reports.py` and `python scripts/check_reports.py`;
  the committed reports must match the regenerated artifacts.
- [ ] Run `python scripts/check_metric_drift.py`; accept an intended number
  change with `--accept "<reason>"` and commit the baseline update.
- [ ] Review synthetic report assumptions and confirm no profitability claim
  is made.
- [ ] Confirm generated results use fixed seeds and include fee/latency
  configuration.
- [ ] Review any real-data schema, source license, timezone, and venue rules
  before publishing a dataset-specific experiment.
- [ ] Inspect Git diff and ensure no credentials or private market data are
  included.
