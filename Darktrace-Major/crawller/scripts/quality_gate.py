"""Compare measured benchmark JSON against reviewer-approved quality thresholds."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def evaluate(metrics: dict, thresholds: dict) -> list[str]:
    """Return human-readable threshold violations."""
    checks = (
        ("min_success_rate", "success_rate", "min"),
        ("min_completeness", "completeness", "min"),
        ("max_dedup_rate", "dedup_rate", "max"),
        ("min_throughput_records_per_second", "throughput", "min"),
    )
    failures: list[str] = []
    configured = 0
    for threshold_key, metric_key, direction in checks:
        threshold = thresholds.get(threshold_key)
        if threshold is None:
            continue
        configured += 1
        if metric_key not in metrics:
            failures.append(f"Missing measured metric: {metric_key}")
            continue
        measured = float(metrics[metric_key])
        target = float(threshold)
        passed = measured >= target if direction == "min" else measured <= target
        if not passed:
            failures.append(
                f"{metric_key}={measured} violates {threshold_key}={target}"
            )
    if configured == 0:
        failures.append(
            "No thresholds configured. Copy config/quality_thresholds.example.json "
            "and enter reviewer-approved values."
        )
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metrics", required=True, help="Benchmark JSON output")
    parser.add_argument(
        "--thresholds", default="config/quality_thresholds.json",
        help="Reviewer-approved threshold JSON",
    )
    args = parser.parse_args()
    metrics = json.loads(Path(args.metrics).read_text(encoding="utf-8"))
    thresholds = json.loads(Path(args.thresholds).read_text(encoding="utf-8"))
    failures = evaluate(metrics, thresholds)
    if failures:
        print("QUALITY GATE: FAIL")
        for failure in failures:
            print(f"- {failure}")
        return 1
    print("QUALITY GATE: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
