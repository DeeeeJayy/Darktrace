// Top bar for navigation and the real crawler status.
import { useEffect, useState } from 'react';
import { useApp } from '../../context/AppContext';
import { useCrawlerStatus } from '../../context/CrawlerContext';
import Icon from './Icon';
import { TABS } from './Sidebar';
import { useAuth } from '../../context/AuthContext';

function Clock() {
  const [t, setT] = useState(new Date());
  useEffect(() => {
    const iv = setInterval(() => setT(new Date()), 1000);
    return () => clearInterval(iv);
  }, []);
  return <span className="mono clock">{t.toISOString().slice(11, 19)} UTC</span>;
}

export default function Topbar() {
  const { activeTab, rainEnabled, setRainEnabled, setPaletteOpen } = useApp();
  const { logout } = useAuth();
  const { status: fleetStatus, torStatus } = useCrawlerStatus();
  const tab = TABS.find((t) => t.id === activeTab);
  const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);

  return (
    <>
      <header className="topbar">
        <div className="crumbs">
          <span className="muted">DarkTrace</span>
          <Icon name="chevron" size={14} />
          <strong key={tab.id}>{tab.label}</strong>
        </div>

        <button className="cmd-btn" data-magnetic onClick={() => setPaletteOpen(true)} aria-label="Open command palette">
          <Icon name="search" size={15} />
          <span>Search or run a command…</span>
          <kbd>{isMac ? '⌘' : 'Ctrl'} K</kbd>
        </button>

        <div className="topbar-right">
          <span className={`live-pill ${['running', 'queued'].includes(fleetStatus) ? '' : 'is-off'}`}>
            <i />
            {fleetStatus.toUpperCase()}
          </span>
          <span className={`live-pill ${torStatus?.tor_proxy_configured ? '' : 'is-off'}`} title="Not configured means the backend lacks a valid socks5h:// proxy URL; it does not mean Tor is down">
            <i />
            TOR PROXY {torStatus?.tor_proxy_configured ? 'CONFIGURED' : torStatus ? 'MISSING' : 'CHECKING'}
          </span>
          <Clock />
          <button
            data-magnetic
            className={`icon-btn ${rainEnabled ? 'on' : ''}`}
            onClick={() => setRainEnabled(!rainEnabled)}
            title={rainEnabled ? 'Turn off digital rain' : 'Turn on digital rain'}
            aria-label="Toggle digital rain"
            aria-pressed={rainEnabled}
          >
            <Icon name="rain" />
          </button>
          <button type="button" className="top-btn logout-btn" onClick={logout} title="Sign out of DarkTrace">
            <span aria-hidden="true">↪</span>
            <span>Log out</span>
          </button>
        </div>
      </header>
    </>
  );
}
