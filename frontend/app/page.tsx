"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowDownRight, ArrowRight, ArrowUpRight, Clock3, FileSearch2, Globe2, Plus, ScanSearch, Sparkles, TriangleAlert } from "lucide-react";
import { api } from "@/services/api";
import type { DashboardData } from "@/types";
import { ErrorState, Loading, PageHeading, Panel } from "@/components/ui";

const fmt = (value: string | null) => value ? new Date(value).toLocaleString() : "No audits yet";

export default function DashboardPage() {
  const [data, setData] = useState<DashboardData | null>(null);
  const [error, setError] = useState("");
  const load = () => { setError(""); api<DashboardData>("/dashboard").then((result) => setData(result)).catch((e: Error) => setError(e.message)); };
  useEffect(() => { api<DashboardData>("/dashboard").then((result) => setData(result)).catch((e: Error) => setError(e.message)); }, []);
  return <>
    <PageHeading eyebrow="WORKSPACE OVERVIEW" title="Overview" description="Here’s what’s happening across your websites today." action={<Link href="/add-website" className="button button-primary"><Plus size={16} />Add website</Link>} />
    {error && <ErrorState message={`Dashboard data could not load: ${error}`} retry={load} />}
    {!data && !error && <Loading label="Loading dashboard" />}
    {data && <>
      <div className="stat-grid">
        <Stat label="Total projects" value={data.total_projects} hint="Websites in your workspace" icon={<Globe2 size={18} />} tone="violet" href="/projects" />
        <Stat label="Pages crawled" value={data.total_pages} hint="Saved crawl page records" icon={<ScanSearch size={18} />} tone="blue" href="/projects" />
        <Stat label="Detected issues" value={data.total_issues} hint="Across saved audit results" icon={<TriangleAlert size={18} />} tone="orange" href="/issues" />
        <Stat label="Critical issues" value={data.critical_issues} hint="Require prompt review" icon={<FileSearch2 size={18} />} tone="red" href="/issues" />
      </div>
      <div className="dashboard-grid">
        <Panel className="recent-projects-panel"><div className="panel-heading"><div><p className="eyebrow">YOUR WEBSITES</p><h2>Recent projects</h2></div><Link className="text-link" href="/projects">View all <ArrowRight size={14} /></Link></div>
          {data.recent_projects.length ? <div className="project-list">{data.recent_projects.map((project) => <Link href={`/projects/${project.id}`} className="project-list-item" key={project.id}><span className="project-favicon">{project.domain.slice(0, 1).toUpperCase()}</span><span className="project-name"><strong>{project.name}</strong><small>{project.domain}</small></span><span className="project-audit-time"><small>Last audit</small><strong>{fmt(project.last_audit_at)}</strong></span><ArrowUpRight size={16} className="row-arrow" /></Link>)}</div> : <div className="inline-empty"><Globe2 size={19} /><span>No projects yet. Add a website to start an audit.</span><Link href="/add-website">Add website</Link></div>}
        </Panel>
        <Panel><div className="panel-heading"><div><p className="eyebrow">LATEST REPORT</p><h2>Audit snapshot</h2></div><span className={`mini-status ${data.latest_audit?.status === "completed" ? "complete" : "muted"}`}>{data.latest_audit?.status || "No audit"}</span></div>
          {data.latest_audit ? <><div className="score-summary"><div className="score-circle" style={{ "--score": `${data.latest_audit.score ?? 0}%` } as React.CSSProperties}><span>{data.latest_audit.score ?? "—"}<small>/100</small></span></div><div><strong>{String(data.latest_audit.summary?.issues_total ?? 0)} findings</strong><p>Generated {fmt(data.latest_audit.created_at)}</p><Link href={`/audit/${data.latest_audit.id}`} className="text-link">Open report <ArrowRight size={14} /></Link></div></div><div className="severity-meter">{(["Critical", "High", "Medium", "Low", "Informational"] as const).map((level) => { const counts = (data.latest_audit?.summary?.severity_counts || {}) as Record<string, number>; const count = Number(counts[level] || 0); return <span key={level} title={`${level}: ${count}`} className={`sev-segment sev-${level.toLowerCase()} ${count === 0 ? "empty" : ""}`} style={{ flexGrow: Math.max(0.08, count) }} />; })}</div><div className="severity-legend">{["Critical", "High", "Medium", "Low", "Informational"].map((level) => <span key={level}><i className={`legend-dot sev-${level.toLowerCase()}`} />{level} {String(((data.latest_audit?.summary?.severity_counts || {}) as Record<string, number>)[level] || 0)}</span>)}</div></> : <div className="empty-state compact"><span className="empty-icon"><FileSearch2 size={21} /></span><h3>Nothing audited yet</h3><p>Your latest audit summary will appear here after the first run.</p><Link className="button button-primary" href="/projects"><ScanSearch size={15} />Choose a project</Link></div>}
        </Panel>
      </div>
      <div className="dashboard-grid lower-grid">
        <Panel><div className="panel-heading"><div><p className="eyebrow">BACKGROUND WORK</p><h2>Recent activity</h2></div><span className="panel-count">{data.recent_activity.length} tasks</span></div>
          {data.recent_activity.length ? <div className="activity-list">{data.recent_activity.map((task) => <div className="activity-item" key={task.task_id}><span className={`activity-icon ${task.status === "completed" ? "done" : task.status === "failed" ? "failed" : "working"}`}><Clock3 size={15} /></span><div><strong>{task.task_type === "audit" ? "Website audit" : task.task_type === "crawl" ? "Website crawl" : "Keyword research"}</strong><small>{task.message}</small></div><span className={`task-status ${task.status}`}>{task.status}</span></div>)}</div> : <div className="inline-empty"><ActivityFallback />No recent tasks. Start a crawl or audit from a project.</div>}
        </Panel>
        <Panel className="quick-start-panel"><div className="panel-heading"><div><p className="eyebrow">GET STARTED</p><h2>Build your search toolkit</h2></div><Sparkles size={18} className="sparkle-muted" /></div><p className="quick-intro">Run a crawl to build evidence, then explore technical issues and content signals in one place.</p><div className="quick-links"><QuickLink href="/projects" icon={<Globe2 size={16} />} label="Manage projects" detail="Add or edit a website" /><QuickLink href="/keywords" icon={<ArrowDownRight size={16} />} label="Explore keywords" detail="Create seed based ideas" /><QuickLink href="/settings/ai" icon={<Sparkles size={16} />} label="Configure AI" detail="Connect an available provider" /></div></Panel>
      </div>
    </>}
  </>;
}
function Stat({ label, value, hint, icon, tone, href }: { label: string; value: number; hint: string; icon: React.ReactNode; tone: string; href: string }) { return <Link href={href} className="stat-card"><div className={`stat-icon ${tone}`}>{icon}</div><span className="stat-label">{label}</span><strong className="stat-value">{value.toLocaleString()}</strong><span className="stat-hint">{hint}</span><ArrowUpRight size={15} className="stat-arrow" /></Link>; }
function QuickLink({ href, icon, label, detail }: { href: string; icon: React.ReactNode; label: string; detail: string }) { return <Link href={href} className="quick-link"><span>{icon}</span><span><strong>{label}</strong><small>{detail}</small></span><ArrowRight size={14} /></Link>; }
function ActivityFallback() { return <span className="fallback-activity"><Clock3 size={16} /></span>; }

