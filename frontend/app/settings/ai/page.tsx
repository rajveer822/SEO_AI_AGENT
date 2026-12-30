"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Check, CircleAlert, Cpu, KeyRound, LoaderCircle, Plug, RefreshCw, Sparkles, WandSparkles } from "lucide-react";
import { api } from "@/services/api";
import { ErrorState, Loading, PageHeading, Panel } from "@/components/ui";

type Status = {
  primary_provider: string;
  gemini: { configured: boolean; model: string };
  groq?: { configured: boolean; model: string };
  ollama: { enabled: boolean; endpoint_configured: boolean; model: string };
  timeout_seconds: number;
  max_retries: number;
};
type LocalModel = { name: string; size_gb: number | null; selected: boolean; within_size_limit: boolean };
type ModelsResponse = { status: { reachable: boolean; enabled: boolean; selected_model: string }; installed: LocalModel[]; max_model_gb: number };

type ConnectionState = "idle" | "connecting" | "connected" | "failed";
const connectionLabels: Record<ConnectionState, string> = { idle: "Not Connected", connecting: "Connecting…", connected: "Connected", failed: "Connection Failed" };

function externalProvider(status: Status) {
  if (status.primary_provider === "groq" && status.groq) return { name: "groq", ...status.groq, label: `Groq ${status.groq.model}` };
  const label = status.gemini.model.split("-").filter(Boolean).map((part) => part.charAt(0).toUpperCase() + part.slice(1)).join(" ");
  return { name: "gemini", ...status.gemini, label: label || "Not configured" };
}

export default function AISettingsPage() {
  const [status, setStatus] = useState<Status | null>(null);
  const [models, setModels] = useState<ModelsResponse | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const [connectionError, setConnectionError] = useState("");
  const [busyModel, setBusyModel] = useState("");
  const [testResult, setTestResult] = useState<{ ok: boolean; provider?: string; model?: string; message?: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const visibleProvider = (value?: string) => !value || /gemini/i.test(value) ? "External AI provider" : value;
  const visibleModel = (value?: string) => !value ? "" : /gemini/i.test(value) ? "External AI model" : value;
  const visibleMessage = (value?: string) => (value || "").replace(/Google Gemini/gi, "external AI provider").replace(/Gemini/gi, "external AI provider");

  const load = () => {
    api<Status>("/ai/status").then((next) => {
      setStatus(next);
      setError("");
    }).catch((e: Error) => setError(visibleMessage(e.message)));
    api<ModelsResponse>("/ai/ollama/models").then(setModels).catch(() => setModels(null));
  };
  useEffect(() => { void load(); }, []);

  const test = async () => {
    setTesting(true); setTestResult(null);
    try {
      const result = await api<{ ok: boolean; provider: string; model: string }>("/ai/test-connection", { method: "POST" });
      setTestResult({ ok: true, provider: result.provider, model: result.model });
    } catch (e) {
      setTestResult({ ok: false, message: visibleMessage(e instanceof Error ? e.message : "Connection failed") });
    } finally { setTesting(false); }
  };

  const connect = async () => {
    if (!status) return;
    const provider = externalProvider(status);
    setConnection("connecting"); setConnectionError("");
    try {
      if (!provider.configured) throw new Error("No API key is configured for this provider on the backend.");
      const result = await api<{ ok: boolean; provider: string; model: string }>("/ai/test-connection", { method: "POST" });
      if (!result.ok || result.provider !== provider.name) throw new Error("The configured external AI provider did not respond.");
      setConnection("connected");
    } catch (e) {
      setConnection("failed");
      setConnectionError(e instanceof Error ? e.message : "Connection failed");
    }
  };
  const selectLocal = async (name: string) => {
    setBusyModel(name); setError(""); setNotice("");
    try {
      await api("/ai/ollama", { method: "PUT", body: JSON.stringify({ model: name, enabled: true }) });
      setNotice(`${name} is now used for source fixes.`);
      load();
    } catch (e) { setError(e instanceof Error ? e.message : "Could not select the local model"); }
    finally { setBusyModel(""); }
  };
  return <>
    <PageHeading eyebrow="PREFERENCES" title="AI providers" description="External AI handles SEO, AEO, GEO, keyword research, and recommendations. Source fixes use the external model unless a local model is selected. API credentials stay on the backend." action={<button className="button button-quiet" onClick={load}><RefreshCw size={15} />Refresh Status</button>} />
    {error && <ErrorState message={error} retry={load} />}
    {notice && <div className="test-success" role="status"><Check size={16} />{notice}</div>}
    {!status && !error && <Loading label="Checking provider settings" />}
    {status && <>
      <div className="provider-banner"><span className="provider-banner-icon"><Sparkles size={20} /></span><div><span className="eyebrow">EXTERNAL AI PROVIDER</span><h2>External AI Model and Provider</h2><p>External AI providers are used for SEO, AEO, GEO, keyword research and AI-powered recommendations. API credentials are securely managed on the backend.</p></div><button className="button button-primary" disabled={testing} onClick={() => void test()}><WandSparkles size={15} />{testing ? "Testing…" : "Test Connection"}</button></div>
      {testResult && <div className={testResult.ok ? "test-success" : "alert-error"} role="status">{testResult.ok ? <><Check size={17} />Connected through {visibleProvider(testResult.provider)} ({visibleModel(testResult.model)}).</> : <><CircleAlert size={17} />{testResult.message}</>}</div>}
      <div className="provider-grid">
        <Panel className="provider-card external-provider-card">
          <div className="provider-card-head"><span className="provider-icon"><Sparkles size={18} /></span><div><h2>External AI Model Provider</h2></div><span className={`connection-state external-connection ${connection}`} role="status"><i />{connectionLabels[connection]}</span></div>
          <div className="external-provider-model"><span>Model</span><strong>{externalProvider(status).label}</strong></div>
          <button className="button button-primary" disabled={connection === "connecting"} onClick={() => void connect()}>{connection === "connecting" ? <LoaderCircle size={15} className="spin" /> : <Plug size={15} />}{connection === "connecting" ? "Connecting…" : "Connect"}</button>
          {connection === "failed" && connectionError && <div className="alert-error" role="alert"><CircleAlert size={15} /><span>{connectionError}</span></div>}
        </Panel>
        <Panel className="provider-card">
          <div className="provider-card-head"><span className="provider-icon"><Cpu size={18} /></span><div><h2>Local model</h2></div><span className={`connection-state ${status.ollama.enabled ? "ready" : "off"}`}><i />{status.ollama.enabled ? "Enabled for source fixes" : "Disabled"}</span></div>
          <p>Choose any installed local model under {models?.max_model_gb ?? 20} GB. Larger models stay blocked. External AI continues to use the API key on the left.</p>
          <div className="provider-model"><Cpu size={15} /><span>Selected model</span><code>{status.ollama.enabled ? status.ollama.model : "Not selected"}</code></div>
          {models?.installed.length ? <div className="local-model-choice">{models.installed.map((item) => <div key={item.name}><div><strong>{item.name}</strong><small>{item.size_gb !== null ? `${item.size_gb} GB` : "Size unknown"}{item.within_size_limit ? "" : ` · over ${models.max_model_gb} GB`}</small></div>{item.within_size_limit ? <button className="button button-quiet" disabled={!!busyModel || (item.selected && status.ollama.enabled)} onClick={() => void selectLocal(item.name)}>{busyModel === item.name ? "Selecting…" : item.selected && status.ollama.enabled ? "Selected" : "Use this model"}</button> : <button className="button button-quiet" disabled>Blocked</button>}</div>)}</div> : <p>No local models are installed yet.</p>}
          <Link href="/settings/models" className="button button-quiet">Open local models</Link>
        </Panel>
      </div>
      {status.groq && <Panel className="provider-card"><div className="provider-card-head"><span className="provider-icon"><Sparkles size={18} /></span><div><h2>Groq</h2></div><span className={`connection-state ${status.groq.configured ? "ready" : "off"}`}><i />{status.groq.configured ? "Configured" : "Not configured"}</span></div><p>Optional existing provider. It is used only when LLM_PROVIDER is set to groq.</p><div className="provider-model"><span>Model</span><code>{status.groq.model}</code></div></Panel>}
      <Panel className="privacy-panel"><div className="panel-heading"><div><p className="eyebrow">PRIVACY & RELIABILITY</p><h2>Provider handling</h2></div><KeyRound size={18} className="heading-icon" /></div><div className="privacy-grid"><div><strong>Secret handling</strong><p>API keys are accepted by the backend, stored encrypted, and never returned here.</p></div><div><strong>Bounded retries</strong><p>Each provider request uses the configured timeout and retry limit.</p></div><div><strong>Provider trace</strong><p>AI results record the provider and model used for that response.</p></div><div><strong>Keyword metrics</strong><p>Generated suggestions are not verified against a live keyword data provider.</p></div></div><small className="provider-note">Current timeout: {status.timeout_seconds}s · retries per provider: {status.max_retries}</small></Panel>
    </>}
  </>;
}
