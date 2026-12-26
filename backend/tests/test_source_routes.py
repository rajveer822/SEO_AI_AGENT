from types import SimpleNamespace

import pytest
import httpx
from beanie.odm.fields import ExpressionField
from bson import ObjectId
from fastapi import HTTPException

from app.api import source_routes
from app.main import app


@pytest.fixture(autouse=True)
def add_query_fields_for_uninitialized_beanie_models(monkeypatch):
    for model, fields in (
        (source_routes.FixSuggestion, ("job_id", "status")),
        (source_routes.CodeSnapshot, ("job_id", "suggestion_id")),
        (source_routes.FileChange, ("suggestion_id",)),
    ):
        for field in fields:
            monkeypatch.setattr(model, field, ExpressionField(field), raising=False)


class FakeQuery:
    def __init__(self, items):
        self.items = items

    def sort(self, *_args):
        return self

    async def to_list(self):
        return self.items

    async def count(self):
        return len(self.items)


class FakeDocument(SimpleNamespace):
    async def save(self):
        return self


class FakeHistory:
    events = []

    def __init__(self, **values):
        self.values = values

    async def insert(self):
        self.events.append(self.values)


async def return_value(value):
    return value


@pytest.mark.asyncio
async def test_medium_risk_fix_requires_explicit_approval(monkeypatch):
    suggestion = FakeDocument(id=ObjectId(), risk="medium", status="suggested")
    monkeypatch.setattr(source_routes, "require_fix", lambda _job_id: return_value(
        FakeDocument(project_id="project", workspace_id="workspace")))
    monkeypatch.setattr(source_routes.FixSuggestion, "find", lambda *_args: FakeQuery([suggestion]))

    with pytest.raises(HTTPException) as error:
        await source_routes.approve_fixes(
            "job", source_routes.ApprovePayload(suggestion_ids=[str(suggestion.id)]))

    assert error.value.status_code == 409
    assert suggestion.status == "suggested"


@pytest.mark.asyncio
async def test_low_risk_batch_approval_records_history(monkeypatch):
    suggestions = [FakeDocument(id=ObjectId(), risk="low", status="suggested") for _ in range(2)]
    monkeypatch.setattr(source_routes, "require_fix", lambda _job_id: return_value(
        FakeDocument(project_id="project", workspace_id="workspace")))
    monkeypatch.setattr(source_routes.FixSuggestion, "find", lambda *_args: FakeQuery(suggestions))
    FakeHistory.events = []
    monkeypatch.setattr(source_routes, "FixHistory", FakeHistory)

    result = await source_routes.approve_fixes("job", source_routes.ApprovePayload(approve_low_risk=True))

    assert set(result["approved"]) == {str(item.id) for item in suggestions}
    assert all(item.status == "approved" for item in suggestions)
    assert FakeHistory.events[0]["event"] == "suggestions_approved"


@pytest.mark.asyncio
async def test_low_risk_batch_without_pending_suggestions_is_a_successful_noop(monkeypatch):
    monkeypatch.setattr(source_routes, "require_fix", lambda _job_id: return_value(
        FakeDocument(project_id="project", workspace_id="workspace")))
    monkeypatch.setattr(source_routes.FixSuggestion, "find", lambda *_args: FakeQuery([]))
    FakeHistory.events = []
    monkeypatch.setattr(source_routes, "FixHistory", FakeHistory)

    result = await source_routes.approve_fixes("job", source_routes.ApprovePayload(approve_low_risk=True))

    assert result == {"approved": [], "skipped": 0}
    assert FakeHistory.events == []


@pytest.mark.asyncio
async def test_approval_is_idempotent_for_already_approved_suggestion(monkeypatch):
    suggestion = FakeDocument(id=ObjectId(), risk="low", status="approved")
    monkeypatch.setattr(source_routes, "require_fix", lambda _job_id: return_value(
        FakeDocument(project_id="project", workspace_id="workspace")))
    monkeypatch.setattr(source_routes.FixSuggestion, "find", lambda *_args: FakeQuery([suggestion]))
    FakeHistory.events = []
    monkeypatch.setattr(source_routes, "FixHistory", FakeHistory)

    result = await source_routes.approve_fixes(
        "job", source_routes.ApprovePayload(suggestion_ids=[str(suggestion.id)]))

    assert result == {"approved": [str(suggestion.id)], "skipped": 0}
    assert suggestion.status == "approved"
    assert FakeHistory.events == []


@pytest.mark.asyncio
async def test_diff_preview_contains_before_after_and_unified_diff(tmp_path, monkeypatch):
    path = tmp_path / "index.html"
    path.write_text("<title>Old title</title>", encoding="utf-8")
    suggestion = FakeDocument(id=ObjectId(), job_id="job", issue_id="issue", file_path="index.html",
                              change_type="replace", old_text="<title>Old title</title>",
                              new_text="<title>New title</title>", explanation="Use a descriptive title",
                              risk="low", status="suggested", created_at=source_routes.now())
    monkeypatch.setattr(source_routes, "require_fix", lambda _job_id: return_value(
        FakeDocument(job_id="job", workspace_id="workspace")))
    monkeypatch.setattr(source_routes, "require_workspace", lambda _workspace: return_value(
        FakeDocument(root_path=str(tmp_path))))
    monkeypatch.setattr(source_routes.FixSuggestion, "find", lambda *_args: FakeQuery([suggestion]))
    monkeypatch.setattr(source_routes.CodeSnapshot, "find_one", lambda *_args: return_value(None))
    monkeypatch.setattr(source_routes.CodeSnapshot, "find", lambda *_args: FakeQuery([]))

    result = await source_routes.get_fix_diff("job")

    diff = result["diffs"][0]
    assert diff["original_file"] == "<title>Old title</title>"
    assert diff["modified_file"] == "<title>New title</title>"
    assert "-<title>Old title</title>" in diff["diff"]
    assert "+<title>New title</title>" in diff["diff"]


@pytest.mark.asyncio
async def test_rollback_restores_saved_original_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "index.html"
    path.write_text("<title>New title</title>", encoding="utf-8")
    snapshot = FakeDocument(suggestion_id="suggestion", file_path="index.html",
                            original_content="<title>Old title</title>", modified_content="<title>New title</title>")
    job = FakeDocument(project_id="project", workspace_id="workspace", status="completed")
    change = FakeDocument(status="applied")
    suggestion = FakeDocument(status="applied")
    monkeypatch.setattr(source_routes, "require_fix", lambda _job_id: return_value(job))
    workspace = FakeDocument(root_path=str(tmp_path), export_path="previous.zip", export_info={"status": "ready"})
    monkeypatch.setattr(source_routes, "require_workspace", lambda _workspace: return_value(workspace))
    monkeypatch.setattr(source_routes.CodeSnapshot, "find", lambda *_args: FakeQuery([snapshot]))
    monkeypatch.setattr(source_routes.FileChange, "find_one", lambda *_args: return_value(change))
    monkeypatch.setattr(source_routes.FixSuggestion, "get", lambda *_args: return_value(suggestion))
    FakeHistory.events = []
    monkeypatch.setattr(source_routes, "FixHistory", FakeHistory)

    result = await source_routes.rollback_fixes("job")

    assert result == {"rolled_back": ["suggestion"]}
    assert path.read_text(encoding="utf-8") == "<title>Old title</title>"
    assert change.status == "rolled_back"
    assert suggestion.status == "rolled_back"
    assert job.status == "rolled_back"
    assert workspace.export_path is None
    assert workspace.export_info["status"] == "not_started"
    assert FakeHistory.events[0]["event"] == "rollback"


def test_fix_summary_marks_applied_but_still_detected_issue_unresolved_and_renders_pdf():
    workspace = FakeDocument(id="workspace", project_id="project", source_type="zip", original_name="site.zip",
                            repository_url="", project_type="HTML/CSS/JavaScript", local_branch="",
                            created_at=source_routes.now(), export_info={})
    job = FakeDocument(job_id="job", status="completed", error=None, provider="gemini", model="test",
                       created_at=source_routes.now(), updated_at=source_routes.now(), test_results=[])
    issue = {"id": "issue", "rule": "missing_title", "title": "Missing page title", "file_path": "index.html",
             "line": 1, "severity": "High", "evidence": "No title element found.", "recommendation": "Add a title."}
    suggestion = {"id": "suggestion", "issue_id": "issue", "status": "applied", "explanation": "Added a title."}
    change = FakeDocument(file_path="index.html", original_content="<head></head>", modified_content="<title>Site</title>",
                          status="applied", suggestion_id="suggestion")
    summary = source_routes.build_fix_summary(
        workspace, "Example project", job,
        {"summary": {"files_inspected": 1}, "analyzed_at": source_routes.now().isoformat(), "issues": [issue], "audit_issues": []},
        {("missing_title", "index.html")}, [suggestion], [change],
        {"status": "not_started", "run_id": None, "exit_code": None, "duration_seconds": None,
         "error": None, "commands": [], "output": ""}, False, None,
    )

    assert summary["issues"][0]["status"] == "unresolved"
    assert summary["counts"]["applied_fixes"] == 1
    assert summary["counts"]["remaining_unresolved"] == 1
    assert summary["final_status"] == "partial_success"
    assert source_routes.render_fix_report_pdf(summary).startswith(b"%PDF-")


def test_empty_fix_summary_still_generates_pdf():
    workspace = FakeDocument(id="workspace", project_id="project", source_type="zip", original_name="empty.zip",
                            repository_url="", project_type="unknown", local_branch="",
                            created_at=source_routes.now(), export_info={})
    summary = source_routes.build_fix_summary(
        workspace, "Example project", None, {}, set(), [], [],
        {"status": "not_started", "run_id": None, "exit_code": None, "duration_seconds": None,
         "error": None, "commands": [], "output": ""}, False, None,
    )
    assert summary["counts"]["total_issues"] == 0
    assert source_routes.render_fix_report_pdf(summary).startswith(b"%PDF-")


@pytest.mark.asyncio
async def test_pdf_report_endpoint_returns_downloadable_pdf(monkeypatch):
    summary = {"workspace": {"project_name": "Example", "name": "empty.zip", "created_at": source_routes.now()},
               "analysis": {"completed_at": None},
               "job": {"job_id": None},
               "counts": {"total_issues": 0, "successfully_fixed": 0, "applied_fixes": 0,
                          "failed_fixes": 0, "skipped_fixes": 0, "remaining_unresolved": 0, "files_modified": 0},
               "final_status": "not_started", "issues": [], "changes": [], "warnings": [],
               "verification": {"status": "not_started", "results": []}}

    async def fake_summary(_workspace_id, _job_id=None):
        return summary

    monkeypatch.setattr(source_routes, "source_fix_summary", fake_summary)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.get("/api/source/workspace/report.pdf")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.headers["content-disposition"].endswith('filename="source-fix-report-workspac.pdf"')
    assert response.content.startswith(b"%PDF-")


@pytest.mark.asyncio
async def test_fixed_zip_download_serves_ready_export_and_rejects_processing_export(tmp_path, monkeypatch):
    archive = tmp_path / "fixed-source.zip"
    archive.write_bytes(b"fixed-zip-data")
    workspace = FakeDocument(workspace_key="a" * 32, export_path=str(archive),
                             export_info={"status": "ready"})
    monkeypatch.setattr(source_routes, "require_workspace", lambda _workspace_id: return_value(workspace))
    monkeypatch.setattr(source_routes.source_code, "root_path_for", lambda _workspace_key: tmp_path)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        ready = await client.get("/api/source/workspace/download")
        workspace.export_info = {"status": "processing"}
        processing = await client.get("/api/source/workspace/download")

    assert ready.status_code == 200
    assert ready.headers["content-type"].startswith("application/zip")
    assert ready.headers["content-disposition"].endswith('filename="aaaaaaaa-modified-source.zip"')
    assert ready.content == b"fixed-zip-data"
    assert processing.status_code == 404
