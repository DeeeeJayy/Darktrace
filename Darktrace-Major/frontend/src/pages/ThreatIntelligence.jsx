import { PageHeader } from './PageShell';
import ThreatBody from '../modules/ThreatIntelligence/ThreatIntelligence'; // Anshu

export default function ThreatIntelligence() {
  return (
    <div className="page">
      <PageHeader
        eyebrow="Crawler output"
        title="Collected Records"
        description="Search normalized records actually collected and stored by the crawler."
      />
      <ThreatBody />
    </div>
  );
}
