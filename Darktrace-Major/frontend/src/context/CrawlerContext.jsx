import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { createCrawlJob, createSource, getCrawlerRecords, getCrawlerRuntimeStatus, getCrawlJobs, getSources, retryCrawlJob, reviewCrawlerRecord as reviewCrawlerRecordRequest, setCrawlerControl } from '../api';

const CrawlerContext = createContext(null);

export function CrawlerProvider({ children }) {
  const [sources, setSources] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [records, setRecords] = useState([]);
  const [recordCount, setRecordCount] = useState(0);
  const [torStatus, setTorStatus] = useState(null);
  const [candidateDraft, setCandidateDraft] = useState('');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [lastUpdated, setLastUpdated] = useState(null);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      const [nextSources, nextJobs, nextRecords, nextTorStatus] = await Promise.all([
        getSources(),
        getCrawlJobs(),
        getCrawlerRecords(),
        getCrawlerRuntimeStatus(),
      ]);
      setSources(nextSources);
      setJobs(nextJobs);
      setRecords(Array.isArray(nextRecords?.records) ? nextRecords.records : []);
      setRecordCount(Number.isFinite(nextRecords?.total) ? nextRecords.total : 0);
      setTorStatus(nextTorStatus);
      setLastUpdated(new Date());
      setError('');
    } catch (err) {
      setError(err.message || 'Could not load crawler data');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const startCrawl = useCallback(async (sourceId) => {
    setError('');
    try {
      const job = await createCrawlJob({
        intent_id: globalThis.crypto?.randomUUID?.() || `crawl-${Date.now()}`,
        source_id: sourceId,
        kind: 'manual',
      });
      setJobs((current) => [job, ...current]);
      await refresh();
      return job;
    } catch (err) {
      setError(err.message || 'Could not start the crawler');
      throw err;
    }
  }, [refresh]);

  const registerSource = useCallback(async (source) => {
    setError('');
    try {
      const created = await createSource(source);
      await refresh();
      return created;
    } catch (err) {
      setError(err.message || 'Could not register the source');
      throw err;
    }
  }, [refresh]);

  const retryCrawl = useCallback(async (jobId) => {
    setError('');
    try {
      const job = await retryCrawlJob(jobId);
      await refresh();
      return job;
    } catch (err) {
      setError(err.message || 'Could not retry the crawl');
      throw err;
    }
  }, [refresh]);

  const controlCrawler = useCallback(async (action) => {
    setError('');
    try {
      const result = await setCrawlerControl(action);
      await refresh();
      return result;
    } catch (err) {
      setError(err.message || 'Could not update crawler controls');
      throw err;
    }
  }, [refresh]);

  const reviewCrawlerRecord = useCallback(async (recordId, reviewStatus, note) => {
    setError('');
    try {
      const updated = await reviewCrawlerRecordRequest(recordId, reviewStatus, note);
      setRecords((current) => current.map((record) => record.record_id === recordId ? updated : record));
      return updated;
    } catch (err) {
      setError(err.message || 'Could not save analyst review');
      throw err;
    }
  }, []);

  const prepareCandidate = useCallback((url) => setCandidateDraft(url), []);
  const clearCandidateDraft = useCallback(() => setCandidateDraft(''), []);

  const status = jobs.some((job) => job.state === 'running')
    ? 'running'
    : jobs.some((job) => job.state === 'queued')
      ? 'queued'
      : jobs.length
        ? 'idle'
        : 'not configured';

  const value = useMemo(
    () => ({ sources, jobs, records, recordCount, torStatus, candidateDraft, loading, refreshing, lastUpdated, error, status, refresh, startCrawl, retryCrawl, registerSource, controlCrawler, reviewCrawlerRecord, prepareCandidate, clearCandidateDraft }),
    [sources, jobs, records, recordCount, torStatus, candidateDraft, loading, refreshing, lastUpdated, error, status, refresh, startCrawl, retryCrawl, registerSource, controlCrawler, reviewCrawlerRecord, prepareCandidate, clearCandidateDraft]
  );
  return <CrawlerContext.Provider value={value}>{children}</CrawlerContext.Provider>;
}

export function useCrawlerData() {
  const value = useContext(CrawlerContext);
  if (!value) throw new Error('useCrawlerData must be used within CrawlerProvider');
  return value;
}

export function useCrawlerStatus() {
  const { status, torStatus } = useCrawlerData();
  return { status, torStatus };
}
