import { test as base, expect } from '@playwright/test';

// Every test starts with the boot screen skipped and fails on console errors, page errors or any request that leaves localhost.
export const test = base.extend({
  // console errors a test expects (matched as substrings), e.g. an effect complaining when a browser API is blocked on purpose
  allowErrors: [[], { option: true }],
  page: async ({ page, baseURL, allowErrors }, use) => {
    const problems = [];
    page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error') problems.push(`console.error: ${m.text()}`); });
    page.on('response', (r) => { if (r.status() >= 400) problems.push(`http ${r.status()}: ${r.url()}`); });
    page.on('request', (r) => { if (!r.url().startsWith(baseURL) && !r.url().startsWith('data:') && !r.url().startsWith('blob:')) problems.push(`external request: ${r.url()}`); });
    await page.addInitScript(() => {
      try {
        sessionStorage.setItem('dt-booted', '1');
      } catch { /* ignore */ }
    });
    await use(page);
    expect(problems.filter((p) => !allowErrors.some((a) => p.includes(a))), 'errors or external requests during the test').toEqual([]);
  },
});
export { expect };

export async function mockBackend(page, { sources = [], jobs = [], records = [] } = {}) {
  const savedSources = [...sources];
  const savedJobs = [...jobs];
  await page.route('**/api/v1/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === 'GET' && url.pathname === '/api/v1/auth/me') {
      return route.fulfill({ json: { username: 'e2e-analyst', role: 'analyst', status: 'active' } });
    }
    if (request.method() === 'GET' && url.pathname === '/api/v1/sources') {
      return route.fulfill({ json: savedSources });
    }
    if (request.method() === 'GET' && url.pathname === '/api/v1/crawl-jobs') {
      return route.fulfill({ json: savedJobs });
    }
    if (request.method() === 'GET' && url.pathname === '/api/v1/crawler/records') {
      return route.fulfill({ json: { records, total: records.length } });
    }
    if (request.method() === 'POST' && url.pathname === '/api/v1/sources') {
      const payload = request.postDataJSON();
      const created = {
        ...payload,
        source_id: `src-e2e-${savedSources.length + 1}`,
        status: 'active',
        health: {},
      };
      savedSources.push(created);
      return route.fulfill({ status: 201, json: created });
    }
    if (request.method() === 'POST' && url.pathname === '/api/v1/crawl-jobs') {
      const payload = request.postDataJSON();
      const job = {
        job_id: `job-e2e-${savedJobs.length + 1}`,
        ...payload,
        state: 'queued',
        stats: {},
      };
      savedJobs.unshift(job);
      return route.fulfill({ status: 201, json: job });
    }
    return route.fulfill({ status: 404, json: { detail: 'Not found' } });
  });
}
