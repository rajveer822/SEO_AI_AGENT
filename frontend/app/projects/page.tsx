"use client";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { ArrowUpRight, ExternalLink, Globe2, Plus, Trash2 } from "lucide-react";
import { api } from "@/services/api";
import type { PageResult, Project } from "@/types";
import { EmptyState, ErrorState, Loading, PageHeading, SearchInput } from "@/components/ui";

export default function ProjectsPage() {
  const [items, setItems] = useState<Project[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const load = () => api<PageResult<Project>>("/projects?limit=100").then((r) => setItems(r.items)).catch((e: Error) => setError(e.message));
  useEffect(() => { void load(); }, []);
  const filtered = useMemo(() => (items || []).filter((p) => `${p.name} ${p.domain}`.toLowerCase().includes(query.toLowerCase())), [items, query]);
  const remove = async (project: Project) => {
    if (!window.confirm(`Delete ${project.name} and its saved audit data?`)) return;
    try { await api(`/projects/${project.id}`, { method: "DELETE" }); setItems((current) => current?.filter((p) => p.id !== project.id) || []); }
    catch (e) { setError(e instanceof Error ? e.message : "Could not delete project"); }
  };
  return <><PageHeading eyebrow="WORKSPACE" title="Projects" description="Manage websites and open the latest crawl or audit." action={<Link className="button button-primary" href="/add-website"><Plus size={16} />Add website</Link>} />
    {error && <ErrorState message={error} retry={() => { setError(""); void load(); }} />}
    <div className="toolbar"><SearchInput value={query} onChange={setQuery} placeholder="Search projects…" /><span className="result-count">{items ? `${filtered.length} projects` : ""}</span></div>
    {items === null && !error ? <Loading /> : filtered.length ? <div className="projects-table-wrap"><table className="data-table"><thead><tr><th>WEBSITE</th><th>DOMAIN</th><th>LAST AUDIT</th><th>ADDED</th><th aria-label="Actions" /></tr></thead><tbody>{filtered.map((p) => <tr key={p.id}><td><Link href={`/projects/${p.id}`} className="project-cell"><span className="project-favicon">{p.domain.slice(0, 1).toUpperCase()}</span><span><strong>{p.name}</strong><small>{p.website_url}</small></span></Link></td><td><a className="domain-link" href={p.website_url} target="_blank" rel="noreferrer">{p.domain}<ExternalLink size={13} /></a></td><td>{p.last_audit_at ? new Date(p.last_audit_at).toLocaleDateString() : <span className="muted-text">Not audited</span>}</td><td>{new Date(p.created_at).toLocaleDateString()}</td><td><div className="row-actions"><Link className="icon-button" aria-label={`Open ${p.name}`} href={`/projects/${p.id}`}><ArrowUpRight size={16} /></Link><button className="icon-button danger" aria-label={`Delete ${p.name}`} onClick={() => void remove(p)}><Trash2 size={16} /></button></div></td></tr>)}</tbody></table></div> : <EmptyState title={items?.length ? "No projects match" : "Add your first website"} detail={items?.length ? "Try another search phrase." : "Create a project to crawl pages and review evidence based SEO findings."} href={items?.length ? undefined : "/add-website"} cta="Add website" />}
    {!!filtered.length && <p className="table-footnote"><Globe2 size={14} />Projects are saved in your MongoDB workspace.</p>}
  </>;
}

