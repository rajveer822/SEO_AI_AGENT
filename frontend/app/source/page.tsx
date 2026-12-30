"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Archive, Check, ChevronDown, CircleAlert, Code2, Download, FileText, GitBranch, Github, LoaderCircle, RefreshCw, RotateCcw, ShieldCheck, Sparkles, Upload, X } from "lucide-react";
import { PageHeading, Panel } from "@/components/ui";
import { GithubPushDialog } from "@/components/github-push-dialog";
import { api, download } from "@/services/api";
import type { PageResult, Project, Task } from "@/types";

type Workspace = {
  id: string; project_id: string; source_type: "zip" | "github"; status: string; original_name: string;
  repository_url: string; repository_id: string | null; base_branch: string; local_branch: string; current_branch?: string; project_type: string; framework: string;
  language: string; file_count: number; task_id: string | null; analysis: Analysis | Record<string, never>;
  export_info: Record<string, unknown>; export_status: string; error: string | null; created_at: string; updated_at: string;
};
type Issue = { id: string; rule: string; title: string; description?: string; file_path: string | null; line: number | null; evidence: string; recommendation: string; severity: string; audit_issue_id?: string; affected_url?: string; category?: string; why_it_matters?: string; expected_improvement?: string };
type Analysis = { summary: { files_inspected: number; issues_found: number; audit_issues_considered: number; project_type: string; unsupported: boolean }; issues: Issue[]; audit_issues: Issue[] };
type Suggestion = { id: string; issue_id: string; file_path: string; change_type: string; old_text: string; new_text: string; original_file: string; modified_file: string; preview_truncated: boolean; diff: string; explanation: string; risk: string; status: string };
type FixJob = { job_id: string; status: string; local_branch: string; modified_files: string[]; error: string | null; apply_report?: { applied?: { id: string; file_path: string }[]; failed?: { id: string; file_path: string; reason: string }[]; skipped?: { id: string; file_path: string; reason: string }[] }; suggestions: Suggestion[]; test_results?: { command: string; exit_code: number | null; output: string; duration_seconds: number; status?: string }[] };
const PAGE_SIZE = 10;
function paginate<T>(items: T[], page: number) {
  const total = items.length;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE) || 1);
  const current = Math.min(Math.max(1, page), pages);
  const start = (current - 1) * PAGE_SIZE;
  return { items: items.slice(start, start + PAGE_SIZE), page: current, pages, total, start };
}
function PaginationBar({ page, pages, total, onChange }: { page: number; pages: number; total: number; onChange: (page: number) => void }) {
  if (!total) return null;
  const numbers = Array.from({ length: pages }, (_, index) => index + 1).filter((value) => value === 1 || value === pages || Math.abs(value - page) <= 1);
  return <div className="pagination-bar"><span>{total} records · page {page} of {pages}</span><div className="pagination-controls"><button className="button button-small button-quiet" disabled={page <= 1} onClick={() => onChange(page - 1)}>Previous</button>{numbers.map((value, index) => <span key={value} className="pagination-number-wrap">{index > 0 && numbers[index - 1] !== value - 1 ? <em>…</em> : null}<button className={`button button-small ${value === page ? "button-primary" : "button-quiet"}`} onClick={() => onChange(value)}>{value}</button></span>)}<button className="button button-small button-quiet" disabled={page >= pages} onClick={() => onChange(page + 1)}>Next</button></div></div>;
}
type SummaryIssue = Issue & { status: "fixed" | "failed" | "pending" | "skipped" | "unresolved"; resolved: boolean; change_description: string; suggestions: Suggestion[] };
type FixSummary = {
  workspace: { id: string; project_name: string; name: string; source_type: string; project_type: string; branch: string; created_at: string };
  analysis: { status: string; completed_at: string | null; files_inspected: number };
  job: { job_id: string | null; status: string; error: string | null; provider: string; model: string; test_results: FixJob["test_results"] };
  counts: { total_issues: number; successfully_fixed: number; applied_fixes: number; failed_fixes: number; skipped_fixes: number; pending_fixes: number; remaining_unresolved: number; files_modified: number };
  issues: SummaryIssue[];
  changes: { file_path: string; original_file: string; modified_file: string; status: string; suggestion_id: string; diff: string; change_description: string }[];
  modified_files: string[];
  verification: { status: string; result?: string; run_id: string | null; exit_code: number | null; duration_seconds: number | null; error: string | null; progress?: number; current_check?: string; checks?: { id: string; group: string; name: string; status: string; required: boolean; detail: string; output?: string }[]; commands: string[]; results?: FixJob["test_results"]; output: string };
  export: { status: string; file_name: string | null; info: Record<string, unknown> };
  final_status: string;
  warnings: string[];
};
type SourceFile = { id: string; path: string; size: number; language: string };
type HistoryItem = { id: string; job_id: string; event: string; details: Record<string, unknown>; created_at: string };
type RepositoryValidation = { owner: string; name: string; repository_url: string; branches: string[] };
type Comparison = { resolved: Issue[]; remaining: Issue[]; introduced: Issue[] };

const wait = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

const prettyStatus = (value: string) => ({
  not_started: "Not Started", in_progress: "In Progress", completed: "Completed", failed: "Failed",
  partial_success: "Partially Completed", pending_approval: "Awaiting Approval", no_fixes_needed: "No Fixes Needed",
  fixed: "Fixed", passed: "Passed", running: "Running", pending: "Pending", skipped: "Skipped", unresolved: "Unresolved", rolled_back: "Rolled Back",
  partial: "Partially Run", not_run: "Not Run",
}[value] || value.replaceAll("_", " "));

function DiffCode({ diff }: { diff: string }) {
  if (!diff) return <p className="source-note">No code diff was returned for this change.</p>;
  return <pre className="source-diff">{diff.split("\n").map((line, index) => {
    const kind = line.startsWith("+++") || line.startsWith("---") ? "diff-file" : line.startsWith("+") ? "diff-added" : line.startsWith("-") ? "diff-removed" : line.startsWith("@@") ? "diff-hunk" : "";
    return <span className={kind} key={`${index}-${line}`}>{line || " "}{"\n"}</span>;
  })}</pre>;
}

export default function SourceWorkspacePage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState(() => typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("projectId") || "" : "");
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState(() => typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("workspaceId") || "" : "");
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [files, setFiles] = useState<SourceFile[]>([]);
  const [fixes, setFixes] = useState<FixJob[]>([]);
  const [activeFix, setActiveFix] = useState<FixJob | null>(null);
  const [selectedSuggestions, setSelectedSuggestions] = useState<string[]>([]);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [comparison, setComparison] = useState<Comparison | null>(null);
  const [summary, setSummary] = useState<FixSummary | null>(null);
  const [workspaceTask, setWorkspaceTask] = useState<Task | null>(null);
  const [repoUrl, setRepoUrl] = useState("");
  const [repoBranch, setRepoBranch] = useState("main");
  const [repoValidation, setRepoValidation] = useState<RepositoryValidation | null>(null);
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [pushOpen, setPushOpen] = useState(false);
  const closePush = useCallback(() => setPushOpen(false), []);
  const [fixesPage, setFixesPage] = useState(1);
  const [changesPage, setChangesPage] = useState(1);
  const [remainingPage, setRemainingPage] = useState(1);

  const project = useMemo(() => projects.find((item) => item.id === projectId), [projects, projectId]);
  const loadWorkspaces = useCallback(async (id: string) => {
    const result = await api<{ items: Workspace[] }>(`/projects/${id}/source-workspaces`);
    setWorkspaces(result.items);
    if (!workspaceId && result.items[0]) setWorkspaceId(result.items[0].id);
  }, [workspaceId]);
  const refreshWorkspace = useCallback(async (id: string) => {
    const value = await api<Workspace>(`/source/${id}`);
    setWorkspace(value);
    return value;
  }, []);
  const loadWorkspaceData = useCallback(async (id: string) => {
    try {
      const [value, fileResult, fixResult] = await Promise.all([
        api<Workspace>(`/source/${id}`), api<{ items: SourceFile[] }>(`/source/${id}/files`),
        api<{ items: Array<{ job_id: string; status: string; local_branch: string; modified_files: string[]; error: string | null; created_at: string }> }>(`/source/${id}/fixes`),
      ]);
      setWorkspace(value);
      setFiles(fileResult.items);
      setFixes(fixResult.items.map((item) => ({ ...item, suggestions: [] })));
      const [status, task] = await Promise.all([
        api<FixSummary>(`/source/${id}/summary`),
        value.task_id ? api<Task>(`/tasks/${value.task_id}`).catch(() => null) : Promise.resolve(null),
      ]);
      setSummary(status);
      setWorkspaceTask(task);
      if (status.job.job_id) {
        const latest = await api<FixJob>(`/fixes/${status.job.job_id}`);
        setActiveFix(latest);
        setFixes((current) => [latest, ...current.filter((item) => item.job_id !== latest.job_id)]);
        if (status.counts.applied_fixes > 0) {
          try { setComparison(await api<Comparison>(`/source/${id}/comparison`)); }
          catch { setComparison(null); }
        } else setComparison(null);
      } else {
        setActiveFix(null);
        setComparison(null);
      }
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not load source workspace"); }
  }, []);
  const loadJob = useCallback(async (id: string) => {
    const value = await api<FixJob>(`/fixes/${id}`);
    setActiveFix(value);
    setFixes((current) => [value, ...current.filter((item) => item.job_id !== id)]);
    setSelectedSuggestions((current) => current.filter((suggestionId) => value.suggestions.some((item) => item.id === suggestionId && item.status === "suggested")));
    if (workspaceId) {
      const nextSummary = await api<FixSummary>(`/source/${workspaceId}/summary?job_id=${encodeURIComponent(id)}`);
      setSummary(nextSummary);
      if (nextSummary.counts.applied_fixes > 0) {
        try { setComparison(await api<Comparison>(`/source/${workspaceId}/comparison`)); }
        catch { setComparison(null); }
      } else setComparison(null);
    }
    return value;
  }, [workspaceId]);
  const pollTask = useCallback(async (taskId: string, label: string) => {
    setBusy(label);
    for (let attempt = 0; attempt < 240; attempt++) {
      const task = await api<Task>(`/tasks/${taskId}`);
      setMessage(task.message);
      if (task.status === "completed") { setBusy(""); return task; }
      if (task.status === "failed") throw new Error(task.error || task.message || "Background task failed");
      await wait(1500);
    }
    setBusy("");
    throw new Error("The task is still running. Refresh the workspace to check its status.");
  }, []);

  useEffect(() => {
    let active = true;
    api<PageResult<Project>>("/projects?limit=100").then((result) => {
      if (!active) return;
      setProjects(result.items);
      const stored = typeof window !== "undefined" ? localStorage.getItem("selectedProjectId") : null;
      setProjectId((current) => current || (stored && result.items.some((item) => item.id === stored) ? stored : result.items[0]?.id || ""));
    }).catch((cause: Error) => active && setError(cause.message));
    return () => { active = false; };
  }, []);
  useEffect(() => {
    if (!projectId) return;
    localStorage.setItem("selectedProjectId", projectId);
    const timer = window.setTimeout(() => {
      void loadWorkspaces(projectId).catch((cause: Error) => setError(cause.message));
      void api<{ items: HistoryItem[] }>(`/projects/${projectId}/fix-history`).then((value) => setHistory(value.items)).catch(() => setHistory([]));
    }, 0);
    return () => window.clearTimeout(timer);
  }, [projectId, refresh, loadWorkspaces]);
  useEffect(() => {
    if (!workspaceId) return;
    const timer = window.setTimeout(() => { void loadWorkspaceData(workspaceId); }, 0);
    return () => window.clearTimeout(timer);
  }, [workspaceId, refresh, loadWorkspaceData]);
  const workspaceStatus = workspace?.status;
  useEffect(() => {
    if (!workspaceId || !workspaceStatus || !["extracting", "cloning", "analyzing"].includes(workspaceStatus)) return;
    const timer = window.setInterval(() => { void refreshWorkspace(workspaceId).then((value) => { if (value.status === "ready" || value.status === "failed") setRefresh((n) => n + 1); }).catch(() => undefined); }, 1800);
    return () => window.clearInterval(timer);
  }, [workspaceId, workspaceStatus, refreshWorkspace]);
  useEffect(() => {
    if (!workspaceTask?.task_id || !["pending", "running"].includes(workspaceTask.status)) return;
    const timer = window.setInterval(() => {
      void api<Task>(`/tasks/${workspaceTask.task_id}`).then((task) => {
        setWorkspaceTask(task);
        if (task.status === "completed" || task.status === "failed") setRefresh((n) => n + 1);
      }).catch(() => undefined);
    }, 1800);
    return () => window.clearInterval(timer);
  }, [workspaceTask?.task_id, workspaceTask?.status]);
  useEffect(() => {
    if (!activeFix?.job_id || !["generating", "applying", "testing"].includes(activeFix.status)) return;
    const timer = window.setInterval(() => { void loadJob(activeFix.job_id).catch(() => undefined); }, 1800);
    return () => window.clearInterval(timer);
  }, [activeFix?.job_id, activeFix?.status, loadJob]);
  const act = async (label: string, action: () => Promise<void>) => {
    setBusy(label); setMessage(""); setError("");
    try { await action(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Action failed"); }
    finally { setBusy(""); }
  };
  const upload = () => act("Uploading and extracting…", async () => {
    if (!uploadFile) throw new Error("Choose a ZIP archive first");
    const form = new FormData(); form.append("project_id", projectId); form.append("file", uploadFile);
    const result = await api<{ workspace: Workspace; task: Task }>("/source/upload", { method: "POST", body: form });
    setWorkspace(null); setSummary(null); setActiveFix(null); setComparison(null); setWorkspaceTask(result.task); setWorkspaceId(result.workspace.id); setUploadFile(null); setMessage("ZIP uploaded. Extraction is running.");
  });
  const validateRepo = () => act("Validating repository…", async () => {
    const result = await api<RepositoryValidation>("/github/repositories/validate", { method: "POST", body: JSON.stringify({ project_id: projectId, repository_url: repoUrl, branch: repoBranch || "main" }) });
    setRepoValidation(result); setRepoBranch(result.branches.includes(repoBranch) ? repoBranch : result.branches[0] || "main");
  });
  const cloneRepo = () => act("Cloning to a local branch…", async () => {
    const result = await api<{ workspace: Workspace; task: Task }>("/github/repositories/clone", { method: "POST", body: JSON.stringify({ project_id: projectId, repository_url: repoValidation?.repository_url || repoUrl, branch: repoBranch }) });
    setWorkspace(null); setSummary(null); setActiveFix(null); setComparison(null); setWorkspaceTask(result.task); setWorkspaceId(result.workspace.id); setMessage("Clone queued. A new local, uncommitted branch will be created.");
  });
  const analyze = () => act("Analyzing source…", async () => {
    if (!workspace) return;
    const task = await api<Task>(`/source/${workspace.id}/analyze`, { method: "POST" });
    setWorkspaceTask(task); setWorkspace((current) => current ? { ...current, status: "analyzing", task_id: task.task_id } : current);
    try { await pollTask(task.task_id, "Analyzing source…"); }
    catch (cause) { setRefresh((n) => n + 1); throw cause; }
    setRefresh((n) => n + 1);
  });
  const generate = () => act("Generating suggestions…", async () => {
    if (!workspace) return;
    const result = await api<{ job_id: string; task: Task }>(`/source/${workspace.id}/fixes/generate`, { method: "POST", body: JSON.stringify({ issue_ids: [] }) });
    setActiveFix({ job_id: result.job_id, status: "generating", local_branch: workspace.local_branch, modified_files: [], error: null, suggestions: [] });
    setSummary((current) => current ? { ...current, job: { ...current.job, job_id: result.job_id, status: "generating", error: null }, final_status: "in_progress" } : current);
    try { await pollTask(result.task.task_id, "Generating suggestions…"); }
    catch (cause) { await loadJob(result.job_id).catch(() => undefined); setRefresh((n) => n + 1); throw cause; }
    await loadJob(result.job_id);
    setSelectedSuggestions([]);
  });
  const approve = () => act("Saving approval…", async () => {
    if (!activeFix) return;
    const chosen = activeFix.suggestions.filter((item) => selectedSuggestions.includes(item.id));
    if (!chosen.length) throw new Error("Select a pending suggestion to approve.");
    const risky = chosen.some((item) => item.risk !== "low");
    if (risky && !window.confirm("Some selected suggestions have medium or high risk. Approve these code changes for application?")) {
      setMessage("Approval cancelled. No suggestions were changed.");
      return;
    }
    const result = await api<{ approved: string[] }>(`/fixes/${activeFix.job_id}/approve`, { method: "POST", body: JSON.stringify({ suggestion_ids: chosen.map((item) => item.id), approve_risky: risky }) });
    await loadJob(activeFix.job_id);
    setSelectedSuggestions([]);
    setMessage(`${result.approved.length} suggestion(s) approved.`);
  });
  const reject = () => act("Rejecting suggestions…", async () => {
    if (!activeFix) return;
    const chosen = activeFix.suggestions.filter((item) => item.status === "suggested" && selectedSuggestions.includes(item.id));
    if (!chosen.length) throw new Error("Select a pending suggestion to reject.");
    const result = await api<{ rejected: string[] }>(`/fixes/${activeFix.job_id}/reject`, { method: "POST", body: JSON.stringify({ suggestion_ids: chosen.map((item) => item.id) }) });
    await loadJob(activeFix.job_id);
    setSelectedSuggestions([]);
    setMessage(`${result.rejected.length} suggestion(s) rejected. Rejected suggestions cannot be applied.`);
  });
  const applyAll = () => act("Applying all eligible fixes…", async () => {
    if (!activeFix) return;
    const eligible = activeFix.suggestions.filter((item) => item.status === "suggested" || item.status === "approved");
    const rejected = activeFix.suggestions.filter((item) => item.status === "rejected");
    if (!eligible.length) throw new Error("No eligible AI-generated fixes are available to apply.");
    const risky = eligible.some((item) => item.risk !== "low");
    const confirmed = window.confirm(`Apply all ${eligible.length} eligible fix(es)? ${rejected.length} rejected fix(es) will be skipped. Each file will be revalidated before changes are written. Snapshots remain available for rollback.`);
    if (!confirmed) { setMessage("Apply All Fixes cancelled. No files were changed."); return; }
    if (risky && !window.confirm("Some eligible suggestions have medium or high risk. Confirm that these code changes may be applied?")) {
      setMessage("Apply All Fixes cancelled. No files were changed.");
      return;
    }
    const queued = await api<Task & { approved: string[]; skipped_rejected: string[] }>(`/fixes/${activeFix.job_id}/apply-all`, { method: "POST", body: JSON.stringify({ confirm: true, approve_risky: risky }) });
    setWorkspaceTask(queued); setActiveFix((current) => current ? { ...current, status: "applying" } : current);
    setSummary((current) => current ? { ...current, job: { ...current.job, status: "applying" }, final_status: "in_progress" } : current);
    try { await pollTask(queued.task_id, "Applying all eligible fixes…"); }
    catch (cause) { await loadJob(activeFix.job_id).catch(() => undefined); setRefresh((n) => n + 1); throw cause; }
    const latest = await loadJob(activeFix.job_id);
    const report = latest.apply_report || {};
    setMessage(`Apply All Fixes finished. Applied: ${(report.applied || []).length}. Failed: ${(report.failed || []).length}. Skipped: ${(report.skipped || []).length}.`);
    setRefresh((n) => n + 1);
  });
  const apply = () => act("Applying approved changes…", async () => {
    if (!activeFix) return;
    const task = await api<Task>(`/fixes/${activeFix.job_id}/apply`, { method: "POST" });
    setWorkspaceTask(task); setActiveFix((current) => current ? { ...current, status: "applying" } : current);
    setSummary((current) => current ? { ...current, job: { ...current.job, status: "applying" }, final_status: "in_progress" } : current);
    try { await pollTask(task.task_id, "Applying approved changes…"); }
    catch (cause) { await loadJob(activeFix.job_id).catch(() => undefined); setRefresh((n) => n + 1); throw cause; }
    await loadJob(activeFix.job_id); setRefresh((n) => n + 1);
  });
  const regenerate = (issueId: string) => act("Regenerating one suggestion…", async () => {
    if (!activeFix) return;
    const result = await api<{ job_id: string; task: Task }>(`/fixes/${activeFix.job_id}/regenerate`, { method: "POST", body: JSON.stringify({ issue_id: issueId }) });
    await pollTask(result.task.task_id, "Regenerating one suggestion…");
    await loadJob(result.job_id);
  });
  const compare = () => act("Comparing source checks…", async () => {
    if (!workspace) return;
    setComparison(await api<Comparison>(`/source/${workspace.id}/comparison`));
  });
  const verify = () => act("Running final verification…", async () => {
    if (!workspace) return;
    const started = await api<{ run_id: string; status: string }>(`/source/${workspace.id}/final-verification`, { method: "POST" });
    setSummary((current) => current ? { ...current, verification: { ...current.verification, status: "pending", result: "pending", run_id: started.run_id, progress: 0, current_check: "Starting final verification", checks: [], error: null } } : current);
    for (let attempt = 0; attempt < 1200; attempt++) {
      const current = await api<{ status: string; result: string; progress: number; current_check: string; checks: FixSummary["verification"]["checks"]; error: string | null; duration_seconds: number | null }>(`/source/${workspace.id}/final-verification`);
      setSummary((summaryValue) => summaryValue ? { ...summaryValue, verification: { ...summaryValue.verification, status: current.status === "queued" ? "pending" : current.status, result: current.result, progress: current.progress, current_check: current.current_check, checks: current.checks || [], error: current.error, duration_seconds: current.duration_seconds } } : summaryValue);
      if (current.status === "passed" || current.status === "failed") {
        setRefresh((n) => n + 1);
        if (current.status !== "passed" || current.result !== "pass") throw new Error(current.error || "Final verification failed. Review the recorded checks.");
        const task = await api<Task>(`/source/${workspace.id}/export`, { method: "POST" });
        await pollTask(task.task_id, "Preparing verified ZIP…");
        setMessage("STATUS: COMPLETED. RESULT: PASS. The verified ZIP is ready to download.");
        return;
      }
      await wait(1500);
    }
    throw new Error("Final verification is still in progress");
  });
  const openPush = () => {
    if (!workspace || workspace.source_type !== "github" || !workspace.repository_id) { setError("Pushing is available for cloned GitHub workspaces."); return; }
    setError("");
    setPushOpen(true);
  };
  const rollback = (suggestionIds: string[] = []) => act("Restoring snapshots…", async () => {
    if (!activeFix || !window.confirm(suggestionIds.length ? "Revert this applied fix and restore the original file snapshot?" : "Restore the saved original source for this fix job?")) return;
    await api(`/fixes/${activeFix.job_id}/rollback`, { method: "POST", body: JSON.stringify({ suggestion_ids: suggestionIds }) });
    await loadJob(activeFix.job_id); setRefresh((n) => n + 1);
  });
  const downloadFixedZip = () => act("Downloading fixed ZIP…", async () => {
    if (!workspace) return;
    const filename = summary?.export.file_name || `${workspace.id.slice(0, 8)}-modified-source.zip`;
    await download(`/source/${workspace.id}/download`, filename);
    setMessage("Fixed ZIP downloaded.");
  });
  const downloadPdfReport = () => act("Preparing PDF report…", async () => {
    if (!workspace) return;
    const suffix = summary?.job.job_id ? `?job_id=${encodeURIComponent(summary.job.job_id)}` : "";
    await download(`/source/${workspace.id}/report.pdf${suffix}`, `${workspace.id.slice(0, 8)}-source-fix-report.pdf`);
    setMessage("PDF report downloaded.");
  });

  const analysis = workspace?.analysis && "issues" in workspace.analysis ? workspace.analysis as Analysis : null;
  const generatedFixes = summary?.issues || [];
  const changeRows = summary?.changes || [];
  const remainingIssues = (summary?.issues || []).filter((item) => !item.resolved);
  const pagedFixes = paginate(generatedFixes, fixesPage);
  const pagedChanges = paginate(changeRows, changesPage);
  const pagedRemaining = paginate(remainingIssues, remainingPage);
  useEffect(() => { setFixesPage(1); setChangesPage(1); setRemainingPage(1); }, [workspaceId, summary?.job.job_id]);
  useEffect(() => { if (fixesPage !== pagedFixes.page) setFixesPage(pagedFixes.page); }, [fixesPage, pagedFixes.page]);
  useEffect(() => { if (changesPage !== pagedChanges.page) setChangesPage(pagedChanges.page); }, [changesPage, pagedChanges.page]);
  useEffect(() => { if (remainingPage !== pagedRemaining.page) setRemainingPage(pagedRemaining.page); }, [remainingPage, pagedRemaining.page]);
  const canAnalyze = workspace?.status === "ready" || (workspace?.status === "failed" && Boolean(workspace.file_count));
  const jobStatus = summary?.job.status || "not_started";
  const fixStep = !summary?.job.job_id ? "not_started" : ["generating", "applying", "testing"].includes(jobStatus) ? "in_progress" : jobStatus === "failed" ? "failed" : "completed";
  const applyStep = summary?.counts.applied_fixes
    ? (jobStatus === "failed" ? "partial_success" : jobStatus === "applying" ? "in_progress" : "completed")
    : jobStatus === "applying" ? "in_progress" : jobStatus === "failed" ? "failed" : jobStatus === "rejected" ? "partial_success" : "not_started";
  const uploadStep = !workspace ? (workspaceTask && ["pending", "running"].includes(workspaceTask.status) ? "in_progress" : "not_started") : workspace.status === "failed" ? "failed" : ["extracting", "cloning"].includes(workspace.status) ? "in_progress" : "completed";
  const analysisStep = summary?.analysis.status === "completed" ? "completed" : workspace?.status === "analyzing" ? "in_progress" : workspace?.status === "failed" ? "failed" : "not_started";
  const issueStep = summary?.analysis.status === "completed" ? "completed" : "not_started";
  const verificationStep = summary?.verification.status === "passed"
    ? "completed"
    : summary?.verification.status === "failed" ? "failed"
      : summary?.verification.status === "partial" ? "partial_success"
      : ["pending", "running"].includes(summary?.verification.status || "") ? "in_progress" : "not_started";
  const exportStep = summary?.export.status === "ready" ? "completed"
    : summary?.export.status === "processing" ? "in_progress"
      : summary?.export.status === "failed" ? "failed" : "not_started";
  const workflowSteps = [
    ["Add Repo", uploadStep], ["Run Analysis", analysisStep], ["Generate Fixes", fixStep],
    ["Review Changes", applyStep], ["Final Verification", verificationStep],
  ] as const;
  return <>
    <PageHeading eyebrow="SOURCE CODE WORKSPACE" title="Source workspace" description="Clone a repository, run analysis, review each fix, verify the result, then download a ZIP or commit with confirmation." action={project ? <label className="source-project-select">Project<select value={projectId} onChange={(event) => { setProjectId(event.target.value); setWorkspaceId(""); setWorkspace(null); setFiles([]); setActiveFix(null); setSummary(null); setWorkspaceTask(null); setComparison(null); setWorkspaces([]); setError(""); }} aria-label="Select project">{projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label> : null} />
    {!projects.length && <Panel><div className="source-empty"><Code2 size={24} /><h2>Add a website project first</h2><p>Source workspaces are saved under an existing dashboard project.</p><a href="/add-website" className="button button-primary">Add website</a></div></Panel>}
    {error && <div className="alert-error" role="alert"><CircleAlert size={16} />{error}</div>}
    {workspaceTask?.status === "failed" && <div className="alert-error" role="alert"><CircleAlert size={16} />{workspaceTask.error || workspaceTask.message || "The latest workspace task failed."}</div>}
    {message && <div className="source-message" role="status"><Check size={16} />{message}</div>}
    {busy && <div className="source-progress"><LoaderCircle size={16} className="spin" />{busy}</div>}
    {project && <div className="source-ingest-grid">
      <Panel className="source-form-panel"><div className="source-panel-title"><span className="source-icon"><Archive size={18} /></span><div><h2>Upload ZIP source</h2><p>Archives are extracted with path, file-count, and expanded-size checks.</p></div></div>
        <label className="source-file-input"><Upload size={17} /><span>{uploadFile ? uploadFile.name : "Choose a .zip archive"}</span><input type="file" accept=".zip,application/zip" onChange={(event) => setUploadFile(event.target.files?.[0] || null)} /></label>
        <button className="button button-primary" disabled={!uploadFile || !!busy} onClick={() => void upload()}>Upload source</button>
      </Panel>
      <Panel className="source-form-panel"><div className="source-panel-title"><span className="source-icon github-icon"><Github size={18} /></span><div><h2>Connect GitHub</h2><p>GitHub credentials stay in the backend environment. Clone creates a local branch only.</p></div></div>
        <label className="field-label">Repository URL<input value={repoUrl} onChange={(event) => { setRepoUrl(event.target.value); setRepoValidation(null); }} placeholder="https://github.com/owner/repository" /></label>
        {repoValidation ? <label className="field-label">Base branch<select value={repoBranch} onChange={(event) => setRepoBranch(event.target.value)}>{repoValidation.branches.map((branch) => <option key={branch}>{branch}</option>)}</select></label> : <label className="field-label">Branch<input value={repoBranch} onChange={(event) => setRepoBranch(event.target.value)} placeholder="main" /></label>}
        <div className="source-button-row"><button className="button button-quiet" disabled={!repoUrl || !!busy} onClick={() => void validateRepo()}>Validate repository</button><button className="button button-primary" disabled={!repoUrl || !!busy} onClick={() => void cloneRepo()}>Clone locally</button></div>
      </Panel>
    </div>}
    {workspaces.length > 0 && <Panel className="source-workspace-picker"><label>Saved source workspace<select value={workspaceId} onChange={(event) => { setWorkspaceId(event.target.value); setWorkspace(null); setActiveFix(null); setSummary(null); setWorkspaceTask(null); setComparison(null); }}>{workspaces.map((item) => <option key={item.id} value={item.id}>{item.source_type === "github" ? item.repository_url : item.original_name} · {item.status} · {new Date(item.created_at).toLocaleString()}</option>)}</select></label><button className="icon-button" aria-label="Refresh workspace" onClick={() => setRefresh((n) => n + 1)}><RefreshCw size={15} /></button></Panel>}
    {workspace && <>
      <Panel className="source-workspace-card"><div className="source-workspace-head"><div><p className="eyebrow">{workspace.source_type === "github" ? "GITHUB REPOSITORY" : "ZIP UPLOAD"}</p><h2>{workspace.source_type === "github" ? workspace.repository_url : workspace.original_name}</h2><p>{workspace.project_type} · {workspace.framework} · {workspace.file_count} files</p></div><span className={`source-status ${workspace.status}`}>{workspace.status}</span></div>
        {workspace.source_type === "github" && <div className="local-branch-callout"><GitBranch size={16} /><span>Current local branch: <code>{workspace.current_branch || workspace.local_branch || "being created"}</code></span><small>Cloning and analysis stay local. A GitHub commit or push happens only after you confirm it.</small></div>}
        {workspace.error && <div className="alert-error"><CircleAlert size={15} />{workspace.error}</div>}
        {workspace.project_type === "unknown" && workspace.status === "ready" && <p className="source-note">The project type could not be detected. Source files are still available; automated build profiles may be limited.</p>}
        <div className="source-action-row"><button className="button button-primary" disabled={!canAnalyze || !!busy} onClick={() => void analyze()}><Sparkles size={15} />{analysis ? "Run analysis again" : "Run analysis"}</button>{analysis && <button className="button button-quiet" disabled={!!busy} onClick={() => void generate()}><Code2 size={15} />Generate fixes</button>}{analysis && <button className="button button-quiet" disabled={!!busy} onClick={() => void verify()}>Final verification</button>}{analysis && <button className="button button-quiet" disabled={!!busy} onClick={() => void compare()}>Compare SEO checks</button>}{workspace.source_type === "github" && <button className="button button-quiet" disabled={!!busy || workspace.status !== "ready"} onClick={openPush}><Github size={15} />Push to GitHub</button>}</div>
        <div className="source-export-card"><div><span className={`source-result-status ${summary?.verification.status === "passed" && summary.verification.result === "pass" ? "passed" : summary?.export.status || "not_started"}`}>{summary?.verification.status === "passed" && summary.verification.result === "pass" && summary?.export.status === "ready" ? "Download ready" : "Verification required"}</span><strong>{summary?.export.file_name || "Verified ZIP export"}</strong><small>{summary?.verification.status === "passed" && summary.verification.result === "pass" ? "Final verification passed. Download the verified project ZIP." : "Download stays disabled until final verification passes on the current files."}</small></div><button className="button button-primary" disabled={!!busy || summary?.verification.status !== "passed" || summary?.verification.result !== "pass" || summary?.export.status !== "ready"} onClick={() => void downloadFixedZip()}><Download size={15} />Download ZIP</button></div>
      </Panel>
      <Panel className="source-workflow-panel"><div className="panel-heading"><div><p className="eyebrow">WORKFLOW PROGRESS</p><h2>Source to verified export</h2></div><span className="source-result-status">{prettyStatus(summary?.final_status || "not_started")}</span></div><ol className="source-stepper">{workflowSteps.map(([label, state], index) => <li className={`source-step ${state}`} key={label}><span className="source-step-number">{state === "completed" ? <Check size={13} /> : index + 1}</span><span><strong>{label}</strong><small>{prettyStatus(state)}</small></span></li>)}</ol><p className="source-note">Progress follows persisted task, fix, verification, and export states. No percentage is estimated.</p></Panel>
      {analysis && <div className="source-analysis-grid"><Panel><div className="panel-heading"><div><p className="eyebrow">SOURCE ANALYSIS</p><h2>{analysis.summary.issues_found} issues found</h2></div><ShieldCheck size={19} className="heading-icon" /></div><p className="source-note">Inspected {analysis.summary.files_inspected} files and considered {analysis.summary.audit_issues_considered} saved audit findings. Each source finding includes a real file path and line when available.</p><div className="source-issue-list">{analysis.issues.slice(0, 30).map((issue) => <article className="source-issue" key={issue.id}><span className={`severity-badge ${issue.severity.toLowerCase()}`}><i />{issue.severity}</span><strong>{issue.title}</strong><code>{issue.file_path}:{issue.line || 1}</code><p>{issue.category ? `${issue.category}. ` : ""}{issue.evidence}</p>{issue.why_it_matters && <p>{issue.why_it_matters}</p>}<p><strong>Recommended:</strong> {issue.recommendation}</p>{issue.expected_improvement && <p>{issue.expected_improvement}</p>}</article>)}{analysis.issues.length === 0 && <p className="source-note">No source-level checks found a supported issue.</p>}</div>{analysis.audit_issues.length > 0 && <><p className="eyebrow source-audit-eyebrow">SAVED AUDIT EVIDENCE</p><div className="source-issue-list">{analysis.audit_issues.slice(0, 20).map((issue) => <article className="source-issue" key={issue.id}><span className={`severity-badge ${issue.severity.toLowerCase()}`}><i />{issue.severity}</span><strong>{issue.title}</strong><code>{issue.file_path ? `${issue.file_path}:${issue.line || 1}` : issue.affected_url || "No matching source file"}</code><p>{issue.evidence}</p></article>)}</div></>}</Panel>
        <Panel><div className="panel-heading"><div><p className="eyebrow">PROJECT FILES</p><h2>Workspace inventory</h2></div><Archive size={18} className="heading-icon" /></div><div className="source-file-list">{files.slice(0, 120).map((file) => <div key={file.id}><code>{file.path}</code><span>{(file.size / 1024).toFixed(1)} KB</span></div>)}{files.length > 120 && <small>Showing first 120 of {files.length} files.</small>}</div></Panel></div>}
      {summary && <>
        <div id="verification" />
        <Panel className={`source-completion-card ${summary.final_status}`}>
          <div className="source-completion-head"><span className={`source-result-status ${summary.final_status}`}>{summary.final_status === "completed" ? "Fixes Completed" : prettyStatus(summary.final_status)}</span><button className="button button-quiet" disabled={!!busy} onClick={() => void downloadPdfReport()}><FileText size={15} />Download PDF Report</button></div>
          {summary.final_status === "completed" ? <p>All applicable fixes have been generated and applied successfully.</p> : summary.final_status === "partial_success" ? <p>Some fixes were applied. Review failed, skipped, and unresolved items below before exporting.</p> : summary.final_status === "pending_approval" ? <p>Fix suggestions were generated successfully. Review and approve them before the app applies any changes.</p> : summary.final_status === "failed" ? <p>The backend reported a failure. Review the error and issue statuses below.</p> : <p>Review the current analysis and fix state. No completion is reported until the backend confirms it.</p>}
          <div className="source-completion-meta"><span>Analysis: <strong>{prettyStatus(summary.analysis.status)}</strong></span><span>Fix generation: <strong>{prettyStatus(summary.job.status)}</strong></span><span>Updated ZIP: <strong>{summary.export.status === "ready" ? "Ready to Download" : prettyStatus(summary.export.status)}</strong></span></div>
          {summary.job.error && <p className="source-warning">{summary.job.error}</p>}
        </Panel>
        <Panel className="source-results-panel"><div className="panel-heading"><div><p className="eyebrow">ISSUE-BY-ISSUE RESULTS</p><h2>Generated Fixes</h2></div><span className="source-note">Issue results come from saved analysis and fix records.</span></div>
          <div className="source-result-counts">{[["Total issues detected", summary.counts.total_issues], ["Successfully fixed", summary.counts.successfully_fixed], ["Failed fixes", summary.counts.failed_fixes], ["Skipped fixes", summary.counts.skipped_fixes], ["Remaining unresolved", summary.counts.remaining_unresolved], ["Files modified", summary.counts.files_modified]].map(([label, count]) => <div key={String(label)}><strong>{count}</strong><small>{label}</small></div>)}</div>
          {summary.issues.length ? <><div className="source-generated-list">{pagedFixes.items.map((issue) => <details className="source-generated-issue" key={issue.id}><summary><span className={`severity-badge ${issue.severity.toLowerCase()}`}><i />{issue.severity}</span><strong>{issue.title}</strong><code>{issue.file_path ? `${issue.file_path}${issue.line ? `:${issue.line}` : ""}` : issue.affected_url || "No matching source file"}</code><span className={`source-result-status ${issue.status}`}>{prettyStatus(issue.status)}</span></summary><p>{issue.description || issue.evidence || "No additional description was returned."}</p>{issue.recommendation && <p><strong>Recommendation:</strong> {issue.recommendation}</p>}{issue.change_description && <p><strong>Change:</strong> {issue.change_description}</p>}{issue.suggestions.map((suggestion) => <details className="source-result-diff" key={suggestion.id}><summary>{suggestion.file_path} · {prettyStatus(suggestion.status)} · View code diff</summary><DiffCode diff={suggestion.diff} /><div className="source-result-previews"><div><strong>Before</strong><pre>{suggestion.original_file || "(new file)"}</pre></div><div><strong>After</strong><pre>{suggestion.modified_file || "(no modified preview returned)"}</pre></div></div></details>)}{!issue.suggestions.length && <p className="source-note">No fix suggestion was returned for this issue.</p>}</details>)}</div><PaginationBar page={pagedFixes.page} pages={pagedFixes.pages} total={pagedFixes.total} onChange={setFixesPage} /></> : <div className="source-empty-state"><Code2 size={20} /><strong>{summary.analysis.status === "completed" ? "No issues were returned by the source analysis." : "Source analysis has not completed."}</strong><p>Generated fix details appear here when the backend stores them.</p></div>}
        </Panel>
        <Panel className="source-changes-panel"><div className="panel-heading"><div><p className="eyebrow">WORKSPACE OUTCOME</p><h2>Changes Summary</h2></div></div><div className="source-changes-overview"><div><strong>{summary.counts.total_issues}</strong><small>Original problems detected</small></div><div><strong>{summary.counts.applied_fixes}</strong><small>Fixes successfully applied</small></div><div><strong>{summary.counts.files_modified}</strong><small>Files modified</small></div><div><strong>{summary.counts.remaining_unresolved}</strong><small>Remaining issues</small></div></div>
          {summary.changes.length > 0 ? <><h3>File-by-file changes</h3><div className="source-file-changes">{pagedChanges.items.map((change, index) => <details key={`${change.suggestion_id}-${index}`}><summary><code>{change.file_path}</code><span className={`source-result-status ${change.status === "applied" ? "fixed" : "unresolved"}`}>{prettyStatus(change.status)}</span></summary>{change.change_description && <p>{change.change_description}</p>}<DiffCode diff={change.diff} /><div className="source-result-previews"><div><strong>Before</strong><pre>{change.original_file || "(new file)"}</pre></div><div><strong>After</strong><pre>{change.modified_file || "(new file was removed)"}</pre></div></div></details>)}</div><PaginationBar page={pagedChanges.page} pages={pagedChanges.pages} total={pagedChanges.total} onChange={setChangesPage} /></> : <div className="source-empty-state"><Archive size={20} /><strong>No applied file changes were returned.</strong><p>Suggested changes stay pending until they are approved and applied.</p></div>}
          <h3>Final verification</h3><div className="source-verification-card"><span className={`source-result-status ${summary.verification.status}`}>{summary.verification.status === "passed" && summary.verification.result === "pass" ? "STATUS: COMPLETED · RESULT: PASS" : summary.verification.status === "failed" ? "STATUS: FAILED · RESULT: FAIL" : prettyStatus(summary.verification.status)}</span>{summary.verification.current_check && <small>{summary.verification.current_check}{typeof summary.verification.progress === "number" ? ` · ${summary.verification.progress}%` : ""}</small>}{summary.verification.duration_seconds !== null && <small>Duration: {summary.verification.duration_seconds.toFixed(2)}s</small>}{summary.verification.error && <p>{summary.verification.error}</p>}{(summary.verification.checks || []).map((check) => <details key={check.id}><summary><strong>{check.group}: {check.name}</strong><span className={`source-result-status ${check.status === "passed" ? "fixed" : check.status}`}>{prettyStatus(check.status)}</span></summary><p>{check.detail}</p>{check.output && <pre>{check.output}</pre>}</details>)}{summary.verification.status === "not_started" && <p>Final verification has not been run.</p>}</div>
          {remainingIssues.length > 0 && <><h3>Remaining unresolved issues</h3><div className="source-remaining-list">{pagedRemaining.items.map((item) => <div key={item.id}><span className={`source-result-status ${item.status}`}>{prettyStatus(item.status)}</span><strong>{item.title}</strong><small>{item.file_path || item.affected_url || "No matching source file"}</small></div>)}</div><PaginationBar page={pagedRemaining.page} pages={pagedRemaining.pages} total={pagedRemaining.total} onChange={setRemainingPage} /></>}
          {summary.warnings.length > 0 && <div className="source-warning-list"><h3>Warnings</h3>{summary.warnings.map((warning, index) => <p key={`${index}-${warning}`}><CircleAlert size={14} />{warning}</p>)}</div>}
          <p className="source-final-analysis">Final analysis status: <strong>{prettyStatus(summary.final_status)}</strong></p>
        </Panel>
      </>}
      {activeFix && <Panel className="source-fix-panel" ><div className="panel-heading"><div><p className="eyebrow">CODE REVIEW · {activeFix.job_id.slice(0, 8)}</p><h2>Review suggested changes</h2><p className="source-note">Status: {activeFix.status}{activeFix.local_branch ? ` · local branch ${activeFix.local_branch}` : ""}</p></div><button className="button button-quiet" onClick={() => void loadJob(activeFix.job_id)}><RefreshCw size={14} />Refresh</button></div>
        {activeFix.error && activeFix.error !== "One or more sandbox checks failed" && <div className="alert-error">{activeFix.error}</div>}
        <div className="source-suggestion-list">{activeFix.suggestions.map((suggestion) => { const related = [...(analysis?.issues || []), ...(analysis?.audit_issues || [])].find((item) => item.id === suggestion.issue_id); return <article className="source-suggestion" key={suggestion.id}><div className="source-suggestion-head"><label><input type="checkbox" checked={selectedSuggestions.includes(suggestion.id)} disabled={suggestion.status !== "suggested"} onChange={(event) => setSelectedSuggestions((current) => event.target.checked ? [...current, suggestion.id] : current.filter((id) => id !== suggestion.id))} /><strong>{suggestion.file_path}</strong></label><span className={`source-risk ${suggestion.risk}`}>{suggestion.risk} risk</span><span className="source-status">{suggestion.status}</span></div>{related && <p className="source-related-issue">Related issue: {related.title}{related.file_path ? ` · ${related.file_path}:${related.line || 1}` : ""}</p>}<p>{suggestion.explanation}</p><pre>{suggestion.diff || "No line diff available"}</pre><details className="source-before-after"><summary>View original and modified file previews{suggestion.preview_truncated ? " (truncated)" : ""}</summary><div><strong>Original file</strong><pre>{suggestion.original_file || "(new file)"}</pre></div><div><strong>Modified file</strong><pre>{suggestion.modified_file}</pre></div></details><div className="source-button-row"><button className="button button-small button-quiet" disabled={!!busy} onClick={() => void regenerate(suggestion.issue_id)}>Regenerate this suggestion</button>{suggestion.status === "applied" && <button className="button button-small button-quiet" disabled={!!busy} onClick={() => void rollback([suggestion.id])}>Revert this fix</button>}</div></article>; })}{!activeFix.suggestions.length && <p className="source-note">This job has no suggestions yet.</p>}</div>
        <div className="source-action-row"><button className="button button-quiet" disabled={!selectedSuggestions.some((id) => activeFix.suggestions.some((item) => item.id === id && item.status === "suggested")) || !!busy} onClick={() => void approve()}>Accept selected</button><button className="button button-quiet" disabled={!activeFix.suggestions.some((item) => item.status === "suggested" && item.risk === "low") || !!busy} onClick={() => void act("Approving low-risk suggestions…", async () => { if (!activeFix) return; const result = await api<{ approved: string[] }>(`/fixes/${activeFix.job_id}/approve`, { method: "POST", body: JSON.stringify({ suggestion_ids: [], approve_low_risk: true }) }); await loadJob(activeFix.job_id); setSelectedSuggestions([]); setMessage(result.approved.length ? `${result.approved.length} low-risk suggestion(s) approved.` : "No pending low-risk suggestions were available."); })}>Accept low-risk batch</button><button className="button button-quiet" disabled={!selectedSuggestions.some((id) => activeFix.suggestions.some((item) => item.id === id && item.status === "suggested")) || !!busy} onClick={() => void reject()}><X size={14} />Reject selected</button><button className="button button-primary" disabled={!activeFix.suggestions.some((item) => item.status === "approved") || !!busy} onClick={() => void apply()}><Check size={14} />Apply accepted fixes</button><button className="button button-primary" disabled={!activeFix.suggestions.some((item) => item.status === "suggested" || item.status === "approved") || !!busy} onClick={() => void applyAll()}><Check size={14} />Apply All Fixes</button><button className="button button-quiet" disabled={!activeFix.modified_files.length || !!busy} onClick={() => void rollback()}><RotateCcw size={14} />Revert applied fixes</button></div>
        {activeFix.apply_report && ((activeFix.apply_report.applied || []).length || (activeFix.apply_report.failed || []).length || (activeFix.apply_report.skipped || []).length) ? <div className="apply-report"><strong>Last apply report</strong><p>Applied: {(activeFix.apply_report.applied || []).length}. Failed: {(activeFix.apply_report.failed || []).length}. Skipped: {(activeFix.apply_report.skipped || []).length}.</p>{(activeFix.apply_report.failed || []).map((item) => <p key={item.id}>{item.file_path}: {item.reason}</p>)}</div> : null}
      </Panel>}
      {fixes.length > 0 && <Panel><div className="panel-heading"><div><p className="eyebrow">FIX HISTORY</p><h2>Previous code fix jobs</h2></div><ChevronDown size={17} className="heading-icon" /></div><div className="source-history-list">{fixes.map((item) => <button key={item.job_id} onClick={() => void loadJob(item.job_id)}><span>{item.job_id.slice(0, 8)}</span><strong>{item.status}</strong><small>{item.modified_files.length} changed files</small></button>)}</div></Panel>}
      {history.length > 0 && <Panel><div className="panel-heading"><div><p className="eyebrow">PROJECT HISTORY</p><h2>Approval and rollback events</h2></div><RefreshCw size={16} className="heading-icon" /></div><div className="source-history-list">{history.slice(0, 8).map((item) => <div className="source-history-entry" key={item.id}><strong>{item.event.replaceAll("_", " ")}</strong><span>{item.job_id.slice(0, 8)}</span><small>{new Date(item.created_at).toLocaleString()}</small></div>)}</div></Panel>}
      {comparison && <Panel className="source-comparison"><div className="panel-heading"><div><p className="eyebrow">SOURCE RE-AUDIT</p><h2>Before and after checks</h2></div><button className="icon-button" aria-label="Close comparison" onClick={() => setComparison(null)}><X size={15} /></button></div><div className="comparison-stats"><span><strong>{comparison.resolved.length}</strong> resolved</span><span><strong>{comparison.remaining.length}</strong> remaining</span><span><strong>{comparison.introduced.length}</strong> introduced</span></div></Panel>}
      <Panel className="source-security-note"><ShieldCheck size={17} /><span>Files are treated as untrusted data. ZIPs are extracted without execution. Final verification runs local syntax, integrity, dependency, build, and test checks. The app itself still starts with Docker Compose.</span></Panel>
      {pushOpen && workspace.repository_id && <GithubPushDialog repositoryId={workspace.repository_id} onClose={closePush} onPushed={() => setRefresh((n) => n + 1)} />}
    </>}
  </>;
}
