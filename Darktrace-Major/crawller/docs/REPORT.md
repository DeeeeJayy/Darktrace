# M2 Pipeline Quality and Performance Report

> **Status:** Measurement template. Populate every result from a real run in the
> target environment. Do not copy historical baseline numbers as current results.

## 1. Environment

| Item | Measured / recorded value |
|---|---|
| Date and time (UTC) | TODO |
| Git commit | TODO |
| OS / version | TODO |
| CPU / cores | TODO |
| RAM | TODO |
| Python version | TODO |
| Dependency lock/version | TODO |
| Database / Redis configuration | TODO |
| Tor/proxy enabled | No by default; record approved test configuration if changed |

## 2. Commands and dataset

| Run | Command | Dataset / fixtures | Result file |
|---|---|---|---|
| Phase 3 extended benchmark | `python scripts/benchmark.py --items 1000 --json docs/phase3-benchmark.json` | Synthetic + frozen fixtures | TODO |
| Resource benchmark | `python scripts/benchmark_resources.py --items 1000 --json docs/phase4-benchmark.json` | Synthetic + frozen fixtures | TODO |
| Regression suite | `python -m pytest -q` | Unit + integration tests | TODO |
| Demo | `python scripts/demo.py` | Frozen local fixtures | TODO |

## 3. Pipeline quality results

| Metric | Measured value |
|---|---:|
| Crawl success rate | TODO |
| Throughput (records/second) | TODO |
| Average extraction latency (ms) | TODO |
| Average normalization latency (ms) | TODO |
| Average quality-stage latency (ms) | TODO |
| Average ingestion latency (ms) | TODO |
| Exact duplicate rate | TODO |
| Near-duplicate rate | TODO |
| Extraction accuracy on known-good samples | TODO |
| Source coverage | TODO |
| Failure rate | TODO |
| Completeness | TODO |
| CPU utilization / process CPU time | TODO |
| Peak memory (MB) | TODO |

## 4. Reliability tests

Record pass/fail and evidence for:
- degraded-source backoff;
- unavailable-source pause and scheduled re-probe;
- recovered-source cadence restoration;
- bounded crash/resume (maximum three attempts);
- dead-letter behavior after exhausted attempts;
- UTF-8 BOM and non-UTF-8 input handling;
- empty/partial pages and invalid/missing publication timestamps;
- JSON array detection;
- RSS/Atom/JSON full-runner feed branch;
- idempotent ingestion and frozen fixture integration.

## 5. Phase 3 QA and reviewer verdict

- Extraction-accuracy sample set and expected outputs:
- JSON-array and feed-format runner test:
- Health transition / re-probe test:
- Crash-resume retry / dead-letter test:
- QA reviewer:
- Reviewer verdict: **PENDING**
- Blocking defects:
- Follow-up actions:

## 6. Regression and reviewer verdict

- Test command:
- Passed:
- Failed:
- Skipped:
- Reviewer:
- Verdict: **PENDING**
- Blocking defects:
- Follow-up actions:

## 7. Phase 4 targeted fixes

List only defects observed in Phase 3, their root cause, the targeted fix, and the regression test added. Avoid broad rewrites.

## 8. Known limitations

See [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md). Add source-specific or deployment-specific limitations discovered during QA.

## 9. Final conclusion

**Do not mark this report complete until all TODO fields are replaced with measured
results or explicitly marked not measured with a reason.**
