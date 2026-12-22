import { useMemo, useState } from 'react';
import { useCrawlerData } from '../../context/CrawlerContext';
import '../DarkWebCrawler/crawler-ops.css';

const COMMON_WORDS = new Set('about after again against also among and are because been before being between both but can could did does for from further had has have having her here hers herself him himself his how into itself its itself may might more most must not off once only other our ours out over own same she should some such than that the their theirs them themselves then there these they this those through too under until very was were what when where which while who whom why will with would you your'.split(' '));

export const DEMO_RECORDS = [
  {
    record_id: 'demo-record-001', source: 'demo-forum', source_type: 'forum',
    url: 'https://sample-forum.invalid/threads/community-update',
    title: 'Community board maintenance update', language: 'en',
    collected_at: '2026-12-15T14:20:00Z',
    content: 'This fictional community forum is announcing scheduled maintenance for its discussion board. Members can read the service status page and subscribe to updates. The sample includes a few links to demonstrate extracted page metadata.',
    links: ['https://sample-forum.invalid/status', 'https://sample-forum.invalid/updates'], tags: ['maintenance', 'community'], extra: {},
  },
  {
    record_id: 'demo-record-002', source: 'demo-paste', source_type: 'paste',
    url: 'https://sample-paste.invalid/posts/review-cue-example',
    title: 'Synthetic analyst-review cue example', language: 'en',
    collected_at: '2026-12-15T13:05:00Z',
    content: 'This synthetic training page contains the phrase password dump so reviewers can see how a low-confidence keyword cue appears in the interface. It contains no real credentials, people, or incident details. The phrase is not evidence that the page or its publisher is engaged in wrongdoing.',
    links: [], tags: ['training'],
    extra: { review_signals: [{ category: 'credential_exposure', matched_terms: ['password dump'], confidence: 'low', source: 'keyword_heuristic', requires_analyst_review: true }] },
  },
  {
    record_id: 'demo-record-003', source: 'demo-blog', source_type: 'blog',
    url: 'https://sample-blog.invalid/posts/research-notes',
    title: 'Research notes: reading public status pages', language: 'en',
    collected_at: '2026-12-15T11:40:00Z',
    content: 'A fictional blog post describing a simple way to compare public service status pages over time. The author recommends recording dates, source URLs, and exact wording so readers can distinguish direct observations from interpretation. This example demonstrates a normal page with no review cue.',
    links: ['https://sample-blog.invalid/about'], tags: ['research', 'status'], extra: {},
  },
];

function getPageOverview(record) {
  const content = String(record.content || '').replace(/\s+/g, ' ').trim();
  const sentences = content.match(/[^.!?]+[.!?]+|[^.!?]+$/g) || [];
  const summary = sentences.map((sentence) => sentence.trim()).filter((sentence) => sentence.length > 35).slice(0, 2).join(' ');
  const words = content.toLowerCase().match(/[\p{L}\p{N}]{4,}/gu) || [];
  const counts = new Map();
  for (const word of words) if (!COMMON_WORDS.has(word)) counts.set(word, (counts.get(word) || 0) + 1);
  const keywords = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 6).map(([word]) => word);
  return { summary, wordCount: words.length, keywords };
}

function getPageTypeCues(record) {
  const text = `${record.title || ''} ${record.content || ''}`.toLowerCase();
  const patterns = {
    'forum-like': ['forum', 'thread', 'discussion', 'reply'],
    'marketplace-like': ['marketplace', 'vendor', 'listing', 'price', 'for sale', 'shop'],
    'paste-like': ['paste', 'pasted text', 'posted note'],
    'blog/article-like': ['blog', 'article', 'author', 'research notes'],
  };
  return Object.entries(patterns).flatMap(([label, terms]) => {
    const matches = terms.filter((term) => text.includes(term));
    return matches.length ? [{ label, matches }] : [];
  });
}

export default function ThreatIntelligence() {
  const { records, sources, recordCount, loading, error, refresh } = useCrawlerData();
  const [query, setQuery] = useState('');
  const [copiedRecord, setCopiedRecord] = useState('');
  const [showDemo, setShowDemo] = useState(false);
  const displayedRecords = showDemo ? DEMO_RECORDS : records;
  const visibleRecords = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return displayedRecords.filter((record) =>
      !needle || [record.title, record.url, record.source, record.content]
        .some((value) => String(value || '').toLowerCase().includes(needle))
    );
  }, [displayedRecords, query]);

  return (
    <section className="crawler-panel" aria-label="Collected crawler records">
      <header className="crawler-panel__header">
        <div>
          <h2>Collected records</h2>
          <p>{showDemo ? `${DEMO_RECORDS.length} synthetic sample records for exploring the interface.` : `${recordCount} normalized records stored by the crawler. Showing the most recent records.`}</p>
        </div>
        <div className="crawler-record-actions">
          <button type="button" onClick={() => { setShowDemo((value) => !value); setQuery(''); }}>{showDemo ? 'Show live records' : 'Load demo data'}</button>
          {!showDemo && <button type="button" onClick={refresh} disabled={loading}>Refresh</button>}
        </div>
      </header>
      {showDemo && <aside className="crawler-demo-banner" role="status"><strong>DEMO DATA · SYNTHETIC</strong><span>These fictional records are for exploring the dashboard only. They were not fetched from websites and are not live intelligence.</span></aside>}
      {error && <p role="alert" className="crawler-error">{error}</p>}
      <label className="crawler-search">
        <span>Search collected content</span>
        <input value={query} onChange={(event) => setQuery(event.target.value)} type="search" />
      </label>
      {visibleRecords.length ? visibleRecords.map((record) => {
        const overview = getPageOverview(record);
        const sourceInfo = sources.find((source) => source.source_id === record.source);
        const reviewSignals = Array.isArray(record.extra?.review_signals) ? record.extra.review_signals : [];
        const pageTypeCues = getPageTypeCues(record);
        let onionRecord = false;
        try { onionRecord = new URL(record.url).hostname.toLowerCase().endsWith('.onion'); } catch { /* malformed stored URLs are rendered as text */ }
        return (
          <article className="crawler-record" key={record.record_id}>
            <header>
              <div>
                <h3>{record.title || 'Untitled crawler record'}</h3>
                {onionRecord ? (
                  <div className="onion-record-url">
                    <code>{record.url}</code>
                    <span>Open this address in Tor Browser; this dashboard browser does not use the crawler’s Tor circuit.</span>
                    <button type="button" onClick={async () => {
                      try {
                        await navigator.clipboard.writeText(record.url);
                        setCopiedRecord(record.record_id);
                      } catch {
                        setCopiedRecord('');
                      }
                    }}>{copiedRecord === record.record_id ? 'Copied' : 'Copy onion URL'}</button>
                  </div>
                ) : (
                  <a href={record.url} target="_blank" rel="noreferrer">{record.url}</a>
                )}
              </div>
              <time>{record.collected_at ? new Date(record.collected_at).toLocaleString() : '—'}</time>
            </header>
            <p className="crawler-record__meta">{record.source} · {record.source_type}</p>
            <section className="crawler-page-overview" aria-label="Observed page overview">
              <strong>Observed page overview</strong>
              <p>{overview.summary || 'The crawler stored page text, but there was not enough readable text to form a short preview.'}</p>
              <div>
                <span>{overview.wordCount.toLocaleString()} words in stored preview</span>
                {record.language && <span>Language: {record.language}</span>}
                {Array.isArray(record.links) && <span>{record.links.length} links extracted</span>}
              </div>
              {overview.keywords.length > 0 && <p className="crawler-page-overview__keywords">Frequent terms: {overview.keywords.join(' · ')}</p>}
              <small>Text-based summary of this page only; it does not determine whether the site is trustworthy or harmful.</small>
            </section>
            <section className="crawler-site-assessment" aria-label="Evidence-based site readout">
              <header><strong>Site readout</strong><span>TEXT CUES · NOT A VERDICT</span></header>
              <div className="crawler-site-assessment__facts">
                <p><span>Registered source type</span><strong>{sourceInfo?.source_type || record.source_type || 'unknown'}</strong></p>
                <p><span>Legitimacy</span><strong>Not determined</strong></p>
              </div>
              <p className="crawler-site-assessment__signals"><strong>Page-type text cues:</strong>{' '}
                {pageTypeCues.length ? pageTypeCues.map((cue) => `${cue.label} (“${cue.matches.join(', ')}”)`).join(' · ') : 'No clear page-type cues in this preview.'}
              </p>
              <p className="crawler-site-assessment__signals"><strong>Potential content or offer mentions:</strong>{' '}
                {reviewSignals.length ? reviewSignals.map((signal) => {
                  const terms = Array.isArray(signal.matched_terms) ? signal.matched_terms.join(', ') : '';
                  return `${signal.category.replaceAll('_', ' ')}${terms ? ` — “${terms}”` : ''}`;
                }).join(' · ') : 'No configured keyword cues matched this page preview.'}
              </p>
              <small>Keyword matches are low-confidence machine cues. Page context is required; this report cannot determine legality or whether a site is genuine.</small>
            </section>
            {record.extra?.review_signals?.length > 0 && (
              <p className="crawler-record__meta">
                Low-confidence review cues (analyst confirmation required):{' '}
                {record.extra.review_signals.map((signal) => {
                  const terms = Array.isArray(signal.matched_terms) ? signal.matched_terms.join(', ') : '';
                  return `${signal.category.replaceAll('_', ' ')}${terms ? ` (${terms})` : ''}`;
                }).join(' · ')}
              </p>
            )}
            {record.analyst_review && (
              <section className="crawler-analyst-review" aria-label="Analyst assessment">
                <strong>Analyst assessment: {record.analyst_review.status.replaceAll('_', ' ')}</strong>
                {record.analyst_review.note && <p>{record.analyst_review.note}</p>}
                {record.analyst_review.reviewed_at && <small>Recorded {new Date(record.analyst_review.reviewed_at).toLocaleString()}</small>}
              </section>
            )}
            <pre>{record.content}{record.content_truncated ? '\n\n[Preview truncated]' : ''}</pre>
          </article>
        ); }) : (
        <p className="crawler-empty">
          {showDemo ? 'No demo records match this search.' : loading ? 'Loading crawler records…' : records.length ? 'No records match this search.' : 'The crawler has not stored any records yet.'}
        </p>
      )}
    </section>
  );
}
