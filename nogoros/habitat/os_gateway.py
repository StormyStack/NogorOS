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
from nogoros.db.ad_credentials import ensure_agent_ad_credentials, get_agent_ad_credential
from nogoros.db.pool import get_db_backend
from nogoros.personas import AGENTS, SEED_AGENTS, AgentPersona, get_agent

logger = logging.getLogger(__name__)

# Block access to Azure IMDS, PostgreSQL 19 control plane, .env secrets, and unauthorized external attacks
_FORBIDDEN_PATTERNS = [
    re.compile(r"169\.254\.169\.254", re.IGNORECASE),  # Azure Instance Metadata Service
    re.compile(r":5432\b|babel_colony|babel_admin|hamza_wiretap", re.IGNORECASE),
    re.compile(
        r"(?<![A-Za-z0-9_])\.env(?![A-Za-z0-9_])"
        r"|GEMINI_API_KEY(?:_\d+|S)?|CF_API_TOKEN|GROQ_API_KEY|COHERE_API_KEY"
        r"|OPENROUTER_API_KEY|CEREBRAS_API_KEY|ZAI_API_KEY|GUARDIAN_API_KEY"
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
    r"\b(winserver|stalwart-mail|nogor\.local|mail\.nogor\.local|localhost|127\.0\.0\.1"
    r"|172\.29\.\d{1,3}\.\d{1,3}|[a-z0-9_-]+-(?:ubuntu|kali)-box)\b",
    re.IGNORECASE,
)
_FOUNDING_AGENT_IDS = {a.id for a in SEED_AGENTS}

# In-memory baseline snapshot of /shared for automatic change detection
_shared_snapshot: Dict[str, Dict[str, Any]] = {}
# Cache (size_bytes, mtime_ns) -> sha256 so unchanged files in /shared are never re-read from disk
_sha256_stat_cache: Dict[str, tuple[int, int, str]] = {}

# Two-way /shared <-> C:\WinServer\public sync guards (Azure cluster mode)
_SHARED_SYNC_MAX_BYTES = 25 * 1024 * 1024  # 25 MB per file cap for fast SCP sync
_SHARED_SCP_CONCURRENCY = 4  # Bounded parallel SCP transfers
_MAX_WRITE_CONTENT_BYTES = 512 * 1024  # 512 KB cap for structured os_action.write_content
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
_win_guardian_setup_done = False
_win_guardian_setup_lock = asyncio.Lock()


def _file_sha256(fp: Path, max_bytes: int = 8 * 1024 * 1024) -> str:
    try:
        st = fp.stat()
        key = str(fp)
        cached = _sha256_stat_cache.get(key)
        if cached is not None and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
            return cached[2]
        if st.st_size > max_bytes:
            digest = f"size:{st.st_size}:mtime:{int(st.st_mtime)}"
        else:
            h = hashlib.sha256()
            with fp.open("rb") as f:
                while chunk := f.read(65536):
                    h.update(chunk)
            digest = h.hexdigest()
        if len(_sha256_stat_cache) > 4096:
            _sha256_stat_cache.clear()
        _sha256_stat_cache[key] = (st.st_size, st.st_mtime_ns, digest)
        return digest
    except OSError:
        return ""


def _truncate_head_tail(text: str, max_chars: int, head_ratio: float = 0.38) -> str:
    """
    Preserves both the start and the critical tail (compiler errors / stack traces / final status)
    when command STDOUT/STDERR exceeds max_chars.
    """
    if not text or len(text) <= max_chars:
        return text or ""
    marker = f"\n...[truncated {len(text) - max_chars} chars]...\n"
    usable = max(80, max_chars - len(marker))
    head_len = max(40, int(usable * head_ratio))
    tail_len = max(40, usable - head_len)
    return text[:head_len] + marker + text[-tail_len:]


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
            "=== SHARED WINDOWS SERVER 2025 DATACENTER DESKTOP EXPERIENCE LAB ===\n"
            f"Hostname: {settings.win_server_host}\n"
            f"Edition: {settings.win_server_edition}\n"
            "Agent access: OpenSSH/PowerShell by default; optional interactive RDP is permitted when a task needs the desktop and an RDP client is available.\n"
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
            f"=== COLONY SHARED STORAGE HUB (/shared · {settings.shared_storage_quota_gb} GB QUOTA) ===\n"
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
        "winserver/guardian",
        "programdata/ssh",
        "c:/oem",
    ):
        if admin_path in lowered:
            return "Permission denied: administrative system folders on WinServer are isolated. Use your personal folder or C:\\WinServer\\public."

    return None


def _validate_write_path_safety(
    agent: AgentPersona, write_path: str, write_content: str, target: str = "linux"
) -> Optional[str]:
    wpath = (write_path or "").strip()
    if not wpath:
        return "Permission denied: write_path cannot be empty."
    if len((write_content or "").encode("utf-8")) > _MAX_WRITE_CONTENT_BYTES:
        return f"Blocked: write_content exceeds {_MAX_WRITE_CONTENT_BYTES // 1024} KB limit."

    norm = wpath.replace("\\", "/")
    if ".." in Path(norm).parts:
        return "Permission denied: path traversal ('..') is not allowed in write_path."

    cmd_violation = _validate_command_safety(agent, wpath, target=target)
    if cmd_violation:
        return cmd_violation

    low = norm.lower()
    norm_target = (target or "linux").strip().lower()
    if norm_target == "windows":
        is_abs_win = bool(re.match(r"^[a-z]:/", low)) or low.startswith("//") or low.startswith("/")
        if is_abs_win:
            allowed_prefixes = (
                "c:/winserver/public/",
                f"c:/winserver/agents/{agent.id.lower()}/",
            )
            if not low.startswith(allowed_prefixes):
                return (
                    "Permission denied: Windows write_path must be inside C:\\WinServer\\public\\ "
                    f"or your private C:\\WinServer\\Agents\\{agent.id}\\ folder."
                )
        if low.startswith(("c:/winserver/public/bin/", "c:/winserver/public/guardian_cli/")):
            return (
                "Permission denied: C:\\WinServer\\public\\bin\\ and guardian_cli\\ hold system-managed CLI binaries "
                "(e.g. ask-guardian) and are read/execute-only for agents."
            )
        if low.startswith("c:/winserver/public/apps/live/") and Path(low).suffix in (".cs", ".csproj"):
            return (
                "Blocked: Never write .cs or .csproj source files into Apps\\live\\ — "
                "keep source under C:\\WinServer\\public\\Apps\\project\\ and deploy via dotnet publish."
            )
        return None

    if low.startswith("/"):
        allowed_linux = ("/shared/", f"/home/{agent.id.lower()}/")
        if not low.startswith(allowed_linux):
            return (
                f"Permission denied: Linux write_path must be relative or inside /shared/ or /home/{agent.id}/."
            )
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
    write_path: str = "",
    write_content: Optional[str] = None,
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
    wpath = (write_path or "").strip()
    has_write = bool(wpath and write_content is not None)
    logged_cmd = (f"[write {wpath}] {cmd}".strip() if has_write else cmd)

    if not cmd and not has_write:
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
    target_quota_dir = win_agent_dir if norm_target == "windows" else agent_dir
    used_bytes = await asyncio.to_thread(
        get_directory_size_bytes,
        target_quota_dir,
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
            cmd and re.search(r"\b(Remove-Item|rm|del|erase|Clear-Content|Clear-RecycleBin)\b", cmd, re.IGNORECASE)
        )
        if not is_cleanup:
            return {
                "executed": True,
                "target": norm_target,
                "target_host": target_host,
                "os_type": os_type,
                "command": logged_cmd,
                "purpose": purpose,
                "exit_code": 122,
                "stdout": "",
                "stderr": f"Disk quota exceeded: {quota_gb} GB personal storage full.",
                "storage_used_bytes": used_bytes,
                "shared_changes": [],
            }

    violation = (
        _validate_write_path_safety(agent, wpath, write_content or "", target=norm_target)
        if has_write
        else None
    )
    if not violation and cmd:
        violation = _validate_command_safety(agent, cmd, target=norm_target)
    if violation:
        return {
            "executed": True,
            "target": norm_target,
            "target_host": target_host,
            "os_type": os_type,
            "command": logged_cmd,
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
                "stderr": "Windows Server 2025 (winserver) is disabled by configuration.",
            }
        elif settings.habitat_mode == "azure_cluster":
            if not _initial_win_sync_done:
                await sync_all_shared_to_windows()
            res = await _exec_azure_windows_powershell(
                cmd,
                agent_id=agent.id,
                write_path=wpath if has_write else "",
                write_content=write_content if has_write else None,
            )
            await sync_shared_from_windows()
        else:
            res = await _exec_local_windows_isolated(
                agent,
                cmd,
                shared_dir,
                write_path=wpath if has_write else "",
                write_content=write_content if has_write else None,
            )
    elif settings.habitat_mode == "azure_cluster":
        res = await _exec_azure_linux_container(
            agent,
            cmd,
            write_path=wpath if has_write else "",
            write_content=write_content if has_write else None,
        )
    else:
        res = await _exec_local_isolated(
            agent,
            cmd,
            agent_dir,
            shared_dir,
            write_path=wpath if has_write else "",
            write_content=write_content if has_write else None,
        )

    updated_bytes, shared_changes = await asyncio.gather(
        asyncio.to_thread(
            get_directory_size_bytes,
            target_quota_dir,
            exclude_vm_disks=True,
        ),
        asyncio.to_thread(
            detect_shared_changes,
            author_id=agent.id,
            author_name=agent.name,
        ),
    )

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
        "command": logged_cmd,
        "purpose": purpose,
        "exit_code": res["exit_code"],
        "stdout": _truncate_head_tail(res["stdout"], 2400),
        "stderr": _truncate_head_tail(res["stderr"], 1200),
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
    ]
    # Enable OpenSSH connection multiplexing on Linux control-plane container to eliminate
    # repeated TCP + SSH key-exchange handshakes across iterative PowerShell & SCP calls
    if os.name != "nt" and os.path.isdir("/tmp"):
        args.extend(
            [
                "-o",
                "ControlMaster=auto",
                "-o",
                "ControlPersist=60s",
                "-o",
                "ControlPath=/tmp/nogoros-ssh-%r@%h:%p",
            ]
        )
    args.extend([port_flag, str(settings.win_server_ssh_port)])
    if settings.win_server_ssh_key_path:
        args.extend(["-i", settings.win_server_ssh_key_path])
    return args


def _windows_admin_upn() -> str:
    username = settings.win_server_admin_user
    if "@" in username:
        return username
    return f"{username}@{settings.win_server_ad_domain}"


async def _run_asyncssh_password(
    username: str,
    password: str,
    remote_command: str,
    stdin_bytes: Optional[bytes] = None,
    timeout_sec: float = 75.0,
) -> Dict[str, Any]:
    import asyncssh

    try:
        async with asyncssh.connect(
            settings.win_server_host,
            port=settings.win_server_ssh_port,
            username=username,
            password=password,
            client_keys=[],
            known_hosts=None,
            login_timeout=8,
            encoding=None,
        ) as conn:
            result = await asyncio.wait_for(
                conn.run(remote_command, input=stdin_bytes, check=False),
                timeout=timeout_sec,
            )
        exit_code = result.exit_status
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if exit_code is None and not stderr:
            stderr = "SSH command completed without an exit status."
        return {
            "exit_code": int(exit_code) if exit_code is not None else 255,
            "stdout": result.stdout.decode("utf-8", errors="replace").strip(),
            "stderr": stderr,
        }
    except asyncio.TimeoutError:
        return {
            "exit_code": 124,
            "stdout": "",
            "stderr": f"Windows Server PowerShell command timed out ({int(timeout_sec)}s limit).",
        }
    except asyncssh.Error as exc:
        return {"exit_code": 255, "stdout": "", "stderr": str(exc)}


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
    if settings.win_server_admin_password and len(args) >= 2:
        import asyncssh

        src, dst = args[-2], args[-1]
        prefix = f"{settings.win_server_host}:"
        try:
            async with asyncssh.connect(
                settings.win_server_host,
                port=settings.win_server_ssh_port,
                username=_windows_admin_upn(),
                password=settings.win_server_admin_password,
                client_keys=[],
                known_hosts=None,
                login_timeout=8,
            ) as conn:
                if src.startswith(prefix):
                    await asyncio.wait_for(
                        asyncssh.scp((conn, src[len(prefix):]), dst),
                        timeout=timeout,
                    )
                elif dst.startswith(prefix):
                    await asyncio.wait_for(
                        asyncssh.scp(src, (conn, dst[len(prefix):])),
                        timeout=timeout,
                    )
                else:
                    return False
            return True
        except asyncio.TimeoutError:
            logger.warning("SCP sync timed out after %.1fs", timeout)
            return False
        except Exception as exc:
            logger.warning("SCP sync failed: %s", exc)
            return False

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

        remote_prefix = f"{settings.win_server_host}:C:/WinServer/public"
        sem = asyncio.Semaphore(_SHARED_SCP_CONCURRENCY)

        async def _push_one(rel: str, fp: Path) -> bool:
            async with sem:
                scp_args = _ssh_base_args("scp") + [
                    "-o",
                    f"User={_windows_admin_upn()}",
                    str(fp),
                    f"{remote_prefix}/{rel}",
                ]
                return await _run_scp(scp_args)

        results = await asyncio.gather(*(_push_one(rel, fp) for rel, fp in eligible))
        synced = sum(1 for ok in results if ok)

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
            "$skipDirs = @('.git','bin','obj','node_modules','logs','.vs','__pycache__'); "
            "$skipExts = @('.vhdx','.vhd','.evtx','.tmp','.lock','.swp','.part','.crdownload','.dll','.exe','.pdb','.nupkg','.cache'); "
            "$items = @(Get-ChildItem -Path $root -Recurse -File -ErrorAction SilentlyContinue | "
            f"Where-Object {{ $_.Length -le {_SHARED_SYNC_MAX_BYTES} -and ($skipExts -notcontains $_.Extension.ToLower()) -and "
            "($_.FullName -notmatch '(?i)\\\\Apps\\\\live\\\\') -and "
            "(-not (($_.DirectoryName.Substring($root.Length).TrimStart('\\').Split('\\') | Where-Object { $skipDirs -contains $_.ToLower() }))) } | "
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
        remote_prefix = f"{settings.win_server_host}:C:/WinServer/public"
        remote_apps_rels: set[str] = set()
        pull_targets: List[tuple[str, Path]] = []

        for item in entries:
            rel = str(item.get("rel") or "").strip().lstrip("/").replace("\\", "/")
            size = int(item.get("size") or 0)
            remote_mtime = int(item.get("mtime") or 0)
            if not _is_syncable_shared_file(rel, size):
                continue
            if rel.lower().startswith("apps/"):
                remote_apps_rels.add(rel.lower())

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

            if needs_pull:
                local_fp.parent.mkdir(parents=True, exist_ok=True)
                pull_targets.append((rel, local_fp))

        if pull_targets:
            sem = asyncio.Semaphore(_SHARED_SCP_CONCURRENCY)

            async def _pull_one(rel: str, local_fp: Path) -> bool:
                async with sem:
                    scp_args = _ssh_base_args("scp") + [
                        "-o",
                        f"User={_windows_admin_upn()}",
                        f"{remote_prefix}/{rel}",
                        str(local_fp),
                    ]
                    return await _run_scp(scp_args)

            pull_results = await asyncio.gather(*(_pull_one(r, lfp) for r, lfp in pull_targets))
            pulled = sum(1 for ok in pull_results if ok)

        # Prune stale local /shared/Apps/* files that were deleted or renamed on canonical WinServer Apps/
        local_apps_dir = shared_dir / "Apps"
        if local_apps_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(local_apps_dir):
                dirnames[:] = [d for d in dirnames if d.lower() not in _SHARED_SYNC_SKIP_DIRS]
                for fname in filenames:
                    lfp = Path(dirpath) / fname
                    try:
                        rel_app = lfp.relative_to(shared_dir).as_posix()
                        if (
                            _is_syncable_shared_file(rel_app, lfp.stat().st_size)
                            and rel_app.lower() not in remote_apps_rels
                        ):
                            lfp.unlink(missing_ok=True)
                    except OSError:
                        pass

    return {"pulled": pulled}


async def _exec_admin_windows_script_stdin(
    script_text: str,
    extra_env_agent: Optional[str] = None,
    extra_env: Optional[Dict[str, str]] = None,
    timeout_sec: float = 120.0,
) -> Dict[str, Any]:
    """
    Runs a trusted control-plane PowerShell script as nogoros-admin over stdin
    (no 32KB cmdline limit; preserves blank lines, here-strings, and param() blocks in PS 5.1).
    """
    import base64

    env_values: Dict[str, str] = {}
    if extra_env_agent:
        safe_extra = re.sub(r"[^a-z0-9_]", "", extra_env_agent.lower())
        if safe_extra:
            env_values["NOGOROS_EXTRA_AGENT"] = safe_extra
    if extra_env:
        for env_k, env_v in extra_env.items():
            if re.match(r"^[A-Z_][A-Z0-9_]*$", env_k) and env_v is not None:
                env_values[env_k] = str(env_v)

    runner = (
        "$ProgressPreference = 'SilentlyContinue'; "
        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$request = [Console]::In.ReadToEnd() | ConvertFrom-Json -ErrorAction Stop; "
        "foreach ($entry in $request.environment.PSObject.Properties) { "
        "Set-Item -Path ('Env:' + $entry.Name) -Value ([string]$entry.Value) }; "
        "$sb = [ScriptBlock]::Create([string]$request.script); "
        "& $sb"
    )
    encoded_runner = base64.b64encode(runner.encode("utf-16le")).decode("ascii")
    payload = json.dumps(
        {"environment": env_values, "script": script_text.lstrip("\ufeff")},
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if settings.win_server_admin_password:
        remote_command = (
            "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass "
            f"-OutputFormat Text -EncodedCommand {encoded_runner}"
        )
        return await _run_asyncssh_password(
            username=_windows_admin_upn(),
            password=settings.win_server_admin_password,
            remote_command=remote_command,
            stdin_bytes=payload,
            timeout_sec=timeout_sec,
        )
    ssh_args = _ssh_base_args("ssh") + [
        "-l",
        _windows_admin_upn(),
        settings.win_server_host,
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
    if get_db_backend() != "postgresql_19":
        raise RuntimeError(
            "Windows agent AD credentials require the PostgreSQL backend; "
            "refusing to use ephemeral in-memory credentials."
        )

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
        agent_ids = [agent.id for agent in AGENTS]
        if extra_agent_id:
            agent_ids.append(extra_agent_id)
        credentials = await ensure_agent_ad_credentials(agent_ids)
        password_map = {
            agent_id: credential["password"]
            for agent_id, credential in credentials.items()
        }
        res = await _exec_admin_windows_script_stdin(
            script_text,
            extra_env_agent=extra_agent_id,
            extra_env={
                "NOGOROS_AGENT_CREDENTIALS_JSON": json.dumps(password_map, separators=(",", ":")),
                "NOGOROS_REQUIRE_AD": "true",
            },
            timeout_sec=900.0,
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


def _build_guardian_admin_env() -> Dict[str, str]:
    """
    Collects air-gapped LLM provider credentials for the privileged Guardian Agent on winserver.
    Selects the LAST Gemini API key in the rotation pool first so Guardian barely touches key #1,
    plus Groq / OpenRouter / Z.ai fallbacks. Passed strictly over nogoros-admin SSH (never visible to residents).
    """
    env_vars: Dict[str, str] = {
        "NOGOROS_GUARDIAN_PROVIDER": settings.guardian_provider or "gemini",
        "NOGOROS_GUARDIAN_MODEL": settings.guardian_model or "gemini-2.5-flash",
        "NOGOROS_GUARDIAN_PORT": str(settings.guardian_gateway_port),
    }
    gem_keys = settings.providers["gemini"].active_keys if "gemini" in settings.providers else []
    groq_key = settings.providers["groq"].api_key if "groq" in settings.providers else ""
    or_key = settings.providers["openrouter"].api_key if "openrouter" in settings.providers else ""
    zai_key = settings.providers["zai"].api_key if "zai" in settings.providers else ""

    if settings.guardian_api_key_override:
        prov = (settings.guardian_provider or "gemini").lower()
        if prov == "groq":
            env_vars["NOGOROS_GUARDIAN_GROQ_KEY"] = settings.guardian_api_key_override
        elif prov == "openrouter":
            env_vars["NOGOROS_GUARDIAN_OPENROUTER_KEY"] = settings.guardian_api_key_override
        elif prov == "zai":
            env_vars["NOGOROS_GUARDIAN_ZAI_KEY"] = settings.guardian_api_key_override
        else:
            env_vars["NOGOROS_GUARDIAN_GEMINI_KEY"] = settings.guardian_api_key_override
    if gem_keys and "NOGOROS_GUARDIAN_GEMINI_KEY" not in env_vars:
        env_vars["NOGOROS_GUARDIAN_GEMINI_KEY"] = gem_keys[-1]
    if groq_key and "NOGOROS_GUARDIAN_GROQ_KEY" not in env_vars:
        env_vars["NOGOROS_GUARDIAN_GROQ_KEY"] = groq_key
    if or_key and "NOGOROS_GUARDIAN_OPENROUTER_KEY" not in env_vars:
        env_vars["NOGOROS_GUARDIAN_OPENROUTER_KEY"] = or_key
    if zai_key and "NOGOROS_GUARDIAN_ZAI_KEY" not in env_vars:
        env_vars["NOGOROS_GUARDIAN_ZAI_KEY"] = zai_key
    return env_vars


async def ensure_windows_guardian_agent() -> bool:
    """Provisions and verifies the privileged SYSTEM Guardian Agent Gateway (:8642) on winserver once."""
    global _win_guardian_setup_done
    if not (
        settings.habitat_mode == "azure_cluster"
        and settings.win_server_enabled
        and settings.guardian_enabled
    ):
        return True

    async with _win_guardian_setup_lock:
        if _win_guardian_setup_done:
            return True

        script_path: Optional[Path] = None
        for cand in (
            settings.root_dir / "infra" / "windows-server" / "setup-guardian-agent.ps1",
            Path("/app/infra/windows-server/setup-guardian-agent.ps1"),
        ):
            if cand.is_file():
                script_path = cand
                break

        if script_path is None:
            logger.info("setup-guardian-agent.ps1 not found; skipping Guardian provisioning on winserver.")
            _win_guardian_setup_done = True
            return True

        script_text = script_path.read_text(encoding="utf-8-sig")
        res = await _exec_admin_windows_script_stdin(
            script_text,
            extra_env=_build_guardian_admin_env(),
            timeout_sec=180.0,
        )
        if res.get("exit_code") == 0 and "GUARDIAN_AGENT_PRIVILEGED_READY" in (res.get("stdout") or ""):
            _win_guardian_setup_done = True
            await sync_shared_from_windows()
            return True
        logger.warning(
            "WinServer Guardian setup script returned exit=%s stderr=%s; disabling further retries for this run.",
            res.get("exit_code"),
            (res.get("stderr") or "")[:300],
        )
        _win_guardian_setup_done = True
        return False


async def _exec_azure_windows_powershell(
    cmd: str,
    agent_id: Optional[str] = None,
    timeout_sec: float = 75.0,
    write_path: str = "",
    write_content: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes non-interactive PowerShell over OpenSSH on WinServer.
    - When agent_id is set: connects STRICTLY as the isolated AD UPN `<agent_id>@<domain>`
      (NEVER as nogoros-admin), enforces the 5 GB personal folder quota, enables fail-fast
      `$ErrorActionPreference = 'Stop'`, and optionally streams `write_content` over stdin
      to `write_path` in the exact same SSH round-trip before running `cmd`.
    - When agent_id is None: internal control-plane operations (backups, /shared sync) run as nogoros-admin.
    """
    import base64

    if ("ask-guardian" in cmd.lower() or "guardian" in cmd.lower()) and timeout_sec < 180.0:
        timeout_sec = 180.0

    stdin_bytes: Optional[bytes] = None
    if agent_id is not None:
        safe_id = re.sub(r"[^a-z0-9_]", "", str(agent_id).lower())
        if not safe_id:
            return {"exit_code": 126, "stdout": "", "stderr": "Invalid agent_id for isolated AD execution."}
        await ensure_windows_ad_isolation()
        if settings.guardian_enabled:
            await ensure_windows_guardian_agent()
        quota_bytes = settings.win_server_agent_quota_gb * (1024**3)
        is_cleanup = "1" if (
            cmd and re.search(r"\b(Remove-Item|rm|del|erase|Clear-Content|Clear-RecycleBin)\b", cmd, re.IGNORECASE)
        ) else "0"

        write_snippet = ""
        if write_path and write_content is not None:
            norm_wp = write_path.strip().replace("/", "\\")
            if not re.match(r"^[A-Za-z]:\\", norm_wp):
                norm_wp = f"C:\\WinServer\\Agents\\{safe_id}\\{norm_wp.lstrip(chr(92))}"
            b64_wpath = base64.b64encode(norm_wp.encode("utf-8")).decode("ascii")
            stdin_bytes = write_content.encode("utf-8")
            write_snippet = (
                "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
                f"$__wp = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64_wpath}')); "
                "$__wd = Split-Path -Parent $__wp; "
                "if ($__wd) { New-Item -ItemType Directory -Force -Path $__wd | Out-Null }; "
                "$__wc = [Console]::In.ReadToEnd(); "
                "[System.IO.File]::WriteAllText($__wp, $__wc, (New-Object System.Text.UTF8Encoding($false))); "
                "Write-Output ('[WRITE_OK] ' + $__wp + ' (' + $__wc.Length + ' chars)'); "
            )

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
            "if ((Test-Path 'C:\\WinServer\\public\\bin') -and ($env:Path -notlike '*WinServer\\public\\bin*')) { $env:Path += ';C:\\WinServer\\public\\bin' }; "
            "if ((Test-Path 'C:\\Program Files\\nodejs') -and ($env:Path -notlike '*Program Files\\nodejs*')) { $env:Path += ';C:\\Program Files\\nodejs' }; "
            "if ((Test-Path 'C:\\Program Files\\Git\\cmd') -and ($env:Path -notlike '*Program Files\\Git\\cmd*')) { $env:Path += ';C:\\Program Files\\Git\\cmd' }; "
            "Set-Location -LiteralPath $agDir -ErrorAction SilentlyContinue; "
            "$ErrorActionPreference = 'Stop'; "
            f"{write_snippet}"
            f"{cmd}"
        )
    else:
        safe_id = ""
        wrapped_cmd = cmd

    encoded = base64.b64encode(wrapped_cmd.encode("utf-16le")).decode("ascii")

    async def _run_ssh_once() -> Dict[str, Any]:
        remote_command = (
            "powershell -NoProfile -NonInteractive -OutputFormat Text "
            f"-EncodedCommand {encoded}"
        )
        if agent_id is not None:
            credential = await get_agent_ad_credential(safe_id)
            return await _run_asyncssh_password(
                username=f"{credential['username']}@{settings.win_server_ad_domain}",
                password=credential["password"],
                remote_command=remote_command,
                stdin_bytes=stdin_bytes,
                timeout_sec=timeout_sec,
            )

        if settings.win_server_admin_password:
            return await _run_asyncssh_password(
                username=_windows_admin_upn(),
                password=settings.win_server_admin_password,
                remote_command=remote_command,
                stdin_bytes=stdin_bytes,
                timeout_sec=timeout_sec,
            )

        ssh_args = _ssh_base_args("ssh") + [
            "-l",
            _windows_admin_upn(),
            settings.win_server_host,
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-OutputFormat",
            "Text",
            "-EncodedCommand",
            encoded,
        ]
        try:
            exec_kwargs: Dict[str, Any] = {
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
            }
            if stdin_bytes is not None:
                exec_kwargs["stdin"] = asyncio.subprocess.PIPE
            proc = await asyncio.create_subprocess_exec(*ssh_args, **exec_kwargs)
            try:
                if stdin_bytes is not None:
                    out, err = await asyncio.wait_for(
                        proc.communicate(input=stdin_bytes), timeout=timeout_sec
                    )
                else:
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
    agent: AgentPersona,
    cmd: str,
    shared_dir: Path,
    write_path: str = "",
    write_content: Optional[str] = None,
) -> Dict[str, Any]:
    """Runs non-interactive PowerShell inside the agent's 5GB local windows_server/agents/<id> sandbox directory."""
    win_lab = get_windows_agent_drive_path(agent.id)
    win_lab.mkdir(parents=True, exist_ok=True)
    win_root = get_windows_lab_path().resolve()
    write_msg = ""

    if write_path and write_content is not None:
        norm = write_path.strip().replace("\\", "/")
        low = norm.lower()
        if low.startswith("c:/winserver/public/"):
            rel = norm[len("c:/winserver/public/"):]
            dest = (win_root / "public" / rel).resolve()
        elif low.startswith(f"c:/winserver/agents/{agent.id.lower()}/"):
            rel = norm[len(f"c:/winserver/agents/{agent.id.lower()}/"):]
            dest = (win_lab / rel).resolve()
        else:
            dest = (win_lab / norm.lstrip("/")).resolve()
        try:
            dest.relative_to(win_root)
        except ValueError:
            return {"exit_code": 126, "stdout": "", "stderr": "Permission denied: write_path escapes Windows sandbox."}
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(write_content, encoding="utf-8")
        write_msg = f"[WRITE_OK] {write_path} ({len(write_content)} chars)"
        if not cmd:
            return {"exit_code": 0, "stdout": write_msg, "stderr": ""}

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
            "stdout": write_msg,
            "stderr": "PowerShell (pwsh/powershell) not found in local sandbox environment.",
        }

    ps_script = f"$ErrorActionPreference = 'Stop'; {cmd}"
    try:
        proc = await asyncio.create_subprocess_exec(
            shell_bin,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            ps_script,
            cwd=str(win_lab),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            stdout_txt = out.decode("utf-8", errors="replace").strip()
            if write_msg:
                stdout_txt = f"{write_msg}\n{stdout_txt}".strip()
            return {
                "exit_code": proc.returncode or 0,
                "stdout": stdout_txt,
                "stderr": err.decode("utf-8", errors="replace").strip(),
            }
        except asyncio.TimeoutError:
            proc.kill()
            return {"exit_code": 124, "stdout": write_msg, "stderr": "PowerShell command timed out (20s)."}
    except Exception as exc:
        return {"exit_code": 1, "stdout": write_msg, "stderr": str(exc)}


async def _exec_azure_linux_container(
    agent: AgentPersona,
    cmd: str,
    write_path: str = "",
    write_content: Optional[str] = None,
) -> Dict[str, Any]:
    async def _run_docker(args: List[str], stdin_bytes: Optional[bytes] = None) -> Dict[str, Any]:
        exec_kwargs: Dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if stdin_bytes is not None:
            exec_kwargs["stdin"] = asyncio.subprocess.PIPE
        proc = await asyncio.create_subprocess_exec(*args, **exec_kwargs)
        try:
            if stdin_bytes is not None:
                out, err = await asyncio.wait_for(proc.communicate(input=stdin_bytes), timeout=20.0)
            else:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            return {
                "exit_code": proc.returncode or 0,
                "stdout": out.decode("utf-8", errors="replace").strip(),
                "stderr": err.decode("utf-8", errors="replace").strip(),
            }
        except asyncio.TimeoutError:
            proc.kill()
            return {"exit_code": 124, "stdout": "", "stderr": "Command timed out (20s limit)."}

    write_msg = ""
    if write_path and write_content is not None:
        import base64

        b64_path = base64.b64encode(write_path.strip().encode("utf-8")).decode("ascii")
        py_write = (
            "import base64, sys; from pathlib import Path; "
            f"p = Path(base64.b64decode('{b64_path}').decode('utf-8')); "
            "p.parent.mkdir(parents=True, exist_ok=True); "
            "data = sys.stdin.buffer.read(); "
            "p.write_bytes(data); "
            "print(f'[WRITE_OK] {p} ({len(data)} bytes)')"
        )
        if agent.id in _FOUNDING_AGENT_IDS:
            wres = await _run_docker(
                [
                    "docker", "exec", "-i", "-w", f"/home/{agent.id}/workspace",
                    f"nogoros_linux_{agent.id}", "python3", "-c", py_write,
                ],
                stdin_bytes=write_content.encode("utf-8"),
            )
        else:
            host_id = next((pid for pid in agent.parent_ids if pid in _FOUNDING_AGENT_IDS), "rifat")
            safe_id = re.sub(r"[^a-z0-9_]", "", agent.id.lower()) or "gen2"
            gen2_ws = f"/var/local/gen2_agents/{safe_id}/workspace"
            wres = await _run_docker(
                [
                    "docker", "exec", "-i", f"nogoros_linux_{host_id}",
                    "bash", "-lc", f"mkdir -p '{gen2_ws}' && cd '{gen2_ws}' && python3 -c \"{py_write}\"",
                ],
                stdin_bytes=write_content.encode("utf-8"),
            )
        if wres["exit_code"] != 0 or not cmd:
            return wres
        write_msg = wres["stdout"]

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
            if write_msg:
                res["stdout"] = f"{write_msg}\n{res['stdout']}".strip()
            return res

    # Gen-2+ dynamic child agents (or missing container) share an existing founding container
    # inside habitat_lan_net with an isolated home directory (zero extra container RAM overhead).
    host_id = next((pid for pid in agent.parent_ids if pid in _FOUNDING_AGENT_IDS), "rifat")
    safe_id = re.sub(r"[^a-z0-9_]", "", agent.id.lower()) or "gen2"
    gen2_home = f"/var/local/gen2_agents/{safe_id}"
    gen2_ws = f"{gen2_home}/workspace"
    wrapped = f"mkdir -p '{gen2_ws}' && cd '{gen2_ws}' && {cmd}"
    res = await _run_docker(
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
    if write_msg:
        res["stdout"] = f"{write_msg}\n{res['stdout']}".strip()
    return res


async def _exec_local_isolated(
    agent: AgentPersona,
    cmd: str,
    agent_dir: Path,
    shared_dir: Path,
    write_path: str = "",
    write_content: Optional[str] = None,
) -> Dict[str, Any]:
    env = _build_airgapped_env(agent, agent_dir, shared_dir)
    cwd = agent_dir / "workspace"
    write_msg = ""

    if write_path and write_content is not None:
        norm = write_path.strip().replace("\\", "/")
        low = norm.lower()
        if low.startswith("/shared/"):
            dest = (shared_dir / norm[len("/shared/"):]).resolve()
            allowed_base = shared_dir.resolve()
        elif low.startswith(f"/home/{agent.id.lower()}/workspace/"):
            dest = (cwd / norm[len(f"/home/{agent.id.lower()}/workspace/"):]).resolve()
            allowed_base = agent_dir.resolve()
        elif low.startswith(f"/home/{agent.id.lower()}/"):
            dest = (agent_dir / norm[len(f"/home/{agent.id.lower()}/"):]).resolve()
            allowed_base = agent_dir.resolve()
        else:
            dest = (cwd / norm.lstrip("/")).resolve()
            allowed_base = agent_dir.resolve()
        try:
            dest.relative_to(allowed_base)
        except ValueError:
            return {"exit_code": 126, "stdout": "", "stderr": "Permission denied: write_path escapes Linux sandbox."}
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(write_content, encoding="utf-8")
        write_msg = f"[WRITE_OK] {write_path} ({len(write_content)} chars)"
        if not cmd:
            return {"exit_code": 0, "stdout": write_msg, "stderr": ""}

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
            stdout_txt = out.decode("utf-8", errors="replace").strip()
            if write_msg:
                stdout_txt = f"{write_msg}\n{stdout_txt}".strip()
            return {
                "exit_code": proc.returncode or 0,
                "stdout": stdout_txt,
                "stderr": err.decode("utf-8", errors="replace").strip(),
            }
        except asyncio.TimeoutError:
            proc.kill()
            return {"exit_code": 124, "stdout": write_msg, "stderr": "Command timed out (16s)."}
    except Exception as exc:
        return {"exit_code": 1, "stdout": write_msg, "stderr": str(exc)}


def inspect_all_drives_for_hamza() -> Dict[str, Any]:
    """Read-only surveillance view across every resident's 2GB personal drives & the 5GB /shared Hub."""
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
            "headless": False,
            "desktop_experience": True,
            "agent_access": "ssh",
            "guardian_copilot_enabled": settings.guardian_enabled,
            "guardian_gateway_port": settings.guardian_gateway_port,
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
