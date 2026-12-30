import json
import os
import stat
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import settings
from app.services import native_verification, sandbox, source_code


def make_zip(path: Path, entries: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return path


def test_safe_zip_extraction_and_project_detection(tmp_path):
    archive = make_zip(tmp_path / "site.zip", {
        "package.json": json.dumps({"dependencies": {"next": "16.0.0"}}),
        "app/layout.tsx": "export const metadata = { title: 'Example' };",
        "app/page.tsx": "export default function Page() { return <h1>Home</h1>; }",
    })
    destination = tmp_path / "extracted"
    manifest = source_code.extract_zip_safely(archive, destination)
    detected = source_code.detect_project(source_code.list_project_files(destination), destination)
    assert len(manifest) == 3
    assert detected == {"project_type": "Next.js", "framework": "Next.js", "language": "TypeScript"}


def test_nested_zip_is_expanded_for_source_analysis(tmp_path):
    nested = make_zip(tmp_path / "design-main.zip", {
        "index.html": "<html><head><title>Example</title></head><body><h1>Home</h1></body></html>",
        "robots.txt": "User-agent: *\nAllow: /\n",
    })
    outer = tmp_path / "upload.zip"
    with zipfile.ZipFile(outer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(nested, "design-main.zip")

    manifest = source_code.extract_zip_safely(outer, tmp_path / "extracted")

    assert "design-main/index.html" in {item["path"] for item in manifest}
    detected = source_code.detect_project(source_code.list_project_files(tmp_path / "extracted"), tmp_path / "extracted")
    assert detected["project_type"] == "HTML/CSS/JavaScript"


def test_existing_workspace_nested_zips_can_be_expanded_in_place(tmp_path):
    nested = make_zip(tmp_path / "bundle.zip", {"index.html": "<html><head><title>Test</title></head><body><h1>Test</h1></body></html>"})
    project = tmp_path / "project"
    project.mkdir()
    (project / "bundle.zip").write_bytes(nested.read_bytes())

    assert source_code.expand_nested_archives_in_place(project) == 1
    assert (project / "bundle" / "index.html").is_file()


def test_zip_slip_is_rejected_and_partial_output_removed(tmp_path):
    archive = make_zip(tmp_path / "unsafe.zip", {"../../outside.txt": "unsafe"})
    destination = tmp_path / "extracted"
    with pytest.raises(ValueError, match="Unsafe source path"):
        source_code.extract_zip_safely(archive, destination)
    assert not destination.exists()
    assert not (tmp_path.parent / "outside.txt").exists()


def test_zip_symbolic_link_is_rejected(tmp_path):
    archive = tmp_path / "symlink.zip"
    entry = zipfile.ZipInfo("project/link")
    entry.create_system = 3
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(entry, "../../outside")
    with pytest.raises(ValueError, match="symbolic link"):
        source_code.extract_zip_safely(archive, tmp_path / "project")


def test_workspace_path_rejects_existing_symlink(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir(); outside.mkdir()
    (outside / "secret.txt").write_text("private", encoding="utf-8")
    try:
        (root / "linked").symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("Creating local symlinks is not available on this host")
    with pytest.raises(ValueError, match="symbolic links"):
        source_code.safe_join(root, "linked/secret.txt")


def test_expanded_size_limit_is_enforced(tmp_path, monkeypatch):
    archive = tmp_path / "large.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("index.html", os.urandom(1024 * 1024 + 32))
    monkeypatch.setattr(settings, "max_archive_expanded_size_mb", 1)
    monkeypatch.setattr(settings, "max_archive_files", 2)
    with pytest.raises(ValueError, match="expanded size"):
        source_code.extract_zip_safely(archive, tmp_path / "project")


@pytest.mark.parametrize("url", [
    "http://github.com/owner/repo", "https://github.com.evil.example/owner/repo",
    "https://user:secret@github.com/owner/repo", "https://github.com/owner/repo/tree/main",
    "file:///tmp/repo", "https://127.0.0.1/owner/repo",
])
def test_github_url_validation_rejects_non_repository_destinations(url):
    with pytest.raises(ValueError):
        source_code._parse_github_url(url)


def test_github_clone_creates_only_a_local_branch_and_never_commits_or_pushes(tmp_path, monkeypatch):
    commands = []

    def fake_inspect(_url):
        return {"owner": "owner", "name": "repo", "clone_url": "https://github.com/owner/repo.git", "branches": ["main"]}

    def fake_run(command, **kwargs):
        commands.append(command)
        if command[:2] == ["git", "clone"]:
            target = Path(command[-1])
            target.mkdir(parents=True)
            (target / ".git").mkdir()
            (target / "index.html").write_text("<h1>Sample</h1>", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(source_code, "inspect_github_repository", fake_inspect)
    monkeypatch.setattr(source_code.subprocess, "run", fake_run)
    result = source_code.clone_repository("https://github.com/owner/repo", "main", tmp_path / "workspace",
                                          "ai-seo-fix/repo-20261220120000")
    assert result["local_branch"] == "ai-seo-fix/repo-20261220120000"
    assert any("switch" in command and "--create" in command for command in commands)
    assert all(not any(token in command for token in ("commit", "push", "merge")) for command in commands)


def test_local_branch_allows_only_recorded_uncommitted_agent_changes(tmp_path, monkeypatch):
    source = tmp_path / "app" / "page.tsx"
    source.parent.mkdir()
    source.write_text("export const title = 'Fixed';", encoding="utf-8")
    calls = iter([
        SimpleNamespace(returncode=0, stdout="ai-seo-fix/site-20261220\n", stderr=""),
        SimpleNamespace(returncode=0, stdout=" M app/page.tsx\n", stderr=""),
    ])
    monkeypatch.setattr(source_code.subprocess, "run", lambda *args, **kwargs: next(calls))
    source_code.validate_local_branch_state(
        tmp_path, "ai-seo-fix/site-20261220", {"app/page.tsx": "export const title = 'Fixed';"},
    )


def test_local_branch_rejects_untracked_user_changes(tmp_path, monkeypatch):
    calls = iter([
        SimpleNamespace(returncode=0, stdout="ai-seo-fix/site-20261220\n", stderr=""),
        SimpleNamespace(returncode=0, stdout="?? local-user-file.txt\n", stderr=""),
    ])
    monkeypatch.setattr(source_code.subprocess, "run", lambda *args, **kwargs: next(calls))
    with pytest.raises(ValueError, match="outside this workspace's fix history"):
        source_code.validate_local_branch_state(tmp_path, "ai-seo-fix/site-20261220", {})


def test_source_analysis_reports_real_files_and_lines(tmp_path):
    html = tmp_path / "index.html"
    html.write_text("<html><head></head><body>\n<img src='hero.png'>\n<h1>One</h1><h3>Skipped</h3>\n</body></html>", encoding="utf-8")
    files = source_code.list_project_files(tmp_path)
    analysis = source_code.analyze_source(tmp_path, files)
    by_rule = {issue["rule"]: issue for issue in analysis["issues"]}
    assert analysis["project"]["project_type"] == "HTML/CSS/JavaScript"
    assert by_rule["missing_title"]["file_path"] == "index.html"
    assert by_rule["missing_image_alt"]["line"] == 2
    assert by_rule["heading_level_skip"]["line"] == 3
    assert by_rule["missing_sitemap"]["file_path"] == "sitemap.xml"


def test_generated_fix_must_match_issue_path_and_unique_source_text(tmp_path):
    source = tmp_path / "app" / "layout.tsx"
    source.parent.mkdir()
    source.write_text("export const metadata = { title: 'Old' };", encoding="utf-8")
    issue = {"id": "src_issue", "file_path": "app/layout.tsx"}
    candidate = {"issue_id": "src_issue", "file_path": "app/layout.tsx", "change_type": "replace",
                 "old_text": "title: 'Old'", "new_text": "title: 'New'", "risk": "low"}
    allowed = {"app/layout.tsx"}
    assert source_code.validate_fix_suggestion(tmp_path, issue, candidate, allowed)["risk"] == "low"
    candidate["file_path"] = "package.json"
    assert source_code.validate_fix_suggestion(tmp_path, issue, candidate, allowed) is None
    candidate["file_path"] = "app/layout.tsx"
    candidate["old_text"] = "title"
    source.write_text("title title", encoding="utf-8")
    assert source_code.validate_fix_suggestion(tmp_path, issue, candidate, allowed) is None


def test_export_includes_verification_report_and_rejects_empty_archive(tmp_path):
    (tmp_path / "index.html").write_text("<title>Site</title>", encoding="utf-8")
    output = tmp_path / "exports" / "source.zip"
    source_code.export_zip(tmp_path, output, extra_files={"verification-report.json": "{\"status\":\"checked\"}"})
    with zipfile.ZipFile(output) as archive:
        assert "verification-report.json" in archive.namelist()
        assert archive.read("verification-report.json") == b'{"status":"checked"}'
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="empty"):
        source_code.export_zip(empty, tmp_path / "exports" / "empty.zip")


def test_native_verification_fails_when_a_relative_import_is_missing(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "App.js").write_text('import Login from "./login";\n', encoding="utf-8")
    result = native_verification.run_native_verification(tmp_path, "HTML/CSS/JavaScript", {}, {})
    imports = next(item for item in result["checks"] if item["id"] == "source_imports")
    assert imports["status"] == "failed"
    assert result["result"] == "fail"


def test_native_verification_passes_a_static_workspace_without_a_frontend_build(tmp_path):
    (tmp_path / "index.html").write_text("<html><head><title>Site</title></head><body><h1>Site</h1></body></html>", encoding="utf-8")
    result = native_verification.run_native_verification(tmp_path, "HTML/CSS/JavaScript", {}, {})
    assert result["result"] == "pass"
    assert result["status"] == "passed"
    assert all(item["status"] != "failed" for item in result["checks"] if item["required"])


def test_commit_requires_git_repository(tmp_path):
    (tmp_path / "index.html").write_text("<title>Site</title>", encoding="utf-8")
    with pytest.raises(ValueError, match="Git repository"):
        source_code.commit_local_changes(tmp_path, "Apply reviewed SEO source fixes")


def test_commit_uses_configured_identity_and_reuses_existing_branch(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "git_commit_name", "Searchlight")
    monkeypatch.setattr(settings, "git_commit_email", "searchlight@localhost")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True, text=True)
    (tmp_path / "index.html").write_text("<title>Site</title>", encoding="utf-8")
    first = source_code.commit_local_changes(tmp_path, "Apply reviewed SEO source fixes", "seo-fix", True)
    (tmp_path / "index.html").write_text("<title>Updated</title>", encoding="utf-8")
    second = source_code.commit_local_changes(tmp_path, "Apply reviewed SEO source fixes", "seo-fix", True)
    author = subprocess.run(["git", "-C", str(tmp_path), "log", "-1", "--format=%an %ae"],
                            capture_output=True, text=True, check=True)
    assert first["branch"] == "seo-fix"
    assert second["branch"] == "seo-fix"
    assert first["commit"] != second["commit"]
    assert author.stdout.strip() == "Searchlight searchlight@localhost"


def test_export_excludes_credentials_and_git_metadata(tmp_path):
    (tmp_path / "index.html").write_text("<title>Site</title>", encoding="utf-8")
    (tmp_path / ".env.production.local").write_text("TOKEN=private-token-value", encoding="utf-8")
    credential_value = "".join(("this-is-a-private-", "secret-value"))
    (tmp_path / "credentials.txt").write_text("api" + f"_key = '{credential_value}'", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("remote config", encoding="utf-8")
    output = tmp_path / "exports" / "source.zip"
    source_code.export_zip(tmp_path, output)
    with zipfile.ZipFile(output) as archive:
        names = archive.namelist()
    assert names == ["index.html"]


def test_export_excludes_json_and_code_secrets_and_writes_extractable_archive(tmp_path):
    (tmp_path / "index.html").write_text("<title>Fixed</title>", encoding="utf-8")
    api_secret = "".join(("this-is-a-private-", "secret-value"))
    token_secret = "".join(("another-private-", "token-value"))
    (tmp_path / "settings.json").write_text(json.dumps({"api" + "_key": api_secret}), encoding="utf-8")
    token_name = "API" + "_TOKEN"
    (tmp_path / "app.js").write_text(f"const {token_name} = {token_secret!r};", encoding="utf-8")
    (tmp_path / "service-account.json").write_text('{"private_key":"private"}', encoding="utf-8")
    output = tmp_path / "exports" / "fixed.zip"

    source_code.export_zip(tmp_path, output)

    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == ["index.html"]
        assert archive.read("index.html") == b"<title>Fixed</title>"


def test_atomic_text_write_replaces_full_source_file(tmp_path):
    target = tmp_path / "app" / "page.html"
    target.parent.mkdir()
    target.write_text("<title>Before</title>", encoding="utf-8")

    source_code.write_text_atomic(target, "<title>After</title>")

    assert target.read_text(encoding="utf-8") == "<title>After</title>"
    assert not list(target.parent.glob(".agentai-*.tmp"))


def test_sandbox_uses_only_known_project_commands(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"prebuild": "curl attacker", "build": "next build", "custom": "do-anything"},
    }), encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    _, commands = sandbox._commands(tmp_path, "Next.js")
    assert commands == [("npm run build", ["npm", "run", "build", "--if-present"])]
    assert all(label not in {"npm ci", "npm install"} for label, _command in commands)


def test_sandbox_copy_keeps_source_that_only_mentions_password_fields(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "copied"
    (source / "src").mkdir(parents=True)
    (source / "src" / "login.jsx").write_text("const form = { password: formData.password };\n", encoding="utf-8")
    (source / ".env").write_text("SECRET=value\n", encoding="utf-8")
    sandbox._copy_project(source, destination)
    assert (destination / "src" / "login.jsx").is_file()
    assert not (destination / ".env").exists()


def test_sandbox_installs_node_dependencies_when_missing(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": "next build", "lint": "eslint", "test": "react-scripts test"}}), encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    _, commands = sandbox._commands(tmp_path, "Next.js")
    assert commands[0] == ("npm ci", ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"])
    assert commands[1:] == [
        ("npm run lint", ["npm", "run", "lint", "--if-present"]),
        ("npm run build", ["npm", "run", "build", "--if-present"]),
        ("npm run test", ["npm", "run", "test", "--if-present", "--", "--watchAll=false"]),
    ]


def test_sandbox_container_has_restricted_runtime_flags(monkeypatch):
    monkeypatch.setattr(settings, "sandbox_network_enabled", False)
    monkeypatch.setattr(settings, "sandbox_cpu_limit", 1.5)
    monkeypatch.setattr(settings, "sandbox_memory_limit", "1024m")
    command = sandbox.container_create_args("docker", "test-container", "node:22-alpine", ["node", "--version"])
    assert command[command.index("--network") + 1] == "none"
    assert command[command.index("--user") + 1] == "65534:65534"
    assert command[command.index("--cpus") + 1] == "1.5"
    assert command[command.index("--memory") + 1] == "1024m"
    assert "--pids-limit" in command and "--read-only" in command and "--cap-drop" in command
    assert "--privileged" not in command and "/var/run/docker.sock" not in command


@pytest.mark.parametrize(("which", "run", "expected"), [
    (None, None, "cli_missing"),
    ("docker", SimpleNamespace(returncode=1, stderr="Cannot connect to daemon", stdout=""), "daemon_unavailable"),
    ("docker", SimpleNamespace(returncode=1, stderr="permission denied while connecting", stdout=""), "permission_denied"),
    ("docker", SimpleNamespace(returncode=0, stderr="", stdout="27.0"), "operational"),
])
def test_docker_status_reports_distinct_states(monkeypatch, which, run, expected):
    monkeypatch.setattr(sandbox.shutil, "which", lambda _name: which)
    if run is not None:
        monkeypatch.setattr(sandbox.subprocess, "run", lambda *args, **kwargs: run)
    assert sandbox.docker_status()["status"] == expected


def test_sandbox_timeout_fails_run_and_removes_container(tmp_path, monkeypatch):
    import app.services.sandbox as module

    (tmp_path / "main.py").write_text("print('safe')", encoding="utf-8")
    monkeypatch.setattr(settings, "sandbox_enabled", True)
    monkeypatch.setattr(settings, "sandbox_timeout_seconds", 15)
    monkeypatch.setattr(module.shutil, "which", lambda name: "docker")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[1:3] == ["start", "--attach"]:
            raise subprocess.TimeoutExpired(command, timeout=15)
        if command[1:2] == ["inspect"]:
            return SimpleNamespace(returncode=0, stdout="sandbox-volume\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    result = module.execute_sandbox(tmp_path, "Python")
    assert result["status"] == "failed"
    assert result["results"][0]["exit_code"] == 124
    assert "timed out" in result["results"][0]["output"].lower()
    assert any(command[1:4] == ["rm", "--force", "--volumes"] for command in calls)
