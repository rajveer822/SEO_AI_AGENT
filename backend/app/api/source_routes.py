from __future__ import annotations

import asyncio
import difflib
import io
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape

from bson import ObjectId
from app.agents.ai import redact_sensitive
from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.config import settings
from app.models.documents import (AgentTask, CodeSnapshot, FileChange, FixHistory, FixJob,
                                  FixSuggestion, GithubRepository, Project, SandboxRun, SourceFile, SourceWorkspace,
                                  VerificationRun)
from app.services import native_verification, source_code
from app.tasks.source_jobs import (analyze_source_job, apply_source_fixes_job, clone_source_job,
                                   dispatch_sandbox_job, export_source_job, extract_source_job,
                                   generate_source_fixes_job, verify_source_job)
from app.utils.urls import validate_public_destination

router = APIRouter(prefix="/api")


class RepositoryPayload(BaseModel):
    project_id: str
    repository_url: str
    branch: str = Field(min_length=1, max_length=180)


class BranchPayload(BaseModel):
    branch_name: str | None = Field(default=None, max_length=180)


class GenerateFixPayload(BaseModel):
    issue_ids: list[str] = Field(default_factory=list, max_length=50)


class RegeneratePayload(BaseModel):
    issue_id: str = Field(min_length=1, max_length=200)


class ApprovePayload(BaseModel):
    suggestion_ids: list[str] = Field(default_factory=list, max_length=100)
    approve_low_risk: bool = False
    approve_risky: bool = False


class RejectPayload(BaseModel):
    suggestion_ids: list[str] = Field(default_factory=list, max_length=100)


class RollbackPayload(BaseModel):
    suggestion_ids: list[str] = Field(default_factory=list, max_length=100)


class ApplyAllPayload(BaseModel):
    confirm: bool = False
    approve_risky: bool = False


class VerifyPayload(BaseModel):
    run_docker: bool = False


class GitCommitPayload(BaseModel):
    message: str = Field(min_length=8, max_length=180)
    create_branch: bool = True
    branch_name: str | None = Field(default=None, max_length=180)
    push: bool = False
    confirm: bool = False


class GitPushPayload(BaseModel):
    mode: Literal["existing", "new"]
    branch_name: str = Field(min_length=1, max_length=255)
    message: str = Field(default="Apply reviewed SEO source fixes", min_length=8, max_length=180)
    confirm: bool = False


def now() -> datetime:
    return datetime.now(timezone.utc)


async def require_project(project_id: str) -> Project:
    if not ObjectId.is_valid(project_id):
        raise HTTPException(404, "Project not found")
    project = await Project.get(project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return project


async def require_workspace(workspace_id: str) -> SourceWorkspace:
    if not ObjectId.is_valid(workspace_id):
        raise HTTPException(404, "Source workspace not found")
    workspace = await SourceWorkspace.get(workspace_id)
    if not workspace:
        raise HTTPException(404, "Source workspace not found")
    await require_project(workspace.project_id)
    return workspace


async def require_fix(job_id: str) -> FixJob:
    job = await FixJob.find_one(FixJob.job_id == job_id)
    if not job:
        raise HTTPException(404, "Fix job not found")
    await require_project(job.project_id)
    return job


async def create_task(project_id: str, task_type: str) -> AgentTask:
    task = AgentTask(task_id=str(uuid.uuid4()), project_id=project_id, task_type=task_type)
    await task.insert()
    return task


async def enqueue_source_task(task: AgentTask, job: Any, args: list[Any]) -> None:
    try:
        await asyncio.wait_for(asyncio.to_thread(job.apply_async, args=args, task_id=task.task_id), timeout=10)
    except Exception as exc:
        task.status, task.progress = "failed", 0
        task.message, task.error = "Task queue unavailable", "Redis or the Celery broker could not accept this task."
        task.updated_at = now()
        await task.save()
        raise HTTPException(503, task.error) from exc


def task_out(task: AgentTask) -> dict[str, Any]:
    return {"task_id": task.task_id, "project_id": task.project_id, "task_type": task.task_type,
            "status": task.status, "progress": task.progress, "message": task.message,
            "result_id": task.result_id, "error": task.error, "created_at": task.created_at,
            "updated_at": task.updated_at}


def workspace_out(item: SourceWorkspace) -> dict[str, Any]:
    export_ready = bool(item.export_info.get("status", "ready") == "ready" and item.export_path and Path(item.export_path).is_file())
    return {"id": str(item.id), "project_id": item.project_id, "source_type": item.source_type,
            "status": item.status, "original_name": item.original_name, "repository_url": item.repository_url,
            "repository_id": item.repository_id, "base_branch": item.base_branch, "local_branch": item.local_branch,
            "current_branch": (source_code.checked_out_branch(Path(item.root_path)) or item.local_branch) if item.source_type == "github" else item.local_branch,
            "project_type": item.project_type, "framework": item.framework, "language": item.language,
            "file_count": item.file_count, "task_id": item.task_id, "analysis": item.analysis,
            "export_info": item.export_info, "export_status": "ready" if export_ready else item.export_info.get("status", "not_started"),
            "error": item.error, "created_at": item.created_at,
            "updated_at": item.updated_at}


def suggestion_out(item: FixSuggestion) -> dict[str, Any]:
    before = item.old_text if item.change_type == "replace" else ""
    after = item.new_text
    diff = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                         fromfile=f"a/{item.file_path}", tofile=f"b/{item.file_path}"))
    return {"id": str(item.id), "job_id": item.job_id, "issue_id": item.issue_id, "file_path": item.file_path,
            "change_type": item.change_type, "old_text": item.old_text, "new_text": item.new_text,
            "diff": diff[:30000], "explanation": item.explanation, "risk": item.risk,
            "status": item.status, "created_at": item.created_at}


async def suggestions_review_out(items: list[FixSuggestion], workspace: SourceWorkspace) -> list[dict[str, Any]]:
    if not items:
        return []
    suggestion_ids = [str(item.id) for item in items]
    snapshots = await CodeSnapshot.find({"suggestion_id": {"$in": suggestion_ids}}).to_list()
    snapshots_by_id = {item.suggestion_id: item for item in snapshots}
    output = []
    for item in items:
        snapshot = snapshots_by_id.get(str(item.id))
        before = snapshot.original_content if snapshot else ""
        after = snapshot.modified_content if snapshot else ""
        if not snapshot:
            try:
                target = source_code.safe_join(Path(workspace.root_path), item.file_path)
                if item.change_type == "create":
                    after = item.new_text
                elif target.is_file() and not target.is_symlink():
                    before = target.read_text(encoding="utf-8")
                    after = before.replace(item.old_text, item.new_text, 1) if before.count(item.old_text) == 1 else before
            except (OSError, UnicodeDecodeError, ValueError):
                before, after = item.old_text, item.new_text
        output.append({**suggestion_out(item), "original_file": before[:40000], "modified_file": after[:40000],
                       "preview_truncated": len(before) > 40000 or len(after) > 40000})
    return output


def build_fix_summary(workspace: SourceWorkspace, project_name: str, job: FixJob | None,
                      analysis: dict[str, Any], current_issue_keys: set[tuple[str, str]],
                      suggestions: list[dict[str, Any]], changes: list[FileChange], verification: dict[str, Any],
                      export_ready: bool, export_file_name: str | None) -> dict[str, Any]:
    original_issues = analysis.get("issues", []) + analysis.get("audit_issues", [])
    suggestions_by_issue: dict[str, list[dict[str, Any]]] = {}
    for suggestion in suggestions:
        suggestions_by_issue.setdefault(suggestion["issue_id"], []).append(suggestion)

    issue_results = []
    for issue in original_issues:
        issue_suggestions = suggestions_by_issue.get(issue.get("id", ""), [])
        path = issue.get("file_path") or ""
        resolved = bool(path and (issue.get("rule", ""), path) not in current_issue_keys)
        states = [item["status"] for item in issue_suggestions]
        if resolved:
            status = "fixed"
        elif "failed" in states:
            status = "failed"
        elif states and all(value == "rejected" for value in states):
            status = "skipped"
        elif any(value in {"suggested", "approved"} for value in states):
            status = "pending"
        else:
            status = "unresolved"
        issue_results.append({
            "id": issue.get("id", ""), "rule": issue.get("rule", ""),
            "title": issue.get("title", "SEO issue"),
            "description": redact_sensitive(issue.get("description") or issue.get("evidence", "")),
            "evidence": redact_sensitive(issue.get("evidence", "")),
            "recommendation": redact_sensitive(issue.get("recommendation", "")),
            "severity": issue.get("severity", "Informational"), "file_path": issue.get("file_path"),
            "line": issue.get("line"), "affected_url": issue.get("affected_url", ""),
            "status": status, "resolved": resolved, "suggestions": issue_suggestions,
            "change_description": "; ".join(dict.fromkeys(item.get("explanation", "") for item in issue_suggestions if item.get("explanation"))),
        })

    applied = sum(item["status"] == "applied" for item in suggestions)
    failed = sum(item["status"] == "failed" for item in suggestions)
    skipped = sum(item["status"] == "rejected" for item in suggestions)
    pending = sum(item["status"] in {"suggested", "approved"} for item in suggestions)
    unresolved = sum(not item["resolved"] for item in issue_results)
    fixed_issues = sum(item["resolved"] for item in issue_results)
    modified_files = sorted({item.file_path for item in changes if item.status == "applied"})
    job_status = job.status if job else "not_started"
    if not job:
        final_status = "no_fixes_needed" if analysis and not original_issues else "not_started"
    elif job_status in {"generating", "applying", "testing"}:
        final_status = "in_progress"
    elif job_status == "awaiting_approval":
        final_status = "pending_approval"
    elif job_status == "rolled_back":
        final_status = "rolled_back"
    elif job_status == "failed":
        final_status = "partial_success" if applied or fixed_issues else "failed"
    elif job_status == "completed":
        final_status = "completed" if not (failed or skipped or pending or unresolved or verification.get("status") in {"failed", "partial", "not_run"}) else "partial_success"
    elif job_status == "rejected":
        final_status = "partial_success" if skipped else "failed"
    else:
        final_status = "in_progress"

    warnings = []
    job_error = job.error if job and job.error and job.error != "One or more sandbox checks failed" else None
    if job_error:
        warnings.append(job_error)
    if skipped:
        warnings.append(f"{skipped} suggested fix(es) were rejected and skipped.")
    if unresolved:
        warnings.append(f"{unresolved} detected issue(s) remain unresolved or could not be verified against source checks.")
    if verification.get("status") == "failed":
        warnings.append(verification.get("error") or "Final verification failed.")
    elif verification.get("status") in {"partial", "not_run"}:
        warnings.append("Final verification has not passed on the current files.")
    if analysis.get("summary", {}).get("unsupported"):
        warnings.append("Project type is unsupported by the automated source checks.")

    return {
        "workspace": {"id": str(workspace.id), "project_id": workspace.project_id, "project_name": project_name,
                      "name": workspace.original_name or workspace.repository_url or str(workspace.id),
                      "source_type": workspace.source_type, "project_type": workspace.project_type,
                      "branch": workspace.local_branch, "created_at": workspace.created_at},
        "analysis": {"status": "completed" if analysis.get("analyzed_at") else "not_started",
                     "completed_at": analysis.get("analyzed_at"), "files_inspected": analysis.get("summary", {}).get("files_inspected", 0)},
        "job": {"job_id": job.job_id if job else None, "status": job_status,
                "error": redact_sensitive(job_error) if job_error else None,
                "provider": job.provider if job else "", "model": job.model if job else "",
                "created_at": job.created_at if job else None, "updated_at": job.updated_at if job else None,
                "test_results": job.test_results if job else []},
        "counts": {"total_issues": len(issue_results), "successfully_fixed": fixed_issues,
                   "applied_fixes": applied, "failed_fixes": failed, "skipped_fixes": skipped,
                   "pending_fixes": pending, "remaining_unresolved": unresolved, "files_modified": len(modified_files)},
        "issues": issue_results,
        "changes": [{"file_path": item.file_path, "original_file": redact_sensitive(item.original_content),
                     "modified_file": redact_sensitive(item.modified_content), "status": item.status,
                     "suggestion_id": item.suggestion_id,
                     "diff": redact_sensitive("".join(difflib.unified_diff(item.original_content.splitlines(True),
                                                                         item.modified_content.splitlines(True),
                                                                         fromfile=f"a/{item.file_path}", tofile=f"b/{item.file_path}")))[:30000],
                     "change_description": next((suggestion.get("explanation", "") for suggestion in suggestions
                                                  if suggestion.get("id") == item.suggestion_id), "")}
                    for item in changes],
        "modified_files": modified_files,
        "verification": verification,
        "export": {"status": "ready" if export_ready else workspace.export_info.get("status", "not_started"),
                   "file_name": export_file_name, "info": workspace.export_info},
        "final_status": final_status, "warnings": warnings,
    }


def _report_paragraph(value: Any, style: ParagraphStyle) -> Paragraph:
    safe = escape(str(value or "")).replace("\n", "<br/>")
    return Paragraph(safe, style)


def render_fix_report_pdf(summary: dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=0.55 * inch, leftMargin=0.55 * inch,
                                 topMargin=0.55 * inch, bottomMargin=0.55 * inch, title="Source Fix Report")
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="ReportSmall", parent=styles["BodyText"], fontSize=8, leading=10, alignment=TA_LEFT))
    story = [Paragraph("Source Code Fix Report", styles["Title"]), Spacer(1, 8)]
    workspace, counts, job = summary["workspace"], summary["counts"], summary["job"]
    info_rows = [["Project", workspace["project_name"]], ["Workspace", workspace["name"]],
                 ["Analysis completed", summary["analysis"]["completed_at"] or "Not completed"],
                 ["Fix job", job["job_id"] or "None"], ["Final status", summary["final_status"].replace("_", " ").title()]]
    table = Table([[ _report_paragraph(label, styles["ReportSmall"]), _report_paragraph(value, styles["ReportSmall"])] for label, value in info_rows],
                  colWidths=[1.45 * inch, 5.45 * inch])
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1eefb")),
                               ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#dedbe7")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 6),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 5),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story.extend([table, Spacer(1, 12), Paragraph("Results", styles["Heading2"])])
    for label, key in (("Total issues detected", "total_issues"), ("Successfully fixed", "successfully_fixed"),
                       ("Applied fixes", "applied_fixes"), ("Failed fixes", "failed_fixes"),
                       ("Skipped fixes", "skipped_fixes"), ("Remaining unresolved", "remaining_unresolved"),
                       ("Files modified", "files_modified")):
        story.append(_report_paragraph(f"{label}: {counts[key]}", styles["BodyText"]))
    story.append(Spacer(1, 10))
    story.append(Paragraph("Original issues and fix status", styles["Heading2"]))
    if summary["issues"]:
        rows = [["Issue", "Severity", "File", "Status"]]
        for item in summary["issues"][:200]:
            rows.append([_report_paragraph(item["title"], styles["ReportSmall"]),
                         _report_paragraph(item["severity"], styles["ReportSmall"]),
                         _report_paragraph(item["file_path"] or item["affected_url"] or "No matching source file", styles["ReportSmall"]),
                         _report_paragraph(item["status"].title(), styles["ReportSmall"])])
        table = Table(rows, repeatRows=1, colWidths=[2.35 * inch, 0.75 * inch, 2.75 * inch, 0.6 * inch])
        table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#302b46")),
                                   ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#e0e2e7")),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 5),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 5), ("TOPPADDING", (0, 0), (-1, -1), 4),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        story.extend([table, Spacer(1, 8)])
        for item in summary["issues"][:200]:
            story.append(_report_paragraph(f"{item['title']} — {item['status'].title()}", styles["Heading3"]))
            story.append(_report_paragraph(item.get("description") or item.get("evidence") or "No further description was recorded.", styles["ReportSmall"]))
            if item.get("change_description"):
                story.append(_report_paragraph("Change: " + item["change_description"], styles["ReportSmall"]))
            story.append(Spacer(1, 4))
    else:
        story.append(_report_paragraph("No issues were recorded for this workspace.", styles["BodyText"]))
    story.append(Paragraph("File changes", styles["Heading2"]))
    if summary["changes"]:
        for item in summary["changes"]:
            story.append(_report_paragraph(f"{item['file_path']} ({item['status']})", styles["Heading3"]))
            matching = [issue for issue in summary["issues"] if any(
                suggestion.get("id") == item["suggestion_id"] for suggestion in issue["suggestions"])]
            if matching:
                story.append(_report_paragraph(matching[0].get("change_description") or "Source change recorded.", styles["ReportSmall"]))
    else:
        story.append(_report_paragraph("No source changes were applied.", styles["BodyText"]))
    story.append(Paragraph("Final verification", styles["Heading2"]))
    story.append(_report_paragraph("Status: " + str(summary["verification"]["status"]).replace("_", " ").title(), styles["BodyText"]))
    for result in summary["verification"].get("results", [])[:100]:
        result_status = "Not run" if result.get("exit_code") is None else "Passed" if result.get("exit_code") == 0 else f"Failed (exit {result.get('exit_code')})"
        story.append(_report_paragraph(f"{result.get('command', 'Check')}: {result_status}; {result.get('duration_seconds', 0)}s", styles["ReportSmall"]))
    if summary["warnings"]:
        story.append(Paragraph("Warnings and remaining work", styles["Heading2"]))
        story.extend(_report_paragraph(f"• {warning}", styles["ReportSmall"]) for warning in summary["warnings"])
    document.build(story)
    return buffer.getvalue()


@router.post("/source/upload", status_code=202)
async def upload_source(project_id: str = Form(...), file: UploadFile = File(...)):
    project = await require_project(project_id)
    filename = (file.filename or "").replace("\\", "/").split("/")[-1]
    if not filename.lower().endswith(".zip"):
        raise HTTPException(415, "Upload a ZIP archive")
    limit = max(1, settings.max_upload_size_mb) * 1024 * 1024
    key = uuid.uuid4().hex
    root = source_code.root_path_for(key)
    root.mkdir(parents=True, exist_ok=False)
    destination = root / "upload.zip"
    size = 0
    workspace = None
    task = None
    try:
        with destination.open("xb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"ZIP exceeds the {settings.max_upload_size_mb} MB upload limit")
                output.write(chunk)
        with destination.open("rb") as upload:
            if upload.read(4)[:2] != b"PK":
                raise HTTPException(415, "File contents do not look like a ZIP archive")
        workspace = SourceWorkspace(project_id=str(project.id), source_type="zip", status="extracting",
                                    workspace_key=key, root_path=str(root), original_name=filename)
        await workspace.insert()
        task = await create_task(project_id, "source_extract")
        workspace.task_id = task.task_id
        await workspace.save()
        await enqueue_source_task(task, extract_source_job, [str(workspace.id), task.task_id, project_id])
        return {"workspace": workspace_out(workspace), "task": task_out(task)}
    except HTTPException:
        if workspace:
            await workspace.delete()
        if task:
            await task.delete()
        shutil.rmtree(root, ignore_errors=True)
        raise
    except Exception as exc:
        if workspace:
            await workspace.delete()
        if task:
            await task.delete()
        shutil.rmtree(root, ignore_errors=True)
        raise HTTPException(500, "Could not save ZIP upload") from exc
    finally:
        await file.close()


@router.get("/source/{workspace_id}")
async def get_workspace(workspace_id: str):
    return workspace_out(await require_workspace(workspace_id))


@router.get("/projects/{project_id}/source-workspaces")
async def list_source_workspaces(project_id: str, limit: int = Query(20, ge=1, le=100)):
    await require_project(project_id)
    items = await SourceWorkspace.find(SourceWorkspace.project_id == project_id).sort("-created_at").limit(limit).to_list()
    return {"items": [workspace_out(item) for item in items]}


@router.get("/source/{workspace_id}/files")
async def get_workspace_files(workspace_id: str, limit: int = Query(500, ge=1, le=2000), offset: int = Query(0, ge=0)):
    workspace = await require_workspace(workspace_id)
    query = SourceFile.find(SourceFile.workspace_id == str(workspace.id))
    total = await query.count()
    items = await query.sort("path").skip(offset).limit(limit).to_list()
    return {"items": [{"id": str(item.id), "path": item.path, "size": item.size, "sha256": item.sha256,
                       "language": item.language} for item in items], "total": total}


@router.post("/github/repositories/validate")
async def validate_repository(payload: RepositoryPayload):
    await require_project(payload.project_id)
    try:
        details = await asyncio.to_thread(source_code.inspect_github_repository, payload.repository_url)
        await asyncio.to_thread(validate_public_destination, details["clone_url"])
        return {"owner": details["owner"], "name": details["name"], "repository_url": details["clone_url"],
                "branches": details["branches"]}
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(422, "Could not validate the GitHub repository") from exc


@router.post("/github/repositories/clone", status_code=202)
async def clone_repository(payload: RepositoryPayload):
    project = await require_project(payload.project_id)
    try:
        details = await asyncio.to_thread(source_code.inspect_github_repository, payload.repository_url)
        await asyncio.to_thread(validate_public_destination, details["clone_url"])
        branch = source_code.validate_branch_name(payload.branch)
        if branch not in details["branches"]:
            raise ValueError("Selected branch was not found in the repository")
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    key = uuid.uuid4().hex
    root = source_code.root_path_for(key)
    workspace = SourceWorkspace(project_id=str(project.id), source_type="github", status="cloning",
                                workspace_key=key, root_path=str(root), repository_url=details["clone_url"],
                                base_branch=branch)
    await workspace.insert()
    repository = GithubRepository(project_id=str(project.id), workspace_id=str(workspace.id),
                                  repository_url=details["clone_url"], owner=details["owner"], name=details["name"],
                                  base_branch=branch, local_branch="pending")
    await repository.insert()
    workspace.repository_id = str(repository.id)
    task = await create_task(str(project.id), "github_clone")
    workspace.task_id = task.task_id
    await workspace.save()
    try:
        await enqueue_source_task(task, clone_source_job, [str(workspace.id), str(repository.id), task.task_id, str(project.id), branch])
    except HTTPException:
        workspace.status, workspace.error, workspace.updated_at = "failed", "Task queue unavailable", now()
        await workspace.save()
        raise
    return {"workspace": workspace_out(workspace), "repository_id": str(repository.id), "task": task_out(task)}


@router.get("/github/repositories")
async def list_repositories(project_id: str):
    await require_project(project_id)
    items = await GithubRepository.find(GithubRepository.project_id == project_id).sort("-created_at").to_list()
    return {"items": [{"id": str(item.id), "workspace_id": item.workspace_id, "repository_url": item.repository_url,
                       "owner": item.owner, "name": item.name, "base_branch": item.base_branch,
                       "local_branch": item.local_branch, "created_at": item.created_at} for item in items]}


@router.post("/github/repositories/{repository_id}/local-branch")
async def create_local_branch(repository_id: str, payload: BranchPayload = BranchPayload()):
    repository = await GithubRepository.get(repository_id) if ObjectId.is_valid(repository_id) else None
    if not repository:
        raise HTTPException(404, "GitHub repository not found")
    await require_project(repository.project_id)
    workspace = await require_workspace(repository.workspace_id)
    if workspace.status != "ready":
        raise HTTPException(409, "Repository clone has not completed")
    branch = payload.branch_name or workspace.local_branch
    try:
        branch = source_code.validate_branch_name(branch)
        status = await asyncio.to_thread(lambda: __import__("subprocess").run(
            ["git", "-C", workspace.root_path, "status", "--porcelain"], capture_output=True, text=True, timeout=10, check=False,
            env=source_code._git_env()))
        if status.returncode or status.stdout.strip():
            raise ValueError("Local branch changes are present; refusing to switch branches")
        if branch != workspace.local_branch:
            switched = await asyncio.to_thread(lambda: __import__("subprocess").run(
                ["git", "-C", workspace.root_path, "switch", "--create", branch, workspace.base_branch],
                capture_output=True, text=True, timeout=10, check=False, env=source_code._git_env()))
            if switched.returncode:
                raise ValueError("Could not create the requested local branch")
            workspace.local_branch = repository.local_branch = branch
            workspace.updated_at = now()
            await workspace.save()
            await repository.save()
        return {"branch": branch, "remote_changed": False, "committed": False, "pushed": False}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/source/{workspace_id}/analyze", status_code=202)
async def analyze_workspace(workspace_id: str):
    workspace = await require_workspace(workspace_id)
    recoverable = workspace.status == "failed" and workspace.root_path and Path(workspace.root_path).is_dir()
    if workspace.status != "ready" and not recoverable:
        raise HTTPException(409, "Source workspace is not ready")
    task = await create_task(workspace.project_id, "source_analysis")
    workspace.status, workspace.task_id, workspace.error = "analyzing", task.task_id, None
    workspace.updated_at = now()
    await workspace.save()
    await enqueue_source_task(task, analyze_source_job, [str(workspace.id), task.task_id, workspace.project_id])
    return task_out(task)


@router.get("/source/{workspace_id}/analysis")
async def get_analysis(workspace_id: str):
    workspace = await require_workspace(workspace_id)
    if not workspace.analysis:
        raise HTTPException(404, "Source analysis has not completed")
    return workspace.analysis


@router.get("/source/{workspace_id}/comparison")
async def compare_source_audit(workspace_id: str):
    workspace = await require_workspace(workspace_id)
    if not workspace.analysis:
        raise HTTPException(409, "Run source analysis before comparing")
    root = Path(workspace.root_path)
    files = await asyncio.to_thread(source_code.list_project_files, root)
    current = await asyncio.to_thread(source_code.analyze_source, root, files)
    before = workspace.analysis.get("issues", [])
    old_keys = {(item.get("rule"), item.get("file_path")) for item in before}
    new_keys = {(item.get("rule"), item.get("file_path")) for item in current.get("issues", [])}
    return {"before": before, "after": current.get("issues", []),
            "resolved": [item for item in before if (item.get("rule"), item.get("file_path")) not in new_keys],
            "remaining": [item for item in before if (item.get("rule"), item.get("file_path")) in new_keys],
            "introduced": [item for item in current.get("issues", []) if (item.get("rule"), item.get("file_path")) not in old_keys]}


@router.get("/source/{workspace_id}/summary")
async def source_fix_summary(workspace_id: str, job_id: str | None = None):
    workspace = await require_workspace(workspace_id)
    analysis = workspace.analysis if isinstance(workspace.analysis, dict) else {}
    if job_id:
        job = await FixJob.find_one(FixJob.job_id == job_id, FixJob.workspace_id == workspace_id)
    else:
        jobs = await FixJob.find(FixJob.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
        job = jobs[0] if jobs else None
    if job_id and not job:
        raise HTTPException(404, "Fix job not found for this workspace")

    current_keys: set[tuple[str, str]] = set()
    current_analysis_error = ""
    suggestions = []
    changes: list[FileChange] = []
    verification = {"status": "not_started", "result": "pending", "run_id": None, "exit_code": None,
                    "duration_seconds": None, "error": None, "progress": 0, "current_check": "",
                    "checks": [], "commands": [], "results": [], "output": ""}
    runs = await VerificationRun.find(VerificationRun.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    if runs:
        run = runs[0]
        verification_status = {"queued": "pending", "running": "running", "passed": "passed", "failed": "failed"}.get(run.status, run.status)
        stale = run.status == "passed" and Path(workspace.root_path).is_dir() and native_verification.workspace_fingerprint(Path(workspace.root_path)) != run.fingerprint
        if stale:
            verification_status = "failed"
        verification = {"status": verification_status, "result": "fail" if stale else run.result,
                        "run_id": str(run.id), "exit_code": 0 if verification_status == "passed" else 1,
                        "duration_seconds": run.duration_seconds,
                        "error": "Files changed after verification. Run final verification again." if stale else run.error,
                        "progress": run.progress, "current_check": run.current_check,
                        "checks": run.checks, "commands": [item.get("name", "") for item in run.checks],
                        "results": [], "output": ""}
    if job:
        stored_suggestions = await FixSuggestion.find(FixSuggestion.job_id == job.job_id).sort("created_at").to_list()
        suggestions = await suggestions_review_out(stored_suggestions, workspace)
        for reviewed in suggestions:
            for key in ("old_text", "new_text", "original_file", "modified_file", "diff", "explanation"):
                reviewed[key] = redact_sensitive(str(reviewed.get(key, "")))
        changes = await FileChange.find(FileChange.job_id == job.job_id).sort("created_at").to_list()

    if analysis:
        current_keys = {(item.get("rule", ""), item.get("file_path", ""))
                        for item in analysis.get("issues", []) if item.get("file_path")}
        if any(item.status == "applied" for item in changes) and Path(workspace.root_path).is_dir():
            try:
                root = Path(workspace.root_path)
                current_files = await asyncio.to_thread(source_code.list_project_files, root)
                current = await asyncio.to_thread(source_code.analyze_source, root, current_files)
                current_keys = {(item.get("rule", ""), item.get("file_path", "")) for item in current.get("issues", [])}
            except (OSError, ValueError) as exc:
                current_analysis_error = str(exc)[:300]

    project = await Project.get(workspace.project_id)
    export_path = Path(workspace.export_path) if workspace.export_path else None
    export_ready = bool(workspace.export_info.get("status", "ready") == "ready" and export_path and export_path.is_file())
    summary = build_fix_summary(workspace, project.name if project else workspace.project_id, job, analysis,
                                current_keys, suggestions, changes, verification, export_ready,
                                export_path.name if export_ready and export_path else None)
    if current_analysis_error:
        summary["warnings"].append("Current source checks could not be completed: " + current_analysis_error)
    return summary


@router.get("/source/{workspace_id}/report.pdf")
async def download_source_fix_report(workspace_id: str, job_id: str | None = None):
    summary = await source_fix_summary(workspace_id, job_id)
    content = render_fix_report_pdf(summary)
    filename = f"source-fix-report-{workspace_id[:8]}.pdf"
    return StreamingResponse(io.BytesIO(content), media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.post("/source/{workspace_id}/fixes/generate", status_code=202)
async def generate_fixes(workspace_id: str, payload: GenerateFixPayload = GenerateFixPayload()):
    workspace = await require_workspace(workspace_id)
    if not workspace.analysis:
        raise HTTPException(409, "Run source analysis before generating fixes")
    job_id = str(uuid.uuid4())
    job = FixJob(job_id=job_id, project_id=workspace.project_id, workspace_id=str(workspace.id),
                 source_type=workspace.source_type, repository_url=workspace.repository_url,
                 local_branch=workspace.local_branch, issue_ids=payload.issue_ids)
    await job.insert()
    task = await create_task(workspace.project_id, "source_fix_generation")
    try:
        await enqueue_source_task(task, generate_source_fixes_job, [str(workspace.id), job_id, task.task_id, workspace.project_id])
    except HTTPException:
        job.status, job.error, job.updated_at = "failed", "Task queue unavailable", now()
        await job.save()
        raise
    return {"job_id": job_id, "task": task_out(task)}


@router.get("/fixes/{job_id}")
async def get_fix_job(job_id: str):
    job = await require_fix(job_id)
    suggestions = await FixSuggestion.find(FixSuggestion.job_id == job_id).sort("created_at").to_list()
    workspace = await require_workspace(job.workspace_id)
    return {"job_id": job.job_id, "project_id": job.project_id, "workspace_id": job.workspace_id,
            "status": job.status, "source_type": job.source_type, "local_branch": job.local_branch,
            "provider": job.provider, "model": job.model, "modified_files": job.modified_files,
            "test_results": job.test_results, "error": job.error, "apply_report": job.apply_report,
            "suggestions": await suggestions_review_out(suggestions, workspace), "created_at": job.created_at}


@router.get("/source/{workspace_id}/fixes")
async def list_workspace_fixes(workspace_id: str, limit: int = Query(20, ge=1, le=100)):
    await require_workspace(workspace_id)
    jobs = await FixJob.find(FixJob.workspace_id == workspace_id).sort("-created_at").limit(limit).to_list()
    return {"items": [{"job_id": item.job_id, "status": item.status, "local_branch": item.local_branch,
                       "modified_files": item.modified_files, "error": item.error, "created_at": item.created_at}
                      for item in jobs]}


@router.get("/fixes/{job_id}/diff")
async def get_fix_diff(job_id: str):
    job = await require_fix(job_id)
    workspace = await require_workspace(job.workspace_id)
    suggestions = await FixSuggestion.find(FixSuggestion.job_id == job_id).sort("file_path").to_list()
    return {"job_id": job_id, "diffs": await suggestions_review_out(suggestions, workspace)}


@router.post("/fixes/{job_id}/regenerate", status_code=202)
async def regenerate_fix(job_id: str, payload: RegeneratePayload):
    original = await require_fix(job_id)
    workspace = await require_workspace(original.workspace_id)
    issue_ids = {item.get("id") for item in workspace.analysis.get("issues", []) + workspace.analysis.get("audit_issues", [])}
    if payload.issue_id not in issue_ids:
        raise HTTPException(404, "Source issue no longer exists")
    replacement = FixJob(job_id=str(uuid.uuid4()), project_id=original.project_id, workspace_id=original.workspace_id,
                        source_type=original.source_type, repository_url=original.repository_url,
                        local_branch=original.local_branch, issue_ids=[payload.issue_id])
    await replacement.insert()
    task = await create_task(original.project_id, "source_fix_regeneration")
    try:
        await enqueue_source_task(task, generate_source_fixes_job,
                           [original.workspace_id, replacement.job_id, task.task_id, original.project_id])
    except HTTPException:
        replacement.status, replacement.error, replacement.updated_at = "failed", "Task queue unavailable", now()
        await replacement.save()
        raise
    return {"job_id": replacement.job_id, "task": task_out(task)}


@router.post("/fixes/{job_id}/approve")
async def approve_fixes(job_id: str, payload: ApprovePayload):
    job = await require_fix(job_id)
    items = await FixSuggestion.find(FixSuggestion.job_id == job_id).to_list()
    requested = set(payload.suggestion_ids)
    pending = [item for item in items if item.status == "suggested"]
    selected = [item for item in pending if str(item.id) in requested]
    if payload.approve_low_risk:
        selected.extend(item for item in pending if item.risk == "low" and item not in selected)
    already_approved = [item for item in items if item.status == "approved" and str(item.id) in requested]
    if payload.approve_low_risk:
        already_approved.extend(item for item in items if item.status == "approved" and item.risk == "low"
                                 and item not in already_approved)
    if not selected and not already_approved and not payload.approve_low_risk:
        raise HTTPException(422, "Select suggestions to approve")
    if any(item.risk != "low" for item in selected) and not payload.approve_risky:
        raise HTTPException(409, "Medium or high-risk suggestions require explicit approval")
    for item in selected:
        item.status, item.updated_at = "approved", now()
        await item.save()
    if selected:
        await FixHistory(project_id=job.project_id, workspace_id=job.workspace_id, job_id=job_id,
                         event="suggestions_approved", details={"suggestion_ids": [str(item.id) for item in selected]}).insert()
    approved_ids = list(dict.fromkeys(str(item.id) for item in [*already_approved, *selected]))
    return {"approved": approved_ids, "skipped": max(0, len(requested) - len(approved_ids)) if requested else 0}


@router.post("/fixes/{job_id}/reject")
async def reject_fixes(job_id: str, payload: RejectPayload):
    job = await require_fix(job_id)
    if not payload.suggestion_ids:
        raise HTTPException(422, "Select suggestions to reject")
    items = await FixSuggestion.find(FixSuggestion.job_id == job_id).to_list()
    selected = [item for item in items if item.status == "suggested" and str(item.id) in payload.suggestion_ids]
    already_rejected = [item for item in items if item.status == "rejected" and str(item.id) in payload.suggestion_ids]
    if not selected and not already_rejected:
        raise HTTPException(422, "No pending suggestions matched the selection")
    for item in selected:
        item.status, item.updated_at = "rejected", now()
        await item.save()
    if selected:
        pending = await FixSuggestion.find(FixSuggestion.job_id == job_id, FixSuggestion.status == "suggested").count()
        approved = await FixSuggestion.find(FixSuggestion.job_id == job_id, FixSuggestion.status == "approved").count()
        job.status = "awaiting_approval" if pending or approved else "rejected"
        job.updated_at = now()
        await job.save()
        await FixHistory(project_id=job.project_id, workspace_id=job.workspace_id, job_id=job_id,
                         event="suggestions_rejected", details={"suggestion_ids": [str(item.id) for item in selected]}).insert()
    return {"rejected": list(dict.fromkeys(str(item.id) for item in [*already_rejected, *selected]))}


@router.post("/fixes/{job_id}/apply", status_code=202)
async def apply_fixes(job_id: str):
    job = await require_fix(job_id)
    if not await FixSuggestion.find(FixSuggestion.job_id == job_id, FixSuggestion.status == "approved").count():
        raise HTTPException(409, "Approve at least one suggestion before applying")
    task = await create_task(job.project_id, "source_fix_apply")
    await enqueue_source_task(task, apply_source_fixes_job,
                       [job.workspace_id, job_id, task.task_id, job.project_id])
    return task_out(task)


@router.post("/fixes/{job_id}/apply-all", status_code=202)
async def apply_all_fixes(job_id: str, payload: ApplyAllPayload = ApplyAllPayload()):
    if not payload.confirm:
        raise HTTPException(409, "Confirm Apply All Fixes before changing source files")
    job = await require_fix(job_id)
    items = await FixSuggestion.find(FixSuggestion.job_id == job_id).to_list()
    rejected = [item for item in items if item.status == "rejected"]
    eligible = [item for item in items if item.status in {"suggested", "approved"}]
    if not eligible:
        raise HTTPException(409, "No eligible AI-generated fixes are available to apply")
    if any(item.risk != "low" for item in eligible) and not payload.approve_risky:
        raise HTTPException(409, "Medium or high-risk suggestions require explicit confirmation before Apply All Fixes")
    newly_approved = []
    for item in eligible:
        if item.status == "suggested":
            item.status, item.updated_at = "approved", now()
            await item.save()
            newly_approved.append(str(item.id))
    if newly_approved:
        await FixHistory(project_id=job.project_id, workspace_id=job.workspace_id, job_id=job_id,
                         event="suggestions_approved",
                         details={"suggestion_ids": newly_approved, "apply_all": True}).insert()
    task = await create_task(job.project_id, "source_fix_apply")
    await enqueue_source_task(task, apply_source_fixes_job,
                       [job.workspace_id, job_id, task.task_id, job.project_id, True])
    return {**task_out(task), "approved": [str(item.id) for item in eligible],
            "skipped_rejected": [str(item.id) for item in rejected]}


@router.post("/fixes/{job_id}/rollback")
async def rollback_fixes(job_id: str, payload: RollbackPayload = RollbackPayload()):
    job = await require_fix(job_id)
    query = CodeSnapshot.find(CodeSnapshot.job_id == job_id)
    snapshots = await query.sort("-created_at").to_list()
    if payload.suggestion_ids:
        snapshots = [item for item in snapshots if item.suggestion_id in payload.suggestion_ids]
    if not snapshots:
        raise HTTPException(404, "No recoverable snapshots were found")
    workspace = await require_workspace(job.workspace_id)
    restored = []
    for snapshot in snapshots:
        target = source_code.safe_join(Path(workspace.root_path), snapshot.file_path)
        if target.is_file():
            current = target.read_text(encoding="utf-8")
            if current != snapshot.modified_content:
                raise HTTPException(409, f"File changed after the snapshot: {snapshot.file_path}")
        elif snapshot.modified_content:
            raise HTTPException(409, f"Snapshot file is missing: {snapshot.file_path}")
        if snapshot.original_content:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(snapshot.original_content, encoding="utf-8", newline="")
        else:
            target.unlink(missing_ok=True)
        change = await FileChange.find_one(FileChange.suggestion_id == snapshot.suggestion_id)
        if change:
            change.status, change.updated_at = "rolled_back", now()
            await change.save()
        suggestion = await FixSuggestion.get(snapshot.suggestion_id)
        if suggestion:
            suggestion.status, suggestion.updated_at = "rolled_back", now()
            await suggestion.save()
        restored.append(snapshot.suggestion_id)
    job.status, job.updated_at = "rolled_back", now()
    await job.save()
    workspace.export_path = None
    workspace.export_info = {**workspace.export_info, "status": "not_started", "error": None}
    workspace.updated_at = now()
    await workspace.save()
    await FixHistory(project_id=job.project_id, workspace_id=job.workspace_id, job_id=job_id,
                     event="rollback", details={"suggestion_ids": restored}).insert()
    return {"rolled_back": restored}


def verification_out(run: VerificationRun) -> dict[str, Any]:
    return {"run_id": str(run.id), "status": run.status, "result": run.result, "progress": run.progress,
            "current_check": run.current_check, "checks": run.checks, "error": run.error,
            "duration_seconds": run.duration_seconds, "fingerprint": run.fingerprint,
            "created_at": run.created_at, "completed_at": run.completed_at}


@router.post("/source/{workspace_id}/final-verification", status_code=202)
async def start_final_verification(workspace_id: str):
    workspace = await require_workspace(workspace_id)
    if not workspace.analysis:
        raise HTTPException(409, "Run source analysis before final verification")
    if workspace.status != "ready" or not Path(workspace.root_path).is_dir():
        raise HTTPException(409, "The source workspace is not ready for verification")
    jobs = await FixJob.find(FixJob.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    job = jobs[0] if jobs else None
    if job and job.status in {"generating", "applying", "testing"}:
        raise HTTPException(409, "Wait for the current fix task to finish before final verification")
    if job:
        pending = await FixSuggestion.find(FixSuggestion.job_id == job.job_id, FixSuggestion.status == "approved").count()
        if pending:
            raise HTTPException(409, "Apply approved changes before final verification")
    run = VerificationRun(workspace_id=workspace_id, project_id=workspace.project_id, job_id=job.job_id if job else None)
    await run.insert()
    task = await create_task(workspace.project_id, "source_verify")
    run.task_id = task.task_id
    await run.save()
    workspace.task_id = task.task_id
    workspace.updated_at = now()
    await workspace.save()
    try:
        await enqueue_source_task(task, verify_source_job, [str(run.id), task.task_id, workspace.project_id])
    except HTTPException:
        run.status, run.result, run.error = "failed", "fail", "Task queue unavailable"
        await run.save()
        raise
    return {"run_id": str(run.id), "status": run.status, "task": task_out(task)}


@router.get("/source/{workspace_id}/final-verification")
async def get_final_verification(workspace_id: str):
    await require_workspace(workspace_id)
    runs = await VerificationRun.find(VerificationRun.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    if not runs:
        return {"status": "not_started", "result": "pending", "checks": [], "progress": 0, "current_check": ""}
    return verification_out(runs[0])


@router.post("/source/{workspace_id}/verify")
async def verify_workspace(workspace_id: str, payload: VerifyPayload = VerifyPayload()):
    workspace = await require_workspace(workspace_id)
    if not workspace.analysis:
        raise HTTPException(409, "Run source analysis before final verification")
    comparison = await compare_source_audit(workspace_id)
    docker = {"available": False, "status": "not_run", "message": "Docker verification was not requested."}
    if payload.run_docker:
        jobs = await FixJob.find(FixJob.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
        if not jobs or not jobs[0].modified_files:
            docker = {"available": False, "status": "not_run", "message": "Apply approved changes before Docker verification."}
        else:
            try:
                queued = await run_job_sandbox(jobs[0].job_id)
                docker = {"available": True, "status": "queued", "message": "Docker verification was queued.", "run_id": queued["run_id"], "task": queued["task"]}
            except HTTPException as exc:
                docker = {"available": False, "status": "unavailable", "message": str(exc.detail)}
    elif not settings.sandbox_enabled:
        docker = {"available": False, "status": "disabled", "message": "Docker sandbox is disabled. Static source checks still ran."}
    return {
        "workspace_id": workspace_id,
        "comparison": comparison,
        "docker": docker,
        "limitations": "Successful builds or tests do not prove improved rankings or AI visibility. Verification reports source-check and optional build evidence only.",
    }


async def require_push_repository(repository_id: str) -> tuple[GithubRepository, SourceWorkspace, str]:
    repository = await GithubRepository.get(repository_id) if ObjectId.is_valid(repository_id) else None
    if not repository:
        raise HTTPException(404, "GitHub repository not found")
    workspace = await require_workspace(repository.workspace_id)
    if workspace.source_type != "github" or workspace.status != "ready":
        raise HTTPException(409, "The cloned repository is not ready for GitHub operations")
    if not (Path(workspace.root_path) / ".git").exists():
        raise HTTPException(409, "The cloned repository files are missing from the workspaces folder. Clone the repository again.")
    try:
        remote = source_code._parse_github_url(repository.repository_url)[2]
        await asyncio.to_thread(validate_public_destination, remote)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, f"GitHub could not be reached: {exc}") from exc
    return repository, workspace, remote


@router.get("/github/repositories/{repository_id}/branches")
async def list_repository_branches(repository_id: str):
    repository, workspace, remote = await require_push_repository(repository_id)
    try:
        options = await asyncio.to_thread(source_code.github_push_options, Path(workspace.root_path), remote, workspace.base_branch)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {**options, "repository": f"{repository.owner}/{repository.name}", "repository_url": remote}


@router.post("/github/repositories/{repository_id}/push")
async def push_repository_changes(repository_id: str, payload: GitPushPayload):
    if not payload.confirm:
        raise HTTPException(409, "Confirm the GitHub push before sending changes")
    repository, workspace, remote = await require_push_repository(repository_id)
    workspace_id = str(workspace.id)
    jobs = await FixJob.find(FixJob.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    if jobs and jobs[0].status in {"generating", "applying", "testing"}:
        raise HTTPException(409, "Wait for the current fix task to finish before pushing")
    runs = await VerificationRun.find(VerificationRun.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    if runs and runs[0].status in {"queued", "running"}:
        raise HTTPException(409, "Wait for final verification to finish before pushing")
    try:
        result = await asyncio.to_thread(source_code.push_workspace_to_branch, Path(workspace.root_path), remote,
                                         workspace.base_branch, payload.branch_name, payload.mode, payload.message)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await FixHistory(project_id=workspace.project_id, workspace_id=workspace_id, job_id=workspace.task_id or "manual",
                     event="git_push", details=result).insert()
    return {**result, "repository": f"{repository.owner}/{repository.name}"}


@router.post("/github/repositories/{repository_id}/commit")
async def commit_repository_changes(repository_id: str, payload: GitCommitPayload):
    if not payload.confirm:
        raise HTTPException(409, "Confirm the commit before writing Git history")
    repository = await GithubRepository.get(repository_id) if ObjectId.is_valid(repository_id) else None
    if not repository:
        raise HTTPException(404, "GitHub repository not found")
    workspace = await require_workspace(repository.workspace_id)
    try:
        result = source_code.commit_local_changes(Path(workspace.root_path), payload.message, payload.branch_name, payload.create_branch)
        if payload.push:
            if not payload.confirm:
                raise HTTPException(409, "Confirm the GitHub push before sending commits")
            pushed = source_code.push_local_branch(Path(workspace.root_path), payload.branch_name or result["branch"])
            result.update(pushed)
        await FixHistory(project_id=workspace.project_id, workspace_id=str(workspace.id), job_id=workspace.task_id or "manual",
                         event="git_commit", details=result).insert()
        return result
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/sandbox/{job_id}/run", status_code=202)
async def run_job_sandbox(job_id: str):
    job = await require_fix(job_id)
    workspace = await require_workspace(job.workspace_id)
    if job.status not in {"completed", "failed"} or not job.modified_files:
        raise HTTPException(409, "Apply approved changes before testing")
    run = SandboxRun(job_id=job_id, project_id=job.project_id, workspace_id=job.workspace_id)
    await run.insert()
    task = await create_task(job.project_id, "sandbox_dispatch")
    run.task_id = task.task_id
    await run.save()
    try:
        await enqueue_source_task(task, dispatch_sandbox_job, [str(run.id), task.task_id, job.project_id])
    except HTTPException:
        run.status, run.error, run.completed_at = "failed", "Task queue unavailable", now()
        await run.save()
        raise
    return {"run_id": str(run.id), "status": run.status, "workspace_id": str(workspace.id), "task": task_out(task)}


@router.get("/sandbox/{job_id}/results")
async def get_sandbox_results(job_id: str):
    await require_fix(job_id)
    items = await SandboxRun.find(SandboxRun.job_id == job_id).sort("-created_at").to_list()
    return {"items": [{"id": str(item.id), "status": item.status, "commands": item.commands,
                       "output": item.output, "exit_code": item.exit_code, "duration_seconds": item.duration_seconds,
                       "error": item.error, "created_at": item.created_at, "completed_at": item.completed_at} for item in items]}


@router.post("/source/{workspace_id}/export", status_code=202)
async def export_workspace(workspace_id: str):
    workspace = await require_workspace(workspace_id)
    jobs = await FixJob.find(FixJob.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    if jobs:
        job = jobs[0]
        if job.status in {"generating", "applying", "testing"}:
            raise HTTPException(409, "Wait for the current fix or verification task to finish before exporting")
        awaiting_apply = await FixSuggestion.find(FixSuggestion.job_id == job.job_id,
                                                   FixSuggestion.status == "approved").count()
        if awaiting_apply:
            raise HTTPException(409, "Apply all approved suggestions before creating the fixed ZIP")
    runs = await VerificationRun.find(VerificationRun.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    if not runs or runs[0].status != "passed" or runs[0].result != "pass":
        raise HTTPException(409, "Final verification must pass before creating the fixed ZIP")
    if native_verification.workspace_fingerprint(Path(workspace.root_path)) != runs[0].fingerprint:
        raise HTTPException(409, "Files changed after verification. Run final verification again.")
    task = await create_task(workspace.project_id, "source_export")
    workspace.task_id = task.task_id
    workspace.export_info = {**workspace.export_info, "status": "processing", "error": None}
    workspace.updated_at = now()
    await workspace.save()
    try:
        await enqueue_source_task(task, export_source_job, [str(workspace.id), task.task_id, workspace.project_id])
    except HTTPException:
        workspace.export_info = {**workspace.export_info, "status": "failed", "error": "Task queue unavailable"}
        workspace.updated_at = now()
        await workspace.save()
        raise
    return task_out(task)


@router.get("/source/{workspace_id}/download")
async def download_workspace(workspace_id: str):
    workspace = await require_workspace(workspace_id)
    runs = await VerificationRun.find(VerificationRun.workspace_id == workspace_id).sort("-created_at").limit(1).to_list()
    if not runs or runs[0].status != "passed" or runs[0].result != "pass":
        raise HTTPException(409, "Final verification must pass before downloading the ZIP")
    if workspace.export_info.get("status", "ready") != "ready" or not workspace.export_path or not Path(workspace.export_path).is_file():
        raise HTTPException(404, "Create a modified ZIP export first")
    path = Path(workspace.export_path).resolve()
    root = source_code.root_path_for(workspace.workspace_key).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".zip":
        raise HTTPException(404, "Export is unavailable")
    return FileResponse(path, media_type="application/zip", filename=f"{workspace.workspace_key[:8]}-modified-source.zip")


@router.get("/projects/{project_id}/fix-history")
async def project_fix_history(project_id: str, limit: int = Query(100, ge=1, le=500)):
    await require_project(project_id)
    items = await FixHistory.find(FixHistory.project_id == project_id).sort("-created_at").limit(limit).to_list()
    return {"items": [{"id": str(item.id), "workspace_id": item.workspace_id, "job_id": item.job_id,
                       "event": item.event, "details": item.details, "created_at": item.created_at} for item in items]}
