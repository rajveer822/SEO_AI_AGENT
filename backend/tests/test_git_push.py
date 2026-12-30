import subprocess
from pathlib import Path

import pytest

from app.services import source_code

MESSAGE = "Apply reviewed SEO source fixes"


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                            capture_output=True, text=True, check=True)
    return result.stdout.strip()


@pytest.fixture
def repos(tmp_path):
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare", "--initial-branch=main")
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "--initial-branch=main")
    (seed / "index.html").write_text("<h1>Site</h1>\n", encoding="utf-8")
    (seed / "about.html").write_text("<h1>About</h1>\n", encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-m", "Initial site")
    git(seed, "remote", "add", "origin", remote.as_uri())
    git(seed, "push", "origin", "main")
    git(seed, "switch", "-c", "feature")
    (seed / "feature.html").write_text("<h1>Feature</h1>\n", encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-m", "Add feature page")
    git(seed, "push", "origin", "feature")
    git(seed, "switch", "main")
    (seed / "about.html").write_text("<h1>About us</h1>\n", encoding="utf-8")
    git(seed, "commit", "-am", "Update about")
    git(seed, "push", "origin", "main")

    workspace = tmp_path / "workspace"
    subprocess.run(["git", "clone", "--depth", "1", "--single-branch", "--branch", "main", remote.as_uri(), str(workspace)],
                   capture_output=True, text=True, check=True)
    git(workspace, "switch", "--create", "ai-seo-fix/site")
    return remote, seed, workspace


def test_lists_all_remote_branches_and_current_branch(repos):
    remote, _seed, workspace = repos
    options = source_code.github_push_options(workspace, remote.as_uri(), "main")
    assert options["branches"] == ["feature", "main"]
    assert options["current_branch"] == "ai-seo-fix/site"


def test_create_new_branch_and_refuse_duplicate(repos):
    remote, _seed, workspace = repos
    (workspace / "index.html").write_text("<h1>Fixed</h1>\n", encoding="utf-8")
    result = source_code.push_workspace_to_branch(workspace, remote.as_uri(), "main", "seo/new", "new", MESSAGE)
    assert result["strategy"] == "created" and result["committed"]
    assert git(remote, "show", "seo/new:index.html") == "<h1>Fixed</h1>"
    assert git(workspace, "branch", "--show-current") == "ai-seo-fix/site"
    assert git(workspace, "status", "--porcelain") == ""
    with pytest.raises(ValueError, match="already exists"):
        source_code.push_workspace_to_branch(workspace, remote.as_uri(), "main", "seo/new", "new", MESSAGE)


def test_push_to_existing_base_branch_fast_forwards(repos):
    remote, _seed, workspace = repos
    (workspace / "index.html").write_text("<h1>Fixed</h1>\n", encoding="utf-8")
    result = source_code.push_workspace_to_branch(workspace, remote.as_uri(), "main", "main", "existing", MESSAGE)
    assert result["strategy"] == "fast_forward"
    assert git(remote, "show", "main:index.html") == "<h1>Fixed</h1>"
    with pytest.raises(ValueError, match="already contains"):
        source_code.push_workspace_to_branch(workspace, remote.as_uri(), "main", "main", "existing", MESSAGE)


def test_push_to_diverged_branch_merges_without_changing_workspace(repos):
    remote, _seed, workspace = repos
    before = git(remote, "rev-parse", "feature")
    (workspace / "index.html").write_text("<h1>Fixed</h1>\n", encoding="utf-8")
    result = source_code.push_workspace_to_branch(workspace, remote.as_uri(), "main", "feature", "existing", MESSAGE)
    assert result["strategy"] == "merged"
    assert git(remote, "show", "feature:index.html") == "<h1>Fixed</h1>"
    assert git(remote, "show", "feature:feature.html") == "<h1>Feature</h1>"
    git(remote, "merge-base", "--is-ancestor", before, "feature")
    assert not (workspace / "feature.html").exists()
    assert git(workspace, "branch", "--show-current") == "ai-seo-fix/site"


def test_conflict_keeps_remote_and_uncommitted_changes(repos):
    remote, seed, workspace = repos
    git(seed, "switch", "feature")
    (seed / "index.html").write_text("<h1>Remote</h1>\n", encoding="utf-8")
    git(seed, "commit", "-am", "Remote edit")
    git(seed, "push", "origin", "feature")
    before = git(remote, "rev-parse", "feature")
    (workspace / "index.html").write_text("<h1>Local</h1>\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Merge conflict"):
        source_code.push_workspace_to_branch(workspace, remote.as_uri(), "main", "feature", "existing", MESSAGE)
    assert git(remote, "rev-parse", "feature") == before
    assert "index.html" in git(workspace, "status", "--porcelain")
    assert (workspace / "index.html").read_text(encoding="utf-8") == "<h1>Local</h1>\n"


def test_failed_commit_does_not_create_local_branch(repos):
    _remote, _seed, workspace = repos
    with pytest.raises(ValueError, match="no local changes"):
        source_code.commit_local_changes(workspace, MESSAGE, "unused-branch", True)
    assert git(workspace, "branch", "--show-current") == "ai-seo-fix/site"
