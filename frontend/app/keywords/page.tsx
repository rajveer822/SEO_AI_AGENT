"use client";
import { useEffect, useMemo, useState } from "react";
import { Info, Lightbulb, RefreshCw, Search, Sparkles } from "lucide-react";
import { api } from "@/services/api";
import { useSelectedProject } from "@/hooks/use-selected-project";
import { useTask } from "@/hooks/use-task";
import type { PageResult, Task } from "@/types";
import { EmptyState, ErrorState, PageHeading, Panel, ProjectSelect, useToast } from "@/components/ui";

type Research = { id: string; seed_keyword: string; target_language: string; target_country: string; provider: string; metrics_verified: boolean; suggestions: Suggestion[]; created_at: string };
type Suggestion = { keyword: string; category: string; intent: string; relevance: string; content_topic: string };
type AiKeyword = { keyword: string; type: string; search_intent: string; recommendation: string; priority: string; target_page?: string; filter_group?: string };
type Underperforming = { keyword: string; clicks?: number | null; impressions?: number | null; ctr?: number | null; position?: number | null; page?: string; reason: string; priority: string };
type Replacement = { existing_keyword: string; current_performance?: string; suggested_keyword: string; reason: string; search_intent: string; target_page?: string; content_improvement?: string; action: string; priority: string };
type KeywordPlan = {
  available?: boolean; ok?: boolean; error?: string | null; message?: string; cached?: boolean; target_country?: string;
  gsc_available?: boolean; metrics_verified?: boolean; notes?: string[]; recommended_keywords?: AiKeyword[];
  underperforming_keywords?: Underperforming[]; replacement_suggestions?: Replacement[]; updated_at?: string;
};
const FILTERS = [
  ["all", "All Keywords"],
  ["recommended", "Recommended"],
  ["underperforming", "Underperforming"],
  ["replacement", "Replacement Opportunities"],
  ["long_tail", "Long-Tail"],
  ["content_opportunity", "Content Opportunities"],
] as const;

export default function KeywordsPage() {
  const selected = useSelectedProject(); const [items, setItems] = useState<Research[]>([]); const [loadedProject, setLoadedProject] = useState(""); const [seed, setSeed] = useState(""); const [language, setLanguage] = useState("English"); const [country, setCountry] = useState(""); const [context, setContext] = useState(""); const [error, setError] = useState(""); const [taskId, setTaskId] = useState(""); const [submitting, setSubmitting] = useState(false); const task = useTask(taskId);
  const [aiCountry, setAiCountry] = useState("United States");
  const [plan, setPlan] = useState<KeywordPlan | null>(null);
  const [planKey, setPlanKey] = useState("");
  const [planLoading, setPlanLoading] = useState(false);
  const [planError, setPlanError] = useState("");
  const [filter, setFilter] = useState<(typeof FILTERS)[number][0]>("all");
  const [expanded, setExpanded] = useState("");
  const { show, Toast } = useToast();
  const requestKey = `${selected.projectId}|${aiCountry}`;
  useEffect(() => { if (!selected.projectId) return; let active = true; const projectId = selected.projectId; api<PageResult<Research>>(`/projects/${projectId}/keywords?limit=50`).then((r) => { if (!active) return; setItems(r.items); setError(""); setLoadedProject(projectId); }).catch((e: Error) => { if (!active) return; setError(e.message); setLoadedProject(projectId); }); return () => { active = false; }; }, [selected.projectId]);
  useEffect(() => { if (task?.status !== "completed" || !selected.projectId) return; let active = true; const projectId = selected.projectId; api<PageResult<Research>>(`/projects/${projectId}/keywords?limit=50`).then((r) => { if (!active) return; setItems(r.items); setLoadedProject(projectId); }).catch((e: Error) => active && setError(e.message)); return () => { active = false; }; }, [task?.status, task?.result_id, selected.projectId]);
  useEffect(() => {
    if (!selected.projectId) return;
    let active = true;
    const key = requestKey;
    setPlanLoading(true); setPlanError(""); setPlan(null); setPlanKey("");
    api<KeywordPlan>(`/projects/${selected.projectId}/keyword-plan`, { method: "POST", body: JSON.stringify({ target_country: aiCountry, refresh: false }) })
      .then((data) => { if (!active) return; setPlan(data); setPlanKey(key); if (data.available === false) setPlanError(data.error || data.message || "AI keyword suggestions are unavailable."); })
      .catch((cause: Error) => { if (!active) return; setPlanError(cause.message); setPlanKey(key); })
      .finally(() => { if (active) setPlanLoading(false); });
    return () => { active = false; };
  }, [selected.projectId, aiCountry, requestKey]);
  const submit = async (event: React.FormEvent) => { event.preventDefault(); if (!selected.projectId) return; setSubmitting(true); setError(""); try { const job = await api<Task>(`/projects/${selected.projectId}/keywords`, { method: "POST", body: JSON.stringify({ seed_keyword: seed, target_language: language, target_country: country, context }) }); setTaskId(job.task_id); show("Keyword research queued"); } catch (e) { setError(e instanceof Error ? e.message : "Could not queue keyword research"); } finally { setSubmitting(false); } };
  const refreshPlan = async () => {
    if (!selected.projectId) return;
    setPlanLoading(true); setPlanError("");
    try {
      const data = await api<KeywordPlan>(`/projects/${selected.projectId}/keyword-plan`, { method: "POST", body: JSON.stringify({ target_country: aiCountry, refresh: true }) });
      setPlan(data); setPlanKey(requestKey);
      if (data.available === false) setPlanError(data.error || "AI keyword suggestions could not be generated.");
    } catch (cause) {
      setPlanError(cause instanceof Error ? cause.message : "Could not refresh keyword suggestions");
    } finally { setPlanLoading(false); }
  };
  const visiblePlan = planKey === requestKey ? plan : null;
  const keywords = visiblePlan?.recommended_keywords || [];
  const underperforming = visiblePlan?.underperforming_keywords || [];
  const replacements = visiblePlan?.replacement_suggestions || [];
  const filteredKeywords = useMemo(() => keywords.filter((item) => {
    if (filter === "all") return true;
    if (filter === "recommended") return item.filter_group === "recommended" || item.type === "Recommended" || item.type === "Primary" || item.type === "Secondary";
    if (filter === "long_tail") return item.filter_group === "long_tail" || item.type === "Long-tail";
    if (filter === "content_opportunity") return item.filter_group === "content_opportunity" || item.type === "Content opportunity" || item.type === "Keyword gap";
    return false;
  }), [keywords, filter]);

  return <><Toast /><PageHeading eyebrow="CONTENT PLANNING" title="Keyword research" description="Research a seed phrase, or select a website to load AI keyword suggestions automatically." action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />}{(error || (task?.status === "failed" ? task.error || task.message : "")) && <ErrorState message={error || task?.error || task?.message || "Keyword research failed"} />}
    {!selected.loading && !selected.projects.length ? <EmptyState title="Add a project to continue" detail="Keyword suggestions use project and website context." href="/add-website" cta="Add website" /> : selected.projectId && loadedProject !== selected.projectId ? <div className="state-box">Loading saved keyword research…</div> : <>
      <Panel className="keyword-toolbar">
        <label className="field-label">Select Website<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} /></label>
        <label className="field-label">Target country<input value={aiCountry} onChange={(event) => setAiCountry(event.target.value)} placeholder="e.g. India" /></label>
        <button className="button button-quiet" disabled={!selected.projectId || planLoading} onClick={() => void refreshPlan()}><RefreshCw size={15} />Refresh Suggestions</button>
      </Panel>
      <div className="keyword-layout keyword-layout-ai">
        <div className="keyword-left-stack">
          <Panel className="keyword-form-panel"><div className="panel-heading"><div><p className="eyebrow">NEW RESEARCH</p><h2>Start with a seed phrase</h2></div><Sparkles size={18} className="heading-icon" /></div><form onSubmit={(e) => void submit(e)} className="keyword-form"><label className="field-label">Seed keyword<input required minLength={2} maxLength={160} value={seed} onChange={(e) => setSeed(e.target.value)} placeholder="e.g. sustainable home insulation" /></label><div className="field-pair"><label className="field-label">Target language<select className="form-select" value={language} onChange={(e) => setLanguage(e.target.value)}><option>English</option><option>Hindi</option><option>Spanish</option><option>French</option><option>German</option><option>Japanese</option><option>Other</option></select></label><label className="field-label">Target country<input value={country} onChange={(e) => setCountry(e.target.value)} placeholder="e.g. India" /></label></div><label className="field-label">Additional context <span>Optional</span><textarea rows={3} value={context} onChange={(e) => setContext(e.target.value)} placeholder="Audience, services, or topic focus" /></label><button disabled={submitting || !seed.trim()} className="button button-primary full-button"><Search size={15} />{submitting ? "Queueing research…" : "Generate keyword ideas"}</button></form>{task && <div className="task-inline"><span className={`task-status ${task.status}`}>{task.status}</span><span>{task.message}</span>{["running", "pending"].includes(task.status) && <div className="progress-track"><span style={{ width: `${task.progress}%` }} /></div>}</div>}<div className="notice-box keyword-notice"><Info size={16} />Suggestions do not include live search volume, CPC, difficulty, ranking, or traffic metrics.</div></Panel>
          <Panel><div className="panel-heading"><div><p className="eyebrow">SAVED RESEARCH</p><h2>Your keyword ideas</h2></div><span className="panel-count">{items.reduce((total, item) => total + item.suggestions.length, 0)} suggestions</span></div>{items.length ? <div className="research-groups">{items.map((research) => <div className="research-group" key={research.id}><div className="research-meta"><span>Seed: <strong>{research.seed_keyword}</strong></span><span>{research.target_country || "Country not specified"}</span><span>{new Date(research.created_at).toLocaleDateString()}</span><span className="source-tag">{research.provider}</span></div><div className="keyword-table-wrap"><table className="data-table keyword-table"><thead><tr><th>KEYWORD</th><th>TYPE</th><th>INTENT</th><th>CONTENT TOPIC</th></tr></thead><tbody>{research.suggestions.map((suggestion, index) => <tr key={`${suggestion.keyword}-${index}`}><td><strong>{suggestion.keyword}</strong><small>{suggestion.relevance}</small></td><td><span className="keyword-type">{suggestion.category}</span></td><td>{suggestion.intent}</td><td>{suggestion.content_topic}</td></tr>)}</tbody></table></div></div>)}</div> : <div className="empty-state compact"><span className="empty-icon"><Lightbulb size={22} /></span><h3>No research saved</h3><p>Submit a seed phrase to create a first set of ideas.</p></div>}</Panel>
        </div>
        <div className="keyword-results">
          <Panel>
            <div className="panel-heading"><div><p className="eyebrow">AI WEBSITE KEYWORDS</p><h2>AI Website Keyword Suggestions</h2></div><span className="panel-count">{keywords.length} suggestions</span></div>
            <p className="source-note">Selecting a website loads recommendations for that project and country. Results are not mixed across websites.</p>
            {planLoading && <div className="state-box">Generating AI keyword suggestions…</div>}
            {planError && !planLoading && <ErrorState message={planError} retry={() => void refreshPlan()} />}
            {!planLoading && visiblePlan && visiblePlan.available !== false && <>
              <div className="notice-box keyword-notice"><Info size={16} />{visiblePlan.gsc_available ? "Underperforming keywords use the latest Google Search Console snapshot for this project." : "Google Search Console is not connected or no snapshot is available. Recommendations are based on website content and AI analysis rather than actual performance metrics."} Search volume and difficulty are omitted because no live keyword-metrics provider is configured.</div>
              <div className="keyword-filters">{FILTERS.map(([id, label]) => <button key={id} className={`button button-small ${filter === id ? "button-primary" : "button-quiet"}`} onClick={() => setFilter(id)}>{label}</button>)}</div>
              {(filter === "all" || filter === "recommended" || filter === "long_tail" || filter === "content_opportunity") && <div className="keyword-table-wrap"><table className="data-table keyword-table"><thead><tr><th>KEYWORD</th><th>TYPE</th><th>SEARCH INTENT</th><th>PRIORITY</th><th>RECOMMENDATION</th></tr></thead><tbody>{filteredKeywords.map((item) => <tr key={`${item.keyword}-${item.type}`}><td><button className="text-link" onClick={() => setExpanded(expanded === item.keyword ? "" : item.keyword)}><strong>{item.keyword}</strong></button>{expanded === item.keyword && <small>{item.target_page || "No specific page assigned"} · {item.recommendation}</small>}</td><td><span className="keyword-type">{item.type}</span></td><td>{item.search_intent}</td><td><span className={`priority-badge ${item.priority.toLowerCase()}`}>{item.priority}</span></td><td>{item.recommendation}</td></tr>)}</tbody></table>{!filteredKeywords.length && <p className="disclaimer-note">No keywords match this filter.</p>}</div>}
              {(filter === "all" || filter === "underperforming") && <><h3 className="subheading">Underperforming existing keywords</h3>{underperforming.length ? <div className="keyword-table-wrap"><table className="data-table keyword-table"><thead><tr><th>KEYWORD</th><th>CLICKS</th><th>IMPRESSIONS</th><th>CTR</th><th>POSITION</th><th>REASON</th></tr></thead><tbody>{underperforming.map((item) => <tr key={item.keyword}><td><strong>{item.keyword}</strong></td><td>{item.clicks ?? "—"}</td><td>{item.impressions ?? "—"}</td><td>{item.ctr == null ? "—" : `${(item.ctr * 100).toFixed(1)}%`}</td><td>{item.position ?? "—"}</td><td>{item.reason}</td></tr>)}</tbody></table></div> : <p className="disclaimer-note">{visiblePlan.gsc_available ? "No underperforming queries met the performance thresholds in the current Search Console snapshot." : "Underperforming keywords are not inferred without Search Console performance data."}</p>}</>}
              {(filter === "all" || filter === "replacement") && <><h3 className="subheading">Keyword replacement and improvement suggestions</h3>{replacements.length ? <div className="suggestion-stack">{replacements.map((item) => <details className="suggestion-card" key={`${item.existing_keyword}-${item.suggested_keyword}`}><summary><span className={`priority-badge ${item.priority.toLowerCase()}`}>{item.priority}</span><strong>{item.existing_keyword}</strong><span className="kind-badge optional">{item.action.replaceAll("_", " ")}</span></summary><p><strong>Current performance:</strong> {item.current_performance || (visiblePlan.gsc_available ? "See Search Console metrics where available." : "Performance metrics are unavailable.")}</p><p><strong>Suggested keyword:</strong> {item.suggested_keyword}</p><p><strong>Reason:</strong> {item.reason}</p><p><strong>Search intent:</strong> {item.search_intent}</p><p><strong>Recommended target page:</strong> {item.target_page || "Review the closest existing page"}</p><p><strong>Suggested content improvement:</strong> {item.content_improvement || "Review the page copy before changing targeting."}</p></details>)}</div> : <p className="disclaimer-note">No replacement recommendations were returned for this website and country.</p>}</>}
              {(visiblePlan.notes || []).map((note) => <p className="disclaimer-note" key={note}>{note}</p>)}
            </>}
          </Panel>
        </div>
      </div>
    </>}
  </>;
}
