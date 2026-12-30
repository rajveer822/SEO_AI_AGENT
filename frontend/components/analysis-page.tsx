"use client";
import { useEffect, useState } from "react";
import { BookOpenCheck, CircleHelp, FileCheck2, Lightbulb, Sparkles } from "lucide-react";
import { api } from "@/services/api";
import { useSelectedProject } from "@/hooks/use-selected-project";
import { EmptyState, ErrorState, Loading, PageHeading, Panel, ProjectSelect } from "@/components/ui";

type Issue = {
  title: string; category?: string; severity?: string; affected_pages?: string[]; explanation?: string;
  why_it_matters?: string; recommendation?: string; ai_solution?: string; implementation_steps?: string; example?: string;
};
type Suggestion = {
  title: string; what_needs_improvement?: string; why_it_matters?: string; affected_page?: string;
  recommended_solution?: string; implementation_guidance?: string; example?: string; kind?: string;
  related_issue_title?: string; priority?: string;
};
type Analysis = Record<string, unknown> & {
  recommendations?: string[];
  pages_analyzed?: number;
  limitations?: string;
  available?: boolean;
  score?: number;
  score_methodology?: string;
  issues?: Issue[];
  source?: string;
  requested_url?: string;
  ai_status?: string;
  ai_error?: string | null;
  ai_provider?: string | null;
  ai_suggestions?: Suggestion[];
  optimization_opportunities?: Suggestion[];
};

export function AnalysisPage({ kind }: { kind: "aeo" | "geo" }) {
  const selected = useSelectedProject();
  const [result, setResult] = useState<{ key: string; data: Analysis } | null>(null);
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null);
  const [url, setUrl] = useState("");
  const [running, setRunning] = useState(false);
  const key = `${selected.projectId}|${kind}`;
  useEffect(() => {
    if (!selected.projectId) return;
    let active = true;
    api<Analysis>(`/projects/${selected.projectId}/${kind}`).then((data) => {
      if (!active) return;
      setResult({ key, data });
      setFailure(null);
      setUrl((current) => current || selected.project?.website_url || "");
    }).catch((e: Error) => active && setFailure({ key, message: e.message }));
    return () => { active = false; };
  }, [selected.projectId, selected.project?.website_url, kind, key]);
  const data = result?.key === key ? result.data : null;
  const error = failure?.key === key ? failure.message : "";
  const isAeo = kind === "aeo";
  const issues = data?.issues || [];
  const suggestions = (data?.ai_suggestions && data.ai_suggestions.length) ? data.ai_suggestions : (data?.optimization_opportunities || []);
  const issueTitles = new Set(issues.map((issue) => issue.title));
  const findingSolutions = suggestions.filter((item) => issueTitles.has(item.related_issue_title || "") || (item.kind === "finding_solution" && issueTitles.has(item.title)));
  const optionalSuggestions = suggestions.filter((item) => !findingSolutions.includes(item));
  const shownTitles = new Set([...findingSolutions, ...optionalSuggestions].map((item) => item.title));
  const opportunities = (data?.optimization_opportunities || []).filter((item) => !shownTitles.has(item.title));

  const run = async () => {
    if (!selected.projectId) return;
    setRunning(true);
    setFailure(null);
    try {
      const next = await api<Analysis>(`/projects/${selected.projectId}/${kind}`, {
        method: "POST",
        body: JSON.stringify({ url: url.trim() || selected.project?.website_url, max_pages: 8 }),
      });
      setResult({ key, data: next });
    } catch (cause) {
      setFailure({ key, message: cause instanceof Error ? cause.message : "Analysis failed" });
    } finally {
      setRunning(false);
    }
  };

  return <><PageHeading eyebrow="CONTENT DISCOVERY" title={isAeo ? "AEO analysis" : "GEO analysis"} description={isAeo ? "Answer Engine Optimization: measure answer-ready page signals, then review AI suggestions based on the crawled website." : "Generative Engine Optimization: measure discoverability signals, then review AI solutions based on the crawled website."} action={<ProjectSelect projects={selected.projects} value={selected.projectId} onChange={selected.select} />} />
    {selected.error && <ErrorState message={selected.error} />}{error && <ErrorState message={error} />}
    {!selected.loading && !selected.projects.length ? <EmptyState title="No project selected" detail="Add a website, then run an analysis from its public URL." href="/add-website" cta="Add website" /> : <>
      <Panel className="analysis-run">
        <div className="panel-heading"><div><p className="eyebrow">RUN ANALYSIS</p><h2>Enter a website URL</h2></div></div>
        <div className="gsc-inspect-form">
          <input value={url} onChange={(event) => setUrl(event.target.value)} placeholder={selected.project?.website_url || "https://example.com"} aria-label="Website URL" />
          <button className="button button-primary" disabled={!selected.projectId || running} onClick={() => void run()}>{running ? "Analyzing…" : isAeo ? "Run AEO analysis" : "Run GEO analysis"}</button>
        </div>
        <p className="disclaimer-note">The crawler reads public pages on this project’s domain. Scores describe measurable page signals. They are not rankings from Google, ChatGPT, or any other answer or generative engine.</p>
      </Panel>
      {!data && !error ? <Loading label={`Loading ${kind.toUpperCase()} analysis`} /> : data?.available === false ? <EmptyState title="No analysis yet" detail="Enter the website URL and run the analysis, or complete an audit first." href={`/projects/${selected.projectId}`} cta="Open project" /> : data && <>
        <section className="score-hero">
          <div className="score-hero-copy">
            <p className="eyebrow">{isAeo ? "AEO SCORE" : "GEO SCORE"}</p>
            <h2>{isAeo ? "AEO Score" : "GEO Score"}</h2>
            <p>{data.source === "live_crawl" ? `Live crawl of ${data.requested_url || url}.` : "Results from the most recent saved audit."}</p>
          </div>
          <div className="score-ring" style={{ ["--score" as string]: `${Math.max(0, Math.min(100, Number(data.score ?? 0)))}%` }}>
            <strong>{typeof data.score === "number" ? data.score : "—"}</strong>
            <small>/ 100</small>
          </div>
        </section>
        {data.score_methodology && <p className="disclaimer-note">{data.score_methodology}</p>}
        <div className="analysis-overview-grid">
          <Panel>
            <div className="panel-heading"><div><p className="eyebrow">ANALYSIS OVERVIEW</p><h2>Observed signals</h2></div><FileCheck2 size={18} className="heading-icon" /></div>
            <div className="signal-list">{isAeo ? <><Signal label="Question headings" value={Array.isArray(data.question_headings) ? data.question_headings.length : 0} detail="Headings phrased as user questions" /><Signal label="FAQ sections" value={Array.isArray(data.faq_pages) ? data.faq_pages.length : 0} detail="Pages whose headings or URL indicate FAQ content" /><Signal label="Direct answer signals" value={Number(data.direct_answer_signals ?? 0)} detail="Short definition-like sentences identified by heuristics" /><Signal label="Pages analyzed" value={Number(data.pages_analyzed ?? 0)} detail="Public pages included in this analysis" /><Signal label="Detected issues" value={issues.length} detail="Findings from the current website analysis" /></> : <><Signal label="Organization signals" value={data.organization_signals_detected ? "Detected" : "Not detected"} detail="Brand or organization language found in crawled text" /><Signal label="Authorship signals" value={data.authorship_signals_detected ? "Detected" : "Not detected"} detail="Author or reviewer language found in crawled text" /><Signal label="Source references" value={Number(data.source_attribution_signals ?? 0)} detail="Source attribution phrases found in page text" /><Signal label="Entity markup" value={Array.isArray(data.entity_structured_data) ? data.entity_structured_data.length : 0} detail="Organization, Person, or Article JSON-LD records found" /><Signal label="AI crawler access" value={String((data.ai_crawler_access as { ai_crawler_access?: string } | undefined)?.ai_crawler_access || "Not checked in saved audit")} detail="Based on robots.txt when a live analysis was run" /><Signal label="Detected findings" value={issues.length} detail="Findings from the current website analysis" /></>}</div>
          </Panel>
          <Panel>
            <div className="panel-heading"><div><p className="eyebrow">ANALYSIS FINDINGS</p><h2>{issues.length} detected {isAeo ? (issues.length === 1 ? "issue" : "issues") : (issues.length === 1 ? "finding" : "findings")}</h2></div></div>
            <p className="source-note">{issues.length ? "These items were detected from the crawled website. They are separate from optional AI recommendations." : `No ${isAeo ? "AEO issues" : "GEO findings"} were detected in this analysis.`}</p>
          </Panel>
        </div>
        <Panel>
          <div className="panel-heading"><div><p className="eyebrow">DETECTED ISSUES</p><h2>{isAeo ? "Detected issues" : "Detected findings"}</h2></div><span className="panel-count">{issues.length}</span></div>
          {issues.length ? <div className="issue-list">{issues.map((issue) => <details className="issue-card suggestion-card" key={`${issue.title}-${issue.category}`} open={issues.length <= 4}><summary><span className={`severity-badge ${(issue.severity || "medium").toLowerCase()}`}><i />{issue.severity || "Medium"}</span><strong>{issue.title}</strong><span className="issue-rule">{issue.category}</span></summary><p>{issue.explanation}</p>{issue.why_it_matters && <p><strong>Why it matters:</strong> {issue.why_it_matters}</p>}<div className="evidence-row recommendation"><strong>Analysis fix</strong><span>{issue.recommendation}</span></div>{issue.ai_solution && <div className="evidence-row recommendation"><strong>AI solution</strong><span>{issue.ai_solution}</span></div>}{issue.implementation_steps && <div className="evidence-row"><strong>Steps</strong><span>{issue.implementation_steps}</span></div>}{issue.example && <div className="evidence-row"><strong>Example</strong><span>{issue.example}</span></div>}{(issue.affected_pages || []).slice(0, 5).map((page) => <a className="affected-url" key={page} href={page} target="_blank" rel="noreferrer">{page}</a>)}</details>)}</div> : <p className="disclaimer-note">No issues were detected. Optional optimization recommendations are listed below when the AI service returns them.</p>}
        </Panel>
        <Panel className="ai-suggestion-panel">
          <div className="panel-heading"><div><p className="eyebrow">AI SUGGESTIONS</p><h2>{isAeo ? "AI Suggestions & Recommendations" : "AI Suggestions & Solutions"}</h2></div><Sparkles size={18} className="heading-icon" /></div>
          {data.ai_status === "unavailable" ? <ErrorState message={data.ai_error || "AI suggestions could not be generated. No fabricated recommendations were substituted."} /> : suggestions.length ? <div className="suggestion-stack">{[...findingSolutions, ...optionalSuggestions].map((item) => <SuggestionCard item={item} key={`${item.title}-${item.kind}`} finding={findingSolutions.includes(item)} />)}</div> : <p className="disclaimer-note">AI suggestions will appear after the analysis service returns structured recommendations.</p>}
          {data.ai_provider && <p className="disclaimer-note">Suggestions were generated by {data.ai_provider} from the crawled website analysis. They are recommendations, not guaranteed ranking outcomes.</p>}
        </Panel>
        <Panel>
          <div className="panel-heading"><div><p className="eyebrow">RECOMMENDED SOLUTIONS</p><h2>Recommended solutions</h2></div><Lightbulb size={18} className="heading-icon" /></div>
          {issues.length ? <div className="suggestion-stack">{issues.map((issue) => <article className="solution-card" key={`solution-${issue.title}`}><h3>{issue.title}</h3><p>{issue.ai_solution || issue.recommendation}</p>{issue.implementation_steps && <p><strong>Implementation:</strong> {issue.implementation_steps}</p>}</article>)}</div> : <p className="disclaimer-note">No issue-specific solutions are required. Review the optional recommendations below.</p>}
        </Panel>
        <Panel>
          <div className="panel-heading"><div><p className="eyebrow">OPTIMIZATION OPPORTUNITIES</p><h2>Optimization opportunities</h2></div>{isAeo ? <CircleHelp size={18} className="heading-icon" /> : <BookOpenCheck size={18} className="heading-icon" />}</div>
          {opportunities.length ? <div className="suggestion-stack">{opportunities.map((item) => <SuggestionCard item={item} key={`opp-${item.title}`} finding={false} />)}</div> : optionalSuggestions.length ? <div className="suggestion-stack">{optionalSuggestions.map((item) => <SuggestionCard item={item} key={`opt-${item.title}`} finding={false} />)}</div> : <p className="disclaimer-note">{data.ai_status === "unavailable" ? "Optional recommendations were not generated because the AI service was unavailable." : "No additional optimization opportunities were returned for this analysis."}</p>}
          <p className="disclaimer-note">{String(data.limitations || "Heuristic signals only; no inclusion or visibility is guaranteed.")}</p>
        </Panel>
      </>}
    </>}
  </>;
}
function Signal({ label, value, detail }: { label: string; value: string | number; detail: string }) { return <div className="signal-row"><div><strong>{label}</strong><small>{detail}</small></div><span>{value}</span></div>; }
function SuggestionCard({ item, finding }: { item: Suggestion; finding: boolean }) {
  return <details className="suggestion-card" open>
    <summary><span className={`priority-badge ${(item.priority || "Medium").toLowerCase()}`}>{item.priority || "Medium"}</span><strong>{item.title}</strong><span className={`kind-badge ${finding ? "finding" : "optional"}`}>{finding ? "Detected issue solution" : "Optional recommendation"}</span></summary>
    <p><strong>What needs improvement:</strong> {item.what_needs_improvement}</p>
    <p><strong>Why it matters:</strong> {item.why_it_matters}</p>
    {item.affected_page && <p><strong>Affected page or element:</strong> {item.affected_page}</p>}
    <p><strong>Recommended solution:</strong> {item.recommended_solution}</p>
    <p><strong>Implementation guidance:</strong> {item.implementation_guidance}</p>
    {item.example && <p><strong>Example:</strong> {item.example}</p>}
  </details>;
}
