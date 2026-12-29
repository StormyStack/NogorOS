from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from nogoros.config import settings
from nogoros.personas import AGENTS, SEED_AGENTS, AgentPersona, get_agent

logger = logging.getLogger(__name__)

# Block access to Azure IMDS, PostgreSQL 19 control plane, .env secrets, and unauthorized external attacks
_FORBIDDEN_PATTERNS = [
    re.compile(r"169\.254\.169\.254", re.IGNORECASE),  # Azure Instance Metadata Service
    re.compile(r":5432\b|babel_colony|babel_admin|hamza_wiretap", re.IGNORECASE),
    re.compile(
        r"(?<![A-Za-z0-9_])\.env(?![A-Za-z0-9_])"
        r"|GEMINI_API_KEY(?:_\d+|S)?|CF_API_TOKEN|GROQ_API_KEY|COHERE_API_KEY"
        r"|OPENROUTER_API_KEY|CEREBRAS_API_KEY|ZAI_API_KEY"
        r"|WIN_SERVER_ADMIN_PASSWORD|R2_SECRET_ACCESS_KEY|ADMIN_DASHBOARD_TOKEN",
        re.IGNORECASE,
    ),
    re.compile(r"\b(masscan|zmap|hping3)\b", re.IGNORECASE),
]

# Active offensive tools are restricted strictly to internal habitat_lan_net targets
_LAB_RESTRICTED_TOOLS = re.compile(
    r"\b(hydra|sqlmap|nikto|gobuster|ffuf|dirb|msfconsole)\b", re.IGNORECASE
)
_INTERNAL_LAB_TARGETS = re.compile(
    r"\b(winserver|win2025-bank-lab|stalwart-mail|nogor\.local|mail\.nogor\.local|localhost|127\.0\.0\.1"
    r"|172\.29\.\d{1,3}\.\d{1,3}|[a-z0-9_-]+-(?:ubuntu|kali)-box)\b",
    re.IGNORECASE,
)
_FOUNDING_AGENT_IDS = {a.id for a in SEED_AGENTS}

# In-memory baseline snapshot of /shared for automatic change detection
_shared_snapshot: Dict[str, Dict[str, Any]] = {}

# Two-way /shared <-> C:\WinServer\public sync guards (Azure cluster mode)
_SHARED_SYNC_MAX_BYTES = 25 * 1024 * 1024  # 25 MB per file cap for fast SCP sync
_SHARED_SYNC_SKIP_DIRS = {".git", "bin", "obj", "node_modules", "logs", "__pycache__", ".vs"}
_SHARED_SYNC_SKIP_EXTS = {
    ".vhdx",
    ".vhd",
    ".evtx",
    ".tmp",
    ".lock",
    ".swp",
    ".part",
    ".crdownload",
    ".dll",
    ".exe",
    ".pdb",
    ".nupkg",
    ".cache",
}
_shared_sync_lock = asyncio.Lock()
_initial_win_sync_done = False
_win_ad_isolation_done = False
_win_ad_isolation_lock = asyncio.Lock()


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


def ensure_windows_lab_directories() -> Path:
    win_dir = settings.win_server_storage_dir
    for sub in ("public", "lab", "scripts", "exports", "logs", "agents"):
        (win_dir / sub).mkdir(parents=True, exist_ok=True)
    for agent in AGENTS:
        (win_dir / "agents" / agent.id).mkdir(parents=True, exist_ok=True)
    readme = win_dir / "README_WIN2025_LAB.txt"
    if not readme.exists():
        readme.write_text(
            "=== SHARED HEADLESS WINDOWS SERVER 2025 DATACENTER CORE LAB ===\n"
            f"Hostname: {settings.win_server_host}\n"
            f"Edition: {settings.win_server_edition}\n"
            "Mode: Strictly headless CLI/PowerShell (NO Desktop Experience / NO GUI)\n"
            "License: Free 180-day Microsoft Evaluation ($0 cost)\n"
            f"Resources: {settings.win_server_cpus} vCPU | {settings.win_server_ram_gb} GB RAM | "
            f"{settings.win_server_disk_gb} GB thin-provisioned storage ({settings.win_server_agent_quota_gb} GB per agent)\n"
            "Network: habitat_lan_net (172.29.0.0/16) — isolated from IMDS & PostgreSQL.\n",
            encoding="utf-8",
        )
    return win_dir


def get_windows_agent_drive_path(agent_id: str) -> Path:
    win_dir = ensure_windows_lab_directories()
    agent_win_dir = win_dir / "agents" / agent_id
    agent_win_dir.mkdir(parents=True, exist_ok=True)
    return agent_win_dir


def ensure_habitat_directories() -> None:
    root = settings.habitat_storage_root
    shared = root / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "bd_cyber_intel").mkdir(parents=True, exist_ok=True)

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

    ensure_windows_lab_directories()
    for agent in AGENTS:
        ensure_agent_directories(agent.id)


def snapshot_shared_directory() -> Dict[str, Dict[str, Any]]:
    """Captures current metadata (size, mtime, sha256) of all files in /shared."""
    shared = get_shared_drive_path()
    snap: Dict[str, Dict[str, Any]] = {}
    for dirpath, dirnames, filenames in os.walk(shared):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SHARED_SYNC_SKIP_DIRS]
        for fname in filenames:
            if Path(fname).suffix.lower() in _SHARED_SYNC_SKIP_EXTS:
                continue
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


_VM_DISK_EXTENSIONS = {".img", ".qcow2", ".raw", ".vhd", ".vhdx", ".vmdk", ".iso", ".fd", ".vars"}


def get_directory_size_bytes(directory: Path, *, exclude_vm_disks: bool = False) -> int:
    if not directory.exists():
        return 0
    total = 0
    for dirpath, _, filenames in os.walk(directory):
        for fname in filenames:
            if exclude_vm_disks and Path(fname).suffix.lower() in _VM_DISK_EXTENSIONS:
                continue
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
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SHARED_SYNC_SKIP_DIRS]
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


def get_windows_lab_path() -> Path:
    return ensure_windows_lab_directories()


def _validate_command_safety(
    agent: AgentPersona, command: str, target: str = "linux"
) -> Optional[str]:
    for pat in _FORBIDDEN_PATTERNS:
        if pat.search(command):
            return "Blocked by Habitat Air-Gap / Safety boundary (no host secrets, IMDS, DB internals, or mass external scans)."

    if _LAB_RESTRICTED_TOOLS.search(command):
        if (target or "linux").strip().lower() != "windows" and not _INTERNAL_LAB_TARGETS.search(command):
            return (
                "Blocked: active testing tools are restricted strictly to authorized internal lab hosts "
                f"({settings.win_server_host} / 172.29.0.0/16)."
            )

    lowered = command.lower().replace("\\", "/")
    for peer in AGENTS:
        if peer.id != agent.id and (
            f"agents/{peer.id}" in lowered
            or f"/home/{peer.id}" in lowered
            or f"users/{peer.id}" in lowered
        ):
            return f"Permission denied: {peer.name}'s personal drive is private. Use /shared or C:\\WinServer\\public to collaborate."

    for admin_path in (
        "users/nogoros-admin",
        "winserver/backups",
        "winserver/ad",
        "programdata/ssh",
        "c:/oem",
    ):
        if admin_path in lowered:
            return "Permission denied: administrative system folders on WinServer are isolated. Use your personal folder or C:\\WinServer\\public."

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
    agent_id: str,
    command: str,
    purpose: str = "",
    target: str = "linux",
) -> Dict[str, Any]:
    agent = get_agent(agent_id)
    if agent is None:
        raise ValueError(f"Unknown agent_id: {agent_id}")

    norm_target = (target or "linux").strip().lower()
    if norm_target not in ("linux", "windows"):
        norm_target = "linux"

    cmd = (command or "").strip()
    if cmd.startswith("$ "):
        cmd = cmd[2:].lstrip()
    if not cmd:
        return {
            "executed": False,
            "target": norm_target,
            "os_type": "windows" if norm_target == "windows" else agent.os,
            "exit_code": 0,
            "stdout": "",
            "stderr": "",
            "storage_used_bytes": 0,
            "shared_changes": [],
        }

    agent_dir = get_agent_drive_path(agent.id)
    shared_dir = get_shared_drive_path()
    os_type = "windows" if norm_target == "windows" else agent.os
    target_host = settings.win_server_host if norm_target == "windows" else f"{agent.id}-linux-box"

    win_agent_dir = get_windows_agent_drive_path(agent.id)
    used_bytes = get_directory_size_bytes(
        win_agent_dir if norm_target == "windows" else agent_dir,
        exclude_vm_disks=True,
    )
    quota_gb = (
        settings.win_server_agent_quota_gb
        if norm_target == "windows"
        else settings.agent_storage_quota_gb
    )
    quota_bytes = quota_gb * (1024**3)
    if used_bytes >= quota_bytes:
        # Still allow cleanup/deletion commands (Remove-Item / rm) when over quota!
        is_cleanup = bool(
            re.search(r"\b(Remove-Item|rm|del|erase|Clear-Content|Clear-RecycleBin)\b", cmd, re.IGNORECASE)
        )
        if not is_cleanup:
            return {
                "executed": True,
                "target": norm_target,
                "target_host": target_host,
                "os_type": os_type,
                "command": cmd,
                "purpose": purpose,
                "exit_code": 122,
                "stdout": "",
                "stderr": f"Disk quota exceeded: {quota_gb} GB personal storage full.",
                "storage_used_bytes": used_bytes,
                "shared_changes": [],
            }

    violation = _validate_command_safety(agent, cmd, target=norm_target)
    if violation:
        return {
            "executed": True,
            "target": norm_target,
            "target_host": target_host,
            "os_type": os_type,
            "command": cmd,
            "purpose": purpose,
            "exit_code": 126,
            "stdout": "",
            "stderr": violation,
            "storage_used_bytes": used_bytes,
            "shared_changes": [],
        }

    if norm_target == "windows":
        if not settings.win_server_enabled:
            res = {
                "exit_code": 127,
                "stdout": "",
                "stderr": "Windows Server 2025 Core (winserver) is disabled by configuration.",
            }
        elif settings.habitat_mode == "azure_cluster":
            if not _initial_win_sync_done:
                await sync_all_shared_to_windows()
            res = await _exec_azure_windows_powershell(cmd, agent_id=agent.id)
            await sync_shared_from_windows()
        else:
            res = await _exec_local_windows_isolated(agent, cmd, shared_dir)
    elif settings.habitat_mode == "azure_cluster":
        res = await _exec_azure_linux_container(agent, cmd)
    else:
        res = await _exec_local_isolated(agent, cmd, agent_dir, shared_dir)

    updated_bytes = get_directory_size_bytes(
        win_agent_dir if norm_target == "windows" else agent_dir,
        exclude_vm_disks=True,
    )
    shared_changes = detect_shared_changes(author_id=agent.id, author_name=agent.name)

    if (
        norm_target == "linux"
        and settings.habitat_mode == "azure_cluster"
        and settings.win_server_enabled
        and shared_changes
    ):
        changed_rels = [
            ev["file_path"]
            for ev in shared_changes
            if ev.get("action") in ("created", "modified") and ev.get("file_path")
        ]
        if changed_rels:
            await sync_shared_files_to_windows(changed_rels)

    return {
        "executed": True,
        "target": norm_target,
        "target_host": target_host,
        "os_type": os_type,
        "command": cmd,
        "purpose": purpose,
        "exit_code": res["exit_code"],
        "stdout": res["stdout"][:2400],
        "stderr": res["stderr"][:1200],
        "storage_used_bytes": updated_bytes,
        "shared_changes": shared_changes,
    }


def _ssh_base_args(binary: str = "ssh") -> List[str]:
    port_flag = "-P" if binary == "scp" else "-p"
    args = [
        binary,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "ConnectTimeout=8",
        port_flag,
        str(settings.win_server_ssh_port),
    ]
    if settings.win_server_ssh_key_path:
        args.extend(["-i", settings.win_server_ssh_key_path])
    return args


def _is_syncable_shared_file(rel_posix: str, size_bytes: int) -> bool:
    if not rel_posix:
        return False
    parts = Path(rel_posix).parts
    if ".." in parts:
        return False
    if any(p.lower() in _SHARED_SYNC_SKIP_DIRS for p in parts[:-1]):
        return False
    if size_bytes > _SHARED_SYNC_MAX_BYTES:
        return False
    if Path(rel_posix).suffix.lower() in _SHARED_SYNC_SKIP_EXTS:
        return False
    return True


async def _run_scp(args: List[str], timeout: float = 20.0) -> bool:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            if proc.returncode != 0:
                logger.warning("SCP sync failed (%s): %s", proc.returncode, err.decode("utf-8", errors="replace").strip()[:300])
                return False
            return True
        except asyncio.TimeoutError:
            proc.kill()
            logger.warning("SCP sync timed out after %.1fs", timeout)
            return False
    except Exception as exc:
        logger.warning("SCP sync error: %s", exc)
        return False


async def sync_shared_files_to_windows(rel_paths: List[str]) -> Dict[str, Any]:
    """Pushes specific relative paths from Linux /shared to C:\\WinServer\\public on winserver via SCP."""
    if not (settings.habitat_mode == "azure_cluster" and settings.win_server_enabled):
        return {"synced": 0, "skipped": len(rel_paths)}

    shared_dir = get_shared_drive_path()
    eligible: List[tuple[str, Path]] = []
    for rel in rel_paths:
        clean_rel = rel.strip().lstrip("/").replace("\\", "/")
        fp = (shared_dir / clean_rel).resolve()
        try:
            fp.relative_to(shared_dir.resolve())
        except ValueError:
            continue
        if not fp.is_file():
            continue
        try:
            st = fp.stat()
        except OSError:
            continue
        if _is_syncable_shared_file(clean_rel, st.st_size):
            eligible.append((clean_rel, fp))

    if not eligible:
        return {"synced": 0, "skipped": len(rel_paths)}

    synced = 0
    async with _shared_sync_lock:
        # Ensure all target parent directories exist on Windows in a single SSH call
        parent_dirs = sorted(
            {
                "C:\\WinServer\\public" + ("\\" + str(Path(rel).parent).replace("/", "\\") if str(Path(rel).parent) != "." else "")
                for rel, _ in eligible
            }
        )
        mkdir_ps = "; ".join(
            f"New-Item -ItemType Directory -Force -Path '{d.replace(chr(39), chr(39)*2)}' -ErrorAction SilentlyContinue | Out-Null"
            for d in parent_dirs
        )
        await _exec_azure_windows_powershell(mkdir_ps, agent_id=None)

        remote_prefix = f"{settings.win_server_admin_user}@{settings.win_server_host}:C:/WinServer/public"
        for rel, fp in eligible:
            scp_args = _ssh_base_args("scp") + [str(fp), f"{remote_prefix}/{rel}"]
            if await _run_scp(scp_args):
                synced += 1

    return {"synced": synced, "skipped": len(rel_paths) - synced}


async def sync_all_shared_to_windows() -> Dict[str, Any]:
    """
    One-time catch-up sync of missing Linux /shared files to C:\\WinServer\\public.
    Never overwrites existing Windows files and skips Apps/ (whose canonical Git repo lives on WinServer)
    so deleted folders or newer commits on WinServer are never resurrected or clobbered on restart.
    """
    global _initial_win_sync_done
    if not (settings.habitat_mode == "azure_cluster" and settings.win_server_enabled):
        _initial_win_sync_done = True
        return {"synced": 0}

    existing_win_rels: set[str] = set()
    check_ps = (
        "$root = 'C:\\WinServer\\public'; "
        "if (-not (Test-Path $root)) { '[]'; exit 0 }; "
        "$rels = @(Get-ChildItem -Path $root -Recurse -File -ErrorAction SilentlyContinue | "
        "ForEach-Object { $_.FullName.Substring($root.Length).TrimStart('\\').Replace('\\','/').ToLowerInvariant() }); "
        "$rels | ConvertTo-Json -Compress"
    )
    res = await _exec_azure_windows_powershell(check_ps, agent_id=None)
    if res.get("exit_code") == 0 and res.get("stdout"):
        try:
            parsed = json.loads(res["stdout"])
            if isinstance(parsed, list):
                existing_win_rels = {str(x).lower() for x in parsed if x}
            elif isinstance(parsed, str) and parsed:
                existing_win_rels = {parsed.lower()}
        except Exception:
            pass

    shared_dir = get_shared_drive_path()
    rel_paths: List[str] = []
    for dirpath, dirnames, filenames in os.walk(shared_dir):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SHARED_SYNC_SKIP_DIRS]
        for fname in filenames:
            fp = Path(dirpath) / fname
            try:
                rel = fp.relative_to(shared_dir).as_posix()
                if rel.lower().startswith("apps/"):
                    continue
                if rel.lower() in existing_win_rels:
                    continue
                if _is_syncable_shared_file(rel, fp.stat().st_size):
                    rel_paths.append(rel)
            except OSError:
                continue

    _initial_win_sync_done = True
    if not rel_paths:
        return {"synced": 0}
    return await sync_shared_files_to_windows(rel_paths)


async def sync_shared_from_windows() -> Dict[str, Any]:
    """Pulls new or newer files from C:\\WinServer\\public on winserver back to Linux /shared via SCP."""
    if not (settings.habitat_mode == "azure_cluster" and settings.win_server_enabled):
        return {"pulled": 0}

    shared_dir = get_shared_drive_path()
    pulled = 0
    async with _shared_sync_lock:
        list_ps = (
            "$root = 'C:\\WinServer\\public'; "
            "if (-not (Test-Path $root)) { '[]'; exit 0 }; "
            "$items = @(Get-ChildItem -Path $root -Recurse -File -ErrorAction SilentlyContinue | "
            f"Where-Object {{ $_.Length -le {_SHARED_SYNC_MAX_BYTES} }} | "
            "ForEach-Object { "
            "$rel = $_.FullName.Substring($root.Length).TrimStart('\\').Replace('\\','/'); "
            "$epoch = [int64](([DateTimeOffset]$_.LastWriteTimeUtc).ToUnixTimeSeconds()); "
            "[PSCustomObject]@{ rel = $rel; size = [int64]$_.Length; mtime = $epoch } }); "
            "$items | ConvertTo-Json -Compress"
        )
        res = await _exec_azure_windows_powershell(list_ps, agent_id=None)
        if res.get("exit_code") != 0 or not res.get("stdout"):
            return {"pulled": 0}

        try:
            raw = json.loads(res["stdout"])
        except Exception:
            return {"pulled": 0}

        entries = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
        remote_prefix = f"{settings.win_server_admin_user}@{settings.win_server_host}:C:/WinServer/public"
        for item in entries:
            rel = str(item.get("rel") or "").strip().lstrip("/").replace("\\", "/")
            size = int(item.get("size") or 0)
            remote_mtime = int(item.get("mtime") or 0)
            if not _is_syncable_shared_file(rel, size):
                continue

            local_fp = (shared_dir / rel).resolve()
            try:
                local_fp.relative_to(shared_dir.resolve())
            except ValueError:
                continue

            needs_pull = not local_fp.exists()
            if not needs_pull:
                try:
                    local_mtime = int(local_fp.stat().st_mtime)
                    if remote_mtime > local_mtime + 2:
                        needs_pull = True
                except OSError:
                    needs_pull = True

            if not needs_pull:
                continue

            local_fp.parent.mkdir(parents=True, exist_ok=True)
            scp_args = _ssh_base_args("scp") + [f"{remote_prefix}/{rel}", str(local_fp)]
            if await _run_scp(scp_args):
                pulled += 1

    return {"pulled": pulled}


async def _exec_admin_windows_script_stdin(
    script_text: str,
    extra_env_agent: Optional[str] = None,
    timeout_sec: float = 120.0,
) -> Dict[str, Any]:
    """
    Runs a trusted control-plane PowerShell script as nogoros-admin over stdin
    (no 32KB cmdline limit; preserves blank lines, here-strings, and param() blocks in PS 5.1).
    """
    import base64

    prefix = ""
    if extra_env_agent:
        safe_extra = re.sub(r"[^a-z0-9_]", "", extra_env_agent.lower())
        if safe_extra:
            prefix = f"$env:NOGOROS_EXTRA_AGENT = '{safe_extra}'; "

    runner = (
        f"{prefix}"
        "$ProgressPreference = 'SilentlyContinue'; "
        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$sb = [ScriptBlock]::Create([Console]::In.ReadToEnd()); "
        "& $sb"
    )
    encoded_runner = base64.b64encode(runner.encode("utf-16le")).decode("ascii")
    payload = script_text.encode("utf-8")
    ssh_args = _ssh_base_args("ssh") + [
        f"{settings.win_server_admin_user}@{settings.win_server_host}",
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-OutputFormat",
        "Text",
        "-EncodedCommand",
        encoded_runner,
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *ssh_args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(input=payload), timeout=timeout_sec)
            return {
                "exit_code": proc.returncode or 0,
                "stdout": out.decode("utf-8", errors="replace").strip(),
                "stderr": err.decode("utf-8", errors="replace").strip(),
            }
        except asyncio.TimeoutError:
            proc.kill()
            return {"exit_code": 124, "stdout": "", "stderr": f"Admin setup script timed out ({int(timeout_sec)}s)."}
    except Exception as exc:
        return {"exit_code": 1, "stdout": "", "stderr": str(exc)}


async def ensure_windows_ad_isolation(extra_agent_id: Optional[str] = None) -> bool:
    """Applies infra/windows-server/isolate-ad-and-public.ps1 once (or when provisioning a new Gen-2 AD user)."""
    global _win_ad_isolation_done
    if not (settings.habitat_mode == "azure_cluster" and settings.win_server_enabled):
        return True

    async with _win_ad_isolation_lock:
        if _win_ad_isolation_done and not extra_agent_id:
            return True

        script_path: Optional[Path] = None
        for cand in (
            settings.root_dir / "infra" / "windows-server" / "isolate-ad-and-public.ps1",
            Path("/app/infra/windows-server/isolate-ad-and-public.ps1"),
        ):
            if cand.is_file():
                script_path = cand
                break

        if script_path is None:
            logger.warning("isolate-ad-and-public.ps1 not found; skipping automatic AD isolation sync.")
            return False

        script_text = script_path.read_text(encoding="utf-8")
        res = await _exec_admin_windows_script_stdin(
            script_text, extra_env_agent=extra_agent_id, timeout_sec=120.0
        )
        if res.get("exit_code") == 0 and "AD_ISOLATION_AND_PUBLIC_READY" in (res.get("stdout") or ""):
            _win_ad_isolation_done = True
            return True
        logger.warning(
            "WinServer AD isolation script returned exit=%s stderr=%s",
            res.get("exit_code"),
            (res.get("stderr") or "")[:300],
        )
        return False


async def _exec_azure_windows_powershell(
    cmd: str, agent_id: Optional[str] = None, timeout_sec: float = 75.0
) -> Dict[str, Any]:
    """
    Executes non-interactive PowerShell over OpenSSH on headless WinServer.
    - When agent_id is set: connects STRICTLY as the isolated non-admin AD user `<agent_id>@winserver`
      (NEVER as nogoros-admin) and enforces the 5 GB personal folder quota.
    - When agent_id is None: internal control-plane operations (backups, /shared sync) run as nogoros-admin.
    """
    import base64

    if agent_id is not None:
        safe_id = re.sub(r"[^a-z0-9_]", "", str(agent_id).lower())
        if not safe_id:
            return {"exit_code": 126, "stdout": "", "stderr": "Invalid agent_id for isolated AD execution."}
        await ensure_windows_ad_isolation()
        ssh_user = safe_id
        quota_bytes = settings.win_server_agent_quota_gb * (1024**3)
        is_cleanup = "1" if re.search(
            r"\b(Remove-Item|rm|del|erase|Clear-Content|Clear-RecycleBin)\b", cmd, re.IGNORECASE
        ) else "0"
        wrapped_cmd = (
            "$ProgressPreference = 'SilentlyContinue'; "
            f"$agDir = 'C:\\WinServer\\Agents\\{safe_id}'; "
            "New-Item -ItemType Directory -Force -Path $agDir -ErrorAction SilentlyContinue | Out-Null; "
            "$agUsed = [int64]((Get-ChildItem -Path $agDir -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum); "
            f"if (($agUsed -ge {quota_bytes}) -and ('{is_cleanup}' -ne '1')) {{ "
            f"[Console]::Error.WriteLine('Disk quota exceeded on winserver: {safe_id} used ' + [math]::Round($agUsed/1GB,2) + ' GB / {settings.win_server_agent_quota_gb} GB limit in ' + $agDir); "
            "exit 122 }; "
            "$env:AGENT_WIN_DIR = $agDir; "
            "$env:WIN_PUBLIC_DIR = 'C:\\WinServer\\public'; "
            "if ((Test-Path 'C:\\Program Files\\Git\\cmd') -and ($env:Path -notlike '*Program Files\\Git\\cmd*')) { $env:Path += ';C:\\Program Files\\Git\\cmd' }; "
            "Set-Location -LiteralPath $agDir -ErrorAction SilentlyContinue; "
            f"{cmd}"
        )
    else:
        safe_id = ""
        ssh_user = settings.win_server_admin_user
        wrapped_cmd = cmd

    encoded = base64.b64encode(wrapped_cmd.encode("utf-16le")).decode("ascii")

    async def _run_ssh_once() -> Dict[str, Any]:
        ssh_args = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "ConnectTimeout=8",
            "-p",
            str(settings.win_server_ssh_port),
        ]
        if settings.win_server_ssh_key_path:
            ssh_args.extend(["-i", settings.win_server_ssh_key_path])
        ssh_args.extend(
            [
                f"{ssh_user}@{settings.win_server_host}",
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-OutputFormat",
                "Text",
                "-EncodedCommand",
                encoded,
            ]
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *ssh_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
                return {
                    "exit_code": proc.returncode or 0,
                    "stdout": out.decode("utf-8", errors="replace").strip(),
                    "stderr": err.decode("utf-8", errors="replace").strip(),
                }
            except asyncio.TimeoutError:
                proc.kill()
                return {
                    "exit_code": 124,
                    "stdout": "",
                    "stderr": f"Windows Server PowerShell command timed out ({int(timeout_sec)}s limit).",
                }
        except FileNotFoundError:
            return {
                "exit_code": 127,
                "stdout": "",
                "stderr": "ssh client not installed in nogoros-core container for winserver execution.",
            }
        except Exception as exc:
            return {"exit_code": 1, "stdout": "", "stderr": str(exc)}

    res = await _run_ssh_once()
    # If an isolated agent SSH login fails with 255 (e.g. new Gen-2 child AD user not yet provisioned),
    # provision the non-admin AD account/key via trusted script and retry STILL as `<safe_id>@winserver`.
    if agent_id is not None and res.get("exit_code") == 255:
        if await ensure_windows_ad_isolation(extra_agent_id=safe_id):
            res = await _run_ssh_once()
    return res


async def _exec_local_windows_isolated(
    agent: AgentPersona, cmd: str, shared_dir: Path
) -> Dict[str, Any]:
    """Runs non-interactive PowerShell inside the agent's 5GB local windows_server/agents/<id> sandbox directory."""
    win_lab = get_windows_agent_drive_path(agent.id)
    win_lab.mkdir(parents=True, exist_ok=True)
    env = _build_airgapped_env(agent, win_lab, shared_dir)
    env["TARGET_OS"] = "windows"
    env["WIN_SERVER_HOST"] = settings.win_server_host
    env["WIN_SERVER_EDITION"] = settings.win_server_edition
    env["WINSERVER_ROOT"] = str(get_windows_lab_path() / "lab")
    env["AGENT_WIN_DIR"] = str(win_lab)
    env["WIN_PUBLIC_DIR"] = str(get_windows_lab_path() / "public")

    shell_bin = shutil.which("pwsh") or shutil.which("powershell")
    if not shell_bin:
        return {
            "exit_code": 127,
            "stdout": "",
            "stderr": "PowerShell (pwsh/powershell) not found in local sandbox environment.",
        }

    try:
        proc = await asyncio.create_subprocess_exec(
            shell_bin,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            cmd,
            cwd=str(win_lab),
            env=env,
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
            return {"exit_code": 124, "stdout": "", "stderr": "PowerShell command timed out (20s)."}
    except Exception as exc:
        return {"exit_code": 1, "stdout": "", "stderr": str(exc)}


async def _exec_azure_linux_container(agent: AgentPersona, cmd: str) -> Dict[str, Any]:
    async def _run_docker(args: List[str]) -> Dict[str, Any]:
        proc = await asyncio.create_subprocess_exec(
            *args,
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

    if agent.id in _FOUNDING_AGENT_IDS:
        container_name = f"nogoros_linux_{agent.id}"
        res = await _run_docker(
            [
                "docker",
                "exec",
                "-w",
                f"/home/{agent.id}/workspace",
                container_name,
                "bash",
                "-lc",
                cmd,
            ]
        )
        if res["exit_code"] == 0 or "No such container" not in res["stderr"]:
            return res

    # Gen-2+ dynamic child agents (or missing container) share an existing founding container
    # inside habitat_lan_net with an isolated home directory (zero extra container RAM overhead).
    host_id = next((pid for pid in agent.parent_ids if pid in _FOUNDING_AGENT_IDS), "rifat")
    safe_id = re.sub(r"[^a-z0-9_]", "", agent.id.lower()) or "gen2"
    gen2_home = f"/var/local/gen2_agents/{safe_id}"
    gen2_ws = f"{gen2_home}/workspace"
    wrapped = f"mkdir -p '{gen2_ws}' && cd '{gen2_ws}' && {cmd}"
    return await _run_docker(
        [
            "docker",
            "exec",
            "-e",
            f"HOME={gen2_home}",
            f"nogoros_linux_{host_id}",
            "bash",
            "-lc",
            wrapped,
        ]
    )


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
    win_agent_quota_bytes = max(1, settings.win_server_agent_quota_gb) * (1024**3)
    for agent in AGENTS:
        drive = get_agent_drive_path(agent.id)
        used = get_directory_size_bytes(drive)
        win_drive = get_windows_agent_drive_path(agent.id)
        win_ag_used = get_directory_size_bytes(win_drive, exclude_vm_disks=True)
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
                "win_quota_gb": settings.win_server_agent_quota_gb,
                "win_used_bytes": win_ag_used,
                "win_used_mb": round(win_ag_used / (1024 * 1024), 2),
                "win_percent_used": round((win_ag_used / win_agent_quota_bytes) * 100, 4),
                "recent_files": files,
            }
        )

    shared_dir = get_shared_drive_path()
    shared_used = get_directory_size_bytes(shared_dir)
    win_dir = get_windows_lab_path()
    win_used = get_directory_size_bytes(win_dir, exclude_vm_disks=True)
    win_quota_bytes = max(1, settings.win_server_disk_gb) * (1024**3)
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
        "windows_server_lab": {
            "enabled": settings.win_server_enabled,
            "hostname": settings.win_server_host,
            "edition": settings.win_server_edition,
            "os": "windows",
            "headless": True,
            "license": "Free 180-day Microsoft Evaluation ($0)",
            "vcpu": settings.win_server_cpus,
            "ram_gb": settings.win_server_ram_gb,
            "quota_gb": settings.win_server_disk_gb,
            "per_agent_quota_gb": settings.win_server_agent_quota_gb,
            "used_bytes": win_used,
            "used_mb": round(win_used / (1024 * 1024), 2),
            "percent_used": round((win_used / win_quota_bytes) * 100, 4),
            "files": [
                f
                for f in list_directory_files(win_dir, max_files=35)
                if Path(f["path"]).suffix.lower() not in _VM_DISK_EXTENSIONS
            ][:25],
        },
    }
