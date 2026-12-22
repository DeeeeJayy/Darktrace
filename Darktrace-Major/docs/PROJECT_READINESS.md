# CyArt DarkTrace project readiness

**Reference:** [CyArt DarkTrace MVP Architecture Blueprint](reference/CyArt_DarkTrace.pdf), version 1.0, September 2026.  
**Repository baseline:** Existing DarkTrace frontend, FastAPI development API, PostgreSQL/MongoDB stores, and M2 crawler.  
**Readiness:** Security and collection foundations have been implemented in this repository, but the project is not yet an MVP implementation of the blueprint. The new paths have not been validated against live PostgreSQL, MongoDB, or an object-lock-enabled S3-compatible store.

## Existing foundation

- React/Vite dashboard with login, command center, crawler operations, and threat views.
- FastAPI development API with JWT sessions, PostgreSQL-backed users/sources/jobs, MongoDB-backed alerts/threats/crawler records.
- Crawler with authorization-gated, same-origin link discovery bounded by per-source depth/page budgets; HTML/feed/JSON extraction, normalization, deduplication, retry/checkpoint behavior, and ingestion adapter.
- SQL schema/seed scripts, MongoDB models/seed data, tests, local crawler Docker Compose, and QA evidence.

## Requirements traceability

“Partial” means there is a useful building block but the blueprint acceptance criterion is not met. “Missing” means no implementation or acceptance evidence was found in this repository review. All proposed targets remain unverified until measured in a representative environment.

| Blueprint area | Current state | Readiness gap / next work |
| --- | --- | --- |
| FR-C1 controlled Tor/I2P egress | Partial | Linux local setup starts a localhost-only Tor SOCKS proxy and routes crawler HTTP(S) requests through it. Dedicated gateway pools, per-worker circuit isolation, I2P, and enforced network segmentation remain open. |
| FR-C2 source registry and authorization | Implemented foundation | Authorization records include legal basis, purpose, jurisdiction, validity, and retention. Two distinct supervisors/sysadmins approve; requester self-approval is rejected. Sources/jobs require current approved authorization. Verify against a deployed PostgreSQL instance and define jurisdiction policy. |
| FR-C3 scheduled/incremental crawl | Partial | Integrated jobs are persisted in PostgreSQL and claimed with `FOR UPDATE SKIP LOCKED`; the API lifespan worker renews a database lease, and expired worker leases become failed jobs with an explicit retry path. The worker still shares the API process, and durable per-page cursors and an operational schedule contract remain open. |
| FR-C4 source strategies | Partial | Bounded same-origin crawling is implemented; outbound `.onion` links from ingested records are surfaced as dashboard candidates, with a UI handoff to source registration. The backend still requires a current approved authorization before registration or crawling; candidates are never auto-crawled. Analysts can record and audit relevant, not relevant, or follow-up assessments for flagged records. Generic HTML, RSS, Atom, and JSON parsing exists. Directory-specific pagination and forum/marketplace-specific strategies remain incomplete. |
| FR-C5 fingerprinting/dedup | Partial / present | SHA-256 and SimHash stages exist; raw crawler response capture now runs before parsing when integrated. Acceptance still needs persistent dedup behavior against the target corpus. |
| FR-C6 priority queue, retries, DLQ | Partial | Celery retries and checkpoint/dead-letter support exist in `crawller/`; priority/maintenance policy and operator alerting are not integrated with the product API. |
| FR-C7 health/backoff | Partial | Source health counters and states exist; PDF metrics, scheduled probes, and automatic backoff need integration and acceptance evidence. |
| FR-C8 crawler isolation | Missing | Split crawler workers from core API/data stores; define egress-only network policy, no inbound access, no stored core credentials, and deployment checks. |
| FR-C9 provenance/evidence | Implemented foundation | Integrated crawler uploads original response bytes before parsing; backend checks current authorization, hashes content, applies S3 Object Lock COMPLIANCE retention, stores crawler/source/run metadata, and appends custody/audit events. Circuit ID is currently optional/empty; trusted time anchoring and end-to-end deployment verification remain. |
| FR-M1..M9 watchlists/matching | Missing | Build versioned watchlists, safe boolean/regex compiler, indicator detectors, fuzzy matching, custom indicators/expiry, suppression feedback, and audit history. |
| FR-N1..N4, N7, N9 analysis | Partial foundation | Integrated records carry low-confidence keyword review cues for selected abuse categories, with an audited analyst assessment field kept separate from machine output. This is not a threat classifier; multilingual language ID, entity extraction, explainable factor scores, and calibrated evaluation remain missing. No accuracy claim is established. |
| FR-A1..A6 alert lifecycle | Partial | Crawler review cues now create stable, low-severity, per-record dashboard alerts; analysts can acknowledge, resolve, or mark false positives, with status changes audited. The development API reports SIEM delivery as false unless a dispatcher actually delivers; external real-time/batch routing, correlation, suppression, escalation timers, and acceptance evidence remain open. |
| FR-W1..W3 investigation/actor graph | Partial / missing | SQL has case tables; the earlier incomplete API prototypes are archived. Working case/evidence workflows and Neo4j actor profiles with observed/derived/hypothesis labels are absent. |
| FR-R1..R3 reporting | Missing | Add investigation-ready PDF, JSON, and CSV exports with evidence references and explicit separation of model output from analyst conclusions. |
| FR-I1 SIEM/STIX/TAXII | Missing | The development API does not deliver to SIEM and no longer infers delivery from severity. Add authenticated, signed, retryable integrations and standards-compliant exports with audit records. |
| RBAC, MFA, audit | Partial | Public signup is disabled; a bootstrap CLI and sysadmin provisioning API exist. Active API routes enforce role checks for core mutations; audit rows are append-only and hash-chained, with a verifier that reports legacy unhashed coverage. MFA and six-role negative acceptance tests remain. |
| Storage architecture | Partial | PostgreSQL and MongoDB are used. Evidence storage now requires an S3-compatible Object Lock bucket; Elasticsearch/OpenSearch and Neo4j are not deployed or connected. |
| Deployment / operations | Partial | Local backend setup and crawler Compose stack exist separately. Compose for the integrated MVP, secrets/TLS, backup/restore drills, observability, SBOM/security scanning, and clean-room deployment evidence are missing. |
| NFRs and acceptance | Not measured | No valid evidence here for p95 search/alert/NLP latency, throughput target, 99.5% availability, RPO/RTO, multilingual macro-F1, or all 15 acceptance criteria. Do not infer these from synthetic crawler benchmarks or old QA notes. |

## Delivery sequence

Use the blueprint's 13-week plan as the outer schedule. Before feature work, complete the following dependency gates:

1. **Governance and scope gate:** provision the authorized source list; define source authorization records, retention/purpose policies, two-person approval, allowed jurisdictions, and vetted-user onboarding. No live source collection before this gate.
2. **Security foundation:** establish the segmented deployment topology, controlled egress gateway, secrets handling, consistent RBAC/MFA policy, append-only audit design, and test fixtures. Remove self-service signup for the MVP; seed/provision accounts administratively.
3. **Collection and evidence vertical slice:** link approved sources to crawl intents; keep crawler workers away from core databases; capture original bytes to an immutable evidence store before parsing; verify hash and custody metadata end to end.
4. **Processing and intelligence vertical slice:** normalization -> watchlists/detectors -> multilingual analysis -> explainable scoring -> analyst review -> alert lifecycle, with each machine result labelled as an inference.
5. **Investigation and dissemination:** cases, actor graph with confidence/type labels, timeline, report generation, redacted exports, SIEM/webhook and STIX/TAXII integrations.
6. **Acceptance and operations:** run negative RBAC/MFA/audit tests, benchmark against agreed datasets, complete backup/restore and evidence verification drills, and record evidence for each Chapter 33 acceptance criterion.

## First implementation backlog

1. Deploy and verify the authorization and evidence vertical slice with PostgreSQL, RustFS/S3 Object Lock, and the integrated crawler; exercise duplicate retries, expired/revoked authorization, hash verification, and retention.
2. Add MFA and complete the six-role route matrix; test that every mutation has the intended authorization and audit behavior.
3. Define domain/API contracts and migrations for watchlists, matches, alert lifecycle, actors, and reporting; the crawler-record review contract is now implemented against MongoDB.
4. Implement watchlists, multilingual analysis, explainable scores, and evaluation before presenting content as intelligence. The new analyst assessment controls are manual labels, not validated automated analysis.
5. Add deployable services and local Compose profiles for PostgreSQL, MongoDB (or a documented migration plan), Redis/Celery, search, graph, evidence storage, API, frontend, and isolated workers.
6. Add a requirement-to-test-to-evidence matrix for all MVP requirements; only mark a requirement complete when implementation and acceptance evidence exist.

## Local setup baseline

The existing root README covers the current development stack, not the complete blueprint deployment. The backend and crawler currently have separate environment/configuration and Compose paths. Keep credentials in ignored local environment files, use synthetic fixtures for development, and do not point the crawler at live sources without approved source records and the approved egress environment.

## Decision log to establish

- Which blueprint components are mandatory for this delivery versus a phased MVP cutline?
- Is MongoDB retained alongside PostgreSQL, or should alerts/threats migrate into the blueprint's transactional/search stores?
- Which OIDC/MFA provider, search cluster, graph store, and WORM object-store implementation are approved?
- What are the source authorization record schema, retention schedule, and two-person approval roles?
- Which dataset and environment will define proposed performance, availability, accuracy, RPO, and RTO targets?
