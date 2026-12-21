"use client";
import Link from "next/link";
import { useState } from "react";
import { ArrowLeft, ArrowRight, Globe2, ShieldCheck } from "lucide-react";
import { useRouter } from "next/navigation";
import { api } from "@/services/api";
import type { Project } from "@/types";
import { ErrorState, PageHeading } from "@/components/ui";

export default function AddWebsitePage() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [website, setWebsite] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const submit = async (event: React.FormEvent) => {
    event.preventDefault(); setSaving(true); setError("");
    try {
      const project = await api<Project>("/projects", { method: "POST", body: JSON.stringify({ name, website_url: website, description }) });
      localStorage.setItem("selectedProjectId", project.id); router.push(`/projects/${project.id}`);
    } catch (e) { setError(e instanceof Error ? e.message : "Could not create project"); }
    finally { setSaving(false); }
  };
  return <><PageHeading eyebrow="PROJECT SETUP" title="Add a website" description="Create a project to start a respectful crawl and evidence based analysis." />
    <Link href="/projects" className="back-link"><ArrowLeft size={15} />Back to projects</Link>
    <div className="form-layout"><form className="panel website-form" onSubmit={submit}><div className="form-title"><span className="form-icon"><Globe2 size={18} /></span><div><h2>Website details</h2><p>Enter the public website you own or are authorized to analyze.</p></div></div>
      {error && <ErrorState message={error} />}
      <label className="field-label">Project name <span>Required</span><input autoFocus required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Northwind Studio" /></label>
      <label className="field-label">Website URL <span>Required</span><input required type="url" value={website} onChange={(e) => setWebsite(e.target.value)} placeholder="https://example.com" /><small>Only public HTTP and HTTPS websites can be crawled. Local and private network addresses are blocked.</small></label>
      <label className="field-label">Project context <span>Optional</span><textarea rows={4} maxLength={1000} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Describe your audience, products, or focus areas." /></label>
      <div className="form-actions"><Link href="/projects" className="button button-quiet">Cancel</Link><button className="button button-primary" disabled={saving}>{saving ? "Saving project…" : "Create project"}<ArrowRight size={15} /></button></div>
    </form>
      <aside className="setup-aside"><div className="setup-illustration"><div className="browser-frame"><div className="browser-controls"><i /><i /><i /></div><div className="browser-line wide" /><div className="browser-line medium" /><div className="browser-block"><span /></div><div className="browser-line short" /></div><span className="scan-badge"><ShieldCheck size={18} /></span></div><h3>What happens next?</h3><div className="step-row"><span>01</span><p><strong>We inspect crawl rules</strong><small>The crawler reads robots.txt and checks public destinations.</small></p></div><div className="step-row"><span>02</span><p><strong>Pages are collected</strong><small>Titles, headings, links, structured data, and metadata are saved.</small></p></div><div className="step-row"><span>03</span><p><strong>Findings are reported</strong><small>Rule based checks include evidence and practical next steps.</small></p></div></aside>
    </div>
  </>;
}

