import { PageHeader } from './PageShell';
import CommandCenterBody from '../modules/CommandCenter/CommandCenter';

export default function CommandCenter() {
  return (
    <div className="page">
      <PageHeader
        eyebrow="Operations overview"
        title="Command Center"
        description="Actual source, job and ingestion status reported by the backend crawler pipeline."
      />
      <CommandCenterBody />
    </div>
  );
}
