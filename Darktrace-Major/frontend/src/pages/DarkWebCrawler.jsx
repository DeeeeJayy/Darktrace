import { PageHeader } from './PageShell';
import CrawlerTab from '../modules/DarkWebCrawler/CrawlerTab'; // Himanshu

export default function DarkWebCrawler() {
  return (
    <div className="page">
      <PageHeader
        eyebrow="Collection"
        title="Dark Web Crawler"
        description="Paste an onion URL, select a current approved authorization, queue a bounded crawl, and review the observed page text and content cues."
      />
      <div className="crawler-host">
        <CrawlerTab />
      </div>
    </div>
  );
}
