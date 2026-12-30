"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ArrowUpRight, Bot, Boxes, ChevronDown, CircleHelp, Code2, Cpu, FileBarChart2, Gauge, GitBranch, Globe2, Lightbulb, ListChecks, Menu, PanelLeftClose, SearchCheck, Settings2, ShieldCheck, Sparkles, Target, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "@/services/api";

const primary = [
  { label: "Overview", href: "/", icon: Gauge },
  { label: "Projects", href: "/projects", icon: Boxes },
  { label: "Source workspace", href: "/source", icon: Code2 },
  { label: "SEO analysis", href: "/issues", icon: ListChecks },
  { label: "AEO analysis", href: "/aeo", icon: Lightbulb },
  { label: "GEO analysis", href: "/geo", icon: Globe2 },
  { label: "Keyword research", href: "/keywords", icon: Target },
  { label: "Google Search Console", href: "/search-console", icon: SearchCheck },
  { label: "Final verification", href: "/verification", icon: ShieldCheck },
  { label: "Git integration", href: "/git", icon: GitBranch },
  { label: "Audit reports", href: "/reports", icon: FileBarChart2 },
];
const secondary = [{ label: "AI providers", href: "/settings/ai", icon: Bot }, { label: "Local models", href: "/settings/models", icon: Cpu }, { label: "General settings", href: "/settings/general", icon: Settings2 }];

export function AppShell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const [open, setOpen] = useState(false);
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  useEffect(() => { let active = true; api<{ status: string }>("/health").then(() => active && setApiOnline(true)).catch(() => active && setApiOnline(false)); return () => { active = false; }; }, []);
  const nav = (items: typeof primary) => items.map(({ label, href, icon: Icon }) => {
    const active = href === "/" ? path === href : path.startsWith(href);
    return <Link key={href} href={href} className={`nav-link ${active ? "active" : ""}`} onClick={() => setOpen(false)}><Icon size={17} strokeWidth={1.8} /><span>{label}</span>{active && <span className="nav-dot" />}</Link>;
  });
  return <div className="app-root">
    <aside className={`sidebar ${open ? "sidebar-open" : ""}`}>
      <Link href="/" className="brand"><span className="brand-mark"><Sparkles size={18} /></span><span>searchlight<span className="brand-sub">SEO workspace</span></span></Link>
      <div className="workspace-card"><span className="workspace-avatar">S</span><span className="workspace-text"><strong>Local workspace</strong><small>Self-hosted</small></span><ChevronDown size={15} /></div>
      <p className="nav-section-label">WORKSPACE</p><nav>{nav(primary)}</nav>
      <p className="nav-section-label nav-settings-label">PREFERENCES</p><nav>{nav(secondary)}</nav>
      <div className="sidebar-bottom"><div className="help-card"><span className="help-icon"><CircleHelp size={17} /></span><div><strong>Need a hand?</strong><p>Learn how to run your first audit.</p><Link href="/settings/general">View setup <ArrowUpRight size={13} /></Link></div></div><div className="profile-row"><div className="profile-avatar">W</div><div><strong>Workspace</strong><span>Self-hosted instance</span></div><PanelLeftClose size={17} className="profile-more" /></div></div>
    </aside>
    {open && <button aria-label="Close menu" className="mobile-scrim" onClick={() => setOpen(false)} />}
    <main className="main-area"><header className="topbar"><button aria-label="Open navigation" className="mobile-menu" onClick={() => setOpen(!open)}>{open ? <X size={20} /> : <Menu size={20} />}</button><div className="crumbs"><span>Workspace</span><span className="crumb-divider">/</span><strong>{path === "/" ? "Overview" : (path.split("/").filter(Boolean).at(-1)?.replaceAll("-", " ") || "Overview")}</strong></div><div className="topbar-actions"><span className="status-pill"><span className={`status-dot ${apiOnline === false ? "offline" : ""}`} />{apiOnline === null ? "Checking API" : apiOnline ? "API connected" : "API unavailable"}</span><button className="avatar-button" aria-label="Account">A</button></div></header><div className="content-area">{children}</div></main>
  </div>;
}

