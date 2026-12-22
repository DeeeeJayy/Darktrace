"""Run the pipeline benchmark and report measured process CPU/RSS usage.

Peak RSS is reported using the platform's resource module. On platforms where
resource is unavailable, the script reports memory as unavailable rather than
inventing a value.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.benchmark import _format_report, _quiet_logging, run_benchmark  # noqa: E402


def _peak_rss_mb() -> float | None:
    try:
        import resource
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports bytes; Linux reports KiB.
        return round(value / (1024 * 1024 if sys.platform == "darwin" else 1024), 2)
    except (ImportError, AttributeError, OSError):
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark throughput, latency and resources.")
    parser.add_argument("--items", type=int, default=1000)
    parser.add_argument("--json", dest="json_path", default="benchmark-resources.json")
    args = parser.parse_args()
    if args.items < 1:
        parser.error("--items must be >= 1")

    _quiet_logging()
    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    metrics = run_benchmark(args.items)
    wall_seconds = time.perf_counter() - wall_start
    cpu_seconds = time.process_time() - cpu_start

    peak_rss = _peak_rss_mb()
    report = {
        **metrics,
        "process_cpu_seconds": round(cpu_seconds, 4),
        "benchmark_wall_seconds": round(wall_seconds, 4),
        "process_cpu_percent_one_core": round(
            (cpu_seconds / wall_seconds) * 100.0, 2
        ) if wall_seconds > 0 else 0.0,
        "peak_rss_mb": peak_rss,
        "resource_note": (
            "Peak resident memory measured by resource.getrusage."
            if peak_rss is not None
            else "Peak resident memory unavailable on this platform."
        ),
    }
    print(_format_report(metrics))
    print(f"process_cpu_seconds: {report['process_cpu_seconds']}")
    print(f"process_cpu_percent_one_core: {report['process_cpu_percent_one_core']}")
    print(f"peak_rss_mb: {report['peak_rss_mb']}")
    Path(args.json_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"JSON report written to: {args.json_path}")


if __name__ == "__main__":
    main()
