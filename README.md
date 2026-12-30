# Autonomous AI SEO Agent - Phase 3

A self-hosted SEO workspace for website projects, respectful page crawling, evidence-backed technical checks, AEO/GEO content signals, keyword ideation, and saved audit reports. MongoDB stores application data, Redis brokers Celery work, and the Next.js dashboard reads everything from the FastAPI API.

## What is implemented

- MongoDB/Beanie documents for users, projects, crawls, pages, audit reports, issues, keyword research, background tasks, and application settings.
- FastAPI project CRUD, crawl and audit task endpoints, pages/issues/reports, AEO/GEO views, keyword research, AI status, health, and Swagger docs.
- An HTTPX/BeautifulSoup crawler with same-host link discovery, URL normalization, robots.txt rules and crawl delay, sitemap checks, redirect limits, response metadata, page evidence, configurable concurrency, and SSRF checks for public destinations.
- An optional Playwright render pass for low-content JavaScript app shells. Browser requests are limited to the public project host. Install Chromium as described below.
- Rule-based SEO checks with evidence, severity, remediation, and a detection rule for every issue.
- Separate AEO and GEO heuristics over saved page content and structured data.
- Groq-first JSON generation with Gemini support, Pydantic validation, and optional Ollama fallback. Results record the provider and model. Keyword suggestions never include invented volume, CPC, difficulty, traffic, or rank metrics.
- Celery jobs for crawling, audit/report creation, and keyword research. Task status is persisted in MongoDB and can be polled from the dashboard.
- Responsive dashboard pages for overview, projects, add website, audit reports, SEO issues, AEO, GEO, keyword research, and AI/general settings.
- JSON and PDF report downloads.
- Phase 2 source workspaces for safe ZIP extraction, GitHub clones on local branches, source-backed SEO analysis, reviewed fixes, sandbox checks, snapshots, rollback, and sanitized ZIP export.
- Google Search Console OAuth connections with encrypted tokens, accessible property association, Search Analytics snapshots, URL Inspection, sitemap validation/submission, indexing issue detection, and AI recommendations.
- Quota-aware Celery synchronization and monitoring schedules, plus a dedicated responsive Search Console dashboard.

## Architecture

```text
Browser (Next.js App Router / TypeScript / Tailwind)
              │ HTTP JSON
              ▼
          FastAPI ─────────────► MongoDB (Beanie / Async PyMongo)
              │
              ├── Redis broker ──► Celery worker ──► crawler + analyzers + AI
              │
              └── Groq / Gemini primary ──► Ollama fallback (optional)
```

## Prerequisites

- Docker Desktop with Compose, or Python 3.12+, Node.js 22+, MongoDB 7+, and Redis 7+.
- A Groq or Gemini API key for hosted AI summaries and keyword ideation. Ollama can be used as a local fallback.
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
| `LLM_PROVIDER` | Primary provider (`groq` by default; supports `groq`, `gemini`, or `ollama`) |
| `GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_BASE_URL` | Groq credentials and OpenAI-compatible endpoint settings |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Optional Gemini credentials and configurable model |
| `OLLAMA_ENABLED`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | Optional fallback. For Docker on Windows, use `http://host.docker.internal:11434` to reach host Ollama. |
| `AI_TIMEOUT`, `AI_MAX_RETRIES` | Bounded provider request handling |
| `CRAWLER_MAX_PAGES`, `CRAWLER_TIMEOUT`, `CRAWLER_DELAY`, `CRAWLER_MAX_CONCURRENCY` | Respectful crawler limits |
| `CRAWLER_USER_AGENT` | Crawler identity used for robots.txt checks |
| `NEXT_PUBLIC_API_URL` | Browser-visible API origin, default `http://localhost:8000/api` |
| `GOOGLE_OAUTH_ENABLED` | Enables the backend Google OAuth connection flow |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | OAuth web application credentials; backend only |
| `GOOGLE_REDIRECT_URI` | Must exactly match the Google OAuth client redirect URI |
| `GOOGLE_TOKEN_ENCRYPTION_KEY` | Fernet key used to encrypt access and refresh tokens at rest |
| `GOOGLE_API_TIMEOUT` | Timeout in seconds for Google and sitemap validation requests |
| `GOOGLE_INSPECTION_MIN_INTERVAL_MS` | Shared minimum delay for URL Inspection calls |
| `GOOGLE_INSPECTION_DAILY_LIMIT` | Conservative shared daily cap for URL Inspection calls per property |

AI providers are accessed by the backend only. AI provider status endpoints expose whether a key is configured, never the key itself. Provider responses and logs do not include credentials. Source content and prompts receive common secret-pattern redaction before an AI request.

## Start with Docker Compose

```powershell
Copy-Item .env.example .env
# Add GROQ_API_KEY, or select Gemini and add GEMINI_API_KEY, for hosted AI features.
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

### Celery scheduler

Run this as a separate process for scheduled Search Console monitoring:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
celery -A app.tasks.celery_app:celery_app beat --loglevel=INFO
```

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

The API startup pings MongoDB and initializes Beanie collections/indexes. If MongoDB is unavailable, startup fails clearly instead of showing sample data. Background crawl/audit/keyword and Search Console operations require Redis and a running worker. Docker Compose starts a separate Celery Beat scheduler for monitoring dispatch.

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
| Search Console OAuth | `GET /api/search-console/oauth/authorize`, `GET /api/search-console/oauth/callback`, `GET /api/search-console/status`, `POST /api/search-console/disconnect/{connection_id}` |
| Properties | `GET /api/search-console/connections/{connection_id}/properties`, `GET/PUT /api/search-console/projects/{project_id}/property` |
| Performance | `GET /api/search-console/projects/{project_id}/performance`, `POST /api/search-console/projects/{project_id}/performance/sync` |
| URL Inspection | `POST /api/search-console/projects/{project_id}/inspect`, `GET /api/search-console/projects/{project_id}/inspections`, `GET /api/search-console/jobs/{job_id}` |
| Sitemaps | `GET /api/search-console/projects/{project_id}/sitemaps`, `POST /api/search-console/projects/{project_id}/sitemaps/sync`, `POST /api/search-console/projects/{project_id}/sitemaps/submit`, `GET /api/search-console/projects/{project_id}/sitemap-submissions` |
| Indexing / AI / keywords | `GET /api/search-console/projects/{project_id}/issues`, `GET/POST /api/search-console/projects/{project_id}/recommendations`, `GET /api/search-console/projects/{project_id}/keyword-opportunities` |
| Monitoring | `GET/PUT /api/search-console/projects/{project_id}/monitoring` |
| Search Console to Phase 2 fixes | `POST /api/search-console/projects/{project_id}/issues/{issue_id}/code-fix` |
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

Unit tests cover URL validation/normalization, same-host redirects, metadata extraction, duplicate metadata and SEO rules, AEO/GEO analysis, secret redaction, JSON parsing, Ollama requests, provider fallback, Search Console property matching, date filters, Google inspection mapping, sitemap XML validation, OAuth scope construction, encrypted token storage, and signed session cookies. External sites and providers are mocked where practical.

Phase 2 source safety tests cover ZIP traversal, symlinks, expanded-size limits, GitHub URL and local-branch behavior, source analysis, export secret filtering, and sandbox command restrictions. GitHub clone behavior is mocked in tests; automated tests never clone or execute a real repository.

## Phase 2 source-code workflow

1. Select a dashboard project, then upload a `.zip` or validate a GitHub repository and select its base branch.
2. ZIP uploads are streamed to a unique project workspace. Extraction checks paths, entry types, duplicate names, file count, declared expanded size, compression ratios, and actual entry sizes. Extraction does not run project files.
3. GitHub cloning accepts HTTPS repository URLs on `github.com`. Public repositories work without credentials. Private repositories use backend-only `GITHUB_TOKEN`; the token is passed to Git through process environment configuration and is not saved in `.git/config` or returned to the browser.
4. A clone creates a local `ai-seo-fix/<repository>-<timestamp>` branch. Fixes remain uncommitted. The workflow never commits, pushes, creates a remote branch or PR, merges, or deploys.
5. Source analysis inspects supported project files, records actual file paths/lines and evidence, and adds saved audit evidence where it can be mapped. Unsupported structures are reported as unknown.
6. Fix generation uses the configured Groq or Gemini provider and optional Ollama fallback. The backend validates minimal exact-text replacements or new-file proposals before saving them. Users review the diff, approve or reject suggestions, and must explicitly approve medium/high-risk changes.
7. Applying approved changes stores MongoDB snapshots before writing to the local workspace. Review history and rollback remain available. The source comparison reruns source checks; it does not claim the production site changed.
8. Docker checks run after the user starts a sandbox run. The backend prepares a copy without environment files and known credentials, then launches a fixed project profile as UID 65534 with no capabilities, no-new-privileges, a read-only root filesystem, a dedicated writable project volume, no network by default, bounded CPU/memory/PIDs, and an execution timeout. The sandbox container never receives the Docker socket or host workspace path. If Node dependencies are missing, the sandbox installs them from the lockfile with install scripts disabled, then runs the configured lint, typecheck, build, and test scripts.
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
| `GIT_COMMIT_NAME`, `GIT_COMMIT_EMAIL` | Author identity used when the backend creates a local Git commit |
| `SANDBOX_ENABLED` | Enables or disables Docker sandbox execution |
| `SANDBOX_CPU_LIMIT`, `SANDBOX_MEMORY_LIMIT`, `SANDBOX_TIMEOUT_SECONDS` | Per-container resource and time bounds |
| `SANDBOX_NETWORK_ENABLED` | Network is disabled by default; enable only for a deliberate check |
| `DOCKER_GID` | Required supplementary group ID for the Docker socket in the Celery worker container |

Compose mounts the Docker socket only into the Celery worker. Set `DOCKER_GID` in the root `.env` to the group ID reported by `stat -c %g /var/run/docker.sock` on the Docker host before starting Compose. The API does not mount the socket. Official Node, Python, and PHP images are pulled on a first sandbox run when absent.

ZIP extraction, GitHub cloning, source analysis, fix generation/application, export, and Docker sandbox execution use the existing Celery worker. The API validates and enqueues a sandbox run; the worker atomically claims the queued run and calls the sandbox service directly. `SandboxRun`, `BuildResult`, fix status, task status, and fix history are persisted by the worker. The `/api/health` response reports worker-side Docker CLI/daemon/socket status.

MongoDB adds `source_workspaces`, `source_files`, `github_repositories`, `fix_jobs`, `fix_suggestions`, `file_changes`, `sandbox_runs`, `build_results`, `code_snapshots`, and `fix_history` collections.

### Phase 3 Google Search Console setup

1. Create or choose a Google Cloud project and enable the [Google Search Console API](https://console.cloud.google.com/apis/library/searchconsole.googleapis.com).
2. Configure the OAuth consent screen. Add authorized test users while the consent app is in testing.
3. Create an OAuth client ID for a Web application. Add this exact redirect URI: `http://localhost:8000/api/search-console/oauth/callback` (or your deployed backend callback URL).
4. Set `GOOGLE_OAUTH_ENABLED=true`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI` in the backend environment. Generate an encryption key with:

   ```powershell
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Store the output in `GOOGLE_TOKEN_ENCRYPTION_KEY`. Keep it stable; changing it makes existing encrypted tokens unreadable. Do not put Google credentials in the frontend environment.

5. Restart the backend and open **Google Search Console** in the dashboard. Connect an account that already has access to the target property, then choose a property returned by Google. The app never marks a manually typed URL as verified.
6. Search performance and URL Inspection use the read-only `webmasters.readonly` scope. Inspect one URL or a controlled batch of discovered pages.
7. To submit a sitemap, choose **Authorize sitemap submission**. This asks Google for the broader `webmasters` scope only at that step. Submission is validated and recorded, but it does not guarantee indexing.
8. Configure a monitoring frequency in the dashboard. The Celery Beat scheduler must run; Compose starts it as the `scheduler` service.

The backend uses a signed, HTTP-only Google session cookie for Search Console data, with user-scoped OAuth connections and project-property associations. The rest of the existing self-hosted Phase 1/2 API still has no general user login/ownership layer. Keep the app in a trusted workspace until that broader layer is added.

The integration uses Google's [Sites API](https://developers.google.com/webmaster-tools/v1/sites/list), [Search Analytics API](https://developers.google.com/webmaster-tools/v1/searchanalytics/query), [URL Inspection API](https://developers.google.com/webmaster-tools/v1/urlInspection.index/inspect), and [Sitemaps API](https://developers.google.com/webmaster-tools/v1/sitemaps/list). Search Analytics can omit rows and reports can be delayed. URL Inspection reads Google's known index version and does not request live indexing. External keyword volume, CPC, and difficulty are not supplied by Search Console.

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
- **AI provider unavailable:** verify the selected provider and its key (`GROQ_API_KEY` or `GEMINI_API_KEY`), model, project access, and quota. When enabled and reachable, Ollama is tried after a hosted-provider failure; the used provider is saved with generated content.
- **Ollama unavailable from Compose:** use `host.docker.internal` as the base URL on Windows/macOS and verify the selected model has been pulled.
- **Page blocked by crawler:** private, loopback, local, metadata, and non-HTTP destinations are rejected. Redirects outside the configured project host are blocked. The crawler honors robots.txt disallows and applicable crawl-delay values.
- **JavaScript page stays thin:** confirm Playwright Chromium is installed in the backend image/environment. External host scripts are blocked by the same-host browser boundary.
- **Google authorization fails:** check that the callback URI exactly matches the OAuth web client, that the Search Console API is enabled, and that the consent screen allows this user. A revoked or expired connection needs to be connected again.
- **No Search Console properties appear:** the Google account must already have permission in Search Console. The integration only lists properties returned by Google.
- **Sitemap submission is unavailable:** reconnect and grant the broader Search Console scope; the account also needs a suitable property permission. Fix sitemap validation errors before retrying.
- **Monitoring does not run:** confirm both the Celery worker and scheduler/Beat process are healthy and Redis is reachable.

## Current limitations

- General user authentication for the Phase 1/2 APIs is not implemented. Search Console data uses Google OAuth sessions and user-scoped records; existing project and source-code endpoints remain in the single-workspace model.
- Keyword suggestions are ideation only and have no live metrics provider.
- The crawler uses exact host matching and only checks same-host internal links that it actually crawled. External link status checks are not run.
- DNS destinations are validated before HTTP/browser requests and at redirects; the implementation does not pin the resolved IP to the network connection, so DNS rebinding is a residual transport-level risk.
- Browser rendering is an optional fallback and blocks off-host subresources. Highly distributed sites may need a future authorized-domain configuration.
- Sitemap discovery reads `robots.txt` references and `/sitemap.xml`, with bounded validation and sitemap-index parsing. Validation records only the first 5,000 sitemap URLs for local comparisons.
- SEO/AEO/GEO checks are transparent heuristics and do not guarantee search ranking, answer selection, AI citations, or traffic.
- PDF layout is a compact summary of the saved report and first 100 findings.

## Remaining product boundaries

Authentication/teams across the existing project and source APIs, scheduled full website crawls, rank tracking, paid keyword metrics, and deployment automation remain future work. Search Console monitoring synchronizes performance, sitemap status, and a capped batch of stale inspections. Source-level re-audit checks saved code and does not change or redeploy the production website.

