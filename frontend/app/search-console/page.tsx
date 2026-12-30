"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Activity, AlertTriangle, ArrowUpRight, Check, ChevronLeft, ChevronRight, CircleHelp, Clock3, ExternalLink, FileSearch, Globe2, RefreshCw, Search, ShieldCheck, UploadCloud } from "lucide-react";
import { PageHeading, Panel, ProjectSelect, ErrorState, EmptyState, Loading } from "@/components/ui";
import { useSelectedProject } from "@/hooks/use-selected-project";
import { api } from "@/services/api";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api";
type Connection = { id: string; email: string; status: string; last_error: string | null; can_submit_sitemaps: boolean };
type Property = { id: string; project_id: string; connection_id: string; account_email: string; site_url: string; property_type: "domain" | "url_prefix"; permission_level: string; connection_status: string; last_successful_sync: string | null };
type GscProperty = { site_url: string; property_type: string; permission_level: string; platform_property: boolean };
type Row = { query?: string; page?: string; country?: string; device?: string; date?: string; clicks: number; impressions: number; ctr: number; position: number };
type Inspection = { id: string; url: string; status: string; coverage_state: string; last_crawl_time?: string; google_canonical?: string; user_canonical?: string; robots_txt_state?: string; indexing_state?: string; page_fetch_state?: string; inspected_at: string };
type Issue = { id: string; url: string; title: string; severity: string; evidence: Record<string, unknown>; probable_cause: string; recommendation: string; code_fix_possible: boolean; rule: string };
type Sitemap = { id: string; sitemap_url: string; source: string; status: string; metadata: { google?: Record<string, unknown>; validation?: { valid?: boolean; error?: string; location_count?: number; urls?: string[] } }; checked_at: string };
type SitemapSubmission = { id: string; sitemap_url: string; status: string; message: string; created_at: string };
type Recommendation = { id: string; title: string; evidence: Record<string, unknown>[]; expected_benefit: string; priority: string; affected_urls: string[]; suggested_action: string; automatable: boolean; source: string };
type Job = { job_id: string; status: string; progress: number; message: string; error: string | null };
type CrawlTask = { task_id: string; status: string; message: string; error: string | null; updated_at: string };
type Monitor = { enabled: boolean; interval_hours: number; next_sync_at: string | null; last_sync_at: string | null; last_success_at: string | null; last_error: string | null };
type Perf = { site_url: string; requested_date_range: { start: string; end: string }; actual_date_range: { start: string | null; end: string | null }; synced_at: string; totals: Row; items: Row[]; total_rows: number; metadata: { note?: string } };
type KeywordOpportunity = { query: string; clicks: number; impressions: number; ctr: number; position: number; pages: Row[]; cannibalization_signal: boolean };

function number(value?: number, digits = 0) { return typeof value === "number" ? value.toLocaleString(undefined, { maximumFractionDigits: digits }) : "—"; }
function percent(value?: number) { return typeof value === "number" ? `${(value * 100).toFixed(2)}%` : "—"; }
function shortDate(value?: string | null) { return value ? new Date(value).toLocaleDateString() : "Not available"; }
function sitemapHasError(item: Sitemap) { const errors = item.metadata.google?.errors; return item.status === "error" || item.metadata.validation?.valid === false || (Array.isArray(errors) && errors.length > 0); }

function TrendChart({ items }: { items: Row[] }) {
  const line = (key: keyof Row) => {
    if (items.length < 2) return "";
    const values = items.map((row) => Number(row[key] || 0));
    const max = Math.max(...values, 1);
    return values.map((value, index) => `${index * (100 / (values.length - 1))},${43 - (value / max) * 37}`).join(" ");
  };
  return <div className="gsc-chart"><div className="gsc-chart-legend"><span><i className="clicks" />Clicks</span><span><i className="impressions" />Impressions</span><span><i className="ctr" />CTR</span><span><i className="position" />Position</span></div>
    {items.length > 1 ? <svg viewBox="0 0 100 48" preserveAspectRatio="none" role="img" aria-label="Search performance trends"><polyline className="chart-line impressions" points={line("impressions")} /><polyline className="chart-line clicks" points={line("clicks")} /><polyline className="chart-line ctr" points={line("ctr")} /><polyline className="chart-line position" points={line("position")} /></svg> : <div className="gsc-empty-chart">No daily Search Console rows were returned for this date range.</div>}
    <div className="gsc-chart-dates"><span>{items[0]?.date || ""}</span><span>{items.at(-1)?.date || ""}</span></div>
  </div>;
}

export default function SearchConsolePage() {
  const router = useRouter();
  const selected = useSelectedProject();
  const [connections, setConnections] = useState<Connection[]>([]);
  const [connectionId, setConnectionId] = useState("");
  const [property, setProperty] = useState<Property | null>(null);
  const [availableProperties, setAvailableProperties] = useState<GscProperty[]>([]);
  const [authenticated, setAuthenticated] = useState(false);
  const [configured, setConfigured] = useState(true);
  const [period, setPeriod] = useState("28d");
  const [customStart, setCustomStart] = useState("");
  const [customEnd, setCustomEnd] = useState("");
  const [perf, setPerf] = useState<Perf | null>(null);
  const [trend, setTrend] = useState<Row[]>([]);
  const [tab, setTab] = useState<"queries" | "pages" | "countries" | "devices">("queries");
  const [rows, setRows] = useState<Row[]>([]);
  const [rowCount, setRowCount] = useState(0);
  const [offset, setOffset] = useState(0);
  const [sortBy, setSortBy] = useState<"clicks" | "impressions" | "ctr" | "position">("clicks");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [pageRows, setPageRows] = useState<Row[]>([]);
  const [previousTotals, setPreviousTotals] = useState<Row | null>(null);
  const [inspections, setInspections] = useState<Inspection[]>([]);
  const [inspectionCounts, setInspectionCounts] = useState<Record<string, number>>({});
  const [discoveredCount, setDiscoveredCount] = useState(0);
  const [discoveredInspectedCount, setDiscoveredInspectedCount] = useState(0);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [sitemaps, setSitemaps] = useState<Sitemap[]>([]);
  const [submissions, setSubmissions] = useState<SitemapSubmission[]>([]);
  const [recommendations, setRecommendations] = useState<Recommendation[]>([]);
  const [opportunities, setOpportunities] = useState<KeywordOpportunity[]>([]);
  const [monitor, setMonitor] = useState<Monitor | null>(null);
  const [syncJobs, setSyncJobs] = useState<Job[]>([]);
  const [crawlJobs, setCrawlJobs] = useState<CrawlTask[]>([]);
  const [sitemapUrl, setSitemapUrl] = useState("");
  const [inspectUrl, setInspectUrl] = useState("");
  const [interval, setInterval] = useState(24);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loaded, setLoaded] = useState(false);
  const userChangedConnection = useRef(false);

  const account = useMemo(() => connections.find((item) => item.id === connectionId) || connections[0], [connections, connectionId]);
  const propertyConnection = useMemo(() => connections.find((item) => item.id === property?.connection_id), [connections, property?.connection_id]);
  const loadStatus = useCallback(async () => {
    const result = await api<{ authenticated: boolean; configured: boolean; connections: Connection[] }>("/search-console/status");
    setAuthenticated(result.authenticated); setConfigured(result.configured); setConnections(result.connections);
    if (result.connections.length) setConnectionId((current) => result.connections.some((item) => item.id === current) ? current : result.connections[0].id);
  }, []);

  useEffect(() => {
    let active = true;
    api<{ authenticated: boolean; configured: boolean; connections: Connection[] }>("/search-console/status").then((result) => {
      if (!active) return;
      setAuthenticated(result.authenticated); setConfigured(result.configured); setConnections(result.connections);
      if (result.connections[0]) setConnectionId(result.connections[0].id);
      const query = new URLSearchParams(window.location.search);
      if (query.get("google_connected")) userChangedConnection.current = true;
      if (query.get("google_connected")) setNotice("Google Search Console account connected.");
      if (query.get("google_error")) setError(query.get("google_error") === "authorization_cancelled" ? "Google authorization was cancelled." : `Google connection failed: ${query.get("google_error")}`);
      if (query.has("google_connected") || query.has("google_error")) window.history.replaceState({}, "", window.location.pathname);
    }).catch((cause: Error) => active && setError(cause.message));
    return () => { active = false; };
  }, []);

  const loadDashboard = useCallback(async (force = false) => {
    if (!selected.projectId || !authenticated || !account) return;
    setError(""); setLoaded(false);
    try {
      const selectedProp = await api<{ connected: boolean; property: Property | null }>(`/search-console/projects/${selected.projectId}/property`);
      setProperty(selectedProp.property);
      if (selectedProp.property && !userChangedConnection.current) setConnectionId(selectedProp.property.connection_id);
      if (!selectedProp.property) { setLoaded(true); return; }
      if (period === "custom" && (!customStart || !customEnd)) { setLoaded(true); return; }
      const custom = period === "custom" ? `&start_date=${customStart}&end_date=${customEnd}` : "";
      const suffix = `?period=${period}${custom}${force ? "&force=true" : ""}`;
      const [performanceResult, inspectionResult, sitemapResult, submissionResult, monitorResult, recommendationResult, keywordResult] = await Promise.all([
        api<Perf>(`/search-console/projects/${selected.projectId}/performance${suffix}`),
        api<{ items: Inspection[]; total_inspected_urls: number; discovered_urls: number; discovered_inspected_urls: number; status_counts: Record<string, number> }>(`/search-console/projects/${selected.projectId}/inspections?limit=500`),
        api<{ items: Sitemap[] }>(`/search-console/projects/${selected.projectId}/sitemaps?refresh=${force || sitemaps.length === 0}`),
        api<{ items: SitemapSubmission[] }>(`/search-console/projects/${selected.projectId}/sitemap-submissions?limit=5`),
        api<{ configuration: Monitor | null; jobs: Job[]; crawl_jobs: CrawlTask[] }>(`/search-console/projects/${selected.projectId}/monitoring`),
        api<{ items: Recommendation[] }>(`/search-console/projects/${selected.projectId}/recommendations`),
        api<{ items: KeywordOpportunity[] }>(`/search-console/projects/${selected.projectId}/keyword-opportunities`),
      ]);
      const issueResult = await api<{ items: Issue[] }>(`/search-console/projects/${selected.projectId}/issues?refresh=${force || issues.length === 0}`);
      setPerf(performanceResult); setTrend(performanceResult.items); setInspections(inspectionResult.items);
      setInspectionCounts(inspectionResult.status_counts); setDiscoveredCount(inspectionResult.discovered_urls);
      setDiscoveredInspectedCount(inspectionResult.discovered_inspected_urls);
      setIssues(issueResult.items); setSitemaps(sitemapResult.items); setMonitor(monitorResult.configuration);
      setSubmissions(submissionResult.items);
      setSyncJobs(monitorResult.jobs); setCrawlJobs(monitorResult.crawl_jobs);
      setInterval(monitorResult.configuration?.interval_hours || 24); setRecommendations(recommendationResult.items);
      setOpportunities(keywordResult.items); setSitemapUrl((value) => value || `${selected.project?.website_url.replace(/\/$/, "")}/sitemap.xml`);
      setLoaded(true);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not load Search Console data"); setLoaded(true); }
  }, [selected.projectId, selected.project?.website_url, authenticated, account, period, customStart, customEnd, sitemaps.length, issues.length]);

  useEffect(() => {
    if (!authenticated || !account || !selected.projectId) return;
    const timer = window.setTimeout(() => { void loadDashboard(); }, 0);
    return () => window.clearTimeout(timer);
  }, [authenticated, account, selected.projectId, period, loadDashboard]);

  useEffect(() => {
    if (!selected.projectId || !property || !loaded) return;
    if (period === "custom" && (!customStart || !customEnd)) return;
    let active = true;
    const view = tab === "queries" ? "queries" : tab;
    const custom = period === "custom" ? `&start_date=${customStart}&end_date=${customEnd}` : "";
    api<{ items: Row[]; total_rows: number }>(`/search-console/projects/${selected.projectId}/performance?period=${period}${custom}&view=${view}&limit=10&offset=${offset}&sort_by=${sortBy}&order=${order}`)
      .then((result) => { if (active) { setRows(result.items); setRowCount(result.total_rows); } })
      .catch((cause: Error) => active && setError(cause.message));
    return () => { active = false; };
  }, [selected.projectId, property, period, customStart, customEnd, tab, offset, loaded, sortBy, order]);

  useEffect(() => {
    if (!selected.projectId || !property || !loaded || !perf?.requested_date_range.start || !perf.requested_date_range.end) return;
    let active = true;
    const start = new Date(`${perf.requested_date_range.start}T00:00:00Z`);
    const end = new Date(`${perf.requested_date_range.end}T00:00:00Z`);
    const days = Math.max(1, Math.round((end.getTime() - start.getTime()) / 86400000) + 1);
    const prevEnd = new Date(start.getTime() - 86400000);
    const prevStart = new Date(prevEnd.getTime() - (days - 1) * 86400000);
    const iso = (value: Date) => value.toISOString().slice(0, 10);
    Promise.all([
      api<Perf>(`/search-console/projects/${selected.projectId}/performance?period=custom&start_date=${iso(prevStart)}&end_date=${iso(prevEnd)}&view=trend&limit=1`),
      api<{ items: Row[] }>(`/search-console/projects/${selected.projectId}/performance?period=${period}${period === "custom" ? `&start_date=${customStart}&end_date=${customEnd}` : ""}&view=pages&limit=50&sort_by=impressions&order=desc`),
    ]).then(([previous, pages]) => {
      if (!active) return;
      setPreviousTotals(previous.totals || null);
      setPageRows(pages.items);
    }).catch(() => { if (active) { setPreviousTotals(null); setPageRows([]); } });
    return () => { active = false; };
  }, [selected.projectId, property, loaded, perf, period, customStart, customEnd]);

  const googleAuthorize = (write = false) => {
    const url = new URL(`${API_URL}/search-console/oauth/authorize`);
    if (selected.projectId) url.searchParams.set("project_id", selected.projectId);
    if (write) {
      url.searchParams.set("sitemap_write", "true");
      const associatedConnectionId = property?.connection_id || connectionId;
      if (associatedConnectionId) url.searchParams.set("connection_id", associatedConnectionId);
    }
    window.location.assign(url.toString());
  };

  const loadProperties = async (id = connectionId) => {
    if (!id) return;
    setBusy("properties"); setError("");
    try {
      const result = await api<{ items: GscProperty[] }>(`/search-console/connections/${id}/properties`);
      setAvailableProperties(result.items.filter((item) => !item.platform_property));
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not load Search Console properties"); }
    finally { setBusy(""); }
  };

  const chooseProperty = async (siteUrl: string) => {
    if (!siteUrl || !selected.projectId || !connectionId) return;
    setBusy("property"); setError("");
    try {
      const result = await api<Property>(`/search-console/projects/${selected.projectId}/property`, { method: "PUT", body: JSON.stringify({ connection_id: connectionId, site_url: siteUrl }) });
      userChangedConnection.current = false; setProperty(result); setNotice(`Selected ${siteUrl}`); await loadDashboard(true);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not select the property"); }
    finally { setBusy(""); }
  };

  const pollJob = async (jobId: string) => {
    for (let i = 0; i < 240; i++) {
      const job = await api<Job>(`/search-console/jobs/${jobId}`);
      setNotice(job.message);
      if (job.status === "completed") return;
      if (job.status === "failed") throw new Error(job.error || job.message || "Search Console job failed");
      await new Promise((resolve) => window.setTimeout(resolve, 1800));
    }
    throw new Error("The job is still running. Refresh the dashboard to see its latest status.");
  };

  const runSync = async () => {
    if (!selected.projectId) return;
    setBusy("sync"); setError("");
    try {
      // Performance GET performs the real Google Search Analytics sync. Avoid
      // routing the interactive button through Celery/Redis: if a worker is
      // unavailable, polling a queued job leaves the UI stuck on “Syncing…”.
      await loadDashboard(true);
      setNotice("Search Console synchronization completed.");
    }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Synchronization failed"); }
    finally { setBusy(""); }
  };

  const inspect = async (all = false) => {
    if (!selected.projectId) return;
    setBusy("inspect"); setError("");
    try {
      const result = await api<{ status: string; items?: Inspection[]; job_id?: string }>(`/search-console/projects/${selected.projectId}/inspect`, { method: "POST", body: JSON.stringify({ urls: all ? [] : [inspectUrl], force: true }) });
      if (result.job_id) await pollJob(result.job_id);
      setInspectUrl(""); await loadDashboard(true); setNotice("URL inspection completed. Google inspection does not force indexing.");
    } catch (cause) { setError(cause instanceof Error ? cause.message : "URL inspection failed"); }
    finally { setBusy(""); }
  };

  const inspectAgain = async (url: string) => {
    if (!selected.projectId) return;
    setBusy(`inspect:${url}`); setError("");
    try {
      await api(`/search-console/projects/${selected.projectId}/inspect`, { method: "POST", body: JSON.stringify({ urls: [url], force: true }) });
      await loadDashboard(true); setNotice("Google URL Inspection was refreshed. It does not force indexing.");
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not inspect this URL"); }
    finally { setBusy(""); }
  };

  const submitSitemap = async (event: React.FormEvent) => {
    event.preventDefault(); if (!selected.projectId) return;
    setBusy("submit"); setError("");
    try {
      await api(`/search-console/projects/${selected.projectId}/sitemaps/submit`, { method: "POST", body: JSON.stringify({ sitemap_url: sitemapUrl }) });
      await loadDashboard(true); setNotice("Google accepted the sitemap submission request. Submission does not guarantee indexing.");
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not submit the sitemap"); }
    finally { setBusy(""); }
  };

  const configureMonitoring = async (enabled: boolean) => {
    if (!selected.projectId) return;
    setBusy("monitor"); setError("");
    try { const result = await api<Monitor>(`/search-console/projects/${selected.projectId}/monitoring`, { method: "PUT", body: JSON.stringify({ enabled, interval_hours: interval }) }); setMonitor(result); setNotice(enabled ? "Scheduled monitoring enabled." : "Scheduled monitoring paused."); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Could not update monitoring"); }
    finally { setBusy(""); }
  };

  const generateRecommendations = async () => {
    if (!selected.projectId) return;
    setBusy("recommendations"); setError("");
    try { const result = await api<{ items: Recommendation[] }>(`/search-console/projects/${selected.projectId}/recommendations/generate`, { method: "POST" }); setRecommendations((items) => [...result.items, ...items]); setNotice(`${result.items.length} evidence-backed recommendations generated.`); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Could not generate recommendations"); }
    finally { setBusy(""); }
  };

  const startCodeFix = async (issue: Issue) => {
    if (!selected.projectId) return;
    setBusy(issue.id); setError("");
    try { const result = await api<{ workspace_id: string; job_id: string }>(`/search-console/projects/${selected.projectId}/issues/${issue.id}/code-fix`, { method: "POST" }); router.push(`/source?projectId=${encodeURIComponent(selected.projectId)}&workspaceId=${encodeURIComponent(result.workspace_id)}&jobId=${encodeURIComponent(result.job_id)}`); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Could not start source fix generation"); }
    finally { setBusy(""); }
  };

  const disconnect = async (id: string) => {
    setBusy("disconnect"); setError("");
    try { await api(`/search-console/disconnect/${id}`, { method: "POST" }); userChangedConnection.current = false; setProperty(null); await loadStatus(); setNotice("Google account disconnected."); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Could not disconnect account"); }
    finally { setBusy(""); }
  };

  const indexed = inspectionCounts["Indexed"] || 0;
  const nonIndexed = Object.entries(inspectionCounts).filter(([key]) => key !== "Indexed" && key !== "Unknown or inspection unavailable").reduce((sum, [, value]) => sum + value, 0);
  const issueErrors = issues.filter((item) => ["Critical", "High"].includes(item.severity)).length;

  return <>
    <PageHeading eyebrow="GOOGLE SEARCH CONSOLE" title="Search performance & indexing" description="Connect first-party Google search data with your crawl and SEO findings." action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />}
    {error && <ErrorState message={error} retry={() => { setError(""); void loadDashboard(true); }} />}
    {notice && <div className="gsc-notice" role="status"><Check size={15} />{notice}<button onClick={() => setNotice("")} aria-label="Dismiss">×</button></div>}
    {!selected.loading && !selected.projects.length ? <EmptyState title="Add a project to continue" detail="Search Console properties are associated with an existing website project." href="/add-website" cta="Add website" /> : !configured ? <Panel className="gsc-setup"><Globe2 size={24} /><h2>Google OAuth is not configured</h2><p>Set the server-side Google OAuth variables and restart the backend to enable the connection flow.</p><code>GOOGLE_OAUTH_ENABLED · GOOGLE_CLIENT_ID · GOOGLE_CLIENT_SECRET · GOOGLE_REDIRECT_URI · GOOGLE_TOKEN_ENCRYPTION_KEY</code></Panel> : <>
      <Panel className="gsc-connection"><div className="gsc-connection-icon"><ShieldCheck size={19} /></div><div className="gsc-connection-main"><p className="eyebrow">ACCOUNT CONNECTION</p><h2>{account ? account.email : "Connect Google Search Console"}</h2><p>{account ? `${account.status === "connected" ? "Connected" : "Reconnect required"} · Tokens are stored encrypted by the backend` : "Authorize an account to access properties it can already view in Search Console."}</p>{property && <div className="gsc-property-chip"><Globe2 size={13} /><span>{property.site_url}</span><small>{property.account_email} · {property.property_type.replace("_", " ")} · {property.permission_level}</small></div>}</div>
        <div className="gsc-connection-actions">{account ? <><select className="select" aria-label="Google account" value={connectionId} onChange={(event) => { userChangedConnection.current = true; setConnectionId(event.target.value); setAvailableProperties([]); }}><option value="">Choose account</option>{connections.map((item) => <option key={item.id} value={item.id}>{item.email}</option>)}</select><button className="button button-quiet" disabled={busy === "properties"} onClick={() => void loadProperties()}>{busy === "properties" ? "Loading…" : property ? "Change property" : "Choose property"}</button><button className="button button-quiet" disabled={busy === "disconnect"} onClick={() => void disconnect(account.id)}>Disconnect</button><button className="button button-primary" onClick={() => googleAuthorize(false)}>Connect another account</button></> : <button className="button button-primary" onClick={() => googleAuthorize(false)}><Globe2 size={15} />Connect Google Search Console</button>}</div>
      </Panel>
      {availableProperties.length > 0 && <Panel className="gsc-property-picker"><strong>Select a property returned by Google</strong><div className="gsc-property-list">{availableProperties.map((item) => <button key={item.site_url} disabled={busy === "property"} onClick={() => void chooseProperty(item.site_url)}><span>{item.site_url}</span><small>{item.property_type.replace("_", " ")} · {item.permission_level}</small><ArrowUpRight size={15} /></button>)}</div></Panel>}
      {!authenticated && <Panel className="gsc-empty"><CircleHelp size={21} /><h2>Sign in through Google to connect an account</h2><p>Searchlight uses your Google identity for the Search Console session. It requests read access first.</p><button className="button button-primary" onClick={() => googleAuthorize(false)}>Continue with Google</button></Panel>}
      {authenticated && !property && <Panel className="gsc-empty"><Search size={21} /><h2>Choose a property for {selected.project?.name || "this project"}</h2><p>Only properties Google returns for the selected account can be associated. The property must cover {selected.project?.website_url}.</p>{account && <button className="button button-primary" onClick={() => void loadProperties()}>{busy === "properties" ? "Loading properties…" : "List accessible properties"}</button>}</Panel>}
      {authenticated && property && <>
        {!loaded ? <Loading label="Loading Google Search Console data" /> : <>
          <div className="gsc-toolbar"><label className="filter-label">Date range<select className="select" value={period} onChange={(event) => { setPeriod(event.target.value); setOffset(0); }}><option value="7d">Last 7 days</option><option value="28d">Last 28 days</option><option value="3m">Last 3 months</option><option value="6m">Last 6 months</option><option value="custom">Custom range</option></select></label>{period === "custom" && <><label className="filter-label">From<input className="select" type="date" value={customStart} onChange={(event) => setCustomStart(event.target.value)} /></label><label className="filter-label">To<input className="select" type="date" value={customEnd} onChange={(event) => setCustomEnd(event.target.value)} /></label></>}<span>Actual data: {perf?.actual_date_range.start || "No rows"} to {perf?.actual_date_range.end || "No rows"}</span><button className="button button-quiet" disabled={!!busy} onClick={() => void runSync()}><RefreshCw size={14} className={busy === "sync" ? "spin" : ""} />{busy === "sync" ? "Syncing…" : "Sync now"}</button></div>
          <div className="gsc-stat-grid">{[["Total clicks", number(perf?.totals.clicks), "How many times people clicked a search result"], ["Impressions", number(perf?.totals.impressions), "How many times a result was shown"], ["Average CTR", percent(perf?.totals.ctr), "Clicks divided by impressions"], ["Average position", number(perf?.totals.position, 1), "Average ranking position reported by Google"]].map(([label, value, hint]) => <Panel className="gsc-stat" key={label}><span>{label}</span><strong>{value}</strong><small>{hint}</small></Panel>)}</div>
          <Panel><div className="panel-heading"><div><p className="eyebrow">HOW TO READ THESE NUMBERS</p><h2>Search Console metrics</h2></div></div><p className="gsc-source-note">Clicks, impressions, CTR, and position are first-party Google Search Console values for the selected property and date range. They are not estimates. AI recommendations below are separate hypotheses and are labeled as such.</p>{previousTotals && <p className="gsc-source-note">Previous period comparison: clicks {number(previousTotals.clicks)} · impressions {number(previousTotals.impressions)} · CTR {percent(previousTotals.ctr)} · position {number(previousTotals.position, 1)}. Current period: clicks {number(perf?.totals.clicks)} · impressions {number(perf?.totals.impressions)}.</p>}<p className="gsc-source-note">Search appearance breakdowns are shown only when Google returns them. This sync currently stores query, page, country, device, and daily trend rows.</p></Panel>
          <Panel className="gsc-performance"><div className="panel-heading"><div><p className="eyebrow">PERFORMANCE OVER TIME</p><h2>Search visibility trends</h2></div><small>Daily rows may be omitted when Google has no data.</small></div><TrendChart items={trend} /><div className="gsc-source-note">{perf?.metadata.note} Requested {perf?.requested_date_range.start} to {perf?.requested_date_range.end}; data can be delayed.</div></Panel>
          <div className="gsc-overview-grid"><Panel><div className="panel-heading"><div><p className="eyebrow">TOP PAGES</p><h2>Highest-impression pages</h2></div></div>{pageRows.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>PAGE</th><th>CLICKS</th><th>IMPRESSIONS</th><th>CTR</th></tr></thead><tbody>{pageRows.slice(0, 8).map((row) => <tr key={row.page}><td>{row.page}</td><td>{number(row.clicks)}</td><td>{number(row.impressions)}</td><td>{percent(row.ctr)}</td></tr>)}</tbody></table></div> : <p className="gsc-muted">No page rows were returned for this date range.</p>}</Panel><Panel><div className="panel-heading"><div><p className="eyebrow">UNDERPERFORMING PAGES</p><h2>High impressions, lower CTR</h2></div></div>{pageRows.filter((row) => row.impressions >= 10 && row.ctr < (perf?.totals.ctr || 0)).slice(0, 8).length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>PAGE</th><th>IMPRESSIONS</th><th>CTR</th><th>POSITION</th></tr></thead><tbody>{pageRows.filter((row) => row.impressions >= 10 && row.ctr < (perf?.totals.ctr || 0)).slice(0, 8).map((row) => <tr key={`low-${row.page}`}><td>{row.page}</td><td>{number(row.impressions)}</td><td>{percent(row.ctr)}</td><td>{number(row.position, 1)}</td></tr>)}</tbody></table></div> : <p className="gsc-muted">No underperforming pages matched the current threshold of at least 10 impressions and CTR below the property average.</p>}</Panel></div>
          <div className="gsc-overview-grid"><Panel><div className="panel-heading"><div><p className="eyebrow">INDEXING OVERVIEW</p><h2>URL inspection coverage</h2></div><FileSearch size={18} className="heading-icon" /></div><div className="gsc-index-stats"><div><strong>{number(inspectionCounts.total_inspected || inspections.length)}</strong><small>Distinct inspected URLs</small></div><div><strong>{number(discoveredCount)}</strong><small>Discovered by latest crawl</small></div><div><strong>{number(indexed)}</strong><small>Indexed</small></div><div><strong>{number(nonIndexed)}</strong><small>Non-indexed status</small></div><div><strong>{number(Math.max(0, discoveredCount - discoveredInspectedCount))}</strong><small>Awaiting inspection</small></div></div><div className="gsc-inspect-form"><input value={inspectUrl} onChange={(event) => setInspectUrl(event.target.value)} placeholder="https://example.com/page" aria-label="URL to inspect" /><button className="button button-primary" disabled={!!busy || !inspectUrl.trim()} onClick={() => void inspect(false)}><Search size={14} />Inspect URL</button><button className="button button-quiet" disabled={!!busy || !discoveredCount} onClick={() => void inspect(true)}>{busy === "inspect" ? "Inspecting…" : "Inspect discovered URLs"}</button></div><div className="gsc-status-chips">{Object.entries(inspectionCounts).filter(([key]) => key !== "total_inspected").map(([key, value]) => <span key={key}><strong>{value}</strong>{key}</span>)}</div><p className="gsc-source-note">Inspected URLs are separate from the {number(discoveredCount)} URLs found in the latest crawl. Inspection reads Google’s known index state; it does not force indexing.</p></Panel>
            <Panel><div className="panel-heading"><div><p className="eyebrow">SITEMAPS</p><h2>Discovery and submission</h2></div><UploadCloud size={18} className="heading-icon" /></div><div className="gsc-sitemap-stats"><div><strong>{sitemaps.length}</strong><small>Discovered / listed</small></div><div><strong>{sitemaps.filter((item) => item.source === "google").length}</strong><small>Listed in Google</small></div><div><strong>{sitemaps.filter(sitemapHasError).length}</strong><small>Validation / Google errors</small></div></div>{sitemaps.length ? <div className="gsc-sitemap-list">{sitemaps.slice(0, 4).map((item) => { const googleErrors = item.metadata.google?.errors; const submitted = item.metadata.google?.lastSubmitted; const downloaded = item.metadata.google?.lastDownloaded; return <div key={item.id}><span className={sitemapHasError(item) ? "error-dot" : "success-dot"} /><a href={item.sitemap_url} target="_blank" rel="noreferrer">{item.sitemap_url}</a><small>{item.status}{item.metadata.validation?.location_count !== undefined ? ` · ${item.metadata.validation.location_count} locations` : ""}</small>{typeof submitted === "string" && <small>Submitted {shortDate(submitted)}{typeof downloaded === "string" ? ` · Downloaded ${shortDate(downloaded)}` : ""}</small>}{item.metadata.validation?.error && <em>{item.metadata.validation.error}</em>}{Array.isArray(googleErrors) && googleErrors.length > 0 && <em>Google errors: {googleErrors.join(", ")}</em>}</div>; })}</div> : <p className="gsc-muted">No sitemap records yet. Refresh to discover robots.txt references and sitemap.xml.</p>}<div className="gsc-sitemap-actions"><button className="button button-quiet" disabled={!!busy} onClick={() => void loadDashboard(true)}>Refresh sitemap info</button>{propertyConnection?.can_submit_sitemaps ? <form onSubmit={(event) => void submitSitemap(event)}><input value={sitemapUrl} onChange={(event) => setSitemapUrl(event.target.value)} aria-label="Sitemap URL" /><button className="button button-primary" disabled={busy === "submit" || !sitemapUrl.trim()}>{busy === "submit" ? "Submitting…" : "Submit sitemap"}</button></form> : <button className="button button-quiet" onClick={() => googleAuthorize(true)}>Authorize sitemap submission</button>}</div><p className="gsc-source-note">Sitemap submission requests are validated and require the broader Search Console permission. Submission does not guarantee indexing.</p>{submissions.length > 0 && <div className="gsc-submission-history"><strong>Recent submission history</strong>{submissions.map((item) => <div key={item.id}><span className={item.status === "submitted" ? "success-dot" : "error-dot"} /><span>{item.sitemap_url}</span><small>{item.status} · {shortDate(item.created_at)}</small></div>)}</div>}</Panel></div>
          <Panel className="gsc-data-panel"><div className="panel-heading"><div><p className="eyebrow">SEARCH PERFORMANCE DETAILS</p><h2>Queries, pages, countries and devices</h2></div><span className="panel-count">{number(rowCount)} returned rows</span></div><div className="gsc-tabs">{(["queries", "pages", "countries", "devices"] as const).map((item) => <button className={tab === item ? "active" : ""} key={item} onClick={() => { setTab(item); setOffset(0); }}>{item}</button>)}</div><div className="toolbar"><label className="filter-label">Sort<select className="select" value={sortBy} onChange={(event) => { setSortBy(event.target.value as typeof sortBy); setOffset(0); }}><option value="clicks">Clicks</option><option value="impressions">Impressions</option><option value="ctr">CTR</option><option value="position">Position</option></select></label><label className="filter-label">Order<select className="select" value={order} onChange={(event) => { setOrder(event.target.value as typeof order); setOffset(0); }}><option value="desc">High to low</option><option value="asc">Low to high</option></select></label></div><div className="table-wrap"><table className="data-table"><thead><tr><th>{tab === "queries" ? "QUERY" : tab === "pages" ? "PAGE" : tab.toUpperCase()}</th><th>CLICKS</th><th>IMPRESSIONS</th><th>CTR</th><th>POSITION</th></tr></thead><tbody>{rows.map((row, index) => <tr key={`${row.query || row.page || row.country || row.device}-${index}`}><td>{row.query || row.page || row.country || row.device}</td><td>{number(row.clicks)}</td><td>{number(row.impressions)}</td><td>{percent(row.ctr)}</td><td>{number(row.position, 1)}</td></tr>)}{!rows.length && <tr><td colSpan={5}>Google returned no rows for this view and date range.</td></tr>}</tbody></table></div><div className="gsc-pagination"><span>{offset + 1}–{Math.min(offset + rows.length, rowCount)} of {rowCount} returned rows</span><button className="button button-quiet" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 10))}><ChevronLeft size={14} />Previous</button><button className="button button-quiet" disabled={offset + 10 >= rowCount} onClick={() => setOffset(offset + 10)}>Next<ChevronRight size={14} /></button></div><p className="gsc-source-note">Search Console may omit anonymized and lower-ranked rows. Tables paginate only the rows returned by Google.</p></Panel>
          <div className="gsc-overview-grid"><Panel><div className="panel-heading"><div><p className="eyebrow">INDEXING ISSUES</p><h2>Actionable crawl and Google findings</h2></div><span className="severity-badge high"><i />{issueErrors} high severity</span></div>{issues.length ? <div className="gsc-issue-list">{issues.map((issue) => <article key={issue.id}><div><span className={`severity-badge ${issue.severity.toLowerCase()}`}><i />{issue.severity}</span><h3>{issue.title}</h3><a href={issue.url} target="_blank" rel="noreferrer">{issue.url} <ExternalLink size={11} /></a></div><p><strong>Evidence:</strong> {JSON.stringify(issue.evidence)}</p><p><strong>Probable cause:</strong> {issue.probable_cause}</p><p><strong>Recommended:</strong> {issue.recommendation}</p><button className="button button-quiet" disabled={busy === `inspect:${issue.url}`} onClick={() => void inspectAgain(issue.url)}><Search size={13} />Inspect again</button>{issue.code_fix_possible && <button className="button button-quiet" disabled={busy === issue.id} onClick={() => void startCodeFix(issue)}>{busy === issue.id ? "Preparing fix…" : "Generate reviewed code fix"}<ArrowUpRight size={13} /></button>}</article>)}</div> : <p className="gsc-muted">No saved indexing issues. Refresh the sitemap data or inspect URLs to build a combined report.</p>}</Panel>
            <Panel><div className="panel-heading"><div><p className="eyebrow">SEO OPPORTUNITIES</p><h2>Recommendations grounded in retrieved data</h2></div><button className="button button-quiet" disabled={busy === "recommendations"} onClick={() => void generateRecommendations()}>{busy === "recommendations" ? "Generating…" : "Generate"}</button></div>{recommendations.length ? <div className="gsc-recommendations">{recommendations.slice(0, 8).map((item) => <article key={item.id}><span className={`severity-badge ${item.priority.toLowerCase()}`}><i />{item.priority}</span><h3>{item.title}</h3><p>{item.suggested_action}</p><small>{item.expected_benefit}</small><details><summary>Evidence ({item.evidence.length})</summary><pre>{JSON.stringify(item.evidence, null, 2)}</pre></details>{item.affected_urls.map((url) => <a key={url} href={url} target="_blank" rel="noreferrer">{url}</a>)}</article>)}</div> : <p className="gsc-muted">Generate recommendations after Search Console data or indexing results are available. AI actions are hypotheses; reported evidence remains linked.</p>}</Panel></div>
          <div className="gsc-overview-grid"><Panel><div className="panel-heading"><div><p className="eyebrow">FIRST-PARTY KEYWORDS</p><h2>Query opportunities</h2></div><a className="gsc-link" href="/keywords">Open keyword research <ArrowUpRight size={13} /></a></div>{opportunities.length ? <div className="gsc-keywords">{opportunities.slice(0, 8).map((item) => <article key={item.query}><strong>{item.query}</strong><span>{number(item.impressions)} impressions</span><span>{number(item.clicks)} clicks</span><span>{percent(item.ctr)} CTR</span>{item.cannibalization_signal && <em>Multiple pages returned for this query</em>}<small>{item.pages.map((page) => page.page).join(" · ") || "Page mapping was not returned"}</small></article>)}</div> : <p className="gsc-muted">Sync Search Console performance to see queries with impressions and query-to-page mappings.</p>}<p className="gsc-source-note">Search volume, CPC and keyword difficulty remain unavailable unless an optional external provider is configured.</p></Panel>
            <Panel><div className="panel-heading"><div><p className="eyebrow">CONTINUOUS MONITORING</p><h2>Sync schedule and job health</h2></div><Activity size={17} className="heading-icon" /></div><div className="gsc-monitor-row"><label>Frequency<select className="select" value={interval} onChange={(event) => setInterval(Number(event.target.value))}><option value={6}>Every 6 hours</option><option value={12}>Every 12 hours</option><option value={24}>Daily</option><option value={48}>Every 2 days</option><option value={72}>Every 3 days</option><option value={168}>Weekly</option></select></label><button className={`button ${monitor?.enabled ? "button-quiet" : "button-primary"}`} disabled={busy === "monitor"} onClick={() => void configureMonitoring(!monitor?.enabled)}>{monitor?.enabled ? "Pause monitoring" : "Enable monitoring"}</button></div><div className="gsc-monitor-status"><span><Clock3 size={13} />Last sync <strong>{shortDate(monitor?.last_sync_at || property.last_successful_sync)}</strong></span><span><Clock3 size={13} />Next sync <strong>{monitor?.enabled ? shortDate(monitor.next_sync_at) : "Paused"}</strong></span><span><Check size={13} />Last success <strong>{shortDate(monitor?.last_success_at)}</strong></span>{monitor?.last_error && <span className="monitor-error"><AlertTriangle size={13} />{monitor.last_error}</span>}</div>{(syncJobs.length > 0 || crawlJobs.length > 0) && <div className="gsc-recent-jobs"><strong>Recent background jobs</strong>{[...syncJobs.slice(0, 3).map((job) => ({ id: job.job_id, kind: "Search Console", status: job.status, message: job.message, error: job.error })), ...crawlJobs.slice(0, 3).map((job) => ({ id: job.task_id, kind: "Website crawl", status: job.status, message: job.message, error: job.error }))].slice(0, 5).map((job) => <div key={job.id}><span>{job.kind}</span><strong className={job.status === "failed" ? "failed" : ""}>{job.status}</strong><small>{job.error || job.message}</small></div>)}</div>}<p className="gsc-source-note">Scheduled runs crawl the website, sync performance and sitemap status, and inspect up to ten stale URLs. Quota limits and six-day inspection caching keep Google calls bounded.</p></Panel></div>
        </>}
      </>}
    </>}
  </>;
}
