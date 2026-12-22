# Validation Notes for the Remaining Phases

## Static validation performed during packaging
- Python source compilation (`compileall`) completed successfully.
- Checkpoint retry behavior was exercised directly: attempt counters advanced
  1 → 2 → 3, the next resume request was classified as `dead_letter`, and the
  dead-letter listing returned the record.

## Full automated test suite
The full `pytest` suite could not be executed in the packaging environment because
several project dependencies were not installed there (including `structlog`,
`psycopg2-binary`, `trafilatura`, `dateparser`, `tenacity`, `celery`, `redis`,
`simhash`, and `respx`). This is an environment limitation, not a passing test
result.

Run in the project environment after installing `requirements.txt`:

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

Then run the local demo and benchmarks:

```bash
python scripts/demo.py
python scripts/benchmark.py --items 1000 --json docs/phase3-benchmark.json
python scripts/benchmark_resources.py --items 1000 --json docs/phase4-benchmark.json
```

Create `config/quality_thresholds.json` from
`config/quality_thresholds.example.json`, fill in thresholds approved by the
reviewer, and run:

```bash
python scripts/quality_gate.py --metrics docs/phase4-benchmark.json --thresholds config/quality_thresholds.json
```

## Results that must be completed by the project team
- Real benchmark values in `docs/REPORT.md`.
- Extraction-accuracy review against the agreed known-good sample set.
- QA reviewer name and verdict.
- Final benchmark on the actual demo dataset and target deployment environment.
- Any deployment-specific limitations and fixes.


## Merge notes for combined package
- Production ZIP used as the base to preserve its hardened crawler engine, redirect controls, CI configuration, and production-oriented defaults.
- Phase 3–5 documentation, resource benchmark, quality gate, and regression test additions were merged from the crawler ZIP.
- Checkpoint bounded-attempt/dead-letter functions were merged into the base checkpoint store.
- Normalization now removes a decoded UTF-8 BOM before text normalization.
- This package has not been fully executed in the packaging environment; run the complete suite and benchmarks locally and fill in measured report values.
