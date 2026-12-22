import { useCallback, useEffect, useMemo, useState } from 'react';
import { useCrawlerData } from '../../context/CrawlerContext';
import { getAuthorizations } from '../../api';
import { parseSeedUrls } from './discovery';
import './crawler-ops.css';

const displayDate = (value) => (value ? new Date(value).toLocaleString() : '—');

export default function CrawlerTab() {
  const { sources, jobs, recordCount, torStatus, candidateDraft, loading, refreshing, lastUpdated, error, startCrawl, retryCrawl, registerSource, controlCrawler, clearCandidateDraft, refresh } = useCrawlerData();
  const [sourceId, setSourceId] = useState('');
  const [starting, setStarting] = useState(false);
  const [registering, setRegistering] = useState(false);
  const [retryingJob, setRetryingJob] = useState('');
  const [sourceFormOpen, setSourceFormOpen] = useState(Boolean(candidateDraft));
  const [controlling, setControlling] = useState(false);
  const [jobFilter, setJobFilter] = useState('all');
  const [registrationMessage, setRegistrationMessage] = useState('');
  const [authorizations, setAuthorizations] = useState([]);
  const [selectedAuthRef, setSelectedAuthRef] = useState('');
  const [authorizationLoading, setAuthorizationLoading] = useState(false);
  const [authorizationError, setAuthorizationError] = useState('');

  const currentAuthorizations = useMemo(() => {
    const now = Date.now();
    return authorizations.filter((item) => item.status === 'approved'
      && Number(item.approval_count) >= 2
      && Date.parse(item.valid_from) <= now
      && Date.parse(item.valid_until) > now);
  }, [authorizations]);

  const loadAuthorizations = useCallback(async () => {
    setAuthorizationLoading(true);
    setAuthorizationError('');
    try {
      setAuthorizations(await getAuthorizations());
    } catch (loadError) {
      setAuthorizationError(loadError.message || 'Could not load approved authorizations.');
      setAuthorizations([]);
    } finally {
      setAuthorizationLoading(false);
    }
  }, []);

  useEffect(() => {
    if (sourceFormOpen) loadAuthorizations();
  }, [sourceFormOpen, loadAuthorizations]);

  const selectedSource = sources.find((source) => source.source_id === sourceId) || sources[0];
  const totalFetched = jobs.reduce((sum, job) => sum + (job.stats?.fetched || 0), 0);
  const visibleJobs = jobFilter === 'all' ? jobs : jobs.filter((job) => job.state === jobFilter);

  const start = async () => {
    if (!selectedSource) return;
    setStarting(true);
    try {
      await startCrawl(selectedSource.source_id);
    } catch {
      // The context publishes the API error in the panel.
    } finally {
      setStarting(false);
    }
  };

  const addSource = async (event) => {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    setRegistrationMessage('');
    if (authorizationLoading) {
      setRegistrationMessage('Wait for approved authorizations to finish loading, then try again.');
      return;
    }
    if (!currentAuthorizations.some((item) => item.auth_ref === form.get('auth_ref'))) {
      setRegistrationMessage('A current approved authorization is required before a source can be registered.');
      return;
    }
    let urls;
    try {
      urls = parseSeedUrls(form.get('urls'));
    } catch (validationError) {
      setRegistrationMessage(validationError.message);
      return;
    }
    const shouldQueue = event.nativeEvent.submitter?.value === 'register-and-start';
    setRegistering(true);
    const registered = [];
    const queued = [];
    let failedStep = 'source registration';
    try {
      for (const url of urls) {
        const host = new URL(url).hostname;
        const baseName = String(form.get('name') || 'Authorized source').trim().slice(0, 100);
        const name = urls.length === 1 ? baseName : `${baseName} — ${host}`.slice(0, 150);
        const created = await registerSource({
          name,
          source_type: form.get('source_type'),
          onion_addr: url,
          auth_ref: form.get('auth_ref'),
          crawl_policy: {
            depth: Number(form.get('depth')),
            max_pages: Number(form.get('max_pages')),
            respect_robots: true,
          },
        });
        registered.push(created);
        if (shouldQueue) {
          failedStep = 'crawl queueing';
          await startCrawl(created.source_id);
          queued.push(created);
          failedStep = 'source registration';
        }
      }
      setSourceId(registered.at(-1)?.source_id || '');
      setRegistrationMessage(`${registered.length} authorized source${registered.length === 1 ? '' : 's'} registered${queued.length ? ` and ${queued.length} crawl${queued.length === 1 ? '' : 's'} queued` : ''}.`);
      formElement.reset();
      setSourceFormOpen(false);
      clearCandidateDraft();
    } catch (registrationError) {
      setRegistrationMessage(registered.length
        ? `${registered.length} of ${urls.length} source${registered.length === 1 ? '' : 's'} registered; ${queued.length} crawl${queued.length === 1 ? '' : 's'} queued. ${failedStep} failed: ${registrationError.message || 'check the approved authorization and URL.'}`
        : registrationError.message || 'No sources were registered. Check the URL and approved authorization.');
    } finally {
      setRegistering(false);
    }
  };

  const retry = async (jobId) => {
    setRetryingJob(jobId);
    try {
      await retryCrawl(jobId);
    } catch {
      // The context publishes the API error in the panel.
    } finally {
      setRetryingJob('');
    }
  };

  return (
    <section className="crawler-panel" aria-label="Crawler operations">
      <header className="crawler-panel__header">
        <div>
          <h2>Authorized sources</h2>
          <p>Paste a page URL, select a current approved authorization, and queue the crawl from one form. Each job stays on the seed's origin and within the selected page/depth limits. Discovered onion links are candidates and need their own approval.</p>
        </div>
        <button type="button" onClick={refresh} disabled={refreshing}>{refreshing ? 'Refreshing…' : 'Refresh'}</button>
      </header>

      <section className="crawler-control" aria-label="Crawler worker controls">
        <div>
          <span className={`crawler-state ${torStatus?.crawler_paused ? 'crawler-state--paused' : 'crawler-state--running'}`}>
            {torStatus?.crawler_paused ? 'Queue paused' : 'Worker accepting jobs'}
          </span>
          <p>Requires a supervisor or sysadmin account. Stopping pauses new jobs; a crawl already running will finish its current run.</p>
        </div>
        <button type="button" disabled={controlling || !torStatus} onClick={async () => {
          setControlling(true);
          try { await controlCrawler(torStatus.crawler_paused ? 'resume' : 'pause'); } catch { /* shared error banner shows the backend message */ } finally { setControlling(false); }
        }}>{controlling ? 'Updating…' : torStatus?.crawler_paused ? 'Start crawler' : 'Stop crawler'}</button>
      </section>

      {error && <p role="alert" className="crawler-error">{error}</p>}

      <div className="crawler-summary">
        <div><span>Active sources</span><strong>{sources.length}</strong></div>
        <div><span>Crawl jobs</span><strong>{jobs.length}</strong></div>
        <div><span>Fetched in latest 100 jobs</span><strong>{totalFetched}</strong></div>
        <div><span>Records stored</span><strong>{recordCount}</strong></div>
      </div>
      <p className="crawler-updated" aria-live="polite">{lastUpdated ? `Backend data updated ${lastUpdated.toLocaleTimeString()}. Refreshes automatically every 5 seconds.` : 'Connecting to the backend crawler API…'}</p>
      <aside className={`tor-notice ${torStatus?.tor_proxy_configured ? 'tor-notice--ready' : 'tor-notice--missing'}`} role="status">
        <strong>{torStatus?.tor_proxy_configured ? 'Tor proxy configured (SOCKS5H)' : torStatus ? 'Tor proxy setting missing' : 'Checking Tor proxy setting…'}</strong>
        <span>{torStatus?.tor_proxy_configured
          ? 'Onion hostnames are resolved through the configured Tor proxy. This reports configuration only; a successful onion crawl confirms connectivity.'
          : 'The backend needs TOR_SOCKS_PROXY or CRAWLER_TOR_SOCKS_PROXY set to a socks5h:// address before .onion jobs can run.'}</span>
      </aside>

      {sources.length > 0 ? (
        <div className="crawler-start">
          <label htmlFor="crawl-source">Source</label>
          <select
            id="crawl-source"
            value={sourceId || selectedSource?.source_id || ''}
            onChange={(event) => setSourceId(event.target.value)}
          >
            {sources.map((source) => (
              <option key={source.source_id} value={source.source_id}>
                {source.name} ({source.source_type})
              </option>
            ))}
          </select>
          <button type="button" onClick={start} disabled={starting || loading || !torStatus || torStatus.crawler_paused}>
            {starting ? 'Queueing…' : 'Start crawl'}
          </button>
        </div>
      ) : (
        <p className="crawler-empty">
          {loading ? 'Loading registered sources…' : 'No active authorized source is configured. Add an approved source with an HTTP(S) start URL; .onion addresses require the Tor SOCKS5H proxy.'}
        </p>
      )}
      <button type="button" onClick={() => setSourceFormOpen((open) => !open)}>
        {sourceFormOpen ? 'Cancel source registration' : 'Register authorized source'}
      </button>
      {sourceFormOpen && (
        <form className="crawler-register" onSubmit={addSource}>
          <label>Source label<input name="name" required defaultValue={candidateDraft ? 'Reviewed onion candidate' : ''} /></label>
          <label>Seed URLs (up to 20, one per line)<textarea name="urls" required rows="4" defaultValue={candidateDraft || ''} placeholder={'https://approved-directory.example/\nhttps://another-approved-directory.example/'} /><small>Use approved surface directory or onion URLs. Each crawl stays within that seed’s origin and page/depth limits. Discovered .onion links are candidates; adding one requires a current approved authorization.</small></label>
          <label>Source type
            <select name="source_type" defaultValue="onion_site">
              {['onion_site', 'forum', 'marketplace', 'paste', 'blog'].map((type) => (
                <option key={type} value={type}>{type}</option>
              ))}
            </select>
          </label>
          <label>Approved authorization
            <select name="auth_ref" value={selectedAuthRef || (currentAuthorizations.length === 1 ? currentAuthorizations[0].auth_ref : '')} onChange={(event) => setSelectedAuthRef(event.target.value)} disabled={authorizationLoading || currentAuthorizations.length === 0}>
              <option value="" disabled>{authorizationLoading ? 'Loading approved records…' : 'Choose a current authorization'}</option>
              {currentAuthorizations.map((item) => (
                <option key={item.auth_ref} value={item.auth_ref}>
                  {item.auth_ref} · {item.purpose} · until {new Date(item.valid_until).toLocaleDateString()}
                </option>
              ))}
            </select>
          </label>
          <label>Link depth<input name="depth" type="number" min="0" max="5" defaultValue="1" required /></label>
          <label>Maximum pages per run<input name="max_pages" type="number" min="1" max="500" defaultValue="100" required /></label>
          <button type="submit" value="register" disabled={registering || authorizationLoading}>{registering ? 'Registering…' : 'Register source'}</button>
          <button type="submit" value="register-and-start" disabled={registering || authorizationLoading || currentAuthorizations.length === 0 || !torStatus || torStatus.crawler_paused}>{registering ? 'Registering…' : 'Register and start crawl'}</button>
          <button type="button" onClick={loadAuthorizations} disabled={authorizationLoading}>{authorizationLoading ? 'Loading…' : 'Refresh approved records'}</button>
          {authorizationError && <p role="alert" className="crawler-error">{authorizationError}. Source registration is limited to supervisors and sysadmins.</p>}
          {!authorizationLoading && !authorizationError && currentAuthorizations.length === 0 && <p className="crawler-note">No current approved authorization is available. Ask a supervisor or sysadmin to create or approve one.</p>}
        </form>
      )}
      {registrationMessage && <p className="crawler-note" role="status">{registrationMessage}</p>}

      <div className="crawler-section">
        <h3>Registered sources</h3>
        {sources.map((source) => (
          <article className="crawler-row" key={source.source_id}>
            <div><strong>{source.name}</strong><span>{source.onion_addr || 'No URL registered'}</span></div>
            <span className={`crawler-state crawler-state--${source.health?.status || source.health_status || source.status}`}>{source.health?.status || source.health_status || source.status || 'unknown'}</span>
          </article>
        ))}
      </div>

      <div className="crawler-section">
        <h3>Recent crawl jobs</h3>
        <label className="crawler-filter">Show jobs
          <select value={jobFilter} onChange={(event) => setJobFilter(event.target.value)}>
            {['all', 'queued', 'running', 'done', 'failed', 'dead'].map((state) => <option key={state} value={state}>{state === 'all' ? 'All states' : state}</option>)}
          </select>
        </label>
        {visibleJobs.length ? visibleJobs.slice(0, 50).map((job) => {
          const source = sources.find((item) => item.source_id === job.source_id);
          return (
            <article className="crawler-row" key={job.job_id}>
              <div>
                <strong>{source?.name || job.source_id} · <span className={`crawler-state crawler-state--${job.state}`}>{job.state}</span></strong>
                <span>{displayDate(job.started_at || job.finished_at)} · fetched {job.stats?.fetched || 0}, skipped {job.stats?.fetch_skipped_incremental || 0}, fetch failures {job.stats?.fetch_failed || 0}, ingestion failures {job.stats?.ingest_failed || 0}, evidence failures {job.stats?.evidence_failed || 0}</span>
                {job.error && <span className="crawler-error">{job.error}</span>}
              </div>
              <span>
                {job.kind}
                {job.state === 'failed' && (
                  <button type="button" onClick={() => retry(job.job_id)} disabled={retryingJob === job.job_id}>
                    {retryingJob === job.job_id ? 'Retrying…' : 'Retry'}
                  </button>
                )}
              </span>
            </article>
          );
        }) : <p className="crawler-empty">{loading ? 'Loading crawl jobs…' : jobs.length ? 'No jobs match this state.' : 'No crawl jobs have run.'}</p>}
      </div>
    </section>
  );
}
