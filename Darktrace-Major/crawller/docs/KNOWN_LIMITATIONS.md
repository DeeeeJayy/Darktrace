# Known Limitations

This document records limitations that must be considered during review and final
handoff. Update it when a limitation is fixed and retain evidence in the test or
benchmark report.

## Runtime and integration
- Live Tor routing is disabled by default. It must only be enabled for explicitly
  authorized sources and a project-approved proxy configuration.
- End-to-end backend behavior depends on the deployed backend contract and service
  availability; local tests use frozen fixtures and/or the mock sink.
- Queue durability and crash recovery depend on the configured Redis/Celery and
  SQLite checkpoint deployment. Validate restart behavior in the target environment.

## Quality and extraction
- Extraction accuracy is measured only against the available frozen fixtures and
  approved known-good samples; it does not establish accuracy for every source.
- Near-duplicate detection uses the frozen SimHash-64 threshold and may produce
  false positives or false negatives on content outside the evaluation corpus.
- Empty, partial, malformed, and unusual-encoding documents are handled defensively,
  but source-specific parser coverage remains finite.

## Performance
- Benchmark values are environment-dependent. Record the hardware, Python version,
  item count, command, and measured output for every reported result.
- Resource measurements are platform-dependent. If peak RSS is unavailable, report
  it as unavailable rather than estimating it.

## Operational controls
- Health probes indicate endpoint reachability, not authorization or content quality.
- A recovered health state does not itself grant crawl authorization.
- Dead-lettered jobs require operator review; do not silently requeue them.
