import { useEffect, useMemo, useState } from 'react';
import { useCrawlerData } from '../../context/CrawlerContext';
import { useApp } from '../../context/AppContext';
import { getAlerts, updateAlertStatus } from '../../api';
import { getOnionCandidates, getReviewQueue } from '../DarkWebCrawler/discovery';
import '../DarkWebCrawler/crawler-ops.css';
import './CommandCenter.css';

export default function CommandCenter() {
  const { sources, jobs, records, recordCount, torStatus, loading, refreshing, lastUpdated, error, refresh, startCrawl, retryCrawl, controlCrawler, reviewCrawlerRecord, prepareCandidate } = useCrawlerData();
  const { setActiveTab } = useApp();
  const [busy, setBusy] = useState('');
  const [reviewNotes, setReviewNotes] = useState({});
  const [alerts, setAlerts] = useState([]);
  const [alertsError, setAlertsError] = useState('');
  const [alertFilter, setAlertFilter] = useState('active');
  const [alertBusy, setAlertBusy] = useState('');

  useEffect(() => {
    let mounted = true;
    const loadAlerts = async () => {
      try {
        const result = await getAlerts();
        if (mounted) {
          setAlerts(Array.isArray(result) ? result : []);
          setAlertsError('');
        }
      } catch (loadError) {
        if (mounted) setAlertsError(loadError.message || 'Could not load alerts');
      }
    };
    loadAlerts();
    const timer = window.setInterval(loadAlerts, 5000);
    return () => { mounted = false; window.clearInterval(timer); };
  }, []);
  const activeJobs = jobs.filter((job) => job.state === 'queued' || job.state === 'running').length;
  const failedJobs = jobs.filter((job) => job.state === 'failed' || job.state === 'dead').length;
  const fetched = jobs.reduce((sum, job) => sum + (job.stats?.fetched || 0), 0);
  const onionCandidates = useMemo(() => getOnionCandidates(records), [records]);
  const reviewQueue = useMemo(() => getReviewQueue(records), [records]);
  const visibleAlerts = useMemo(() => alertFilter === 'all'
    ? alerts
    : alerts.filter((alert) => alert.status === alertFilter), [alerts, alertFilter]);
  const activeAlertCount = alerts.filter((alert) => alert.status === 'active').length;

  const changeAlertStatus = async (alertId, status) => {
    setAlertBusy(alertId);
    setAlertsError('');
    try {
      const updated = await updateAlertStatus(alertId, status);
      setAlerts((current) => current.map((alert) => alert.id === alertId ? updated : alert));
    } catch (updateError) {
      setAlertsError(updateError.message || 'Could not update alert');
    } finally {
      setAlertBusy('');
    }
  };

  return (
    <section className="cc">
      <header className="cc-head">
        <div>
          <h2>Collection status</h2>
          <p>Live totals from registered sources, backend crawl jobs and stored crawler records.</p>
        </div>
        <div className="cc-head__actions">
          <span className="cc-updated">{lastUpdated ? `Updated ${lastUpdated.toLocaleTimeString()}` : 'Waiting for backend'}</span>
          <button type="button" onClick={refresh} disabled={refreshing}>{refreshing ? 'Refreshing…' : 'Refresh'}</button>
        </div>
      </header>
      {error && <p role="alert" className="crawler-error">{error}</p>}
      <section className="crawler-summary" aria-label="Crawler statistics">
        <div><span>Active sources</span><strong>{sources.length}</strong></div>
        <div><span>Queued / running (latest 100 jobs)</span><strong>{activeJobs}</strong></div>
        <div><span>Fetched (latest 100 jobs)</span><strong>{fetched}</strong></div>
        <div><span>Stored records</span><strong>{recordCount}</strong></div>
        <div><span>Onion links found in latest records</span><strong>{onionCandidates.length}</strong></div>
        <div><span>Pages with review cues</span><strong>{reviewQueue.length}</strong></div>
        <div><span>Active alerts (latest 100)</span><strong>{activeAlertCount}</strong></div>
        <div><span>Failed (latest 100 jobs)</span><strong>{failedJobs}</strong></div>
        <div><span>Tor SOCKS5H proxy</span><strong className={torStatus?.tor_proxy_configured ? 'crawler-tor-good' : torStatus ? 'crawler-tor-bad' : ''}>{torStatus?.tor_proxy_configured ? 'Configured' : torStatus ? 'Missing' : 'Checking…'}</strong></div>
      </section>
      <div className="cc-control-row">
        <p>{!torStatus ? 'Loading crawler worker controls…' : torStatus.crawler_paused ? 'Queue paused. Existing active jobs are allowed to finish.' : 'Crawler worker is accepting authorized jobs. Stop requires a supervisor or sysadmin account.'}</p>
        <button type="button" disabled={!torStatus || !!busy} onClick={async () => {
          setBusy('control');
          try { await controlCrawler(torStatus.crawler_paused ? 'resume' : 'pause'); } catch { /* shared crawler status shows the API error */ } finally { setBusy(''); }
        }}>{busy === 'control' ? 'Updating…' : torStatus?.crawler_paused ? 'Start crawler' : 'Stop crawler'}</button>
      </div>
      {torStatus && !torStatus.tor_proxy_configured && <p role="alert" className="crawler-error">Tor proxy missing means the backend has no valid socks5h:// proxy setting. Add TOR_SOCKS_PROXY to backend/.env and restart the API; .onion crawls will fail without it.</p>}
      <section className="cc-source-list" aria-label="Alert inbox">
        <header>
          <h3>Alert inbox</h3>
          <label className="crawler-filter">Show alerts
            <select value={alertFilter} onChange={(event) => setAlertFilter(event.target.value)}>
              {['active', 'acknowledged', 'resolved', 'false_positive', 'all'].map((status) => <option key={status} value={status}>{status === 'all' ? 'All statuses' : status.replaceAll('_', ' ')}</option>)}
            </select>
          </label>
        </header>
        <p className="crawler-note">Showing the latest 100 alerts. Crawler-generated alerts are low-severity keyword review cues, not confirmed threat findings, and are deduplicated by collected record.</p>
        {alertsError && <p role="alert" className="crawler-error">{alertsError}</p>}
        {visibleAlerts.length ? visibleAlerts.slice(0, 30).map((alert) => (
          <article className="crawler-row" key={alert.id}>
            <div>
              <strong>{alert.title}</strong>
              <span>{alert.severity} · {alert.status.replaceAll('_', ' ')} · {alert.created_at ? new Date(alert.created_at).toLocaleString() : '—'}</span>
              <span>{alert.description}</span>
              {alert.ioc && <code>{alert.ioc}</code>}
            </div>
            <div className="crawler-review-actions">
              {alert.status === 'active' && <button type="button" disabled={alertBusy === alert.id} onClick={() => changeAlertStatus(alert.id, 'acknowledged')}>{alertBusy === alert.id ? 'Saving…' : 'Acknowledge'}</button>}
              {['active', 'acknowledged'].includes(alert.status) && <button type="button" disabled={alertBusy === alert.id} onClick={() => changeAlertStatus(alert.id, 'false_positive')}>Mark false positive</button>}
              {alert.status === 'acknowledged' && <button type="button" disabled={alertBusy === alert.id} onClick={() => changeAlertStatus(alert.id, 'resolved')}>Resolve</button>}
              {['resolved', 'false_positive'].includes(alert.status) && <button type="button" disabled={alertBusy === alert.id} onClick={() => changeAlertStatus(alert.id, 'active')}>Reopen</button>}
            </div>
          </article>
        )) : <p className="crawler-empty">{alerts.length ? 'No alerts match this status.' : 'No alerts have been recorded.'}</p>}
      </section>
      <section className="cc-source-list" aria-label="Registered crawler sources">
        <header><h3>Authorized sources</h3><span>{sources.length} active</span></header>
        {sources.length ? sources.slice(0, 8).map((source) => (
          <article className="crawler-row" key={source.source_id}>
            <div><strong>{source.name}</strong><span>{source.source_type} · {source.onion_addr}</span></div>
            <button type="button" disabled={!!busy || loading || !torStatus || torStatus.crawler_paused} onClick={async () => {
              setBusy(source.source_id);
              try { await startCrawl(source.source_id); } catch { /* the shared crawler panel shows the API error */ } finally { setBusy(''); }
            }}>{busy === source.source_id ? 'Queueing…' : 'Start crawl'}</button>
          </article>
        )) : <p className="crawler-empty">No active authorized sources. Register one in Dark Web Crawler to enable jobs.</p>}
      </section>
      <section className="cc-source-list" aria-label="Onion link discovery candidates">
        <header><h3>Discovered onion links</h3><span>Latest {records.length} records</span></header>
        <p className="crawler-note">Found as outbound links on the latest ingested pages. These are candidates only: review and use a current approved authorization before registering a target. The crawler does not fetch discovered onion links automatically.</p>
        {onionCandidates.length ? onionCandidates.slice(0, 20).map((candidate) => (
          <article className="crawler-row" key={candidate.url}>
            <div><strong>{candidate.host}</strong><code>{candidate.url}</code><span>Found on {candidate.discoveredOn}</span></div>
            <button type="button" onClick={() => { prepareCandidate(candidate.url); setActiveTab('crawler'); }}>Review &amp; register</button>
          </article>
        )) : <p className="crawler-empty">No external .onion links were found in the records currently loaded. Register an authorized link directory as a source to discover its outbound onion links.</p>}
      </section>
      <section className="cc-source-list" aria-label="Analyst review queue">
        <header><h3>Pages flagged for analyst review</h3><span>Low-confidence cues · latest records</span></header>
        <p className="crawler-note">Category-specific keyword cues are screening hints, not threat verdicts. Review the collected page and its evidence before deciding whether it is suspicious.</p>
        {reviewQueue.length ? reviewQueue.slice(0, 10).map((record) => (
          <article className="crawler-row" key={record.record_id}>
            <div>
              <strong>{record.title || record.url}</strong>
              <span>{record.reviewSignals.map((signal) => `${signal.category.replaceAll('_', ' ')}${signal.matched_terms?.length ? ` · ${signal.matched_terms.length} cue${signal.matched_terms.length === 1 ? '' : 's'}` : ''}`).join(', ')}</span>
              <code>{record.url}</code>
              <p className="crawler-record-preview">{record.content || 'No normalized text was stored for this page.'}{record.content_truncated ? ' …' : ''}</p>
              {record.analyst_review?.status === 'needs_follow_up' && <span>Follow-up note: {record.analyst_review.note || 'No note added.'}</span>}
              <label>Analyst note<textarea rows="2" maxLength="2000" value={reviewNotes[record.record_id] ?? record.analyst_review?.note ?? ''} onChange={(event) => setReviewNotes((current) => ({ ...current, [record.record_id]: event.target.value }))} /></label>
              <div className="crawler-review-actions">
                {[
                  ['relevant', 'Mark relevant'],
                  ['not_relevant', 'Mark not relevant'],
                  ['needs_follow_up', 'Needs follow-up'],
                ].map(([status, label]) => (
                  <button type="button" key={status} disabled={busy === `review:${record.record_id}`} onClick={async () => {
                    const key = `review:${record.record_id}`;
                    setBusy(key);
                    try { await reviewCrawlerRecord(record.record_id, status, reviewNotes[record.record_id] ?? record.analyst_review?.note ?? ''); } catch { /* shared API error banner displays the reason */ } finally { setBusy(''); }
                  }}>{busy === `review:${record.record_id}` ? 'Saving…' : label}</button>
                ))}
              </div>
            </div>
            <span className="crawler-state crawler-state--review">{record.analyst_review?.status?.replaceAll('_', ' ') || 'Pending review'}</span>
          </article>
        )) : <p className="crawler-empty">No pending review cues in the records currently loaded.</p>}
      </section>
      <h3>Latest jobs</h3>
      {jobs.length ? jobs.slice(0, 10).map((job) => {
        const source = sources.find((item) => item.source_id === job.source_id);
        return (
          <article className={`crawler-row crawler-row--${job.state}`} key={job.job_id}>
            <div><strong>{source?.name || job.source_id} <span className={`crawler-state crawler-state--${job.state}`}>{job.state}</span></strong><span>{job.stats?.fetched || 0} fetched · {job.stats?.fetch_skipped_incremental || 0} skipped · {job.stats?.fetch_failed || 0} fetch failures · {job.stats?.ingest_failed || 0} ingestion failures</span>{job.error && <span className="crawler-error">{job.error}</span>}</div>
            <div className="cc-job-actions"><time>{job.finished_at || job.started_at || 'Queued'}</time>{job.state === 'failed' && <button type="button" disabled={!!busy} onClick={async () => { setBusy(job.job_id); try { await retryCrawl(job.job_id); } catch { /* the shared crawler panel shows the API error */ } finally { setBusy(''); } }}>{busy === job.job_id ? 'Retrying…' : 'Retry'}</button>}</div>
          </article>
        );
      }) : <p className="crawler-empty">{loading ? 'Loading backend status…' : 'No crawler jobs yet.'}</p>}
    </section>
  );
}
