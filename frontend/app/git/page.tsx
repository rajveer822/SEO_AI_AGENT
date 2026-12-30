"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { api } from "@/services/api";
import { useSelectedProject } from "@/hooks/use-selected-project";
import { EmptyState, ErrorState, PageHeading, Panel, ProjectSelect } from "@/components/ui";

type Workspace = { id: string; repository_id: string | null; repository_url: string; source_type: string; local_branch: string; status: string };

export default function GitIntegrationPage() {
  const selected = useSelectedProject();
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState("");
  const [message, setMessage] = useState("Apply reviewed SEO source fixes");
  const [branchName, setBranchName] = useState("");
  const [createBranch, setCreateBranch] = useState(true);
  const [push, setPush] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const workspace = workspaces.find((item) => item.id === workspaceId);

  useEffect(() => {
    if (!selected.projectId) return;
    api<{ items: Workspace[] }>(`/projects/${selected.projectId}/source-workspaces`).then((data) => {
      const github = data.items.filter((item) => item.source_type === "github");
      setWorkspaces(github);
      setWorkspaceId((current) => github.some((item) => item.id === current) ? current : github[0]?.id || "");
      setBranchName(github[0]?.local_branch || "");
      setError("");
    }).catch((cause: Error) => setError(cause.message));
  }, [selected.projectId]);

  const commit = async () => {
    if (!workspace?.repository_id) { setError("This workspace has no GitHub repository record."); return; }
    if (!window.confirm("Create a Git commit for the reviewed workspace changes?")) return;
    if (push && !window.confirm("Push this branch to GitHub? This sends commits to the remote repository.")) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await api<{ branch: string; commit: string; pushed: boolean }>(`/github/repositories/${workspace.repository_id}/commit`, {
        method: "POST",
        body: JSON.stringify({ message, create_branch: createBranch, branch_name: branchName || undefined, push, confirm: true }),
      });
      setNotice(result.pushed ? `Pushed ${result.commit.slice(0, 8)} to ${result.branch}.` : `Created local commit ${result.commit.slice(0, 8)} on ${result.branch}.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Commit failed");
    } finally { setBusy(false); }
  };

  return <>
    <PageHeading eyebrow="GIT INTEGRATION" title="Commit reviewed changes" description="Review the workspace first, then commit locally or push only after explicit confirmation." action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />}
    {error && <ErrorState message={error} />}
    {notice && <div className="test-success" role="status">{notice}</div>}
    {!selected.loading && !selected.projects.length ? <EmptyState title="Add a website first" detail="Git commits use a cloned source workspace." href="/add-website" cta="Add website" /> : !workspaces.length ? <EmptyState title="No cloned repository" detail="Clone a GitHub repository in the source workspace before committing." href="/source" cta="Open source workspace" /> : <Panel>
      <label className="field-label">Cloned repository<select value={workspaceId} onChange={(event) => { const next = workspaces.find((item) => item.id === event.target.value); setWorkspaceId(event.target.value); setBranchName(next?.local_branch || ""); }}>{workspaces.map((item) => <option key={item.id} value={item.id}>{item.repository_url} · {item.status}</option>)}</select></label>
      {workspace && <p className="disclaimer-note">Current local branch: {workspace.local_branch || "not created yet"}. Cloning never modifies the remote repository.</p>}
      <label className="field-label">Commit message<input value={message} onChange={(event) => setMessage(event.target.value)} /></label>
      <label className="field-label"><input type="checkbox" checked={createBranch} onChange={(event) => setCreateBranch(event.target.checked)} /> Create a separate local branch</label>
      <label className="field-label">Branch name<input value={branchName} onChange={(event) => setBranchName(event.target.value)} placeholder="ai-seo-fix/review" /></label>
      <label className="field-label"><input type="checkbox" checked={push} onChange={(event) => setPush(event.target.checked)} /> Also push to GitHub after the commit</label>
      <div className="source-button-row"><button className="button button-primary" disabled={busy || message.trim().length < 8} onClick={() => void commit()}>{busy ? "Working…" : push ? "Commit and push" : "Create local commit"}</button><Link className="button button-quiet" href={`/source?projectId=${encodeURIComponent(selected.projectId)}&workspaceId=${encodeURIComponent(workspaceId)}`}>Review changes first</Link></div>
    </Panel>}
  </>;
}
