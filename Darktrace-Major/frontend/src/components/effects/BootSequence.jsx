// Terminal-style boot sequence shown on first load (click / any key skips).
import { useEffect, useState } from 'react';

const LINES = [
  ['Loading the local dashboard', 'UI'],
  ['Crawler status loads from the backend', 'API'],
  ['Onion collection requires a SOCKS5H Tor proxy', 'TOR'],
  ['No collection starts automatically', 'IDLE'],
];

const STEP = 140; // ms per boot line (was 260: the intro took ~2.9 s on every first visit)

export default function BootSequence({ onDone }) {
  const [shown, setShown] = useState(0);
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduce) {
      onDone();
      return undefined;
    }
    const timers = LINES.map((_, i) => setTimeout(() => setShown(i + 1), 150 + i * STEP));
    timers.push(setTimeout(() => setLeaving(true), 150 + LINES.length * STEP + 250));
    timers.push(setTimeout(onDone, 150 + LINES.length * STEP + 600));
    const skip = () => {
      setLeaving(true);
      timers.push(setTimeout(onDone, 300));
    };
    window.addEventListener('keydown', skip, { once: true });
    window.addEventListener('pointerdown', skip, { once: true });
    return () => {
      timers.forEach(clearTimeout);
      window.removeEventListener('keydown', skip);
      window.removeEventListener('pointerdown', skip);
    };
  }, [onDone]);

  const pct = Math.round((shown / LINES.length) * 100);

  return (
    <div className={`boot ${leaving ? 'is-leaving' : ''}`} role="status" aria-label="Loading DarkTrace">
      <div className="boot-inner">
        <div className="boot-logo glitch is-glitching" data-text="DARKTRACE">
          DARK<b>TRACE</b>
        </div>
        <div className="boot-sub mono">dark web intelligence platform · v0.1.0</div>
        <div className="boot-term mono">
          {LINES.slice(0, shown).map(([text, status]) => (
            <div key={text} className="boot-line">
              <span className="boot-prompt">&gt;</span>
              <span className="boot-text">{text}</span>
              <span className="boot-dots" />
              <span className="boot-status">{status}</span>
            </div>
          ))}
          {shown < LINES.length && (
            <div className="boot-line">
              <span className="boot-prompt">&gt;</span>
              <span className="boot-caret" />
            </div>
          )}
        </div>
        <div className="boot-bar">
          <span style={{ width: `${pct}%` }} />
        </div>
        <div className="boot-foot mono">
          <span>{pct}%</span>
          <span>click or press any key to skip</span>
        </div>
      </div>
    </div>
  );
}
