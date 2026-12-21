"use client";
import { useEffect, useState } from "react";
import { Activity, Clock3, Database, ExternalLink, Info, Layers3, RefreshCw, ShieldCheck } from "lucide-react";
import { api } from "@/services/api";
import { ErrorState, Loading, PageHeading, Panel } from "@/components/ui";

type Config = { app_env: string; crawler_max_pages: number; crawler_delay: number; crawler_max_concurrency: number; ai: { primary_provider: string } };
export default function GeneralSettingsPage() {
  const [config, setConfig] = useState<Config | null>(null); const [error, setError] = useState(""); const load = () => api<Config>("/settings").then(setConfig).catch((e: Error) => setError(e.message)); useEffect(() => { void load(); }, []);
  const backendOrigin = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api").replace(/\/api\/?$/, "");
  return <><PageHeading eyebrow="PREFERENCES" title="General settings" description="Runtime configuration reported by the backend. Secrets are kept server side." action={<button className="button button-quiet" onClick={() => { setError(""); void load(); }}><RefreshCw size={15} />Refresh</button>} />
    {error && <ErrorState message={error} retry={load} />}{!config && !error && <Loading />}{config && <>
      <Panel className="settings-summary"><div className="panel-heading"><div><p className="eyebrow">APPLICATION</p><h2>Runtime overview</h2></div><ShieldCheck size={18} className="heading-icon" /></div><div className="settings-grid"><Setting label="Environment" value={config.app_env} icon={<Layers3 size={16} />} /><Setting label="Primary AI provider" value={config.ai.primary_provider} icon={<Activity size={16} />} /><Setting label="Maximum crawl pages" value={String(config.crawler_max_pages)} icon={<Database size={16} />} /><Setting label="Delay between requests" value={`${config.crawler_delay}s`} icon={<Clock3 size={16} />} /><Setting label="Crawler concurrency" value={String(config.crawler_max_concurrency)} icon={<Activity size={16} />} /></div></Panel>
      <Panel className="notice-panel"><Info size={17} /><div><strong>Environment settings are managed by deployment configuration</strong><p>Adjust backend variables in your local .env file or deployment secret store, then restart the backend and worker to apply changes.</p></div></Panel>
      <Panel className="settings-links"><div><h2>Useful destinations</h2><p>Operational status and interactive API documentation.</p></div><div className="settings-link-row"><a href={`${backendOrigin}/docs`} target="_blank" rel="noreferrer">FastAPI Swagger docs <ExternalLink size={14} /></a><a href={`${backendOrigin}/api/health`} target="_blank" rel="noreferrer">Backend health <ExternalLink size={14} /></a></div></Panel>
    </>}
  </>;
}
function Setting({ label, value, icon }: { label: string; value: string; icon: React.ReactNode }) { return <div className="setting-item"><span>{icon}</span><div><small>{label}</small><strong>{value}</strong></div></div>; }

