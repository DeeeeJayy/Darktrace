# DarkTrace frontend

The application displays data from the authenticated backend; it does not
simulate crawler activity or generate sample threat records.

## Run

```bash
npm install
npm run dev
npm run build
npm test
npm run test:e2e
```

Requires Node 22.12 or newer. Run the backend first, have an administrator
provision your account, then sign in. Self-service registration is disabled. The Vite
development server proxies API requests to the local backend.

## Crawler data

- **Command Center:** source, job, fetched-record and failure totals from the
  backend.
- **Dark Web Crawler:** register an authorized HTTP(S) source, launch a manual
  crawl job, and view job status and pipeline metrics.
- **Crawler Records:** view and search normalized records accepted from the
  M2 crawler. It does not classify arbitrary collected content as a threat.

The interface refreshes backend sources, jobs and crawler records every five
seconds. API errors are shown in the relevant view. See
[`INTEGRATION_GUIDE.md`](./INTEGRATION_GUIDE.md) for the data flow.

The remaining canvas, rain and layout effects are decorative. They do not
represent network activity, crawler results, threat counts or infrastructure
telemetry.
