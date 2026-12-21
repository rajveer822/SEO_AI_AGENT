from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from app.agents.ai import redact_sensitive
from app.core.config import settings
from app.utils.urls import validate_public_destination

TEXT_EXTENSIONS = {".html", ".htm", ".tsx", ".jsx", ".ts", ".js", ".vue", ".php", ".py", ".css", ".xml", ".json", ".txt", ".md"}
IGNORED_DIRS = {".git", "node_modules", ".next", "dist", "build", "coverage", "vendor", "__pycache__", ".venv", "venv"}
IGNORED_EXPORT_NAMES = {
    ".env", ".env.local", ".env.development", ".env.production", ".env.test", ".netrc", ".npmrc", ".pypirc",
    ".dockercfg", "id_rsa", "id_ed25519", "id_ecdsa", "credentials", "credentials.json",
    "service-account.json", "service_account.json", "secrets.json", "token.json",
}
MAX_SOURCE_FILE_BYTES = 256 * 1024
MAX_ANALYSIS_BYTES = 2 * 1024 * 1024


def is_sensitive_source(path: str, content: str | None = None) -> bool:
    name = PurePosixPath(path.replace("\\", "/")).name.lower()
    if name in IGNORED_EXPORT_NAMES or (name.startswith(".env.") and name not in {".env.example", ".env.sample", ".env.template"}):
        return True
    if name.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    if content is None:
        return False
    sensitive_patterns = (
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,})\b",
        r"(?im)(?:^|[,{;\s])['\"]?(?:aws_secret_access_key|private[_-]?key|client[_-]?secret|api[_-]?(?:key|token)|access[_-]?token|refresh[_-]?token|password|secret[_-]?key|auth[_-]?token)['\"]?\s*[:=]\s*['\"]?(?:Bearer\s+)?[^\s'\",}]{12,}",
    )
    return any(re.search(pattern, content) for pattern in sensitive_patterns)


def file_contains_secret(path: Path, relative_path: str) -> bool:
    if is_sensitive_source(relative_path):
        return True
    patterns = [
        re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{20,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,})\b"),
        re.compile(rb"(?im)(?:^|[,{;\s])['\"]?(?:aws_secret_access_key|private[_-]?key|client[_-]?secret|api[_-]?(?:key|token)|access[_-]?token|refresh[_-]?token|password|secret[_-]?key|auth[_-]?token)['\"]?\s*[:=]\s*['\"]?(?:Bearer\s+)?[^\s'\",}]{12,}"),
    ]
    overlap = 512
    tail = b""
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(128 * 1024):
                content = tail + chunk
                if any(pattern.search(content) for pattern in patterns):
                    return True
                tail = content[-overlap:]
    except OSError:
        return True
    return False


def root_path_for(workspace_key: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", workspace_key):
        raise ValueError("Invalid workspace key")
    root = Path(settings.workspace_path).expanduser().resolve()
    target = (root / workspace_key).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Workspace path is unsafe")
    return target


def safe_relative_path(value: str) -> str:
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (not normalized or not path.parts or path.as_posix() == "." or "\x00" in normalized or
            any(ord(char) < 32 or ord(char) == 127 for char in normalized) or len(normalized) > 240 or
            path.is_absolute() or re.match(r"^[A-Za-z]:", normalized)):
        raise ValueError("Unsafe source path")
    if any(part in {"..", ""} for part in path.parts):
        raise ValueError("Unsafe source path")
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    for part in path.parts:
        stem = part.split(".", 1)[0].upper()
        if len(part) > 255 or ":" in part or part.endswith((".", " ")) or stem in reserved:
            raise ValueError("Unsafe source path")
    return path.as_posix()


def safe_join(root: Path, relative: str) -> Path:
    rel = safe_relative_path(relative)
    base = root.resolve()
    lexical = base / Path(*PurePosixPath(rel).parts)
    current = base
    for part in PurePosixPath(rel).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Source path may not traverse symbolic links")
    result = lexical.resolve()
    if not result.is_relative_to(base):
        raise ValueError("Source path escapes its workspace")
    return result


def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", prefix=".agentai-",
                                         suffix=".tmp", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        if temporary:
            temporary.unlink(missing_ok=True)
        raise


def extract_zip_safely(archive_path: Path, destination: Path) -> list[dict[str, Any]]:
    max_expanded = max(1, settings.max_archive_expanded_size_mb) * 1024 * 1024
    max_files = max(1, settings.max_archive_files)
    state = {"files": 0, "bytes": 0}
    destination.mkdir(parents=True, exist_ok=False)
    try:
        manifest = _extract_archive_contents(archive_path, destination, "", state, max_expanded, max_files, 0)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    if not manifest:
        shutil.rmtree(destination, ignore_errors=True)
        raise ValueError("Archive does not contain project files")
    return manifest


def _extract_archive_contents(
    archive_path: Path,
    destination: Path,
    prefix: str,
    state: dict[str, int],
    max_expanded: int,
    max_files: int,
    depth: int,
) -> list[dict[str, Any]]:
    if depth > 3:
        raise ValueError("Archive nesting exceeds the supported depth")
    destination.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    nested_archives: list[tuple[str, Path]] = []
    try:
        with zipfile.ZipFile(archive_path) as archive:
            entries = archive.infolist()
            if len(entries) > max_files:
                raise ValueError(f"Archive contains more than {max_files} entries")
            seen: set[str] = set()
            for entry in entries:
                relative = safe_relative_path(entry.filename.rstrip("/"))
                if relative.casefold() in seen:
                    raise ValueError("Archive contains duplicate paths")
                seen.add(relative.casefold())
                mode = (entry.external_attr >> 16) & 0xFFFF
                file_type = mode & 0o170000
                if file_type in {0o120000, 0o060000, 0o020000, 0o010000}:
                    raise ValueError("Archive contains a symbolic link or special file")
                if entry.flag_bits & 0x1:
                    raise ValueError("Encrypted archive entries are not supported")
                if entry.is_dir():
                    continue
                state["files"] += 1
                state["bytes"] += entry.file_size
                if state["files"] > max_files:
                    raise ValueError(f"Archive contains more than {max_files} entries")
                if state["bytes"] > max_expanded:
                    raise ValueError(f"Archive expanded size exceeds {settings.max_archive_expanded_size_mb} MB")
                if entry.file_size > 0 and entry.compress_size == 0:
                    raise ValueError("Archive contains a suspicious compressed entry")
                if entry.compress_size and entry.file_size / entry.compress_size > 1000:
                    raise ValueError("Archive contains a suspicious compression ratio")
                output = safe_join(destination, relative)
                output.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                digest = hashlib.sha256()
                with archive.open(entry, "r") as src, output.open("xb") as dst:
                    while chunk := src.read(1024 * 1024):
                        written += len(chunk)
                        if written > entry.file_size or written > max_expanded:
                            raise ValueError("Archive entry exceeds its declared size")
                        digest.update(chunk)
                        dst.write(chunk)
                if written != entry.file_size:
                    raise ValueError("Archive entry size did not match its directory record")
                manifest_path = f"{prefix}/{relative}" if prefix else relative
                manifest.append({"path": manifest_path, "size": written, "sha256": digest.hexdigest()})
                if output.suffix.lower() == ".zip":
                    nested_archives.append((relative, output))
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise

    for relative, nested_archive in nested_archives:
        target_relative = PurePosixPath(relative).with_suffix("")
        nested_destination = destination / Path(*target_relative.parts)
        suffix = 1
        while nested_destination.exists():
            nested_destination = destination / Path(*PurePosixPath(f"{target_relative.as_posix()}-{suffix}").parts)
            suffix += 1
        nested_prefix = f"{prefix}/{target_relative.as_posix()}" if prefix else target_relative.as_posix()
        manifest.extend(_extract_archive_contents(nested_archive, nested_destination, nested_prefix, state, max_expanded, max_files, depth + 1))
    return manifest


def expand_nested_archives_in_place(root: Path) -> int:
    expanded = 0
    archives = sorted((path for path in root.rglob("*") if path.is_file() and path.suffix.lower() == ".zip"), key=lambda path: str(path))
    for archive_path in archives:
        if ".nested-expanded-" in str(archive_path):
            continue
        target = archive_path.with_suffix("")
        suffix = 1
        while target.exists():
            target = archive_path.with_name(f"{archive_path.stem}-{suffix}")
            suffix += 1
        try:
            with tempfile.TemporaryDirectory(prefix="nested-expanded-") as temporary:
                temporary_root = Path(temporary)
                extracted = temporary_root / "extracted"
                extract_zip_safely(archive_path, extracted)
                shutil.copytree(extracted, target)
                expanded += 1
        except (OSError, zipfile.BadZipFile, ValueError):
            continue
    return expanded


def _parse_github_url(repository_url: str) -> tuple[str, str, str]:
    parsed = urlparse(repository_url.strip())
    if parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.port or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Only https://github.com/owner/repository URLs are supported")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2:
        raise ValueError("Enter a GitHub repository URL with an owner and repository name")
    owner, name = parts
    if name.lower().endswith(".git"):
        name = name[:-4]
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name):
        raise ValueError("Invalid GitHub owner or repository name")
    return owner, name, f"https://github.com/{owner}/{name}.git"


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("GIT_"):
            env.pop(key, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env.pop("GITHUB_TOKEN", None)
    env.pop("GITHUB_PRIVATE_KEY", None)
    token = settings.github_token.strip()
    if token:
        import base64
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
        env["GIT_CONFIG_VALUE_0"] = f"AUTHORIZATION: basic {auth}"
    return env


def inspect_github_repository(repository_url: str) -> dict[str, Any]:
    owner, name, clone_url = _parse_github_url(repository_url)
    validate_public_destination(clone_url)
    result = subprocess.run(["git", "ls-remote", "--heads", clone_url], capture_output=True, text=True,
                            timeout=30, check=False, env=_git_env())
    if result.returncode:
        message = "Repository could not be read. Check its URL and backend GitHub credentials."
        raise ValueError(message)
    branches = []
    for line in result.stdout.splitlines():
        if "\trefs/heads/" in line:
            branch = line.split("\trefs/heads/", 1)[1]
            if branch and branch not in branches:
                branches.append(branch)
            if len(branches) >= 100:
                break
    return {"owner": owner, "name": name, "clone_url": clone_url, "branches": branches}


def validate_branch_name(name: str) -> str:
    if not name or len(name) > 180 or name.startswith("-") or ".." in name or "@{" in name or name.endswith(("/", ".", ".lock")):
        raise ValueError("Invalid branch name")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", name) or any(part in {"", "."} for part in name.split("/")):
        raise ValueError("Invalid branch name")
    checked = subprocess.run(["git", "check-ref-format", "--branch", name], capture_output=True, text=True, check=False, timeout=5)
    if checked.returncode:
        raise ValueError("Invalid branch name")
    return name


def clone_repository(repository_url: str, branch: str, destination: Path, local_branch: str) -> dict[str, Any]:
    details = inspect_github_repository(repository_url)
    selected = validate_branch_name(branch)
    if selected not in details["branches"]:
        raise ValueError("Selected branch was not found in this repository")
    destination.mkdir(parents=True, exist_ok=False)
    target = destination / "repository"
    result = subprocess.run(["git", "clone", "--depth", "1", "--single-branch", "--branch", selected,
                             details["clone_url"], str(target)], capture_output=True, text=True,
                            timeout=180, check=False, env=_git_env())
    if result.returncode:
        shutil.rmtree(destination, ignore_errors=True)
        raise ValueError("Repository clone failed. Verify access and selected branch.")
    branch_name = validate_branch_name(local_branch)
    created = subprocess.run(["git", "-C", str(target), "switch", "--create", branch_name],
                             capture_output=True, text=True, timeout=10, check=False, env=_git_env())
    if created.returncode:
        shutil.rmtree(destination, ignore_errors=True)
        raise ValueError("Could not create the local AI fix branch")
    return {**details, "selected_branch": selected, "local_branch": branch_name, "root": target}


def validate_local_branch_state(root: Path, expected_branch: str, known_changes: dict[str, str]) -> None:
    """Allow only the current local branch and uncommitted contents recorded by this app."""
    branch_result = subprocess.run(
        ["git", "-C", str(root), "branch", "--show-current"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if branch_result.returncode or branch_result.stdout.strip() != expected_branch:
        raise ValueError("The local branch is not the expected AI fix branch")

    status_result = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if status_result.returncode:
        raise ValueError("Could not verify local repository changes")
    known = {safe_relative_path(path): content for path, content in known_changes.items()}
    for line in status_result.stdout.splitlines():
        if len(line) < 4 or line[1] in {"R", "C", "U"} or line[0] in {"R", "C", "U"}:
            raise ValueError("The repository contains an unsupported local change")
        relative = safe_relative_path(line[3:].replace("\\", "/"))
        if relative not in known:
            raise ValueError("The repository contains local changes outside this workspace's fix history")
        target = safe_join(root, relative)
        if not target.is_file() or target.read_text(encoding="utf-8") != known[relative]:
            raise ValueError(f"A source file changed after an approved fix: {relative}")


def list_project_files(root: Path, include_ignored: bool = False, max_files: int = 5000) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs[:] = [name for name in dirs if name not in IGNORED_DIRS and not (current_path / name).is_symlink()]
        for name in files:
            file_path = current_path / name
            if file_path.is_symlink() or (not include_ignored and is_sensitive_source(name)):
                continue
            relative = file_path.relative_to(root).as_posix()
            try:
                safe_relative_path(relative)
                size = file_path.stat().st_size
            except (ValueError, OSError):
                continue
            rows.append({"path": relative, "size": size, "language": file_path.suffix.lower().lstrip(".") or "unknown"})
            if len(rows) >= max_files:
                return sorted(rows, key=lambda item: item["path"].lower())
    return sorted(rows, key=lambda item: item["path"].lower())


def detect_project(files: list[dict[str, Any]], root: Path) -> dict[str, str]:
    paths = {item["path"].lower() for item in files}
    package: dict[str, Any] = {}
    package_path = next((item["path"] for item in files if item["path"].lower().endswith("package.json")), None)
    if package_path:
        try:
            package = json.loads(safe_join(root, package_path).read_text(encoding="utf-8"))
        except Exception:
            package = {}
    if not isinstance(package, dict):
        package = {}
    dependencies = package.get("dependencies", {})
    dev_dependencies = package.get("devDependencies", {})
    deps = {**(dependencies if isinstance(dependencies, dict) else {}),
            **(dev_dependencies if isinstance(dev_dependencies, dict) else {})}
    if "wp-config.php" in paths or any(path.startswith("wp-content/") for path in paths):
        return {"project_type": "WordPress", "framework": "WordPress", "language": "PHP"}
    if "next" in deps:
        return {"project_type": "Next.js", "framework": "Next.js", "language": "TypeScript" if any(path.endswith((".tsx", ".ts")) for path in paths) else "JavaScript"}
    if "react" in deps:
        return {"project_type": "React", "framework": "React", "language": "TypeScript" if any(path.endswith((".tsx", ".ts")) for path in paths) else "JavaScript"}
    if "composer.json" in paths or any(path.endswith(".php") for path in paths):
        return {"project_type": "PHP", "framework": "PHP", "language": "PHP"}
    if any(path in paths for path in {"manage.py", "pyproject.toml", "requirements.txt"}):
        framework = "Django" if "manage.py" in paths else "Python web application"
        return {"project_type": "Python web application", "framework": framework, "language": "Python"}
    if "index.html" in paths or any(path.endswith((".html", ".htm")) for path in paths):
        return {"project_type": "HTML/CSS/JavaScript", "framework": "Static website", "language": "HTML/CSS/JavaScript"}
    return {"project_type": "unknown", "framework": "unknown", "language": "unknown"}


class _HTMLSignals(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_count = 0
        self.title_content = False
        self.meta: set[str] = set()
        self.meta_counts: dict[str, int] = {}
        self.meta_values: dict[str, list[str]] = {}
        self.structured_data = False
        self.images: list[tuple[int, bool]] = []
        self.headings: list[tuple[int, int]] = []
        self._in_title = False
        self.title_text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag.lower() == "title":
            self.title_count += 1
            self._in_title = True
        if tag.lower() == "meta":
            key = (values.get("name") or values.get("property") or "").lower()
            if key:
                self.meta.add(key)
                self.meta_counts[key] = self.meta_counts.get(key, 0) + 1
                self.meta_values.setdefault(key, []).append(values.get("content") or "")
        if tag.lower() == "script" and (values.get("type") or "").lower() == "application/ld+json":
            self.structured_data = True
        if tag.lower() == "link" and "canonical" in (values.get("rel") or "").lower().split():
            self.meta.add("canonical")
            self.meta_counts["canonical"] = self.meta_counts.get("canonical", 0) + 1
            self.meta_values.setdefault("canonical", []).append(values.get("href") or "")
        if tag.lower() == "img":
            self.images.append((self.getpos()[0], "alt" in values))
        if re.fullmatch(r"h[1-6]", tag.lower()):
            self.headings.append((int(tag[1]), self.getpos()[0]))
    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False
    def handle_data(self, data: str) -> None:
        if self._in_title and data.strip():
            self.title_content = True
            self.title_text += data.strip()


def _issue(rule: str, title: str, path: str, line: int, evidence: str, recommendation: str, severity: str = "Medium", audit_id: str | None = None) -> dict[str, Any]:
    evidence = redact_sensitive(evidence[:500])
    raw = f"{rule}:{path}:{line}:{evidence}".encode("utf-8", "replace")
    return {"id": f"src_{hashlib.sha256(raw).hexdigest()[:14]}", "rule": rule, "title": title, "file_path": path,
            "line": line or 1, "evidence": evidence, "recommendation": recommendation, "severity": severity,
            "audit_issue_id": audit_id}


def analyze_source(root: Path, files: list[dict[str, Any]], audit_issues: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    project = detect_project(files, root)
    findings: list[dict[str, Any]] = []
    seen_titles: dict[str, str] = {}
    consumed = 0
    text_files: list[tuple[str, str]] = []
    for item in files:
        path = item["path"]
        full = safe_join(root, path)
        if full.suffix.lower() not in TEXT_EXTENSIONS or item["size"] > MAX_SOURCE_FILE_BYTES or consumed + item["size"] > MAX_ANALYSIS_BYTES:
            continue
        try:
            content = full.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        consumed += item["size"]
        text_files.append((path, content))
        if full.suffix.lower() in {".html", ".htm", ".php"}:
            parser = _HTMLSignals()
            try:
                parser.feed(content)
            except Exception:
                pass
            if parser.title_count == 0 or not parser.title_content:
                findings.append(_issue("missing_title", "Missing page title", path, 1, "No non-empty <title> element was found.", "Add one concise, page-specific title in the document head.", "High"))
            if parser.title_count > 1:
                findings.append(_issue("duplicate_title_tags", "Page has more than one title tag", path, 1,
                                       f"Found {parser.title_count} title elements.", "Keep one page-specific title element."))
            normalized_title = " ".join(parser.title_text.split()).casefold()
            if normalized_title and normalized_title in seen_titles:
                findings.append(_issue("duplicate_title", "Page title duplicates another source page", path, 1,
                                       f"The title matches {seen_titles[normalized_title]}.", "Write a distinct title that describes this page."))
            elif normalized_title:
                seen_titles[normalized_title] = path
            for key, rule, title, recommendation in [
                ("description", "missing_meta_description", "Missing meta description", "Add a concise page summary in a meta description tag."),
                ("canonical", "missing_canonical", "Missing canonical URL", "Add a canonical link that points to the preferred absolute page URL."),
                ("og:title", "missing_open_graph", "Missing Open Graph metadata", "Add Open Graph title and description metadata for sharing."),
                ("twitter:card", "missing_twitter_card", "Missing Twitter card metadata", "Add a suitable Twitter card metadata tag."),
            ]:
                if key not in parser.meta or not any(value.strip() for value in parser.meta_values.get(key, [])):
                    findings.append(_issue(rule, title, path, 1, f"No {key} metadata was found.", recommendation))
                elif parser.meta_counts.get(key, 0) > 1:
                    findings.append(_issue(f"duplicate_{rule}", f"Duplicate {title.lower()}", path, 1,
                                           f"Found {parser.meta_counts[key]} {key} declarations.",
                                           "Keep one authoritative metadata declaration."))
            for line, has_alt in parser.images:
                if not has_alt:
                    findings.append(_issue("missing_image_alt", "Image is missing alt text", path, line, "An image element has no alt attribute.", "Add meaningful alt text, or alt=\"\" for a decorative image.", "Medium"))
            h1s = [line for level, line in parser.headings if level == 1]
            if not h1s:
                findings.append(_issue("missing_h1", "Page has no level-one heading", path, 1, "No h1 element was found.", "Add one visible h1 that states the page's main topic."))
            elif len(h1s) > 1:
                findings.append(_issue("multiple_h1", "Page has multiple level-one headings", path, h1s[1], f"Found {len(h1s)} h1 elements.", "Use one primary h1 and nest section headings below it."))
            if not parser.structured_data:
                findings.append(_issue("missing_structured_data", "No structured data was found", path, 1,
                                       "No JSON-LD script was present in this HTML source.",
                                       "Add schema.org structured data only when the represented facts are visible and accurate.", "Low"))
            previous_level = 0
            for level, line in parser.headings:
                if previous_level and level > previous_level + 1:
                    findings.append(_issue("heading_level_skip", "Heading levels skip a section", path, line,
                                           f"Heading level jumps from h{previous_level} to h{level}.",
                                           "Use heading levels in order so sections remain clear."))
                previous_level = level
        elif full.suffix.lower() in {".tsx", ".jsx", ".vue"}:
            for match in re.finditer(r"<img\b(?:(?!>).)*?>", content, flags=re.I | re.S):
                if not re.search(r"\balt\s*=", match.group(0), flags=re.I):
                    line = content.count("\n", 0, match.start()) + 1
                    findings.append(_issue("missing_image_alt", "Image is missing alt text", path, line, match.group(0)[:220], "Add meaningful alt text, or an empty alt attribute for decorative imagery."))
            headings = list(re.finditer(r"<h([1-6])\b[^>]*>", content, flags=re.I))
            h1s = [match for match in headings if match.group(1) == "1"]
            if not h1s:
                findings.append(_issue("missing_h1", "Page component has no level-one heading", path, 1,
                                       "No h1 element was found in this component.", "Add one visible h1 that states the page's main topic."))
            elif len(h1s) > 1:
                line = content.count("\n", 0, h1s[1].start()) + 1
                findings.append(_issue("multiple_h1", "Page component has multiple level-one headings", path, line,
                                       f"Found {len(h1s)} h1 elements.", "Keep one primary h1 and use lower levels for sections."))
            if h1s and re.search(r"<h1\b[^>]*>\s*</h1\s*>", content, flags=re.I):
                match = re.search(r"<h1\b[^>]*>\s*</h1\s*>", content, flags=re.I)
                line = content.count("\n", 0, match.start()) + 1
                findings.append(_issue("empty_h1", "Level-one heading is empty", path, line,
                                       "An empty h1 element was found.", "Give the h1 a clear description of the page topic."))
            previous_level = 0
            for match in headings:
                level = int(match.group(1))
                if previous_level and level > previous_level + 1:
                    line = content.count("\n", 0, match.start()) + 1
                    findings.append(_issue("heading_level_skip", "Heading levels skip a section", path, line,
                                           f"Heading level jumps from h{previous_level} to h{level}.",
                                           "Use heading levels in order so sections remain clear."))
                previous_level = level
    lower_paths = {item["path"].lower() for item in files}
    robots_path = next((item["path"] for item in files if PurePosixPath(item["path"]).name.lower() == "robots.txt"), None)
    if robots_path:
        robots_content = next((content for path, content in text_files if path == robots_path), "")
        for line_number, line in enumerate(robots_content.splitlines(), start=1):
            if re.match(r"^\s*Disallow\s*:\s*/\s*(?:#.*)?$", line, flags=re.I):
                findings.append(_issue("robots_blocks_crawling", "robots.txt blocks all crawling", robots_path, line_number,
                                       line.strip(), "Remove a site-wide Disallow rule unless a deliberate no-crawl policy is intended.", "High"))
                break
    xml_sitemap = next((item["path"] for item in files if PurePosixPath(item["path"]).name.lower() == "sitemap.xml"), None)
    if xml_sitemap:
        try:
            sitemap_root = ET.parse(safe_join(root, xml_sitemap)).getroot()
            if not sitemap_root.tag.lower().endswith(("urlset", "sitemapindex")):
                raise ValueError("Unexpected sitemap root element")
        except (ET.ParseError, OSError, ValueError):
            findings.append(_issue("invalid_sitemap", "Sitemap XML could not be parsed", xml_sitemap, 1,
                                   "The sitemap is not valid XML with a urlset or sitemapindex root.",
                                   "Correct the sitemap XML and keep every listed URL canonical."))
    if project["project_type"] == "Next.js":
        layouts = [path for path, _ in text_files if re.search(r"(^|/)app/layout\.(tsx|jsx|ts|js)$", path)]
        pages_documents = [path for path, _ in text_files if re.search(r"(^|/)pages/.+\.(tsx|jsx|ts|js)$", path)]
        pages_router = not layouts and bool(pages_documents)
        if pages_router:
            metadata_sources = "\n".join(content for path, content in text_files if path in pages_documents)
            layout_path = next((path for path in pages_documents if re.search(r"(^|/)pages/_document\.", path)), pages_documents[0] if pages_documents else "pages/_document.tsx")
            patterns = [
                (r"<title\b|\btitle\s*:", "missing_title", "Next.js page has no title", "Add a page-specific title with next/head in the Pages Router."),
                (r"name\s*=\s*['\"]description['\"]|name:\s*['\"]description['\"]", "missing_meta_description", "Next.js page has no meta description", "Add a concise description in the page head."),
                (r"rel\s*=\s*['\"]canonical['\"]", "missing_canonical", "Next.js page has no canonical URL", "Add one canonical link where the canonical URL is known."),
                (r"property\s*=\s*['\"]og:title['\"]", "missing_open_graph", "Next.js page has no Open Graph title", "Add Open Graph title metadata to the page head."),
                (r"name\s*=\s*['\"]twitter:card['\"]", "missing_twitter_card", "Next.js page has no Twitter card", "Add a suitable Twitter card metadata tag."),
            ]
        else:
            metadata_sources = "\n".join(content for path, content in text_files if path in layouts or re.search(r"(^|/)app/page\.(tsx|jsx|ts|js)$", path))
            layout_path = layouts[0] if layouts else ("src/app/layout.tsx" if "src/app/layout.tsx" in lower_paths else "app/layout.tsx")
            patterns = [
                (r"\btitle\s*:", "missing_title", "Next.js metadata has no title", "Define a descriptive title in the App Router metadata export."),
                (r"\bdescription\s*:", "missing_meta_description", "Next.js metadata has no description", "Define a concise description in the App Router metadata export."),
                (r"\bcanonical\s*:", "missing_canonical", "Next.js metadata has no canonical URL", "Add alternates.canonical to the existing metadata export where the canonical URL is known."),
                (r"openGraph\s*:", "missing_open_graph", "Next.js metadata has no Open Graph fields", "Add page title and description under the Next.js openGraph metadata field."),
                (r"twitter\s*:", "missing_twitter_card", "Next.js metadata has no Twitter card fields", "Add a card and relevant metadata under Next.js twitter metadata."),
            ]
        for needle, rule, title, recommendation in patterns:
            if not re.search(needle, metadata_sources, flags=re.I):
                findings.append(_issue(rule, title, layout_path, 1, "No matching metadata field was found in the inspected Next.js source.", recommendation))
        if not any(path.endswith("robots.txt") for path in lower_paths):
            findings.append(_issue("missing_robots_txt", "Missing robots.txt source file", "public/robots.txt", 1, "No public/robots.txt file was found.", "Add a robots.txt file that permits intended crawling and references a real sitemap."))
        if not any(path.endswith("sitemap.xml") or path.endswith("sitemap.ts") for path in lower_paths):
            sitemap_path = "public/sitemap.xml" if pages_router else "app/sitemap.ts"
            findings.append(_issue("missing_sitemap", "Missing sitemap implementation", sitemap_path, 1,
                                   "No sitemap.xml or framework sitemap file was found.",
                                   "Add a sitemap using real site routes and canonical URLs."))
    elif project["project_type"] in {"HTML/CSS/JavaScript", "React"}:
        if project["project_type"] == "React" and not any(path.endswith("index.html") for path in lower_paths):
            findings.append(_issue("missing_html_shell", "React HTML entry point was not found", "public/index.html", 1,
                                   "No index.html file was found in the detected React project.",
                                   "Inspect the configured bundler entry and add metadata to its actual HTML shell."))
        if not any(path.endswith("robots.txt") for path in lower_paths):
            findings.append(_issue("missing_robots_txt", "Missing robots.txt source file", "robots.txt", 1,
                                   "No robots.txt file was found.", "Add a robots.txt file that permits intended crawling and references a real sitemap."))
        if not any(path.endswith("sitemap.xml") for path in lower_paths):
            findings.append(_issue("missing_sitemap", "Missing sitemap file", "sitemap.xml", 1,
                                   "No sitemap.xml file was found.", "Add an XML sitemap with real public URLs and accurate canonical locations."))
    audit_findings = []
    for issue in (audit_issues or [])[:200]:
        url_path = urlparse(issue.get("affected_url", "")).path.strip("/").lower()
        matching = next((path for path, _ in text_files if url_path and path.lower().endswith(url_path)), None)
        audit_findings.append({"id": f"audit_{issue.get('id')}", "audit_issue_id": issue.get("id"), "rule": issue.get("rule", "audit_issue"),
                              "title": issue.get("title", "SEO audit finding"), "description": issue.get("description", ""),
                              "evidence": issue.get("evidence", ""), "recommendation": issue.get("recommendation", ""),
                              "severity": issue.get("severity", "Medium"), "affected_url": issue.get("affected_url", ""),
                              "file_path": matching, "line": None})
    summary = {"files_inspected": len(text_files), "issues_found": len(findings), "audit_issues_considered": len(audit_findings),
               "project_type": project["project_type"], "unsupported": project["project_type"] == "unknown"}
    return {"project": project, "summary": summary, "issues": findings, "audit_issues": audit_findings,
            "file_paths": [path for path, _ in text_files], "analyzed_at": datetime.now(timezone.utc).isoformat()}


def source_context(root: Path, paths: list[str], max_total: int = 36000) -> list[dict[str, str]]:
    output = []
    remaining = max_total
    for path in paths[:12]:
        try:
            content = safe_join(root, path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if len(content) > 12000:
            content = content[:12000] + "\n[truncated]"
        cleaned = redact_sensitive(content)
        if len(cleaned) > remaining:
            cleaned = cleaned[:remaining]
        if cleaned:
            output.append({"path": path, "content": cleaned})
            remaining -= len(cleaned)
        if remaining <= 0:
            break
    return output


def export_zip(root: Path, output: Path) -> dict[str, int]:
    count = added = deleted = 0
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=f".{output.stem}-", suffix=".tmp", dir=output.parent, delete=False) as temp:
        temporary = Path(temp.name)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for row in list_project_files(root, max_files=20000):
                relative = row["path"]
                lower_parts = {part.lower() for part in PurePosixPath(relative).parts}
                if lower_parts & IGNORED_DIRS or is_sensitive_source(relative):
                    continue
                path = safe_join(root, relative)
                if path.is_file():
                    if path.resolve() in {output.resolve(), temporary.resolve()} or file_contains_secret(path, relative):
                        continue
                    archive.write(path, relative)
                    count += 1
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError("The generated source ZIP failed its integrity check")
        os.replace(temporary, output)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return {"file_count": count, "added_files": added, "deleted_files": deleted}


def validate_project_file(path: str, text: str, root: Path) -> str:
    relative = safe_relative_path(path)
    if relative.startswith(".git/") or any(part in IGNORED_DIRS for part in PurePosixPath(relative).parts):
        raise ValueError("Generated changes may not target repository metadata or build directories")
    if is_sensitive_source(relative):
        raise ValueError("Generated changes may not target credential or environment files")
    if PurePosixPath(relative).name.lower() in {"package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"}:
        raise ValueError("Generated changes may not modify dependency manifests or lockfiles")
    if len(text.encode("utf-8")) > MAX_SOURCE_FILE_BYTES:
        raise ValueError("Generated file change is too large")
    safe_join(root, relative)
    return relative


def validate_fix_suggestion(root: Path, issue: dict[str, Any], candidate: dict[str, Any], allowed_paths: set[str]) -> dict[str, str] | None:
    validated, _ = validate_fix_suggestion_with_reason(root, issue, candidate, allowed_paths)
    return validated


def validate_fix_suggestion_with_reason(root: Path, issue: dict[str, Any], candidate: dict[str, Any], allowed_paths: set[str]) -> tuple[dict[str, str] | None, str]:
    if not isinstance(candidate.get("issue_id"), str) or candidate["issue_id"] != issue.get("id"):
        return None, "issue_id_mismatch"
    raw_path, new_text, old_text = candidate.get("file_path"), candidate.get("new_text"), candidate.get("old_text", "")
    if not isinstance(raw_path, str) or not isinstance(new_text, str) or not isinstance(old_text, str):
        return None, "invalid_field_types"
    if not new_text.strip() or len(old_text.encode("utf-8", "replace")) > 32768:
        return None, "empty_new_text_or_large_old_text"
    try:
        file_path = validate_project_file(raw_path, new_text, root)
        target = safe_join(root, file_path)
    except (ValueError, OSError, UnicodeError):
        return None, "unsafe_or_invalid_path"
    expected_path = issue.get("file_path")
    if expected_path:
        try:
            if file_path != safe_relative_path(expected_path):
                return None, "path_not_issue_target"
        except ValueError:
            return None, "unsafe_issue_path"
    elif file_path not in allowed_paths:
        return None, "path_not_in_analysis"
    change_type = candidate.get("change_type", "replace")
    if change_type == "replace":
        if not old_text or not target.is_file() or target.is_symlink():
            return None, "replace_target_unavailable"
        if target.stat().st_size > MAX_SOURCE_FILE_BYTES:
            return None, "target_too_large"
        try:
            original = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None, "target_read_failed"
        if original.count(old_text) != 1:
            return None, "old_text_not_unique"
    elif change_type == "create":
        if old_text or target.exists():
            return None, "create_target_exists_or_old_text_set"
    else:
        return None, "unsupported_change_type"
    risk = candidate.get("risk", "medium")
    if not isinstance(risk, str) or risk not in {"low", "medium", "high"}:
        risk = "high"
    if issue.get("rule") in {"robots_blocks_crawling", "invalid_sitemap"}:
        risk = "high"
    return ({"file_path": file_path, "change_type": change_type, "old_text": old_text,
             "new_text": new_text, "risk": risk,
             "explanation": str(candidate.get("explanation", ""))[:1500]}, "validated")


def validate_html_document(path: Path) -> list[str]:
    try:
        content = path.read_text(encoding="utf-8")
        ET.fromstring(content)
        return []
    except ET.ParseError as exc:
        return [str(exc)[:200]]
    except (OSError, UnicodeDecodeError):
        return ["File is unreadable as UTF-8"]
