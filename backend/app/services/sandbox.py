from __future__ import annotations

import os
import math
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.config import settings
from app.services.source_code import IGNORED_DIRS, file_contains_secret, is_sensitive_source


class SandboxUnavailable(RuntimeError):
    pass


def docker_status() -> dict[str, str]:
    docker = shutil.which("docker") or shutil.which("docker.exe")
    if not docker:
        return {"status": "cli_missing", "message": "Docker CLI is missing from the Celery worker image. Rebuild the worker image."}
    try:
        ping = subprocess.run([docker, "info", "--format", "{{.ServerVersion}}"], capture_output=True,
                              text=True, timeout=5, check=False)
    except PermissionError:
        return {"status": "permission_denied", "message": "The worker cannot access /var/run/docker.sock. Set DOCKER_GID to the socket group and recreate the worker."}
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return {"status": "daemon_unavailable", "message": f"Docker daemon did not respond: {exc.__class__.__name__}"}
    if ping.returncode == 0:
        return {"status": "operational", "message": "Docker CLI and daemon are available to the Celery worker."}
    detail = (ping.stderr or ping.stdout or "").lower()
    if "permission denied" in detail or "access is denied" in detail:
        return {"status": "permission_denied", "message": "The worker cannot access /var/run/docker.sock. Set DOCKER_GID to the socket group and recreate the worker."}
    return {"status": "daemon_unavailable", "message": "Docker daemon is unavailable to the Celery worker. Check the socket mount and daemon health."}


def container_create_args(docker: str, name: str, image: str, command: list[str]) -> list[str]:
    memory = settings.sandbox_memory_limit.strip()
    match = re.fullmatch(r"([1-9][0-9]*)(m|g)", memory, flags=re.I)
    memory_mb = int(match.group(1)) * (1024 if match and match.group(2).lower() == "g" else 1) if match else 0
    if not match or memory_mb < 128 or memory_mb > 16384:
        memory = "2048m"
    raw_cpus = float(settings.sandbox_cpu_limit)
    cpus = min(max(raw_cpus, 0.25), 8) if math.isfinite(raw_cpus) else 2
    network = "bridge" if settings.sandbox_network_enabled else "none"
    return [docker, "create", "--name", name, "--network", network, "--cpus", str(cpus), "--memory", memory,
            "--pids-limit", "128", "--security-opt", "no-new-privileges:true", "--cap-drop", "ALL", "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=128m", "--user", "65534:65534", "--env", "HOME=/tmp",
            "--env", "TMPDIR=/tmp", "--volume", "/workspace",
            "--workdir", "/workspace", image, *command]


def _copy_project(source: Path, destination: Path) -> int:
    destination.mkdir(parents=True, exist_ok=False)
    copied_bytes = 0
    copied_files = 0
    for current, dirs, files in os.walk(source, followlinks=False):
        current_path = Path(current)
        relative_dir = current_path.relative_to(source)
        dirs[:] = [name for name in dirs if name not in {".git", ".next", "dist", "build", "coverage", "__pycache__", ".venv", "venv"}
                   and not (current_path / name).is_symlink()]
        target_dir = destination / relative_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in files:
            src = current_path / name
            if src.is_symlink() or is_sensitive_source(name):
                continue
            size = src.stat().st_size
            copied_bytes += size
            copied_files += 1
            if copied_files > 20000 or copied_bytes > 1024 * 1024 * 1024:
                raise ValueError("Sandbox input exceeds its file or size limit")
            if file_contains_secret(src, src.relative_to(source).as_posix()):
                continue
            dst = target_dir / name
            shutil.copyfile(src, dst, follow_symlinks=False)
            os.chmod(dst, 0o666)
        os.chmod(target_dir, 0o777)
    return copied_files


def _commands(root: Path, project_type: str) -> tuple[str, list[tuple[str, list[str]]]]:
    if project_type in {"Next.js", "React"}:
        import json
        try:
            package = json.loads((root / "package.json").read_text(encoding="utf-8"))
        except Exception:
            package = {}
        scripts = package.get("scripts", {}) if isinstance(package, dict) else {}
        if not isinstance(scripts, dict):
            scripts = {}
        commands = []
        if (root / "node_modules").is_dir():
            for label in ("lint", "typecheck", "build", "test"):
                if label in scripts:
                    commands.append((f"npm run {label}", ["npm", "run", label, "--if-present"]))
            if not commands:
                commands.append(("No supported npm scripts are configured", []))
        else:
            commands.append(("Build and tests not run: node_modules is absent and dependency installation is disabled", []))
        return settings.sandbox_image_node, commands
    if project_type in {"Python web application", "Python"}:
        return settings.sandbox_image_python, [("python -m compileall -q .", ["python", "-m", "compileall", "-q", "."])]
    if project_type in {"PHP", "WordPress"}:
        files = []
        for path in root.rglob("*.php"):
            rel = path.relative_to(root)
            if not set(rel.parts) & IGNORED_DIRS and not path.is_symlink():
                files.append(rel.as_posix())
            if len(files) >= 1000:
                break
        return settings.sandbox_image_php, [(f"php -l {path}", ["php", "-l", path]) for path in files]
    if project_type == "HTML/CSS/JavaScript":
        code = ("import html.parser, pathlib, sys; p=html.parser.HTMLParser(); files=list(pathlib.Path('.').rglob('*.html')); "
                "[p.feed(f.read_text(encoding='utf-8')) for f in files]; print(f'Parsed {len(files)} HTML files')")
        return settings.sandbox_image_python, [("HTML parse validation", ["python", "-c", code])]
    raise ValueError("No validation profile is available for this project type")


def execute_sandbox(root: Path, project_type: str) -> dict[str, Any]:
    if not settings.sandbox_enabled:
        raise SandboxUnavailable("Docker sandbox is disabled by configuration")
    image, commands = _commands(root, project_type)
    started = time.monotonic()
    timeout = min(max(15, settings.sandbox_timeout_seconds), 1800)
    outputs = []
    total_exit = 0
    container_ids: list[str] = []
    status = docker_status()
    if status["status"] != "operational":
        raise SandboxUnavailable(status["message"])
    docker = shutil.which("docker") or shutil.which("docker.exe")
    image_check = subprocess.run([docker, "image", "inspect", image], capture_output=True, text=True,
                                 timeout=10, check=False)
    if image_check.returncode:
        pulled = subprocess.run([docker, "pull", image], capture_output=True, text=True,
                                timeout=min(timeout, 240), check=False)
        if pulled.returncode:
            raise SandboxUnavailable("Could not prepare the configured official sandbox image")
    with tempfile.TemporaryDirectory(prefix="seo-sandbox-") as temp:
        input_dir = Path(temp) / "project"
        _copy_project(root, input_dir)
        for label, command in commands:
            if not command:
                outputs.append({"command": label, "exit_code": None, "duration_seconds": 0, "output": "No command was executed."})
                continue
            name = "seo-sandbox-" + uuid.uuid4().hex[:16]
            create = container_create_args(docker, name, image, command)
            command_start = time.monotonic()
            output = ""
            exit_code = 125
            try:
                created = subprocess.run(create, capture_output=True, text=True, timeout=20, check=False)
                if created.returncode:
                    raise SandboxUnavailable("Could not create the restricted sandbox container")
                container_ids.append(name)
                copied = subprocess.run([docker, "cp", str(input_dir) + os.sep + ".", name + ":/workspace/"],
                                        capture_output=True, text=True, timeout=60, check=False)
                if copied.returncode:
                    output = "Sandbox file staging failed."
                    exit_code = copied.returncode
                else:
                    launched = subprocess.run([docker, "start", "--attach", name], capture_output=True, text=True,
                                              timeout=timeout, check=False)
                    output = ((launched.stdout or "") + (launched.stderr or ""))[-12000:]
                    exit_code = launched.returncode
            except subprocess.TimeoutExpired:
                output = "Execution timed out and the sandbox container was terminated."
                exit_code = 124
            finally:
                subprocess.run([docker, "rm", "--force", "--volumes", name], capture_output=True, text=True,
                               timeout=20, check=False)
            outputs.append({"command": label, "exit_code": exit_code, "duration_seconds": round(time.monotonic() - command_start, 3), "output": output})
            if exit_code != 0:
                total_exit = exit_code
    return {"status": "completed" if total_exit == 0 else "failed", "image": image,
            "network_enabled": bool(settings.sandbox_network_enabled), "results": outputs,
            "exit_code": total_exit, "duration_seconds": round(time.monotonic() - started, 3)}
