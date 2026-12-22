/** Derive onion link candidates from crawler records; never fetch candidates here. */
export function getOnionCandidates(records = []) {
  const candidates = new Map();
  for (const record of records) {
    if (!record?.url || !Array.isArray(record.links)) continue;
    for (const href of record.links) {
      if (typeof href !== 'string' || !href.trim()) continue;
      try {
        const page = new URL(record.url);
        const target = new URL(href, page);
        target.hash = '';
        if (!['http:', 'https:'].includes(target.protocol)) continue;
        if (!target.hostname.toLowerCase().endsWith('.onion')) continue;
        if (target.hostname.toLowerCase() === page.hostname.toLowerCase()) continue;
        const url = target.toString();
        if (!candidates.has(url)) {
          candidates.set(url, {
            url,
            host: target.hostname,
            discoveredOn: record.url,
            source: record.source,
            recordId: record.record_id,
          });
        }
      } catch { /* ignore malformed stored URLs */ }
    }
  }
  return [...candidates.values()];
}

export function getReviewQueue(records = []) {
  return records.flatMap((record) => {
    const signals = Array.isArray(record?.extra?.review_signals) ? record.extra.review_signals : [];
    const status = record?.analyst_review?.status;
    return signals.length && (!status || status === 'needs_follow_up')
      ? [{ ...record, reviewSignals: signals }]
      : [];
  });
}

/** Validate the complete batch before the UI creates any source records. */
export function parseSeedUrls(value) {
  const urls = [...new Set(String(value || '').split(/\r?\n/).map((url) => url.trim()).filter(Boolean))];
  if (!urls.length) throw new Error('Enter at least one HTTP(S) source URL.');
  if (urls.length > 20) throw new Error('Register at most 20 seed URLs per batch.');

  return urls.map((value) => {
    let url;
    try {
      url = new URL(value);
    } catch {
      throw new Error(`Invalid source URL: ${value}`);
    }
    if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password) {
      throw new Error(`Use an absolute HTTP(S) URL without embedded credentials: ${value}`);
    }
    return url.toString();
  });
}
