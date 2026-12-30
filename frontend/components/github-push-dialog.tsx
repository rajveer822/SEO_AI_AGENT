"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, CircleAlert, GitBranch, LoaderCircle, Plus, RefreshCw, Upload, X } from "lucide-react";
import { api } from "@/services/api";

type PushOptions = {
  repository: string; repository_url: string; current_branch: string; base_branch: string; branches: string[];
  uncommitted_files: number; local_commits: number; has_changes: boolean; authenticated: boolean;
};
type PushResult = { branch: string; current_branch: string; commit: string; strategy: "created" | "fast_forward" | "merged"; warning: string | null; repository: string };
type Mode = "existing" | "new";

const BRANCH_PATTERN = /^[A-Za-z0-9._/-]+$/;

function branchProblem(name: string, branches: string[]) {
  if (!name) return "";
  if (branches.includes(name)) return "This branch already exists on GitHub.";
  if (!BRANCH_PATTERN.test(name) || name.startsWith("-") || name.includes("..") || /(\/|\.|\.lock)$/.test(name) || name.split("/").some((part) => !part || part.startsWith("."))) {
    return "Use letters, numbers, dots, dashes, underscores, and slashes.";
  }
  const clash = branches.find((branch) => branch.startsWith(`${name}/`) || name.startsWith(`${branch}/`));
  return clash ? `This name conflicts with the existing branch ${clash}.` : "";
}

const strategyText: Record<PushResult["strategy"], string> = {
  created: "The new branch was created on GitHub with your workspace changes.",
  fast_forward: "Your changes were added on top of the existing branch.",
  merged: "Your changes were merged with the existing branch. Its earlier commits were kept.",
};

export function GithubPushDialog({ repositoryId, onClose, onPushed }: { repositoryId: string; onClose: () => void; onPushed: () => void }) {
  const [options, setOptions] = useState<PushOptions | null>(null);
  const [loading, setLoading] = useState(true);
  const [mode, setMode] = useState<Mode>("existing");
  const [existing, setExisting] = useState("");
  const [newBranch, setNewBranch] = useState("");
  const [message, setMessage] = useState("Apply reviewed SEO source fixes");
  const [confirmed, setConfirmed] = useState(false);
  const [pushing, setPushing] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<PushResult | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api<PushOptions>(`/github/repositories/${repositoryId}/branches`);
      setOptions(data);
      setExisting((current) => data.branches.includes(current) ? current : data.branches.includes(data.current_branch) ? data.current_branch : data.branches.includes(data.base_branch) ? data.base_branch : data.branches[0] || "");
      setNewBranch((current) => current || (data.branches.includes(data.current_branch) ? `${data.current_branch}-new` : data.current_branch));
      return data;
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load GitHub branches");
      return null;
    } finally { setLoading(false); }
  }, [repositoryId]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape" && !pushing) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, pushing]);

  const target = mode === "existing" ? existing : newBranch.trim();
  const problem = mode === "new" ? branchProblem(target, options?.branches || []) : "";
  const messageLength = message.trim().length;
  const hasChanges = !!options?.has_changes;
  const canPush = !!options && options.authenticated && hasChanges && !!target && !problem && messageLength >= 8 && messageLength <= 180 && confirmed && !pushing && !loading;

  const edit = <T,>(setter: (value: T) => void) => (value: T) => { setter(value); setConfirmed(false); setError(""); setResult(null); };

  const push = async () => {
    if (!canPush) return;
    setPushing(true); setError(""); setResult(null);
    try {
      const pushed = await api<PushResult>(`/github/repositories/${repositoryId}/push`, {
        method: "POST", body: JSON.stringify({ mode, branch_name: target, message: message.trim(), confirm: true }),
      });
      setResult(pushed);
      setConfirmed(false);
      onPushed();
      await load();
      if (mode === "new") { setMode("existing"); setExisting(pushed.branch); setNewBranch(""); }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Push failed");
      setConfirmed(false);
    } finally { setPushing(false); }
  };

  const status = pushing ? "Pushing" : result ? "Pushed" : error ? "Failed" : loading ? "Loading branches" : "Ready";
  const shownTarget = result?.branch || target;
  const statusClass = status.toLowerCase().replace(" ", "-");

  return <div className="dialog-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !pushing) onClose(); }}>
    <div className="edit-dialog push-dialog" role="dialog" aria-modal="true" aria-labelledby="push-dialog-title">
      <div className="panel-heading"><div><p className="eyebrow">PUSH TO GITHUB</p><h2 id="push-dialog-title">Where would you like to push your changes?</h2></div>
        <button type="button" className="icon-button" aria-label="Close push dialog" disabled={pushing} onClick={onClose}><X size={16} /></button></div>

      {options && <dl className="push-summary">
        <div><dt>Repository</dt><dd>{options.repository}</dd></div>
        <div><dt>Current branch</dt><dd><code>{options.current_branch}</code></dd></div>
        <div><dt>Target branch</dt><dd><code>{shownTarget || "Not selected"}</code></dd></div>
        <div><dt>Status</dt><dd><span className={`push-status ${statusClass}`}>{status}</span></dd></div>
      </dl>}

      {loading && !options && <div className="source-progress"><LoaderCircle size={16} className="spin" />Fetching the latest branches from GitHub…</div>}

      {options && <>
        <p className="source-note">{hasChanges
          ? `${options.uncommitted_files} uncommitted file${options.uncommitted_files === 1 ? "" : "s"} and ${options.local_commits} local commit${options.local_commits === 1 ? "" : "s"} since cloning from ${options.base_branch}.`
          : "There are no workspace changes to push yet. Apply fixes first."}</p>
        {!options.authenticated && <div className="alert-error" role="alert"><CircleAlert size={15} />GitHub authentication is not configured. Set GITHUB_TOKEN in the backend environment.</div>}

        <div className="push-modes" role="tablist" aria-label="Push destination">
          <button type="button" role="tab" aria-selected={mode === "existing"} className={mode === "existing" ? "active" : ""} disabled={pushing} onClick={() => edit(setMode)("existing")}><GitBranch size={16} /><span><strong>Existing Branch</strong><small>Push to a branch already on GitHub</small></span></button>
          <button type="button" role="tab" aria-selected={mode === "new"} className={mode === "new" ? "active" : ""} disabled={pushing} onClick={() => edit(setMode)("new")}><Plus size={16} /><span><strong>Create New Branch</strong><small>Create a branch and push to it</small></span></button>
        </div>

        {mode === "existing" ? <div className="push-field-row">
          <label className="field-label">Target branch<select value={existing} disabled={pushing || loading} onChange={(event) => edit(setExisting)(event.target.value)}>
            {!options.branches.length && <option value="">No branches found</option>}
            {options.branches.map((branch) => <option key={branch} value={branch}>{branch}{branch === options.current_branch ? " (current)" : branch === options.base_branch ? " (base)" : ""}</option>)}
          </select></label>
          <button type="button" className="button button-quiet" disabled={pushing || loading} onClick={() => { setError(""); void load(); }}><RefreshCw size={14} className={loading ? "spin" : ""} />Refresh</button>
        </div> : <label className="field-label">New branch name<input value={newBranch} maxLength={180} disabled={pushing} placeholder="seo-fixes/homepage" aria-invalid={!!problem} onChange={(event) => edit(setNewBranch)(event.target.value)} />
          {problem && <small className="push-field-error">{problem}</small>}</label>}

        <label className="field-label">Commit message<input value={message} maxLength={180} disabled={pushing} onChange={(event) => edit(setMessage)(event.target.value)} />
          {messageLength < 8 && <small className="push-field-error">Enter at least 8 characters.</small>}</label>

        <p className="push-hint">{mode === "existing"
          ? "If the target branch has other commits, your changes are merged with them. Conflicts stop the push. Your workspace files stay as they are."
          : "A new branch is created on GitHub from your workspace. Existing branches are left untouched."}</p>

        <label className="push-confirm"><input type="checkbox" checked={confirmed} disabled={pushing || !target || !!problem} onChange={(event) => setConfirmed(event.target.checked)} />
          <span>I confirm pushing these changes to <strong>{target || "the selected branch"}</strong> on GitHub.</span></label>
      </>}

      {error && <div className="alert-error push-feedback" role="alert"><CircleAlert size={15} /><span>{error}</span></div>}
      {result && <div className="test-success push-feedback" role="status"><Check size={15} /><span>Pushed <code>{result.commit.slice(0, 8)}</code> to <strong>{result.branch}</strong>. {strategyText[result.strategy]}{result.warning ? ` ${result.warning}` : ""} <a href={`https://github.com/${result.repository}/tree/${result.branch.split("/").map(encodeURIComponent).join("/")}`} target="_blank" rel="noreferrer">View on GitHub</a></span></div>}

      <div className="push-actions">
        <button type="button" className="button button-quiet" disabled={pushing} onClick={onClose}>{result ? "Done" : "Cancel"}</button>
        {!options && !loading && <button type="button" className="button button-quiet" onClick={() => { setError(""); void load(); }}>Try again</button>}
        {options && <button type="button" className="button button-primary" disabled={!canPush} onClick={() => void push()}>
          {pushing ? <LoaderCircle size={15} className="spin" /> : <Upload size={15} />}{pushing ? "Pushing…" : mode === "existing" ? "Push Changes" : "Create & Push"}</button>}
      </div>
    </div>
  </div>;
}
