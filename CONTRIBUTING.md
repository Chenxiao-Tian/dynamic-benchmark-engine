# Contributing

Start with Python 3.12 and GNU Make. Run `make setup`, `make lint test` and `make acceptance`. For browser and database checks see [README](README.md). Use synthetic fixtures only.

- Keep the detector, reference engine and candidate implementations independent. Add a failing regression test before fixing a behavioral issue.
- Track every eligible target, including missed triggers and stale windows. Record the exact cause of a gap. Use paired witnesses for defect comparisons.
- Do not overwrite released evidence. Save new experimental runs in a fresh directory and explain data, budgets, versions and assumptions.
- Reference the [contracts](engineering/CONTRACT.md) and update the [requirements matrix](engineering/TRACEABILITY.md) for any changed behavior.
- For a release, regenerate the tracked SHA-256 file list after staging the intended files. Verify a fresh checkout and record the scope of any missing tests.

Submit contributions under the [MIT license](LICENSE). Refer to [SECURITY.md](SECURITY.md) before reporting sensitive issues.
