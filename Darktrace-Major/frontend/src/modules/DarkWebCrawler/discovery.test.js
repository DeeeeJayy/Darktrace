import { describe, expect, it } from 'vitest';
import { getOnionCandidates, getReviewQueue } from './discovery';

describe('crawler discovery dashboard data', () => {
  it('collects deduplicated external onion URLs without treating them as crawl jobs', () => {
    const candidates = getOnionCandidates([{
      record_id: 'rec-1',
      source: 'directory',
      url: 'https://directory.example/list',
      links: [
        'http://examplehiddenservice.onion/forum',
        'http://examplehiddenservice.onion/forum#top',
        '/same-site-page',
        'javascript:alert(1)',
      ],
    }]);
    expect(candidates).toHaveLength(1);
    expect(candidates[0].host).toBe('examplehiddenservice.onion');
    expect(candidates[0].recordId).toBe('rec-1');
  });

  it('keeps only records with low-confidence review cues in the review queue', () => {
    const queue = getReviewQueue([
      { record_id: 'review', extra: { review_signals: [{ category: 'credential_exposure' }] } },
      { record_id: 'clear', extra: {} },
    ]);
    expect(queue.map((record) => record.record_id)).toEqual(['review']);
  });

});
