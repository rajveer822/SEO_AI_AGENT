export type Project = { id: string; name: string; website_url: string; domain: string; description: string; created_at: string; updated_at: string; last_audit_at: string | null };
export type PageResult<T> = { items: T[]; total: number; limit: number; offset: number };
export type Task = { task_id: string; project_id: string; task_type: string; status: string; progress: number; message: string; result_id: string | null; error: string | null; created_at: string; updated_at: string };
export type AuditIssue = { id: string; title: string; description: string; severity: string; affected_url: string; evidence: string; recommendation: string; rule: string; created_at: string };
export type AuditReport = { id: string; project_id: string; status: string; score: number | null; summary: Record<string, unknown>; aeo: Record<string, unknown>; geo: Record<string, unknown>; ai_summary: Record<string, unknown> | null; created_at: string; completed_at: string | null; issues?: AuditIssue[] };
export type DashboardData = { total_projects: number; total_pages: number; total_issues: number; critical_issues: number; latest_audit: AuditReport | null; recent_projects: Project[]; recent_activity: Task[]; audit_status: string };

