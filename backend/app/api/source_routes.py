from __future__ import annotations

import asyncio
import difflib
import hmac
import io
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from bson import ObjectId
from app.agents.ai import redact_sensitive
from fastapi import APIRouter, BackgroundTasks, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.config import settings
from app.models.documents import (AgentTask, BuildResult, CodeSnapshot, FileChange, FixHistory, FixJob,
                                  FixSuggestion, GithubRepository, Project, SandboxRun, SourceFile, SourceWorkspace)
from app.services import sandbox, source_code
from app.tasks.source_jobs import (analyze_source_job, apply_source_fixes_job, clone_source_job,
                                   dispatch_sandbox_job, export_source_job, extract_source_job,
                                   generate_source_fixes_job)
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
        job.apply_async(args=args, task_id=task.task_id)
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


async def suggestion_review_out(item: FixSuggestion, workspace: SourceWorkspace) -> dict[str, Any]:
    before = after = ""
    snapshot = await CodeSnapshot.find_one(CodeSnapshot.suggestion_id == str(item.id))
    if snapshot:
        before, after = snapshot.original_content, snapshot.modified_content
    else:
        try:
            target = source_code.safe_join(Path(workspace.root_path), item.file_path)
            if item.change_type == "create":
                after = item.new_text
            elif target.is_file() and not target.is_symlink():
                before = target.read_text(encoding="utf-8")
                after = before.replace(item.old_text, item.new_text, 1) if before.count(item.old_text) == 1 else before
        except (OSError, UnicodeDecodeError, ValueError):
            before, after = item.old_text, item.new_text
    return {**suggestion_out(item), "original_file": before[:40000], "modified_file": after[:40000],
            "preview_truncated": len(before) > 40000 or len(after) > 40000}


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
        final_status = "completed" if not (failed or skipped or pending or unresolved or verification.get("status") in {"failed", "partial"}) else "partial_success"
    elif job_status == "rejected":
        final_status = "partial_success" if skipped else "failed"
    else:
        final_status = "in_progress"

    warnings = []
    if job and job.error:
        warnings.append(job.error)
    if skipped:
        warnings.append(f"{skipped} suggested fix(es) were rejected and skipped.")
    if unresolved:
        warnings.append(f"{unresolved} detected issue(s) remain unresolved or could not be verified against source checks.")
    if verification.get("status") == "failed":
        warnings.append(verification.get("error") or "Final sandbox verification failed.")
    elif verification.get("status") == "partial":
        warnings.append("Some sandbox checks were not run; inspect command results before treating verification as complete.")
    elif verification.get("status") == "not_run":
        warnings.append("The sandbox reported no supported command to execute.")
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
                "error": redact_sensitive(job.error) if job and job.error else None,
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


async def run_sandbox(run_id: str) -> None:
    run = await SandboxRun.get(run_id)
    if not run:
        return
    try:
        workspace = await SourceWorkspace.get(run.workspace_id)
        job = await FixJob.find_one(FixJob.job_id == run.job_id)
        if not workspace or not job:
            run.status, run.error = "failed", "Source workspace or fix job no longer exists"
            run.completed_at = now()
            await run.save()
            return
        run.status = "running"
        await run.save()
        job.status = "testing"
        await job.save()
        try:
            result = await asyncio.to_thread(sandbox.execute_sandbox, Path(workspace.root_path), workspace.project_type)
            run.status = result["status"]
            run.commands = [entry["command"] for entry in result["results"]]
            run.output = redact_sensitive("\n\n".join(f"$ {entry['command']} (exit {entry['exit_code']})\n{entry['output']}" for entry in result["results"]))[-50000:]
            run.exit_code = result["exit_code"]
            run.duration_seconds = result["duration_seconds"]
            for entry in result["results"]:
                safe_output = redact_sensitive(entry["output"])
                build = BuildResult(project_id=run.project_id, workspace_id=run.workspace_id, job_id=run.job_id,
                                    command=entry["command"], exit_code=entry["exit_code"], output=safe_output,
                                    duration_seconds=entry["duration_seconds"],
                                    status="not_run" if entry["exit_code"] is None else ("passed" if entry["exit_code"] == 0 else "failed"))
                await build.insert()
            job.test_results = [{**entry, "output": redact_sensitive(entry["output"])} for entry in result["results"]]
            job.status = "completed" if run.status == "completed" else "failed"
            job.error = None if run.status == "completed" else "One or more sandbox checks failed"
        except Exception as exc:
            run.status, run.error = "failed", str(exc)[:500]
            job.status, job.error = "failed", str(exc)[:300]
        run.completed_at = now()
        job.updated_at = now()
        await run.save()
        await job.save()
        await FixHistory(project_id=run.project_id, workspace_id=run.workspace_id, job_id=run.job_id,
                         event="sandbox_completed", details={"sandbox_run_id": str(run.id), "status": run.status,
                                                              "exit_code": run.exit_code}).insert()
    except Exception as exc:
        run.status, run.error = "failed", str(exc)[:500]
        run.completed_at = now()
        await run.save()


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
    items = await query.sort("path").skip(offset).limit(limit).to_list()
    return {"items": [{"id": str(item.id), "path": item.path, "size": item.size, "sha256": item.sha256,
                       "language": item.language} for item in items], "total": await query.count()}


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
            ["git", "-C", workspace.root_path, "status", "--porcelain"], capture_output=True, text=True, timeout=10, check=False))
        if status.returncode or status.stdout.strip():
            raise ValueError("Local branch changes are present; refusing to switch branches")
        if branch != workspace.local_branch:
            switched = await asyncio.to_thread(lambda: __import__("subprocess").run(
                ["git", "-C", workspace.root_path, "switch", "--create", branch, workspace.base_branch],
                capture_output=True, text=True, timeout=10, check=False))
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
    if workspace.status != "ready":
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
    files = source_code.list_project_files(Path(workspace.root_path))
    current = source_code.analyze_source(Path(workspace.root_path), files)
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
    if analysis and Path(workspace.root_path).is_dir():
        try:
            current_files = source_code.list_project_files(Path(workspace.root_path))
            current = source_code.analyze_source(Path(workspace.root_path), current_files)
            current_keys = {(item.get("rule", ""), item.get("file_path", "")) for item in current.get("issues", [])}
        except (OSError, ValueError) as exc:
            current_analysis_error = str(exc)[:300]
            current_keys = {(item.get("rule", ""), item.get("file_path", ""))
                            for item in analysis.get("issues", []) if item.get("file_path")}

    suggestions = []
    changes: list[FileChange] = []
    verification = {"status": "not_started", "run_id": None, "exit_code": None,
                    "duration_seconds": None, "error": None, "commands": [], "results": [], "output": ""}
    if job:
        stored_suggestions = await FixSuggestion.find(FixSuggestion.job_id == job.job_id).sort("created_at").to_list()
        for item in stored_suggestions:
            reviewed = await suggestion_review_out(item, workspace)
            for key in ("old_text", "new_text", "original_file", "modified_file", "diff", "explanation"):
                reviewed[key] = redact_sensitive(str(reviewed.get(key, "")))
            suggestions.append(reviewed)
        changes = await FileChange.find(FileChange.job_id == job.job_id).sort("created_at").to_list()
        runs = await SandboxRun.find(SandboxRun.job_id == job.job_id).sort("-created_at").limit(1).to_list()
        if runs:
            run = runs[0]
            result_rows = job.test_results or []
            verification_status = run.status
            if run.status == "completed":
                if result_rows and all(item.get("exit_code") is None for item in result_rows):
                    verification_status = "not_run"
                elif any(item.get("exit_code") is None for item in result_rows):
                    verification_status = "partial"
            verification = {"status": verification_status, "run_id": str(run.id), "exit_code": run.exit_code,
                            "duration_seconds": run.duration_seconds, "error": run.error,
                            "commands": run.commands, "results": result_rows,
                            "output": redact_sensitive(run.output)}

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
            "test_results": job.test_results, "error": job.error,
            "suggestions": [await suggestion_review_out(item, workspace) for item in suggestions], "created_at": job.created_at}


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
    return {"job_id": job_id, "diffs": [await suggestion_review_out(item, workspace) for item in suggestions]}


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
    pending = await FixSuggestion.find(FixSuggestion.job_id == job_id, FixSuggestion.status == "suggested").to_list()
    selected = [item for item in pending if str(item.id) in payload.suggestion_ids]
    if payload.approve_low_risk:
        selected.extend(item for item in pending if item.risk == "low" and item not in selected)
    if not selected:
        raise HTTPException(422, "Select suggestions or request approval of low-risk suggestions")
    if any(item.risk != "low" for item in selected) and not payload.approve_risky:
        raise HTTPException(409, "Medium or high-risk suggestions require explicit approval")
    for item in selected:
        item.status, item.updated_at = "approved", now()
        await item.save()
    await FixHistory(project_id=job.project_id, workspace_id=job.workspace_id, job_id=job_id,
                     event="suggestions_approved", details={"suggestion_ids": [str(item.id) for item in selected]}).insert()
    return {"approved": [str(item.id) for item in selected]}


@router.post("/fixes/{job_id}/reject")
async def reject_fixes(job_id: str, payload: RejectPayload):
    job = await require_fix(job_id)
    items = await FixSuggestion.find(FixSuggestion.job_id == job_id, FixSuggestion.status == "suggested").to_list()
    selected = [item for item in items if str(item.id) in payload.suggestion_ids] if payload.suggestion_ids else items
    for item in selected:
        item.status, item.updated_at = "rejected", now()
        await item.save()
    if selected and not await FixSuggestion.find(FixSuggestion.job_id == job_id, FixSuggestion.status == "suggested").count():
        job.status = "rejected"
        job.updated_at = now()
        await job.save()
    await FixHistory(project_id=job.project_id, workspace_id=job.workspace_id, job_id=job_id,
                     event="suggestions_rejected", details={"suggestion_ids": [str(item.id) for item in selected]}).insert()
    return {"rejected": [str(item.id) for item in selected]}


@router.post("/fixes/{job_id}/apply", status_code=202)
async def apply_fixes(job_id: str):
    job = await require_fix(job_id)
    if not await FixSuggestion.find(FixSuggestion.job_id == job_id, FixSuggestion.status == "approved").count():
        raise HTTPException(409, "Approve at least one suggestion before applying")
    task = await create_task(job.project_id, "source_fix_apply")
    await enqueue_source_task(task, apply_source_fixes_job,
                       [job.workspace_id, job_id, task.task_id, job.project_id])
    return task_out(task)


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
    await FixHistory(project_id=job.project_id, workspace_id=job.workspace_id, job_id=job_id,
                     event="rollback", details={"suggestion_ids": restored}).insert()
    return {"rolled_back": restored}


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


@router.post("/internal/sandbox/{run_id}/execute", status_code=202, include_in_schema=False)
async def dispatch_sandbox_execution(run_id: str, background_tasks: BackgroundTasks,
                                     x_sandbox_dispatch_key: str | None = Header(default=None)):
    if not x_sandbox_dispatch_key or not hmac.compare_digest(x_sandbox_dispatch_key, settings.app_secret_key):
        raise HTTPException(403, "Forbidden")
    if not ObjectId.is_valid(run_id):
        raise HTTPException(404, "Sandbox run not found")
    run = await SandboxRun.get(run_id)
    if not run:
        raise HTTPException(404, "Sandbox run not found")
    if run.status != "queued":
        raise HTTPException(409, "Sandbox run was already dispatched")
    background_tasks.add_task(run_sandbox, run_id)
    return {"accepted": True}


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
