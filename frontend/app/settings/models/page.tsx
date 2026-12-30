"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Check, Cpu, Download, RefreshCw, WandSparkles } from "lucide-react";
import { api } from "@/services/api";
import { ErrorState, Loading, PageHeading, Panel } from "@/components/ui";

type ModelRow = { name: string; size_gb: number | null; selected: boolean; within_size_limit: boolean };
type Recommended = { name: string; label: string; approx_size_gb: number; purpose: string; installed: boolean; within_size_limit?: boolean };
type ModelsResponse = { status: { reachable: boolean; enabled: boolean; selected_model: string; message: string }; installed: ModelRow[]; recommended: Recommended[]; max_model_gb: number };

export default function LocalModelsPage() {
  const [data, setData] = useState<ModelsResponse | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [customModel, setCustomModel] = useState("");
  const [testResult, setTestResult] = useState<{ model: string; ok: boolean; message: string } | null>(null);

  const load = () => {
    setError("");
    api<ModelsResponse>("/ai/ollama/models").then(setData).catch((e: Error) => setError(e.message));
  };
  useEffect(() => { void load(); }, []);

  const pull = async (model: string) => {
    const name = model.trim();
    if (!name) return;
    setBusy(`pull:${name}`); setNotice(""); setError("");
    try {
      await api("/ai/ollama/pull", { method: "POST", body: JSON.stringify({ model: name }) });
      setNotice(`${name} is installed. Select it below to use it for local coding.`);
      setCustomModel("");
      load();
    } catch (e) { setError(e instanceof Error ? e.message : "Model download failed"); }
    finally { setBusy(""); }
  };

  const select = async (model: string) => {
    setBusy(`select:${model}`); setError("");
    try {
      await api("/ai/ollama", { method: "PUT", body: JSON.stringify({ model, enabled: true }) });
      setNotice(`${model} is now used for source fixes.`);
      load();
    } catch (e) { setError(e instanceof Error ? e.message : "Could not select the model"); }
    finally { setBusy(""); }
  };

  const useExternal = async () => {
    setBusy("external"); setError(""); setNotice("");
    try {
      await api("/ai/source-provider", { method: "PUT", body: JSON.stringify({ provider: "external" }) });
      setNotice("Source fixes now use the external AI model.");
      load();
    } catch (e) { setError(e instanceof Error ? e.message : "Could not switch source fixes"); }
    finally { setBusy(""); }
  };

  const test = async (model: string) => {
    setBusy(`test:${model}`); setError(""); setNotice(""); setTestResult(null);
    try {
      const result = await api<{ ok: boolean; model: string; response_preview?: string }>("/ai/ollama/test", { method: "POST", body: JSON.stringify({ model }) });
      const message = `Local inference succeeded with ${result.model}.`;
      setNotice(message);
      setTestResult({ model: result.model, ok: true, message });
    } catch (e) {
      const raw = e instanceof Error ? e.message : "Local inference test failed";
      const message = /abort/i.test(raw) ? "The local test timed out. Wait a moment and try again." : raw;
      setError(message);
      setTestResult({ model, ok: false, message });
    }
    finally { setBusy(""); }
  };

  const limit = data?.max_model_gb ?? 20;

  return <>
    <PageHeading eyebrow="LOCAL AI" title="Local models" description={`Choose any installed local model under ${limit} GB, or download another model by name. External AI stays available from the API key on the AI providers page.`} action={<button className="button button-quiet" onClick={load}><RefreshCw size={15} />Refresh</button>} />
    {error && <ErrorState message={error} retry={load} />}
    {notice && <div className="test-success" role="status"><Check size={16} />{notice}</div>}
    {!data && !error && <Loading label="Checking Ollama" />}
    {data && <>
      <Panel>
        <div className="panel-heading"><div><p className="eyebrow">OLLAMA STATUS</p><h2>{data.status.reachable ? "Ollama is reachable" : "Ollama is unavailable"}</h2></div><Cpu size={18} className="heading-icon" /></div>
        <p className="disclaimer-note">{data.status.message} Source fixes: {data.status.enabled ? data.status.selected_model : "external AI model"}. Models larger than {limit} GB can stay installed, but they cannot be selected.</p>
        <div className="source-button-row"><button className="button button-primary" disabled={!!busy || !data.status.enabled} onClick={() => void useExternal()}>{busy === "external" ? "Switching…" : data.status.enabled ? "Use external AI for source fixes" : "External AI is used for source fixes"}</button><Link href="/settings/ai" className="button button-quiet">Open external AI settings</Link></div>
      </Panel>
      <Panel>
        <div className="panel-heading"><div><p className="eyebrow">INSTALLED</p><h2>Models currently on this machine</h2></div></div>
        {data.installed.length ? <div className="provider-grid">{data.installed.map((item) => <Panel className="provider-card" key={item.name}><div className="provider-card-head"><div><h2>{item.name}</h2></div><span className={`connection-state ${item.selected && data.status.enabled ? "ready" : item.within_size_limit ? "off" : "off"}`}><i />{item.selected && data.status.enabled ? "Selected" : item.within_size_limit ? "Ready to select" : `Over ${limit} GB`}</span></div><p>{item.size_gb !== null ? `${item.size_gb} GB` : "Size unknown"}{item.within_size_limit ? ` · under the ${limit} GB limit` : ` · blocked because it exceeds ${limit} GB`}</p><div className="source-button-row">{item.within_size_limit ? <><button className="button button-primary" disabled={!!busy || (item.selected && data.status.enabled)} onClick={() => void select(item.name)}>{busy === `select:${item.name}` ? "Selecting…" : item.selected && data.status.enabled ? "Currently selected" : "Use this model"}</button><button className="button button-quiet" disabled={!!busy} onClick={() => void test(item.name)}><WandSparkles size={14} />{busy === `test:${item.name}` ? "Testing…" : "Test inference"}</button></> : <button className="button button-quiet" disabled>Blocked over {limit} GB</button>}</div>{busy === `test:${item.name}` && <p className="model-test-status" role="status">Running a short local test. This usually finishes in a few seconds.</p>}{testResult?.model === item.name && <p className={testResult.ok ? "model-test-status ok" : "model-test-status fail"} role="status">{testResult.message}</p>}</Panel>)}</div> : <p className="disclaimer-note">No local models are installed yet.</p>}
      </Panel>
      <Panel>
        <div className="panel-heading"><div><p className="eyebrow">DOWNLOAD</p><h2>Add another local model</h2></div></div>
        <p className="disclaimer-note">Enter any Ollama model name. After download, models under {limit} GB can be selected. Larger models stay blocked.</p>
        <label className="field-label">Model name<input value={customModel} onChange={(event) => setCustomModel(event.target.value)} placeholder="e.g. qwen3.5:4b" /></label>
        <button className="button button-primary" disabled={!!busy || !data.status.reachable || !customModel.trim()} onClick={() => void pull(customModel)}><Download size={14} />{busy.startsWith("pull:") ? "Downloading…" : "Download model"}</button>
      </Panel>
      <Panel>
        <div className="panel-heading"><div><p className="eyebrow">RECOMMENDED</p><h2>Coding models under {limit} GB</h2></div></div>
        <div className="provider-grid">{data.recommended.map((item) => <Panel className="provider-card" key={item.name}><div className="provider-card-head"><div><h2>{item.label}</h2></div><span className={`connection-state ${item.installed ? "ready" : "off"}`}><i />{item.installed ? "Installed" : "Not installed"}</span></div><p>{item.purpose}. Approximate size {item.approx_size_gb} GB.</p><div className="source-button-row">{!item.installed && <button className="button button-primary" disabled={!!busy || !data.status.reachable} onClick={() => void pull(item.name)}><Download size={14} />{busy === `pull:${item.name}` ? "Downloading…" : "Download"}</button>}{item.installed && <button className="button button-quiet" disabled={!!busy} onClick={() => void select(item.name)}>{busy === `select:${item.name}` ? "Selecting…" : "Use this model"}</button>}{item.installed && <button className="button button-quiet" disabled={!!busy} onClick={() => void test(item.name)}><WandSparkles size={14} />{busy === `test:${item.name}` ? "Testing…" : "Test inference"}</button>}</div>{busy === `test:${item.name}` && <p className="model-test-status" role="status">Running a short local test. This usually finishes in a few seconds.</p>}{testResult?.model === item.name && <p className={testResult.ok ? "model-test-status ok" : "model-test-status fail"} role="status">{testResult.message}</p>}</Panel>)}</div>
      </Panel>
    </>}
  </>;
}
