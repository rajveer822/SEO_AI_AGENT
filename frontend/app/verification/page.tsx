"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { api } from "@/services/api";
import { useSelectedProject } from "@/hooks/use-selected-project";
import { EmptyState, ErrorState, Loading, PageHeading, Panel, ProjectSelect } from "@/components/ui";

type Workspace = { id: string; original_name: string; repository_url: string; source_type: string; status: string; analysis: Record<string, unknown> };
type Comparison = { resolved: { title: string; file_path?: string | null }[]; remaining: { title: string; file_path?: string | null }[]; introduced: { title: string; file_path?: string | null }[] };
type VerifyResult = { comparison: Comparison; docker: { status: string; message: string }; limitations: string };

export default function VerificationPage() {
  const selected = useSelectedProject();
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState("");
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [runDocker, setRunDocker] = useState(false);

  useEffect(() => {
    if (!selected.projectId) return;
    api<{ items: Workspace[] }>(`/projects/${selected.projectId}/source-workspaces`).then((data) => {
      setWorkspaces(data.items);
      setWorkspaceId((current) => data.items.some((item) => item.id === current) ? current : data.items[0]?.id || "");
      setError("");
    }).catch((cause: Error) => setError(cause.message));
  }, [selected.projectId]);

  const verify = async () => {
    if (!workspaceId) return;
    setBusy(true); setError("");
    try {
      setResult(await api<VerifyResult>(`/source/${workspaceId}/verify`, { method: "POST", body: JSON.stringify({ run_docker: runDocker }) }));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Verification failed");
    } finally { setBusy(false); }
  };

  return <>
    <PageHeading eyebrow="FINAL VERIFICATION" title="Final verification" description="Re-check modified source files against the original analysis. Builds and tests are evidence of code health, not search rankings." action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />}
    {error && <ErrorState message={error} />}
    {!selected.loading && !selected.projects.length ? <EmptyState title="Add a website first" detail="Verification uses a source workspace from an existing project." href="/add-website" cta="Add website" /> : !workspaces.length ? <EmptyState title="No source workspace yet" detail="Clone a repository or upload source, then return here to verify." href="/source" cta="Open source workspace" /> : <>
      <Panel>
        <label className="field-label">Workspace<select value={workspaceId} onChange={(event) => { setWorkspaceId(event.target.value); setResult(null); }}>{workspaces.map((item) => <option key={item.id} value={item.id}>{item.source_type === "github" ? item.repository_url : item.original_name} · {item.status}</option>)}</select></label>
        <label className="field-label"><input type="checkbox" checked={runDocker} onChange={(event) => setRunDocker(event.target.checked)} /> Also request Docker build checks when available</label>
        <div className="source-button-row"><button className="button button-primary" disabled={!workspaceId || busy} onClick={() => void verify()}>{busy ? "Verifying…" : "Run final verification"}</button><Link className="button button-quiet" href={`/source?projectId=${encodeURIComponent(selected.projectId)}&workspaceId=${encodeURIComponent(workspaceId)}`}>Open source workspace</Link></div>
      </Panel>
      {busy && <Loading label="Running verification" />}
      {result && <>
        <Panel>
          <div className="panel-heading"><div><p className="eyebrow">SOURCE CHECKS</p><h2>Before and after</h2></div></div>
          <div className="comparison-stats"><span><strong>{result.comparison.resolved.length}</strong> resolved</span><span><strong>{result.comparison.remaining.length}</strong> remaining</span><span><strong>{result.comparison.introduced.length}</strong> introduced</span></div>
          <p className="disclaimer-note">{result.docker.message}</p>
          <p className="disclaimer-note">{result.limitations}</p>
        </Panel>
        {(["resolved", "remaining", "introduced"] as const).map((key) => <Panel key={key}><div className="panel-heading"><div><p className="eyebrow">{key.toUpperCase()}</p><h2>{result.comparison[key].length} findings</h2></div></div>{result.comparison[key].length ? result.comparison[key].slice(0, 20).map((item, index) => <p key={`${key}-${index}`}>{item.title}{item.file_path ? ` · ${item.file_path}` : ""}</p>) : <p className="disclaimer-note">None recorded.</p>}</Panel>)}
      </>}
    </>}
  </>;
}
