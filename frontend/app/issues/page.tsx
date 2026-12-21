"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, Filter } from "lucide-react";
import { api } from "@/services/api";
import { useSelectedProject } from "@/hooks/use-selected-project";
import type { AuditIssue, PageResult } from "@/types";
import { EmptyState, ErrorState, Loading, PageHeading, Panel, ProjectSelect } from "@/components/ui";

export default function IssuesPage() {
  const selected = useSelectedProject(); const [items, setItems] = useState<AuditIssue[]>([]); const [severity, setSeverity] = useState(""); const [error, setError] = useState(""); const [loadedKey, setLoadedKey] = useState("");
  const queryKey = `${selected.projectId}|${severity}`;
  useEffect(() => { if (!selected.projectId) return; let active = true; const suffix = severity ? `&severity=${severity}` : ""; api<PageResult<AuditIssue>>(`/projects/${selected.projectId}/issues?limit=200${suffix}`).then((r) => { if (!active) return; setItems(r.items); setError(""); setLoadedKey(queryKey); }).catch((e: Error) => { if (!active) return; setError(e.message); setLoadedKey(queryKey); }); return () => { active = false; }; }, [selected.projectId, severity, queryKey]);
  const loading = Boolean(selected.projectId && loadedKey !== queryKey);
  return <><PageHeading eyebrow="TECHNICAL SEO" title="SEO issues" description="Review crawl findings alongside their captured evidence and suggested fixes." action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />} {error && <ErrorState message={error} />}
    {!selected.loading && !selected.projects.length ? <EmptyState title="Choose a website first" detail="Create a project, then run an audit to collect findings." href="/add-website" cta="Add website" /> : <>
      <div className="toolbar"><span className="filter-label"><Filter size={15} />Filter by severity</span><select className="select" value={severity} onChange={(e) => setSeverity(e.target.value)}><option value="">All severities</option>{["Critical", "High", "Medium", "Low", "Informational"].map((v) => <option key={v}>{v}</option>)}</select><span className="result-count">{items.length} findings</span></div>
      {loading ? <Loading /> : items.length ? <div className="issue-list">{items.map((item) => <Panel className="issue-card" key={item.id}><div className="issue-top"><span className={`severity-badge ${item.severity.toLowerCase()}`}><i />{item.severity}</span><span className="issue-rule">{item.rule}</span><Link className="text-link issue-open" href={`/projects/${selected.projectId}`} aria-label="Open project"><ArrowUpRight size={15} /></Link></div><h3>{item.title}</h3><p>{item.description}</p><div className="evidence-row"><strong>Evidence</strong><code>{item.evidence}</code></div><div className="evidence-row recommendation"><strong>Fix</strong><span>{item.recommendation}</span></div><a className="affected-url" href={item.affected_url} target="_blank" rel="noreferrer">{item.affected_url}</a></Panel>)}</div> : <EmptyState title="No findings to show" detail="Run an audit for this project to populate the issue list." href={`/projects/${selected.projectId}`} cta="Open project" />}
    </>}
  </>;
}

