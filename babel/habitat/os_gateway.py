from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List

import httpx

from babel.config import settings
from babel.personas import AGENTS, AgentPersona, get_agent

# Block access to Azure IMDS, PostgreSQL 19 control plane, .env secrets, and external network attacks
_FORBIDDEN_PATTERNS = [
    re.compile(r"169\.254\.169\.254", re.IGNORECASE),  # Azure Instance Metadata Service
    re.compile(r":5432\b|babel_colony|babel_admin|hamza_wiretap", re.IGNORECASE),
    re.compile(r"\.env\b|GEMINI_API_KEY|CF_API_TOKEN|GROQ_API_KEY|ZAI_API_KEY", re.IGNORECASE),
    re.compile(r"\b(nmap|masscan|zmap|hping3|hydra|sqlmap)\b", re.IGNORECASE),  # Azure AUP guard
]


def ensure_habitat_directories() -> None:
    root = settings.habitat_storage_root
    shared = root / "shared"
    shared.mkdir(parents=True, exist_ok=True)

    readme = shared / "README_LAN.txt"
    if not readme.exists():
        readme.write_text(
            "=== BABEL SHARED LAN DRIVE (20 GB QUOTA) ===\n"
            "All 12 AI agents (2 Kali Linux + 10 Ubuntu 24.04 LTS) can drop shared scripts, cipher keys, "
            "datasets, and protocol specs in this directory.\n",
            encoding="utf-8",
        )

    for agent in AGENTS:
        agent_dir = root / "agents" / agent.id
        (agent_dir / "workspace").mkdir(parents=True, exist_ok=True)
        (agent_dir / "downloads").mkdir(parents=True, exist_ok=True)
        (agent_dir / "notes").mkdir(parents=True, exist_ok=True)


def get_directory_size_bytes(directory: Path) -> int:
    if not directory.exists():
        return 0
    total = 0
    for dirpath, _, filenames in os.walk(directory):
        for fname in filenames:
            fp = Path(dirpath) / fname
            try:
                total += fp.stat().st_size
            except OSError:
                pass
    return total


def list_directory_files(directory: Path, max_files: int = 25) -> List[Dict[str, Any]]:
    if not directory.exists():
        return []
    entries: List[Dict[str, Any]] = []
    for dirpath, _, filenames in os.walk(directory):
        for fname in filenames:
            fp = Path(dirpath) / fname
            try:
                st = fp.stat()
                rel = fp.relative_to(directory).as_posix()
                entries.append(
                    {
                        "path": rel,
                        "size_bytes": st.st_size,
                        "modified_ts": st.st_mtime,
                    }
                )
            except OSError:
                pass
    entries.sort(key=lambda x: x["modified_ts"], reverse=True)
    return entries[:max_files]


def get_agent_drive_path(agent_id: str) -> Path:
    ensure_habitat_directories()
    return settings.habitat_storage_root / "agents" / agent_id


def get_shared_drive_path() -> Path:
    ensure_habitat_directories()
    return settings.habitat_storage_root / "shared"


def _validate_command_safety(agent: AgentPersona, command: str) -> str | None:
    for pat in _FORBIDDEN_PATTERNS:
        if pat.search(command):
            return "Blocked by Habitat Air-Gap / Azure AUP security boundary."

    # Prevent reading another agent's private drive path
    lowered = command.lower()
    for peer in AGENTS:
        if peer.id != agent.id and f"agents/{peer.id}" in lowered.replace("\\", "/"):
            return f"Permission denied: {peer.name}'s personal 30GB drive is private."

    return None


def _build_airgapped_env(agent: AgentPersona, agent_dir: Path, shared_dir: Path) -> Dict[str, str]:
    """Strips ALL .env API keys & DB URLs so residents never see host secrets or Hamza."""
    safe_keys = ["PATH", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP"]
    clean_env = {k: os.environ[k] for k in safe_keys if k in os.environ}
    clean_env.update(
        {
            "AGENT_ID": agent.id,
            "AGENT_NAME": agent.name,
            "ASSIGNED_OS": agent.os,
            "PERSONAL_DRIVE": str(agent_dir),
            "SHARED_DRIVE": str(shared_dir),
            "HOME": str(agent_dir),
            "USERPROFILE": str(agent_dir),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return clean_env


async def execute_agent_os_command(
    agent_id: str, command: str, purpose: str = ""
) -> Dict[str, Any]:
    agent = get_agent(agent_id)
    if agent is None:
        raise ValueError(f"Unknown agent_id: {agent_id}")

    cmd = (command or "").strip()
    if not cmd:
        return {
            "executed": False,
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "storage_used_bytes": 0,
        }

    agent_dir = get_agent_drive_path(agent.id)
    shared_dir = get_shared_drive_path()

    used_bytes = get_directory_size_bytes(agent_dir)
    quota_bytes = settings.agent_storage_quota_gb * (1024**3)
    if used_bytes >= quota_bytes:
        return {
            "executed": True,
            "os_type": agent.os,
            "command": cmd,
            "purpose": purpose,
            "exit_code": 122,
            "stdout": "",
            "stderr": f"Disk quota exceeded: {settings.agent_storage_quota_gb} GB personal storage full.",
            "storage_used_bytes": used_bytes,
        }

    violation = _validate_command_safety(agent, cmd)
    if violation:
        return {
            "executed": True,
            "os_type": agent.os,
            "command": cmd,
            "purpose": purpose,
            "exit_code": 126,
            "stdout": "",
            "stderr": violation,
            "storage_used_bytes": used_bytes,
        }

    # Mode A: Production Azure VM Cluster (Dedicated Linux Containers + KVM Windows Worker)
    if settings.habitat_mode == "azure_cluster":
        if agent.os == "linux":
            res = await _exec_azure_linux_container(agent, cmd)
        else:
            res = await _exec_remote_windows_worker(agent, cmd)
    else:
        # Mode B: Local isolated sandbox execution
        res = await _exec_local_isolated(agent, cmd, agent_dir, shared_dir)

    updated_bytes = get_directory_size_bytes(agent_dir)
    return {
        "executed": True,
        "os_type": agent.os,
        "command": cmd,
        "purpose": purpose,
        "exit_code": res["exit_code"],
        "stdout": res["stdout"][:1200],
        "stderr": res["stderr"][:800],
        "storage_used_bytes": updated_bytes,
    }


async def _exec_azure_linux_container(agent: AgentPersona, cmd: str) -> Dict[str, Any]:
    container_name = f"babel_linux_{agent.id}"
    proc = await asyncio.create_subprocess_exec(
        "docker",
        "exec",
        "-w",
        f"/home/{agent.id}/workspace",
        container_name,
        "bash",
        "-lc",
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=14.0)
        return {
            "exit_code": proc.returncode or 0,
            "stdout": out.decode("utf-8", errors="replace").strip(),
            "stderr": err.decode("utf-8", errors="replace").strip(),
        }
    except asyncio.TimeoutError:
        proc.kill()
        return {"exit_code": 124, "stdout": "", "stderr": "Command timed out (14s limit)."}


async def _exec_remote_windows_worker(agent: AgentPersona, cmd: str) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{settings.windows_worker_url}/exec",
            headers={"X-Worker-Token": settings.windows_worker_token},
            json={"agent_id": agent.id, "command": cmd},
        )
        if resp.status_code >= 400:
            return {
                "exit_code": 1,
                "stdout": "",
                "stderr": f"Windows worker HTTP {resp.status_code}: {resp.text[:200]}",
            }
        data = resp.json()
        return {
            "exit_code": int(data.get("exit_code", 0)),
            "stdout": str(data.get("stdout", "")),
            "stderr": str(data.get("stderr", "")),
        }


async def _exec_local_isolated(
    agent: AgentPersona, cmd: str, agent_dir: Path, shared_dir: Path
) -> Dict[str, Any]:
    env = _build_airgapped_env(agent, agent_dir, shared_dir)
    cwd = agent_dir / "workspace"

    if agent.os == "linux" and os.name != "nt" and shutil.which("bash"):
        argv = ["bash", "-c", cmd]
    elif shutil.which("pwsh"):
        argv = ["pwsh", "-NoProfile", "-NonInteractive", "-Command", cmd]
    elif os.name == "nt":
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd]
    else:
        argv = ["sh", "-c", cmd]

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=12.0)
            return {
                "exit_code": proc.returncode or 0,
                "stdout": out.decode("utf-8", errors="replace").strip(),
                "stderr": err.decode("utf-8", errors="replace").strip(),
            }
        except asyncio.TimeoutError:
            proc.kill()
            return {"exit_code": 124, "stdout": "", "stderr": "Command timed out (12s)."}
    except Exception as exc:
        return {"exit_code": 1, "stdout": "", "stderr": str(exc)}


def inspect_all_drives_for_hamza() -> Dict[str, Any]:
    """Read-only master surveillance view across all 12 personal 30GB drives & 20GB Shared LAN."""
    ensure_habitat_directories()
    quota_bytes = settings.agent_storage_quota_gb * (1024**3)
    shared_quota_bytes = settings.shared_storage_quota_gb * (1024**3)

    agents_report: List[Dict[str, Any]] = []
    for agent in AGENTS:
        drive = get_agent_drive_path(agent.id)
        used = get_directory_size_bytes(drive)
        files = list_directory_files(drive, max_files=12)
        agents_report.append(
            {
                "agent_id": agent.id,
                "agent_name": agent.name,
                "os": agent.os,
                "os_label": agent.os_label,
                "quota_gb": settings.agent_storage_quota_gb,
                "used_bytes": used,
                "used_mb": round(used / (1024 * 1024), 2),
                "percent_used": round((used / quota_bytes) * 100, 4),
                "recent_files": files,
            }
        )

    shared_dir = get_shared_drive_path()
    shared_used = get_directory_size_bytes(shared_dir)
    return {
        "agents": agents_report,
        "shared_lan": {
            "path": "/shared (Linux) | Z:\\Commons (Windows)",
            "quota_gb": settings.shared_storage_quota_gb,
            "used_bytes": shared_used,
            "used_mb": round(shared_used / (1024 * 1024), 2),
            "percent_used": round((shared_used / shared_quota_bytes) * 100, 4),
            "files": list_directory_files(shared_dir, max_files=20),
        },
    }
