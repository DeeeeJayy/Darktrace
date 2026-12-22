import { test, expect, mockBackend } from './helpers';

const source = {
  source_id: 'src-e2e',
  name: 'Authorized E2E source',
  source_type: 'forum',
  onion_addr: 'https://research.example.test',
  auth_ref: 'AUTH-E2E',
  status: 'active',
  health: { status: 'healthy' },
};

const record = {
  record_id: 'record-e2e',
  source: source.source_id,
  source_type: 'forum',
  title: 'Crawler output from backend',
  url: 'https://research.example.test/page',
  content: 'Normalized content returned by the real-crawler API.',
  collected_at: '2026-12-02T00:00:00Z',
};

test.describe('backend-backed crawler interface', () => {
  test('Command Center only renders actual source, job and record totals', async ({ page }) => {
    await mockBackend(page, {
      sources: [source],
      jobs: [{
        job_id: 'job-e2e',
        source_id: source.source_id,
        kind: 'manual',
        state: 'done',
        stats: { fetched: 1 },
        finished_at: '2026-12-02T00:00:00Z',
      }],
      records: [record],
    });
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Command Center', level: 1 })).toBeVisible();
    await expect(page.getByText('Active sources')).toBeVisible();
    await expect(page.getByText('Authorized E2E source')).toBeVisible();
    await expect(page.getByText('8 regions')).toHaveCount(0);
    await expect(page.getByText('Simulate activity')).toHaveCount(0);
  });

  test('Crawler tab queues a job for the selected registered source', async ({ page }) => {
    await mockBackend(page, { sources: [source] });
    await page.goto('/');
    await page.keyboard.press('2');
    await page.getByRole('button', { name: 'Start crawl' }).click();
    await expect(page.getByText('Authorized E2E source · queued')).toBeVisible();
  });

  test('Crawler tab registers an authorized HTTP(S) source through the backend', async ({ page }) => {
    await mockBackend(page);
    await page.goto('/');
    await page.keyboard.press('2');
    await page.getByRole('button', { name: 'Register authorized source' }).click();
    await page.getByLabel('Source name').fill('New permitted forum');
    await page.getByLabel('HTTP(S) URL').fill('https://forum.example.test');
    await page.getByLabel('Authorization reference').fill('AUTH-NEW');
    await page.getByRole('button', { name: 'Save authorized source' }).click();
    await expect(page.getByText('New permitted forum', { exact: true })).toBeVisible();
  });

  test('Crawler Records shows searchable normalized crawler output', async ({ page }) => {
    await mockBackend(page, { sources: [source], records: [record] });
    await page.goto('/');
    await page.keyboard.press('3');
    await expect(page.getByText(record.content)).toBeVisible();
    await page.getByRole('searchbox', { name: 'Search collected content' }).fill('not present');
    await expect(page.getByText('No records match this search.')).toBeVisible();
    await expect(page.getByText('No threats found')).toHaveCount(0);
  });

  test('command palette does not offer simulated crawler or threat actions', async ({ page }) => {
    await mockBackend(page);
    await page.goto('/');
    await page.keyboard.press('Control+k');
    await page.getByRole('textbox', { name: 'Command' }).fill('simulate');
    await expect(page.getByText('No matching commands')).toBeVisible();
  });

  test('number keys still switch tabs', async ({ page }) => {
    await mockBackend(page);
    await page.goto('/');
    await page.keyboard.press('2');
    await expect(page.getByRole('heading', { name: 'Authorized sources' })).toBeVisible();
    await page.keyboard.press('3');
    await expect(page.locator('h1[data-text="Collected Records"]')).toBeVisible();
  });
});
