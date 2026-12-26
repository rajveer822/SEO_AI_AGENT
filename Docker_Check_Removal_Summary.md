# Docker Check Removal from Source Code Fixes / Source Workspace

**Project:** AgentAI  
**Date:** 2026-12-24  
**Status:** Planned changes documented (all code edits were reverted; file must be re-applied)

---

## Objective

Permanently remove the **Run Docker Check / Sandbox** feature from **Source Code Fixes / Source Workspace**, keeping **Run Final Verification** as the final step. Do not touch shared Docker infrastructure (health endpoint, compose, worker image).

---

## Updated Workflow

1. Connect GitHub Repository  
2. Clone Repository into Source Workspace  
3. Analyze Website Source Code  
4. Generate AI Source Code Fixes  
5. Review and Approve Fixes  
6. Apply Approved Fixes  
7. **Run Final Verification — Final Step**  
8. Generate and Download Updated ZIP  

---

## Files to Modify / Delete

### 1. `frontend/app/source/page.tsx` — Remove Docker Check UI

| Change | Detail |
|--------|--------|
| Remove `Play` import | Remove `Play` from lucide-react import |
| Page description | Change "...test approved changes in Docker." → "...verify fixes before export." |
| Remove `sandboxRun()` function | Lines 267-287 (polling `/sandbox/{job_id}/run` and `/sandbox/{job_id}/results`) |
| Remove "Run Docker checks" button | Button calling `sandboxRun()` in source action row |
| Remove `test_results` panel | `<div className="source-test-results">...</div>` |
| Remove Docker security note panel | `<Panel className="source-security-note">` with Docker text |
| Update final verification card | Remove Docker `results`/`test_results` mapping; change "Sandbox verification has not been run" → "Final verification has not been run yet" |
| Add Final Verification button | To workflow action row after fixes are applied |

### 2. `backend/app/api/source_routes.py` — Remove Sandbox Routes

| Change | Detail |
|--------|--------|
| Remove imports | `SandboxRun` from documents; `dispatch_sandbox_job` from source_jobs |
| Soften warning text | "Final sandbox verification failed." → "Final verification failed." |
| | "Some sandbox checks were not run..." → "Some verification checks were not run..." |
| | "The sandbox reported no supported command..." → "No verification checks were run." |
| Remove Docker Check comments | In `source_fix_summary` |
| Remove sandbox-run loading | Delete `SandboxRun.find(...)`, `verification_status` mapping, `results`/`commands`/`run_id` assembly in `source_fix_summary` |
| Simplify verification init | `{"status": "not_started", "error": None}` (remove run_id, exit_code, duration_seconds, commands, results, output) |
| Delete endpoints | `POST /sandbox/{job_id}/run` (`run_job_sandbox`) |
| | `GET /sandbox/{job_id}/results` (`get_sandbox_results`) |

### 3. `backend/app/tasks/source_jobs.py` — Remove Dispatch Task

| Change | Detail |
|--------|--------|
| Remove imports | `SandboxRun` from documents; `sandbox` from services |
| Add imports | `shutil`, `subprocess` (for relocated `docker_status()`) |
| Delete `dispatch_sandbox_job` | Entire task (lines ~493-546 in original) |
| Relocate `docker_status()` | Move from `sandbox.py` into this file; update `docker_status_job` to call local `docker_status()` |
| Preserve `docker_status_job` | Task name `source.docker.status` for `/api/health` |

### 4. `backend/app/services/sandbox.py` — **DELETE ENTIRE FILE**

| Change | Detail |
|--------|--------|
| Delete file | All Docker Check / sandbox service code removed |
| Exception | `docker_status()` relocated to `source_jobs.py` |

### 5. `backend/app/models/documents.py` — Remove SandboxRun Model

| Change | Detail |
|--------|--------|
| Remove class | `SandboxRun(Document)` and its Settings |

### 6. `backend/app/database/connection.py` — Remove SandboxRun Registry

| Change | Detail |
|--------|--------|
| Remove import | `SandboxRun` from documents import |
| Remove from DOCUMENT_MODELS | `SandboxRun` entry in the Beanie registry list |

### 7. `backend/app/core/config.py` — Remove Sandbox Settings

| Change | Detail |
|--------|--------|
| Remove settings | `sandbox_enabled`, `sandbox_cpu_limit`, `sandbox_memory_limit`, `sandbox_timeout_seconds`, `sandbox_network_enabled`, `sandbox_image_node`, `sandbox_image_python`, `sandbox_image_php` |

### 8. `backend/app/api/routes.py` — Remove SandboxRun from Project Cleanup

| Change | Detail |
|--------|--------|
| Remove import | `SandboxRun` from documents import |
| Remove from cleanup | `SandboxRun` from project-deletion model loop |

### 9. `backend/tests/test_source_code.py` — Remove Sandbox Tests

| Change | Detail |
|--------|--------|
| Remove import | `sandbox` from `app.services` |
| Delete tests | `test_sandbox_uses_only_known_project_commands` |
| | `test_sandbox_container_has_restricted_runtime_flags` |
| | `test_docker_status_reports_distinct_states` |
| | `test_sandbox_timeout_fails_run_and_removes_container` |

### 10. `.env.example` — Remove SANDBOX_* Settings

| Change | Detail |
|--------|--------|
| Remove settings | `SANDBOX_ENABLED`, `SANDBOX_CPU_LIMIT`, `SANDBOX_MEMORY_LIMIT`, `SANDBOX_TIMEOUT_SECONDS`, `SANDBOX_NETWORK_ENABLED` |

---

## Preserved (Shared Infrastructure — Do NOT Touch)

| Item | Reason |
|------|--------|
| `docker_status_job` task (`source_jobs.py`) | Used by `/api/health` endpoint |
| `docker_status()` function | Relocated to `source_jobs.py`; used by health check |
| `docker-compose.yml` | Shared Docker Compose services |
| `backend/Dockerfile` | Docker CLI in worker image |
| `DOCKER_GID` env var | Docker socket group access |
| `backend/app/crawler/engine.py` line 167 | Playwright `--no-sandbox` flag (unrelated Chromium flag) |
| `backend/app/services/source_code.py` `.dockercfg` | General credential exclusion list |

---

## What Was Actually Changed in This Chat

**Nothing was permanently saved.** All code edits were made and then reverted with `git restore` / `git checkout`. The working tree is clean relative to the committed state (aside from pre-existing staged modifications that existed before this chat).

This markdown document (`Docker_Check_Removal_Summary.md`) serves as the complete record of all changes discussed and planned. To implement them, re-apply each edit listed above.

---

## Testing Checklist (After Re-applying Changes)

1. [ ] Run Docker Check absent from Source Code Fixes UI  
2. [ ] No Docker Check API calls or background tasks triggered  
3. [ ] No Docker Check-related frontend polling remains  
4. [ ] Source Workspace still works correctly  
5. [ ] GitHub repository cloning still works  
6. [ ] Source code analysis still works  
7. [ ] AI fix generation still works  
8. [ ] Review, approval, and apply functionality still works  
9. [ ] Run Final Verification works independently without Docker  
10. [ ] Updated ZIP generation and download work  
11. [ ] Other AgentAI modules and shared infrastructure remain unaffected  
12. [ ] Frontend build and backend tests pass  
