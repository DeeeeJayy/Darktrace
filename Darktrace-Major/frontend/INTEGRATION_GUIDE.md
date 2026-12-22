# DarkTrace frontend integration

The frontend reads registered sources, crawl jobs and normalized records from
the authenticated backend API. There is no browser-side crawler, generated
activity feed, or seeded crawler/threat display data.

## Run and verify

```bash
npm install
npm run dev
npm run build
npm test
npm run test:e2e
```

Requires Node 22.12 or newer. The backend must be running and the signed-in
user must have access to it. See the repository `README.md` for backend and
crawler configuration.

## Data flow

```text
backend /api/v1/sources
backend /api/v1/crawl-jobs
backend /api/v1/crawler/records
           ↓
src/api.js → src/context/CrawlerContext.jsx
           ├─ modules/CommandCenter
           ├─ modules/DarkWebCrawler
           └─ modules/ThreatIntelligence
```

Starting a crawl submits a manual job for an existing authorized source. The
backend runs the M2 crawler pipeline and stores its normalized records. The
frontend refreshes these API resources every five seconds and shows API errors
instead of filling the interface with example values.

Each crawl starts from the approved source URL and follows same-origin links
within that source's configured depth and page budget (maximum 5 levels and
500 pages per run). It does not enumerate Tor services or follow links to other
hosts. Every separately monitored service needs its own approved source record.
The pipeline extracts and normalizes content; it does not classify content as a
threat. Any keyword cues are low-confidence review hints.

## Main folders

```text
src/
  components/       app layout, reusable UI and visual effects
  context/          navigation and API-backed crawler state
  modules/
    CommandCenter/  actual backend job and collection status
    DarkWebCrawler/ registered sources and real crawl jobs
    ThreatIntelligence/ normalized crawler records
  pages/            page wrappers
```
