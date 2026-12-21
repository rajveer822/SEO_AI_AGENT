"use client";
import { useState } from "react";
import { LoaderCircle, Plus, Search } from "lucide-react";

export function PageHeading({ eyebrow, title, description, action }: { eyebrow?: string; title: string; description?: string; action?: React.ReactNode }) {
  return <div className="page-heading"><div>{eyebrow && <p className="eyebrow">{eyebrow}</p>}<h1>{title}</h1>{description && <p className="page-description">{description}</p>}</div>{action}</div>;
}
export function Panel({ children, className = "" }: { children: React.ReactNode; className?: string }) { return <section className={`panel ${className}`}>{children}</section>; }
export function Loading({ label = "Loading data" }: { label?: string }) { return <div className="state-box"><LoaderCircle className="spin" size={20} /><span>{label}…</span></div>; }
export function ErrorState({ message, retry }: { message: string; retry?: () => void }) { return <div className="alert-error" role="alert"><span>{message}</span>{retry && <button className="button button-small" onClick={retry}>Retry</button>}</div>; }
export function EmptyState({ title, detail, href, cta }: { title: string; detail: string; href?: string; cta?: string }) { return <div className="empty-state"><span className="empty-icon">✳</span><h3>{title}</h3><p>{detail}</p>{href && <a className="button button-primary" href={href}><Plus size={16} />{cta || "Get started"}</a>}</div>; }
export function ProjectSelect({ projects, value, onChange }: { projects: { id: string; name: string }[]; value: string; onChange: (id: string) => void }) {
  if (!projects.length) return <a className="button button-primary" href="/add-website"><Plus size={16} />Add website</a>;
  return <select aria-label="Select project" className="select" value={value} onChange={(event) => onChange(event.target.value)}>{projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select>;
}
export function SearchInput({ value, onChange, placeholder = "Search" }: { value: string; onChange: (value: string) => void; placeholder?: string }) {
  return <label className="search-field"><Search size={16} /><input value={value} onChange={(event) => onChange(event.target.value)} placeholder={placeholder} /></label>;
}
export function useToast() {
  const [message, setMessage] = useState("");
  const show = (value: string) => { setMessage(value); window.setTimeout(() => setMessage(""), 3200); };
  const Toast = () => message ? <div className="toast" role="status">{message}</div> : null;
  return { show, Toast };
}

