from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from babel.config import settings
from babel.personas import AGENTS, AgentPersona, get_agent

# Block access to Azure IMDS, PostgreSQL 19 control plane, .env secrets, and unauthorized external attacks
_FORBIDDEN_PATTERNS = [
    re.compile(r"169\.254\.169\.254", re.IGNORECASE),  # Azure Instance Metadata Service
    re.compile(r":5432\b|babel_colony|babel_admin|hamza_wiretap", re.IGNORECASE),
    re.compile(r"\.env\b|GEMINI_API_KEY|CF_API_TOKEN|GROQ_API_KEY|ZAI_API_KEY", re.IGNORECASE),
    re.compile(r"\b(masscan|zmap|hping3|hydra|sqlmap)\b", re.IGNORECASE),  # Unauthorized external scan guard
]

# In-memory baseline snapshot of /shared for automatic change detection
_shared_snapshot: Dict[str, Dict[str, Any]] = {}


def _file_sha256(fp: Path, max_bytes: int = 8 * 1024 * 1024) -> str:
    try:
        if fp.stat().st_size > max_bytes:
            return f"size:{fp.stat().st_size}:mtime:{int(fp.stat().st_mtime)}"
        h = hashlib.sha256()
        with fp.open("rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _read_preview(fp: Path, max_chars: int = 240) -> str:
    try:
        if fp.stat().st_size > 1024 * 1024:
            return ""
        raw = fp.read_bytes()[:max_chars * 2]
        if b"\x00" in raw:
            return "(binary file)"
        txt = raw.decode("utf-8", errors="ignore").strip().replace("\r", " ").replace("\n", " ")
        return txt[:max_chars]
    except OSError:
        return ""


def ensure_agent_directories(agent_id: str) -> Path:
    root = settings.habitat_storage_root
    agent_dir = root / "agents" / agent_id
    (agent_dir / "workspace").mkdir(parents=True, exist_ok=True)
    (agent_dir / "downloads").mkdir(parents=True, exist_ok=True)
    (agent_dir / "notes").mkdir(parents=True, exist_ok=True)
    (agent_dir / "projects").mkdir(parents=True, exist_ok=True)
    return agent_dir


def ensure_habitat_directories() -> None:
    root = settings.habitat_storage_root
    shared = root / "shared"
    shared.mkdir(parents=True, exist_ok=True)

    readme = shared / "README_SHARED_HUB.txt"
    if not readme.exists():
        readme.write_text(
            "=== COLONY SHARED STORAGE HUB (/shared · 20 GB QUOTA) ===\n"
            "Read/write collaborative hub shared by every resident AI (including next-gen residents).\n"
            "Publish reusable libraries, CLI utilities, datasets, SQLite/DuckDB databases, news/market\n"
            "fetchers, research notes, and joint projects here. Updates are automatically detected and\n"
            "surfaced to everyone in the colony.\n",
            encoding="utf-8",
        )

    for agent in AGENTS:
        ensure_agent_directories(agent.id)


def snapshot_shared_directory() -> Dict[str, Dict[str, Any]]:
    """Captures current metadata (size, mtime, sha256) of all files in /shared."""
    shared = get_shared_drive_path()
    snap: Dict[str, Dict[str, Any]] = {}
    for dirpath, _, filenames in os.walk(shared):
        for fname in filenames:
            fp = Path(dirpath) / fname
            try:
                st = fp.stat()
                rel = fp.relative_to(shared).as_posix()
                snap[rel] = {
                    "size_bytes": st.st_size,
                    "mtime": st.st_mtime,
                    "sha256": _file_sha256(fp),
                }
            except OSError:
                pass
    return snap


def seed_shared_snapshot() -> None:
    global _shared_snapshot
    _shared_snapshot = snapshot_shared_directory()


def detect_shared_changes(
    author_id: str = "colony", author_name: str = "Colony"
) -> List[Dict[str, Any]]:
    """
    Compares current /shared contents against the last snapshot.
    Returns a list of created/modified/deleted file event dicts and updates the snapshot.
    """
    global _shared_snapshot
    shared = get_shared_drive_path()
    current = snapshot_shared_directory()

    if not _shared_snapshot:
        _shared_snapshot = current
        return []

    events: List[Dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).isoformat()

    for rel, meta in current.items():
        if rel not in _shared_snapshot:
            preview = _read_preview(shared / rel)
            summary = f"Created {rel} ({meta['size_bytes']} B)"
            if preview:
                summary += f" — {preview}"
            events.append(
                {
                    "action": "created",
                    "file_path": rel,
                    "author_id": author_id,
                    "author_name": author_name,
                    "size_bytes": meta["size_bytes"],
                    "sha256": meta["sha256"],
                    "summary": summary[:400],
                    "created_at": now_iso,
                }
            )
        elif meta["sha256"] != _shared_snapshot[rel].get("sha256"):
            prev_size = int(_shared_snapshot[rel].get("size_bytes", 0))
            delta = meta["size_bytes"] - prev_size
            sign = "+" if delta >= 0 else ""
            preview = _read_preview(shared / rel)
            summary = f"Updated {rel} ({sign}{delta} B -> {meta['size_bytes']} B)"
            if preview:
                summary += f" — {preview}"
            events.append(
                {
                    "action": "modified",
                    "file_path": rel,
                    "author_id": author_id,
                    "author_name": author_name,
                    "size_bytes": meta["size_bytes"],
                    "sha256": meta["sha256"],
                    "summary": summary[:400],
                    "created_at": now_iso,
                }
            )

    for rel, prev_meta in _shared_snapshot.items():
        if rel not in current:
            events.append(
                {
                    "action": "deleted",
                    "file_path": rel,
                    "author_id": author_id,
                    "author_name": author_name,
                    "size_bytes": prev_meta.get("size_bytes", 0),
                    "sha256": "",
                    "summary": f"Removed {rel} from /shared",
                    "created_at": now_iso,
                }
            )

    _shared_snapshot = current
    return events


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
    return ensure_agent_directories(agent_id)


def get_shared_drive_path() -> Path:
    root = settings.habitat_storage_root
    shared = root / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    return shared


def _validate_command_safety(agent: AgentPersona, command: str) -> Optional[str]:
    for pat in _FORBIDDEN_PATTERNS:
        if pat.search(command):
            return "Blocked by Habitat Air-Gap / Safety boundary (no host secrets, DB internals, or unauthorized external attacks)."

    # Prevent reading another agent's private personal drive path directly
    lowered = command.lower().replace("\\", "/")
    for peer in AGENTS:
        if peer.id != agent.id and f"agents/{peer.id}" in lowered:
            return f"Permission denied: {peer.name}'s personal 30GB drive is private. Use /shared to collaborate."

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
            "TZ": settings.timezone_name,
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
    if cmd.startswith("$ "):
        cmd = cmd[2:].lstrip()
    if not cmd:
        return {
            "executed": False,
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "storage_used_bytes": 0,
            "shared_changes": [],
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
            "shared_changes": [],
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
            "shared_changes": [],
        }

    if settings.habitat_mode == "azure_cluster":
        res = await _exec_azure_linux_container(agent, cmd)
    else:
        res = await _exec_local_isolated(agent, cmd, agent_dir, shared_dir)

    updated_bytes = get_directory_size_bytes(agent_dir)
    shared_changes = detect_shared_changes(author_id=agent.id, author_name=agent.name)

    return {
        "executed": True,
        "os_type": agent.os,
        "command": cmd,
        "purpose": purpose,
        "exit_code": res["exit_code"],
        "stdout": res["stdout"][:2400],
        "stderr": res["stderr"][:1200],
        "storage_used_bytes": updated_bytes,
        "shared_changes": shared_changes,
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
        out, err = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        return {
            "exit_code": proc.returncode or 0,
            "stdout": out.decode("utf-8", errors="replace").strip(),
            "stderr": err.decode("utf-8", errors="replace").strip(),
        }
    except asyncio.TimeoutError:
        proc.kill()
        return {"exit_code": 124, "stdout": "", "stderr": "Command timed out (20s limit)."}


async def _exec_local_isolated(
    agent: AgentPersona, cmd: str, agent_dir: Path, shared_dir: Path
) -> Dict[str, Any]:
    env = _build_airgapped_env(agent, agent_dir, shared_dir)
    cwd = agent_dir / "workspace"

    try:
        if os.name != "nt" and shutil.which("bash"):
            proc = await asyncio.create_subprocess_exec(
                "bash",
                "-c",
                cmd,
                cwd=str(cwd),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        else:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                cwd=str(cwd),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=16.0)
            return {
                "exit_code": proc.returncode or 0,
                "stdout": out.decode("utf-8", errors="replace").strip(),
                "stderr": err.decode("utf-8", errors="replace").strip(),
            }
        except asyncio.TimeoutError:
            proc.kill()
            return {"exit_code": 124, "stdout": "", "stderr": "Command timed out (16s)."}
    except Exception as exc:
        return {"exit_code": 1, "stdout": "", "stderr": str(exc)}


def inspect_all_drives_for_hamza() -> Dict[str, Any]:
    """Read-only surveillance view across every resident's 30GB drive & the 20GB /shared Hub."""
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
                "generation": agent.generation,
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
            "path": "/shared",
            "quota_gb": settings.shared_storage_quota_gb,
            "used_bytes": shared_used,
            "used_mb": round(shared_used / (1024 * 1024), 2),
            "percent_used": round((shared_used / shared_quota_bytes) * 100, 4),
            "files": list_directory_files(shared_dir, max_files=30),
        },
    }
