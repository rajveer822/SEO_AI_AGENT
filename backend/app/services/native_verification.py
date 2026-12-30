from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from app.services.source_code import analyze_source, list_project_files, safe_join

ProgressCallback = Callable[[list[dict[str, Any]], int, str], None]

JS_IMPORT = re.compile(
    r"""(?:import|export)\s+(?:[^'"\n]+?\s+from\s+)?['"](\.[^'"]+)['"]|require\(\s*['"](\.[^'"]+)['"]\s*\)"""
)
PY_IMPORT = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][\w.]*)", re.M)
ROUTE_DECORATOR = re.compile(r"""@(?:app|router|api)\.(get|post|put|patch|delete)\(\s*['"]([^'"]+)['"]""", re.I)
FRONTEND_CALL = re.compile(r"""(?:fetch|axios\.(?:get|post|put|patch|delete)|api)\(\s*[`'"]([^`'"]+)[`'"]""")
JS_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json")


def workspace_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for row in list_project_files(root, max_files=20000):
        path = safe_join(root, row["path"])
        digest.update(row["path"].encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _check(check_id: str, group: str, name: str, status: str, detail: str, *, required: bool = True, output: str = "") -> dict[str, Any]:
    return {
        "id": check_id, "group": group, "name": name, "status": status, "required": required,
        "detail": detail, "output": output[-4000:],
    }


def _resolve_js(root: Path, source: Path, specifier: str) -> bool:
    base = (source.parent / specifier).resolve()
    candidates = [base, *[Path(str(base) + ext) for ext in JS_EXTENSIONS], *[base / f"index{ext}" for ext in JS_EXTENSIONS]]
    root_resolved = root.resolve()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if root_resolved in resolved.parents or resolved == root_resolved:
            if resolved.is_file():
                return True
    return False


def _run(command: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    cache = Path(tempfile.gettempdir()) / "searchlight-npm-cache"
    cache.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False,
                               env={**os.environ, "HOME": tempfile.gettempdir(), "npm_config_cache": str(cache),
                                    "NEXT_TELEMETRY_DISABLED": "1"})
    output = ((completed.stdout or "") + (completed.stderr or "")).strip()
    return completed.returncode, output[-8000:]


def _copy_workspace(root: Path) -> Path:
    target = Path(tempfile.mkdtemp(prefix="searchlight-verify-"))
    shutil.copytree(root, target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(".git", "node_modules", ".next", "dist", "build", "coverage", "__pycache__"))
    return target


def _publish(checks: list[dict[str, Any]], on_update: ProgressCallback | None, current: str) -> None:
    if not on_update:
        return
    done = sum(item["status"] not in {"pending", "running"} for item in checks)
    progress = min(95, int(done / max(len(checks), 1) * 100))
    on_update(checks, progress, current)


def run_native_verification(root: Path, project_type: str, applied_files: dict[str, str],
                            original_hashes: dict[str, str], on_update: ProgressCallback | None = None) -> dict[str, Any]:
    started = time.monotonic()
    checks: list[dict[str, Any]] = []

    def add(item: dict[str, Any]) -> None:
        checks.append(item)
        _publish(checks, on_update, item["name"])

    if not root.is_dir():
        add(_check("source_root", "Source Code Verification", "Workspace files are present", "failed",
                   "The source workspace directory is missing."))
        return _finish(checks, started, "")

    files = list_project_files(root, max_files=20000)
    add(_check("source_root", "Source Code Verification", "Workspace files are present",
               "passed" if files else "failed",
               f"{len(files)} source files were found." if files else "No source files were found."))

    unreadable: list[str] = []
    syntax_errors: list[str] = []
    missing_imports: list[str] = []
    text_by_path: dict[str, str] = {}
    for row in files:
        path = safe_join(root, row["path"])
        suffix = path.suffix.lower()
        if suffix not in {".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".html", ".htm", ".css", ".xml", ".php", ".vue", ".md", ".txt"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable.append(row["path"])
            continue
        text_by_path[row["path"]] = text
        if suffix == ".py":
            try:
                ast.parse(text)
            except SyntaxError as exc:
                syntax_errors.append(f"{row['path']}:{exc.lineno or 1} {exc.msg}")
        elif suffix == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                syntax_errors.append(f"{row['path']}:{exc.lineno} {exc.msg}")
        elif suffix == ".xml" or path.name.lower() == "sitemap.xml":
            try:
                ET.fromstring(text)
            except ET.ParseError as exc:
                syntax_errors.append(f"{row['path']} {exc}")
        if suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
            for match in JS_IMPORT.finditer(text):
                specifier = match.group(1) or match.group(2)
                if specifier and not _resolve_js(root, path, specifier):
                    missing_imports.append(f"{row['path']} -> {specifier}")
        if suffix == ".py":
            for match in PY_IMPORT.finditer(text):
                module = match.group(1).split(".")[0]
                local = root / f"{module}.py"
                package = root / module / "__init__.py"
                if (root / module).exists() or local.exists() or package.exists():
                    continue

    add(_check("source_readable", "Source Code Verification", "Source files can be read",
               "failed" if unreadable else "passed",
               "Unreadable files: " + ", ".join(unreadable[:12]) if unreadable else "Inspected source files were readable."))
    add(_check("source_syntax", "Source Code Verification", "Syntax checks",
               "failed" if syntax_errors else "passed",
               "Syntax errors: " + "; ".join(syntax_errors[:12]) if syntax_errors else "Python, JSON, and XML syntax checks passed."))
    add(_check("source_imports", "Source Code Verification", "Relative imports and file references",
               "failed" if missing_imports else "passed",
               "Missing references: " + "; ".join(missing_imports[:12]) if missing_imports else "Relative imports resolved to existing files."))

    integrity_errors: list[str] = []
    for relative, expected in applied_files.items():
        target = root / relative
        if not target.is_file():
            integrity_errors.append(f"{relative} is missing")
            continue
        try:
            current = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            integrity_errors.append(f"{relative} could not be read")
            continue
        if current != expected:
            integrity_errors.append(f"{relative} no longer matches the applied fix")
    unchanged_mismatches: list[str] = []
    for relative, digest in original_hashes.items():
        if relative in applied_files:
            continue
        target = root / relative
        if not target.is_file():
            unchanged_mismatches.append(f"{relative} is missing")
            continue
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            unchanged_mismatches.append(relative)
    add(_check("fix_integrity", "Project Integrity", "Applied fixes match the workspace",
               "failed" if integrity_errors else "passed",
               "; ".join(integrity_errors[:12]) if integrity_errors else "Applied fix contents match the files on disk."))
    add(_check("unrelated_files", "Project Integrity", "Unmodified files stayed unchanged",
               "failed" if unchanged_mismatches else "passed",
               "Unexpected changes: " + ", ".join(unchanged_mismatches[:12]) if unchanged_mismatches else "Files outside the applied fixes still match the saved workspace hashes."))

    seo = analyze_source(root, files)
    remaining = len(seo.get("issues", []))
    add(_check("seo_recheck", "Final Quality Assessment", "Source SEO re-check",
               "warning" if remaining else "passed",
               f"{remaining} source SEO finding(s) are still present." if remaining else "The source SEO re-check found no remaining supported issues.",
               required=False))

    python_files = [path for path in text_by_path if path.endswith(".py")]
    backend_markers = [path for path in text_by_path if PurePosixPath(path).name in {"manage.py", "app.py", "main.py", "wsgi.py"} or path.endswith("requirements.txt")]
    if python_files and backend_markers:
        compiled = subprocess.run(["python", "-m", "compileall", "-q", str(root)], capture_output=True, text=True, timeout=120, check=False)
        routes = []
        for path, text in text_by_path.items():
            if path.endswith(".py"):
                routes.extend(f"{method.upper()} {route}" for method, route in ROUTE_DECORATOR.findall(text))
        add(_check("backend_compile", "Backend Verification", "Python backend compiles",
                   "passed" if compiled.returncode == 0 else "failed",
                   "Python files compiled." if compiled.returncode == 0 else (compiled.stderr or compiled.stdout or "Python compile failed.")[-500:],
                   output=(compiled.stdout or "") + (compiled.stderr or "")))
        add(_check("backend_routes", "Backend Verification", "Backend routes are declared",
                   "passed" if routes else "warning",
                   f"Found {len(routes)} route declaration(s)." if routes else "Backend files were found, but no FastAPI or Flask route decorators were detected.",
                   required=False, output="\n".join(routes[:40])))
        env_example = next((path for path in text_by_path if PurePosixPath(path).name in {".env.example", ".env.sample"}), None)
        add(_check("backend_env", "Backend Verification", "Environment variable requirements",
                   "passed" if env_example else "warning",
                   f"Environment template found at {env_example}." if env_example else "No .env.example file was found. Runtime secrets were not required for this static check.",
                   required=False))
    else:
        add(_check("backend_compile", "Backend Verification", "Backend verification", "skipped",
                   "No backend service files were detected in this workspace.", required=False))

    package_path = root / "package.json"
    frontend_needed = project_type in {"Next.js", "React"} or package_path.is_file()
    package: dict[str, Any] = {}
    if package_path.is_file():
        try:
            package = json.loads(package_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            package = {}
    scripts = package.get("scripts", {}) if isinstance(package.get("scripts"), dict) else {}
    node = shutil.which("node")
    npm = shutil.which("npm")
    if frontend_needed:
        if not node or not npm:
            add(_check("frontend_toolchain", "Frontend Verification", "Node.js toolchain", "failed",
                       "Node.js and npm are required to verify this frontend, and they are not available."))
        else:
            add(_check("frontend_toolchain", "Frontend Verification", "Node.js toolchain", "passed",
                       "Node.js and npm are available for frontend verification."))
            work = _copy_workspace(root)
            try:
                install = ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"] if (work / "package-lock.json").is_file() else ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"]
                try:
                    code, output = _run(install, work, 600)
                except subprocess.TimeoutExpired:
                    code, output = 124, "Dependency installation timed out."
                add(_check("frontend_install", "Frontend Verification", "Install frontend dependencies",
                           "passed" if code == 0 else "failed",
                           "Dependencies installed." if code == 0 else "Dependency installation failed.",
                           output=output))
                if code == 0 and "build" in scripts:
                    try:
                        build_code, build_output = _run(["npm", "run", "build"], work, 600)
                    except subprocess.TimeoutExpired:
                        build_code, build_output = 124, "Frontend build timed out."
                    add(_check("frontend_build", "Frontend Verification", "Frontend build",
                               "passed" if build_code == 0 else "failed",
                               "Frontend build succeeded." if build_code == 0 else "Frontend build failed.",
                               output=build_output))
                elif code == 0:
                    add(_check("frontend_build", "Frontend Verification", "Frontend build", "skipped",
                               "No build script is configured.", required=False))
                if code == 0 and "test" in scripts:
                    test_script = str(scripts.get("test", ""))
                    test_command = ["npm", "test", "--", "--watchAll=false"] if ("react-scripts" in test_script or "jest" in test_script) else ["npm", "test"]
                    try:
                        test_code, test_output = _run(test_command, work, 300)
                    except subprocess.TimeoutExpired:
                        test_code, test_output = 124, "Frontend tests timed out."
                    add(_check("frontend_test", "Frontend Verification", "Frontend tests",
                               "passed" if test_code == 0 else "failed",
                               "Frontend tests passed." if test_code == 0 else "Frontend tests failed.",
                               output=test_output))
                elif code == 0:
                    add(_check("frontend_test", "Frontend Verification", "Frontend tests", "skipped",
                               "No test script is configured.", required=False))
            finally:
                shutil.rmtree(work, ignore_errors=True)
    else:
        add(_check("frontend_build", "Frontend Verification", "Frontend verification", "skipped",
                   "This workspace is not a Node frontend project.", required=False))

    calls = []
    for path, text in text_by_path.items():
        if path.endswith((".js", ".jsx", ".ts", ".tsx")):
            calls.extend(FRONTEND_CALL.findall(text))
    routes = []
    for path, text in text_by_path.items():
        if path.endswith(".py"):
            routes.extend(route for _method, route in ROUTE_DECORATOR.findall(text))
    if calls and routes:
        unmatched = [call for call in calls if call.startswith("/") and not any(call.split("?")[0] == route or route.rstrip("/") == call.split("?")[0] for route in routes)]
        add(_check("integration_static", "Integration Verification", "Frontend calls match backend routes",
                   "warning" if unmatched else "passed",
                   "Unmatched frontend calls: " + ", ".join(unmatched[:12]) if unmatched else "Detected frontend API calls match declared backend routes.",
                   required=False))
    else:
        add(_check("integration_static", "Integration Verification", "Frontend and backend integration", "skipped",
                   "A live frontend-backend pair was not available for a static route comparison.", required=False))
    add(_check("integration_live", "Integration Verification", "Live API communication", "skipped",
               "Live API communication was not started. Verification does not launch the cloned project's servers.",
               required=False))

    fingerprint = workspace_fingerprint(root)
    add(_check("fingerprint", "Project Integrity", "Verified file fingerprint recorded", "passed",
               "The verified source fingerprint was recorded for the ZIP export."))
    return _finish(checks, started, fingerprint)


def _finish(checks: list[dict[str, Any]], started: float, fingerprint: str) -> dict[str, Any]:
    required_failed = [item for item in checks if item["required"] and item["status"] in {"failed", "skipped", "pending", "running"}]
    passed = not required_failed and any(item["required"] and item["status"] == "passed" for item in checks)
    return {
        "status": "passed" if passed else "failed",
        "result": "pass" if passed else "fail",
        "checks": checks,
        "fingerprint": fingerprint,
        "duration_seconds": round(time.monotonic() - started, 3),
        "error": None if passed else (required_failed[0]["detail"] if required_failed else "Required verification checks did not pass."),
    }
