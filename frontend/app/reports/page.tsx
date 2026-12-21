"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { Download, FileBarChart2, FileText } from "lucide-react";
import { api, download } from "@/services/api";
import { useSelectedProject } from "@/hooks/use-selected-project";
import type { AuditReport, PageResult } from "@/types";
import { EmptyState, ErrorState, Loading, PageHeading, ProjectSelect } from "@/components/ui";

export default function ReportsPage() {
  const selected = useSelectedProject(); const [items, setItems] = useState<AuditReport[]>([]); const [loadedProject, setLoadedProject] = useState(""); const [error, setError] = useState("");
  useEffect(() => { if (!selected.projectId) return; let active = true; const projectId = selected.projectId; api<PageResult<AuditReport>>(`/projects/${projectId}/reports?limit=100`).then((r) => { if (!active) return; setItems(r.items); setError(""); setLoadedProject(projectId); }).catch((e: Error) => { if (!active) return; setError(e.message); setLoadedProject(projectId); }); return () => { active = false; }; }, [selected.projectId]);
  return <><PageHeading eyebrow="AUDIT HISTORY" title="Audit reports" description="Open saved reports or export a report as JSON or PDF." action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />}{error && <ErrorState message={error} />}
    {!selected.loading && !selected.projects.length ? <EmptyState title="No project to report on" detail="Add a website to run and save an audit report." href="/add-website" cta="Add website" /> : loadedProject !== selected.projectId ? <Loading /> : items.length ? <div className="reports-grid">{items.map((report) => <article className="report-tile" key={report.id}><div className="report-tile-icon"><FileText size={18} /></div><div className="report-tile-main"><div className="report-tile-meta"><span className={`task-status ${report.status}`}>{report.status}</span><span>{new Date(report.created_at).toLocaleString()}</span></div><Link href={`/audit/${report.id}`}><h2>Website audit</h2></Link><p>{String(report.summary.pages_crawled ?? 0)} pages · {String(report.summary.issues_total ?? 0)} findings · Score {report.score ?? "—"}</p><div className="report-tile-actions"><Link className="button button-small" href={`/audit/${report.id}`}>View report</Link><button className="icon-button" aria-label="Download JSON" onClick={() => void download(`/reports/${report.id}/download?format=json`, `seo-report-${report.id}.json`)}><Download size={15} /></button><button className="icon-button" aria-label="Download PDF" onClick={() => void download(`/reports/${report.id}/download?format=pdf`, `seo-report-${report.id}.pdf`)}><FileBarChart2 size={15} /></button></div></div></article>)}</div> : <EmptyState title="No saved reports" detail="Run an audit from a project. Completed audit data appears here." href={`/projects/${selected.projectId}`} cta="Open project" />}
  </>;
}

