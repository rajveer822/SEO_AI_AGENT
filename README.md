# Autonomous AI SEO Agent - Phase 2

A self-hosted SEO workspace for website projects, respectful page crawling, evidence-backed technical checks, AEO/GEO content signals, keyword ideation, and saved audit reports. MongoDB stores application data, Redis brokers Celery work, and the Next.js dashboard reads everything from the FastAPI API.

## What is implemented

- MongoDB/Beanie documents for users, projects, crawls, pages, audit reports, issues, keyword research, background tasks, and application settings.
- FastAPI project CRUD, crawl and audit task endpoints, pages/issues/reports, AEO/GEO views, keyword research, AI status, health, and Swagger docs.
- An HTTPX/BeautifulSoup crawler with same-host link discovery, URL normalization, robots.txt rules and crawl delay, sitemap checks, redirect limits, response metadata, page evidence, configurable concurrency, and SSRF checks for public destinations.
- An optional Playwright render pass for low-content JavaScript app shells. Browser requests are limited to the public project host. Install Chromium as described below.
- Rule-based SEO checks with evidence, severity, remediation, and a detection rule for every issue.
- Separate AEO and GEO heuristics over saved page content and structured data.
- Gemini-first JSON generation with Pydantic validation and optional Ollama fallback. Results record the provider and model. Keyword suggestions never include invented volume, CPC, difficulty, traffic, or rank metrics.
- Celery jobs for crawling, audit/report creation, and keyword research. Task status is persisted in MongoDB and can be polled from the dashboard.
- Responsive dashboard pages for overview, projects, add website, audit reports, SEO issues, AEO, GEO, keyword research, and AI/general settings.
- JSON and PDF report downloads.
- Phase 2 source workspaces for safe ZIP extraction, GitHub clones on local branches, source-backed SEO analysis, reviewed fixes, sandbox checks, snapshots, rollback, and sanitized ZIP export.

## Architecture

```text
Browser (Next.js App Router / TypeScript / Tailwind)
              │ HTTP JSON
              ▼
          FastAPI ─────────────► MongoDB (Beanie / Async PyMongo)
              │
              ├── Redis broker ──► Celery worker ──► crawler + analyzers + AI
              │
              └── Gemini primary ──► Ollama fallback (optional)
```

## Prerequisites

- Docker Desktop with Compose, or Python 3.12+, Node.js 22+, MongoDB 7+, and Redis 7+.
- Gemini API key for hosted AI summaries and keyword ideation. Ollama can be used as a local fallback.
- For browser rendering outside Docker: Playwright Chromium (`python -m playwright install chromium`).

## Configuration

Copy `.env.example` to `.env` and update values. Never commit `.env` or real credentials.

```powershell
Copy-Item .env.example .env
```

Important variables:

| Variable | Purpose |
| --- | --- |
| `MONGODB_URL`, `MONGODB_DATABASE` | Primary application database |
| `REDIS_URL` | Celery broker and result backend |
| `LLM_PROVIDER` | Primary provider (`gemini` by default) |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Gemini credentials and configurable model (`gemini-3.5-flash-lite` is the current sample) |
| `OLLAMA_ENABLED`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | Optional fallback. For Docker on Windows, use `http://host.docker.internal:11434` to reach host Ollama. |
| `AI_TIMEOUT`, `AI_MAX_RETRIES` | Bounded provider request handling |
| `CRAWLER_MAX_PAGES`, `CRAWLER_TIMEOUT`, `CRAWLER_DELAY`, `CRAWLER_MAX_CONCURRENCY` | Respectful crawler limits |
| `CRAWLER_USER_AGENT` | Crawler identity used for robots.txt checks |
| `NEXT_PUBLIC_API_URL` | Browser-visible API origin, default `http://localhost:8000/api` |

Gemini is accessed by the backend only. AI provider status endpoints expose whether a key is configured, never the key itself. Provider responses and logs do not include credentials. Source content and prompts receive common secret-pattern redaction before an AI request.

## Start with Docker Compose

```powershell
Copy-Item .env.example .env
# Add GEMINI_API_KEY if you want Gemini features.
docker compose up --build
```

Open:

- Dashboard: <http://localhost:3000>
- API: <http://localhost:8000>
- Swagger: <http://localhost:8000/docs>
- ReDoc: <http://localhost:8000/redoc>

Compose starts MongoDB with a persistent named volume, Redis, the API, a Celery worker, and the frontend. The backend/worker use service DNS names for MongoDB and Redis. The frontend defaults to the host-mapped API address.

To run local Ollama, install Ollama separately and download a model, for example:

```powershell
ollama pull qwen2.5-coder:7b
```

Set `OLLAMA_ENABLED=true`. When the backend runs in Docker on Windows, set `OLLAMA_BASE_URL=http://host.docker.internal:11434`. The worker records `ollama` when fallback generated a response.

## Start without Docker

Start MongoDB and Redis first, then use separate terminals.

### Backend API

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
uvicorn app.main:app --reload --port 8000
```

### Celery worker

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
celery -A app.tasks.celery_app:celery_app worker --loglevel=INFO --concurrency=2
```

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

The API startup pings MongoDB and initializes Beanie collections/indexes. If MongoDB is unavailable, startup fails clearly instead of showing sample data. Background crawl/audit/keyword operations require Redis and a running worker.

## API overview

Swagger provides request and response schemas and interactive documentation.

| Area | Endpoints |
| --- | --- |
| Health/dashboard | `GET /api/health`, `GET /api/dashboard` |
| Projects | `POST/GET /api/projects`, `GET/PUT/DELETE /api/projects/{project_id}` |
| Crawl | `POST /api/projects/{project_id}/crawl`, `GET /api/crawls/{crawl_id}`, `GET /api/projects/{project_id}/pages` |
| Audit/issues | `POST /api/projects/{project_id}/audit`, `GET /api/audits/{audit_id}`, `GET /api/projects/{project_id}/issues` |
| AEO/GEO | `GET /api/projects/{project_id}/aeo`, `GET /api/projects/{project_id}/geo` |
| Keyword research | `POST/GET /api/projects/{project_id}/keywords` |
| Reports | `GET /api/projects/{project_id}/reports`, `GET /api/reports/{report_id}`, `GET /api/reports/{report_id}/download?format=json|pdf` |
| Focused agents | `POST /api/projects/{project_id}/agents/{aeo|geo|recommendations|report}` |
| AI/settings | `GET /api/ai/status`, `GET /api/ai/providers`, `POST /api/ai/test-connection`, `GET /api/settings` |
| Task polling | `GET /api/tasks/{task_id}` |
| Source upload/workspaces | `POST /api/source/upload`, `GET /api/source/{workspace_id}`, `GET /api/source/{workspace_id}/files`, `POST /api/source/{workspace_id}/analyze`, `GET /api/source/{workspace_id}/summary` |
| GitHub | `POST /api/github/repositories/validate`, `POST /api/github/repositories/clone`, `GET /api/github/repositories`, `POST /api/github/repositories/{repository_id}/local-branch` |
| Code fixes | `POST /api/source/{workspace_id}/fixes/generate`, `GET /api/fixes/{job_id}`, `GET /api/fixes/{job_id}/diff`, `POST /api/fixes/{job_id}/approve`, `POST /api/fixes/{job_id}/reject`, `POST /api/fixes/{job_id}/apply`, `POST /api/fixes/{job_id}/regenerate`, `POST /api/fixes/{job_id}/rollback` |
| Sandbox and export | `POST /api/sandbox/{job_id}/run`, `GET /api/sandbox/{job_id}/results`, `POST /api/source/{workspace_id}/export`, `GET /api/source/{workspace_id}/download`, `GET /api/source/{workspace_id}/report.pdf` |
| Fix history and re-audit | `GET /api/projects/{project_id}/fix-history`, `GET /api/source/{workspace_id}/comparison` |

Project list, page, issue, keyword, and report endpoints accept bounded `limit` and `offset` parameters. Issue list supports a severity filter. Long-running operations return HTTP 202 and a task ID; the UI polls status without reloading the page.

## Tests and verification

Run backend tests from `backend/`:

```powershell
pytest -q
```

Run frontend checks from `frontend/`:

```powershell
npm run lint
npm run build
```

Unit tests cover URL validation/normalization, same-host redirects, metadata extraction, duplicate metadata and SEO rules, AEO/GEO analysis, secret redaction, JSON parsing, Ollama requests, and provider fallback. External sites and providers are mocked where practical.

Phase 2 source safety tests cover ZIP traversal, symlinks, expanded-size limits, GitHub URL and local-branch behavior, source analysis, export secret filtering, and sandbox command restrictions. GitHub clone behavior is mocked in tests; automated tests never clone or execute a real repository.

## Phase 2 source-code workflow

1. Select a dashboard project, then upload a `.zip` or validate a GitHub repository and select its base branch.
2. ZIP uploads are streamed to a unique project workspace. Extraction checks paths, entry types, duplicate names, file count, declared expanded size, compression ratios, and actual entry sizes. Extraction does not run project files.
3. GitHub cloning accepts HTTPS repository URLs on `github.com`. Public repositories work without credentials. Private repositories use backend-only `GITHUB_TOKEN`; the token is passed to Git through process environment configuration and is not saved in `.git/config` or returned to the browser.
4. A clone creates a local `ai-seo-fix/<repository>-<timestamp>` branch. Fixes remain uncommitted. The workflow never commits, pushes, creates a remote branch or PR, merges, or deploys.
5. Source analysis inspects supported project files, records actual file paths/lines and evidence, and adds saved audit evidence where it can be mapped. Unsupported structures are reported as unknown.
6. Fix generation uses the configured Gemini-first AI manager and optional Ollama fallback. The backend validates minimal exact-text replacements or new-file proposals before saving them. Users review the diff, approve or reject suggestions, and must explicitly approve medium/high-risk changes.
7. Applying approved changes stores MongoDB snapshots before writing to the local workspace. Review history and rollback remain available. The source comparison reruns source checks; it does not claim the production site changed.
8. Docker checks run after the user starts a sandbox run. The backend prepares a copy without environment files and known credentials, then launches a fixed project profile as UID 65534 with no capabilities, no-new-privileges, a read-only root filesystem, a dedicated writable project volume, no network by default, bounded CPU/memory/PIDs, and an execution timeout. The sandbox container never receives the Docker socket or host workspace path. Dependency installation is disabled; missing Node dependencies are reported as not run.
9. Export creates a ZIP that excludes `.git`, local environment files, common credential files, dependency/build caches, and detected secret-bearing files. Original files not modified by the agent remain in the archive.

The source workspace page shows persisted analysis, suggestion and apply states separately. Generated suggestions remain pending until the user approves and applies them. Per-issue summaries use a fresh source check to determine whether an original issue is resolved; an applied suggestion is not shown as fixed while its source check still finds the issue. `GET /api/source/{workspace_id}/summary` returns issue outcomes, file snapshots, verification state, export state, and partial-success warnings. `GET /api/source/{workspace_id}/report.pdf` creates a ReportLab PDF from that same backend summary. ZIP preparation and download are separate actions, so an existing export can be downloaded without creating it again.

### Phase 2 configuration

| Variable | Purpose |
| --- | --- |
| `WORKSPACE_PATH` | Isolated source workspace root, shared by API and Celery worker |
| `MAX_UPLOAD_SIZE_MB` | Maximum incoming ZIP size |
| `MAX_ARCHIVE_EXPANDED_SIZE_MB` | Maximum total extracted size |
| `MAX_ARCHIVE_FILES` | Maximum archive entries |
| `GITHUB_TOKEN` | Optional private-repository credential, backend only |
| `SANDBOX_ENABLED` | Enables or disables Docker sandbox execution |
| `SANDBOX_CPU_LIMIT`, `SANDBOX_MEMORY_LIMIT`, `SANDBOX_TIMEOUT_SECONDS` | Per-container resource and time bounds |
| `SANDBOX_NETWORK_ENABLED` | Network is disabled by default; enable only for a deliberate check |
| `DOCKER_GID` | Docker socket group ID for the API container on Linux Compose hosts |

Compose mounts the Docker socket into the backend API controller so it can create and remove fixed sandbox containers. It is not mounted into Celery workers or sandbox containers. For local runs outside Compose, the API process needs Docker CLI and daemon access. Official Node, Python, and PHP images are pulled on a first sandbox run when absent.

ZIP extraction, GitHub cloning, source analysis, fix generation/application, and export use the existing Celery worker. A Celery dispatch task asks the authenticated backend controller to start the Docker check; the Celery worker itself does not access Docker. `SandboxRun` and `BuildResult` documents retain run state and command results.

MongoDB adds `source_workspaces`, `source_files`, `github_repositories`, `fix_jobs`, `fix_suggestions`, `file_changes`, `sandbox_runs`, `build_results`, `code_snapshots`, and `fix_history` collections.

The current app is self-hosted and has no authentication or multi-tenant ownership layer. Project IDs scope workspaces inside that existing single-user model. Keep it in a trusted local environment; authenticated teams remain future work.

Private GitHub access currently uses `GITHUB_TOKEN` with read-only access to the selected repository. The GitHub App variables are reserved for a future installation-based credential flow.

### Manual verification

- Upload a small ZIP containing an HTML page; confirm the workspace reaches `ready` and lists the extracted files.
- Generate suggestions, refresh the page, and confirm the latest job and generated fixes reload with pending status. Apply a fix, then confirm issue state against the current source checks.
- Download the PDF report before analysis and after a partial fix run; confirm empty and unresolved results are represented accurately.
- Prepare a fixed ZIP once, refresh the page, and confirm the ready state offers a direct download without starting another export.
- Check a ZIP with a `../` entry; the extraction task should fail and remove partial output.
- Validate a public GitHub repository, clone a selected branch, and confirm the displayed `ai-seo-fix/...` branch exists locally and `git status --porcelain` shows no changes before applying fixes.
- Analyze source, generate a suggestion, inspect the before/after preview and diff, approve it, and apply it. Confirm no commit was created and the UI still describes the changes as local and uncommitted.
- Run Docker checks; inspect command exit status and duration. Set `SANDBOX_ENABLED=false` to verify the API reports disabled sandbox execution.
- Roll back an applied suggestion and export a ZIP. Verify `.git`, `.env*`, credential files, and build caches are absent.

## Troubleshooting

- **Backend stops during startup:** confirm MongoDB is running and `MONGODB_URL` is reachable. The API requires MongoDB.
- **Task remains pending:** confirm Redis is reachable and the Celery worker command is running. Redis broker errors are returned by task submission.
- **Gemini unavailable:** verify `GEMINI_API_KEY`, selected `GEMINI_MODEL`, project access, and quota. When enabled and reachable, Ollama is tried after Gemini failure; the used provider is saved with generated content.
- **Ollama unavailable from Compose:** use `host.docker.internal` as the base URL on Windows/macOS and verify the selected model has been pulled.
- **Page blocked by crawler:** private, loopback, local, metadata, and non-HTTP destinations are rejected. Redirects outside the configured project host are blocked. The crawler honors robots.txt disallows and applicable crawl-delay values.
- **JavaScript page stays thin:** confirm Playwright Chromium is installed in the backend image/environment. External host scripts are blocked by the same-host browser boundary.
- **Sitemap issue:** the initial audit checks the conventional `/sitemap.xml` location for valid sitemap XML. Custom sitemap locations are not discovered yet.

## Current limitations

- There is no user authentication or multi-tenant ownership layer yet; the initial workspace is a single self-hosted workspace.
- Keyword suggestions are ideation only and have no live metrics provider.
- The crawler uses exact host matching and only checks same-host internal links that it actually crawled. External link status checks are not run.
- DNS destinations are validated before HTTP/browser requests and at redirects; the implementation does not pin the resolved IP to the network connection, so DNS rebinding is a residual transport-level risk.
- Browser rendering is an optional fallback and blocks off-host subresources. Highly distributed sites may need a future authorized-domain configuration.
- Robots and sitemap checks use `robots.txt` and the conventional `/sitemap.xml` path. Sitemap files referenced at custom locations are not parsed.
- SEO/AEO/GEO checks are transparent heuristics and do not guarantee search ranking, answer selection, AI citations, or traffic.
- PDF layout is a compact summary of the saved report and first 100 findings.

## Remaining product boundaries

Authentication/teams, scheduled audits, rank tracking, live keyword metric integrations, third-party Search Console/Analytics ingestion, and deployment automation remain future work. Source-level re-audit checks saved code and does not change or redeploy the production website.

