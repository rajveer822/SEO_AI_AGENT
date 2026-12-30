"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, Filter } from "lucide-react";
import { api } from "@/services/api";
import { useSelectedProject } from "@/hooks/use-selected-project";
import type { AuditIssue, PageResult } from "@/types";
import { EmptyState, ErrorState, Loading, PageHeading, Panel, ProjectSelect } from "@/components/ui";

const CATEGORY: Record<string, string> = {
  crawl_request: "Technical SEO", http_status: "Technical SEO", redirect_chain: "Technical SEO", https: "Technical SEO",
  title_missing: "On-page SEO", title_duplicate: "On-page SEO", title_length_short: "On-page SEO", title_length_long: "On-page SEO",
  description_missing: "On-page SEO", description_duplicate: "On-page SEO", description_length_short: "On-page SEO", description_length_long: "On-page SEO",
  h1_missing: "Content structure", h1_multiple: "Content structure", heading_hierarchy: "Content structure",
  image_alt_missing: "Accessibility", broken_internal_link: "Internal linking", canonical_missing: "Indexability",
  canonical_duplicate: "Indexability", noindex: "Indexability", viewport_missing: "Mobile friendliness",
  jsonld_invalid: "Structured data", jsonld_context: "Structured data", jsonld_shape: "Structured data", jsonld_missing: "Structured data",
  topic_discoverability: "On-page SEO", robots_txt: "Crawlability", sitemap: "Crawlability",
};

const WHY: Record<string, string> = {
  title_missing: "The title is the main label people and search engines use for a page.",
  description_missing: "The description is the short summary often shown under a search result.",
  h1_missing: "The main heading tells readers what the page is about.",
  image_alt_missing: "Alt text describes images for people who cannot see them.",
  canonical_missing: "A canonical URL tells crawlers which address is preferred.",
  robots_txt: "robots.txt tells crawlers which paths they may request.",
  sitemap: "A sitemap lists important URLs so crawlers can find them.",
  jsonld_missing: "Structured data can describe page facts in a machine-readable way.",
  viewport_missing: "A viewport tag helps the page display correctly on phones.",
};

export default function IssuesPage() {
  const selected = useSelectedProject();
  const [items, setItems] = useState<AuditIssue[]>([]);
  const [severity, setSeverity] = useState("");
  const [category, setCategory] = useState("");
  const [error, setError] = useState("");
  const [loadedKey, setLoadedKey] = useState("");
  const queryKey = `${selected.projectId}|${severity}`;
  useEffect(() => { if (!selected.projectId) return; let active = true; const suffix = severity ? `&severity=${severity}` : ""; api<PageResult<AuditIssue>>(`/projects/${selected.projectId}/issues?limit=200${suffix}`).then((r) => { if (!active) return; setItems(r.items); setError(""); setLoadedKey(queryKey); }).catch((e: Error) => { if (!active) return; setError(e.message); setLoadedKey(queryKey); }); return () => { active = false; }; }, [selected.projectId, severity, queryKey]);
  const loading = Boolean(selected.projectId && loadedKey !== queryKey);
  const categories = useMemo(() => Array.from(new Set(items.map((item) => CATEGORY[item.rule] || "Technical SEO"))).sort(), [items]);
  const visible = category ? items.filter((item) => (CATEGORY[item.rule] || "Technical SEO") === category) : items;
  const counts = { Critical: 0, High: 0, Medium: 0, Low: 0, Informational: 0 };
  for (const item of items) if (item.severity in counts) counts[item.severity as keyof typeof counts] += 1;
  return <><PageHeading eyebrow="TECHNICAL SEO" title="SEO analysis" description="Review crawl findings with severity, affected URLs, plain-language explanations, and practical fixes." action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />} {error && <ErrorState message={error} />}
    {!selected.loading && !selected.projects.length ? <EmptyState title="Choose a website first" detail="Create a project, then run an audit to collect findings." href="/add-website" cta="Add website" /> : <>
      <div className="gsc-stat-grid">{Object.entries(counts).map(([label, value]) => <Panel className="gsc-stat" key={label}><span>{label}</span><strong>{value}</strong><small>Findings in the latest saved audit list</small></Panel>)}</div>
      <div className="toolbar"><span className="filter-label"><Filter size={15} />Filter</span><select className="select" value={severity} onChange={(e) => setSeverity(e.target.value)}><option value="">All severities</option>{["Critical", "High", "Medium", "Low", "Informational"].map((v) => <option key={v}>{v}</option>)}</select><select className="select" value={category} onChange={(e) => setCategory(e.target.value)}><option value="">All categories</option>{categories.map((item) => <option key={item}>{item}</option>)}</select><span className="result-count">{visible.length} findings</span>{selected.projectId && <Link className="button button-quiet" href={`/projects/${selected.projectId}`}>Run or open audit</Link>}</div>
      <p className="disclaimer-note">These findings come from the project crawl. They describe technical and on-page signals. They do not predict a ranking change. Off-page authority metrics are shown only when a connected data source provides them.</p>
      {loading ? <Loading /> : visible.length ? <div className="issue-list">{visible.map((item) => <Panel className="issue-card" key={item.id}><div className="issue-top"><span className={`severity-badge ${item.severity.toLowerCase()}`}><i />{item.severity}</span><span className="issue-rule">{CATEGORY[item.rule] || item.rule}</span><Link className="text-link issue-open" href={`/projects/${selected.projectId}`} aria-label="Open project"><ArrowUpRight size={15} /></Link></div><h3>{item.title}</h3><p>{item.description}</p>{WHY[item.rule] && <p>{WHY[item.rule]}</p>}<div className="evidence-row"><strong>Evidence</strong><code>{item.evidence}</code></div><div className="evidence-row recommendation"><strong>Fix</strong><span>{item.recommendation}</span></div><a className="affected-url" href={item.affected_url} target="_blank" rel="noreferrer">{item.affected_url}</a></Panel>)}</div> : <EmptyState title="No findings to show" detail="Run an audit for this project to populate the issue list." href={`/projects/${selected.projectId}`} cta="Open project" />}
    </>}
  </>;
}
