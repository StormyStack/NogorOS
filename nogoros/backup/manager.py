from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from nogoros.backup.r2_client import r2_client
from nogoros.config import settings
from nogoros.db.pool import get_db_backend, get_pool
from nogoros.db.repository import _mem, _row_to_persona, _serialize_row
from nogoros.habitat.os_gateway import (
    _windows_admin_upn,
    ensure_habitat_directories,
    seed_shared_snapshot,
)
from nogoros.personas import AGENTS, sync_runtime_agents

_SKIP_DIRS = {"__pycache__", "node_modules", ".venv", "venv", ".git", "downloads", "temp", "bin", "obj", ".vs"}
_SKIP_SCRIPT_EXTS = {".dll", ".exe", ".pdb", ".nupkg", ".cache"}
_SKIP_WIN_EXTS = {
    ".img", ".qcow2", ".raw", ".vhd", ".vhdx", ".vmdk", ".iso", ".fd", ".vars",
    ".boot", ".rom", ".mac", ".base", ".ver",
}
_MAX_SINGLE_FILE_BYTES = 25 * 1024 * 1024  # 25 MB cap per individual workspace file
_MAX_WIN_BACKUP_FILE_BYTES = 500 * 1024 * 1024  # 500 MB cap for Windows Server backup archives

LATEST_DUMP_NAME = "latest.dump"
PREV_DUMP_NAMES = ("prev_1.dump", "prev_2.dump", "prev_3.dump")
ALLOWED_DUMP_NAMES = (LATEST_DUMP_NAME, *PREV_DUMP_NAMES)
SCRIPTS_ARCHIVE_NAME = "agent_scripts_latest.tar.gz"
POINTER_NAME = "latest_pointer.json"
JSON_DUMP_MAGIC = b"BABEL_JSON_DUMP_V1\n"

# Dedicated Windows Server 2025 backup layout
WIN_BACKUP_SUBDIR = "windows_server"
WIN_ARCHIVE_NAME = "win2025_core_state_latest.tar.gz"
WIN_PREV_ARCHIVE_NAME = "win2025_core_state_prev_1.tar.gz"
WIN_MANIFEST_NAME = "win2025_manifest.json"
WIN_STAGING_ZIP_REL = Path("exports") / "win2025_staging.zip"
ALLOWED_WIN_ARCHIVE_NAMES = (WIN_ARCHIVE_NAME, WIN_PREV_ARCHIVE_NAME)
ALLOWED_WIN_BACKUP_FILES = (WIN_ARCHIVE_NAME, WIN_PREV_ARCHIVE_NAME, WIN_MANIFEST_NAME)

STALWART_BACKUP_SUBDIR = "stalwart_backup"
STALWART_ARCHIVE_NAME = "stalwart_latest.tar.gz"
STALWART_DATA_DIR = Path("/mnt/data/stalwart")


def _utc_now() -> datetime:
    return settings.now_local()


def _parse_iso_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def _safe_log_filename(agent_name: str, agent_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", (agent_name or agent_id).strip()).strip("_")
    return f"{clean or agent_id}.log"


def _is_within_directory(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def _collect_workspace_files() -> List[Tuple[str, Path]]:
    """
    Collects all crucial files for the single `agent_scripts_latest.tar.gz` archive:
      1. /shared colony hub
      2. Every current agent's workspace/, projects/, and notes/ folders
    Excludes cache/temp directories (__pycache__, node_modules, .venv, .git, downloads, temp).
    """
    ensure_habitat_directories()
    root = settings.habitat_storage_root
    collected: List[Tuple[str, Path]] = []

    targets: List[Tuple[str, Path]] = [("shared", root / "shared")]
    for ag in AGENTS:
        targets.append((f"agents/{ag.id}/workspace", root / "agents" / ag.id / "workspace"))
        targets.append((f"agents/{ag.id}/projects", root / "agents" / ag.id / "projects"))
        targets.append((f"agents/{ag.id}/notes", root / "agents" / ag.id / "notes"))

    for prefix, base_dir in targets:
        if not base_dir.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS]
            for fname in filenames:
                if Path(fname).suffix.lower() in _SKIP_SCRIPT_EXTS:
                    continue
                fp = Path(dirpath) / fname
                try:
                    if not fp.is_file() or fp.stat().st_size > _MAX_SINGLE_FILE_BYTES:
                        continue
                    rel = f"{prefix}/{fp.relative_to(base_dir).as_posix()}"
                    collected.append((rel, fp))
                except OSError:
                    pass
    return collected


def _build_scripts_archive_bytes() -> Tuple[bytes, int]:
    files = _collect_workspace_files()
    buf = io.BytesIO()
    packed = 0
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        for rel, abs_fp in files:
            try:
                tar.add(str(abs_fp), arcname=rel)
                packed += 1
            except OSError:
                continue
    return buf.getvalue(), packed


def _collect_windows_server_files() -> List[Tuple[str, Path]]:
    """Collects Windows Server 2025 lab state, exports, scripts, and logs."""
    ensure_habitat_directories()
    win_root = settings.win_server_storage_dir
    collected: List[Tuple[str, Path]] = []
    if not win_root.exists():
        return collected
    for dirpath, dirnames, filenames in os.walk(win_root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fname in filenames:
            if fname.startswith(".") and fname.endswith(".tmp"):
                continue
            if Path(fname).suffix.lower() in _SKIP_WIN_EXTS:
                continue
            fp = Path(dirpath) / fname
            try:
                if not fp.is_file() or fp.stat().st_size > _MAX_WIN_BACKUP_FILE_BYTES:
                    continue
                rel = f"windows_server/{fp.relative_to(win_root).as_posix()}"
                collected.append((rel, fp))
            except OSError:
                pass
    return collected


def _build_windows_archive_bytes() -> Tuple[bytes, int, List[str]]:
    files = _collect_windows_server_files()
    buf = io.BytesIO()
    components: List[str] = []
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        for rel, abs_fp in files:
            try:
                tar.add(str(abs_fp), arcname=rel)
                components.append(rel)
            except OSError:
                continue
    return buf.getvalue(), len(components), components


def _build_stalwart_archive_bytes() -> Optional[bytes]:
    if not STALWART_DATA_DIR.exists():
        return None
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        tf.add(STALWART_DATA_DIR, arcname="stalwart")
    return buf.getvalue()


def _unpack_windows_archive(archive_bytes: bytes) -> int:
    root = settings.habitat_storage_root.resolve()
    win_root = settings.win_server_storage_dir.resolve()
    win_root.mkdir(parents=True, exist_ok=True)
    restored = 0
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            rel_name = member.name.lstrip("/")
            if not rel_name.startswith("windows_server/"):
                continue
            dest = (root / rel_name).resolve()
            if not _is_within_directory(dest, win_root):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            extracted = tar.extractfile(member)
            if extracted is not None:
                _atomic_write_bytes(dest, extracted.read())
                restored += 1
    return restored


def _unpack_scripts_archive(archive_bytes: bytes) -> int:
    root = settings.habitat_storage_root.resolve()
    restored = 0
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            rel_name = member.name.lstrip("/")
            dest = (root / rel_name).resolve()
            if not _is_within_directory(dest, root):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            extracted = tar.extractfile(member)
            if extracted is not None:
                _atomic_write_bytes(dest, extracted.read())
                restored += 1
    return restored


def _find_windows_backup_script() -> Tuple[Optional[Path], List[str]]:
    candidates = [
        settings.root_dir / "infra" / "windows-server" / "backup-server-core.ps1",
        settings.root_dir.parent / "infra" / "windows-server" / "backup-server-core.ps1",
        Path("/app/infra/windows-server/backup-server-core.ps1"),
    ]
    for path in candidates:
        if path.is_file():
            return path, [str(p) for p in candidates]
    return None, [str(p) for p in candidates]


async def _scp_pull_windows_zip(local_zip: Path) -> Tuple[bool, str]:
    """
    Pulls C:/WinServer/Backups/win2025_staging.zip from Windows OpenSSH into a temp file
    and atomically moves it into place. Tries legacy SCP (-O) first, then SFTP-style
    leading-slash path (/C:/...) for OpenSSH 9.0+ compatibility.
    """
    local_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = local_zip.with_name(f".{local_zip.name}.tmp")
    remote_host = settings.win_server_host

    base_opts = [
        "-o", "BatchMode=yes",
        "-o", f"User={_windows_admin_upn()}",
        "-o", "StrictHostKeyChecking=no",
        "-o", "ConnectTimeout=10",
        "-P", str(settings.win_server_ssh_port),
    ]
    if settings.win_server_ssh_key_path:
        base_opts.extend(["-i", settings.win_server_ssh_key_path])

    attempts = [
        ["scp", "-O", *base_opts, f"{remote_host}:C:/WinServer/Backups/win2025_staging.zip", str(tmp_zip)],
        ["scp", *base_opts, f"{remote_host}:/C:/WinServer/Backups/win2025_staging.zip", str(tmp_zip)],
    ]

    last_err = ""
    for scp_args in attempts:
        tmp_zip.unlink(missing_ok=True)
        try:
            proc = await asyncio.create_subprocess_exec(
                *scp_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, err = await asyncio.wait_for(proc.communicate(), timeout=180.0)
            if proc.returncode == 0 and tmp_zip.exists() and tmp_zip.stat().st_size > 0:
                os.replace(tmp_zip, local_zip)
                return True, ""
            last_err = err.decode("utf-8", errors="replace").strip()[:300] or f"scp exited with code {proc.returncode}"
        except Exception as exc:
            last_err = str(exc)[:300]
        finally:
            tmp_zip.unlink(missing_ok=True)

    return False, last_err


async def _run_windows_prebackup_hook() -> Dict[str, Any]:
    """
    Runs the Windows Server 2025 application- & VSS-consistent
    pre-backup export script on WinServer (when running in azure_cluster).
    Captures AD DS/GPO, IIS config, SQL Express .bak, service configs,
    Security/Sysmon .evtx logs, and C:\\WinServer\\ workspace files.
    """
    if not settings.win_server_enabled or not settings.win_server_backup_enabled:
        return {"hook_ran": False, "reason": "windows_server_backup_disabled"}
    if settings.habitat_mode != "azure_cluster":
        return {"hook_ran": False, "reason": "local_sandbox_mode"}

    from nogoros.habitat.os_gateway import _exec_admin_windows_script_stdin

    script_path, checked_paths = _find_windows_backup_script()
    if script_path is None:
        return {
            "hook_ran": False,
            "reason": "hook_script_missing",
            "checked_paths": checked_paths,
        }

    ps_cmd = script_path.read_text(encoding="utf-8")
    try:
        res = await _exec_admin_windows_script_stdin(ps_cmd, timeout_sec=240.0)
    except Exception as exc:
        return {
            "hook_ran": True,
            "exit_code": 1,
            "pulled_zip": False,
            "pull_error": f"powershell execution failed: {str(exc)[:260]}",
            "stdout": "",
            "stderr": str(exc)[:400],
        }

    pulled_zip = False
    pull_err = ""
    zip_size_bytes = 0
    if res.get("exit_code", 1) == 0:
        local_zip = settings.win_server_storage_dir / WIN_STAGING_ZIP_REL
        pulled_zip, pull_err = await _scp_pull_windows_zip(local_zip)
        if pulled_zip and local_zip.exists():
            zip_size_bytes = local_zip.stat().st_size

    return {
        "hook_ran": True,
        "script_path": str(script_path),
        "exit_code": res.get("exit_code", 1),
        "pulled_zip": pulled_zip,
        "zip_size_bytes": zip_size_bytes,
        "pull_error": pull_err,
        "stdout": (res.get("stdout") or "")[:400],
        "stderr": (res.get("stderr") or "")[:400],
    }


async def _export_full_db_payload() -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            return {
                "agents": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM agents ORDER BY generation ASC, id ASC")],
                "agent_ad_credentials": [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT agent_id, ad_username, encrypted_password, updated_at "
                        "FROM agent_ad_credentials ORDER BY agent_id ASC"
                    )
                ],
                "channels": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM channels")],
                "messages": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM messages ORDER BY id ASC")],
                "os_command_logs": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM os_command_logs ORDER BY id ASC")],
                "agent_memories": [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        """
                        SELECT id, source_message_id, summary_text, witnesses,
                               embedding::text AS embedding, importance, memory_kind,
                               decay_score, recall_count, consolidated, created_at
                        FROM agent_memories ORDER BY id ASC
                        """
                    )
                ],
                "relationships": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM relationships")],
                "life_events": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM life_events ORDER BY id ASC")],
                "shared_file_events": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM shared_file_events ORDER BY id ASC")],
                "knowledge_facts": [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT id, subject, predicate, object, category, status, confidence, source_agent_id, created_at, updated_at "
                        "FROM knowledge_facts ORDER BY id ASC"
                    )
                ],
                "agent_tools": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM agent_tools")],
                "relationship_memories": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM relationship_memories ORDER BY id ASC")],
                "hamza_reports": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM hamza_reports ORDER BY id ASC")],
                "hamza_chats": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM hamza_chats ORDER BY id ASC")],
                "mail_accounts": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM mail_accounts ORDER BY agent_id ASC")],
                "settings": [_serialize_row(r) for r in await conn.fetch("SELECT * FROM settings ORDER BY key ASC")],
            }

    return {
        "agents": list(_mem.agents.values()),
        "channels": list(_mem.channels.values()),
        "messages": list(_mem.messages),
        "os_command_logs": list(_mem.os_logs),
        "agent_memories": list(_mem.memories),
        "relationships": list(_mem.relationships.values()),
        "life_events": list(_mem.life_events),
        "shared_file_events": list(_mem.shared_file_events),
        "knowledge_facts": list(_mem.knowledge_facts),
        "agent_tools": list(_mem.agent_tools.values()),
        "relationship_memories": list(_mem.relationship_memories),
        "hamza_reports": list(_mem.hamza_reports),
        "hamza_chats": list(_mem.hamza_chats),
    }


async def _apply_full_db_payload(db_payload: Dict[str, Any]) -> None:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "TRUNCATE hamza_chats, hamza_reports, mail_accounts, shared_file_events, life_events, "
                    "relationship_memories, agent_tools, knowledge_facts, "
                    "agent_memories, messages, os_command_logs, relationships, channels, "
                    "agent_ad_credentials, agents, settings RESTART IDENTITY CASCADE"
                )
                for st_row in db_payload.get("settings", []):
                    await conn.execute(
                        "INSERT INTO settings (key, value, updated_at) VALUES ($1,$2,$3::timestamptz) "
                        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at",
                        st_row["key"], st_row["value"], _parse_iso_dt(st_row.get("updated_at")),
                    )
                for ma in db_payload.get("mail_accounts", []):
                    await conn.execute(
                        "INSERT INTO mail_accounts (agent_id, email, password, smtp_host, smtp_port, imap_host, imap_port, jmap_url, updated_at) "
                        "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::timestamptz) ON CONFLICT (agent_id) DO NOTHING",
                        ma["agent_id"], ma["email"], ma["password"],
                        ma.get("smtp_host", "stalwart-mail"), int(ma.get("smtp_port", 587)),
                        ma.get("imap_host", "stalwart-mail"), int(ma.get("imap_port", 143)),
                        ma.get("jmap_url", "http://stalwart-mail:8080/jmap/"), _parse_iso_dt(ma.get("updated_at")),
                    )
                for ag in db_payload.get("agents", []):
                    await conn.execute(
                        """
                        INSERT INTO agents
                        (id, name, gender, age, is_teen, generation, avatar, color, os, os_label,
                         storage_quota_gb, iq_tier, smartness_score, archetype, partner_id, parent_ids,
                         marital_status, personality, cognitive_profile, long_term_goals, scratchpad)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16::jsonb,$17,$18,$19,$20::jsonb,$21)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        ag["id"], ag["name"], ag["gender"], int(ag["age"]), bool(ag.get("is_teen", False)),
                        int(ag.get("generation", 1)), ag.get("avatar", "🤖"), ag.get("color", "#38bdf8"),
                        ag.get("os", "linux"), ag.get("os_label", "Ubuntu 24.04 LTS (root)"),
                        int(ag.get("storage_quota_gb", settings.agent_storage_quota_gb)), ag.get("iq_tier", ""),
                        float(ag.get("smartness_score", 8.5)), ag.get("archetype", ""),
                        ag.get("partner_id"), json.dumps(ag.get("parent_ids", [])),
                        ag.get("marital_status", "single"), ag.get("personality", ""),
                        ag.get("cognitive_profile", ""), json.dumps(ag.get("long_term_goals", [])),
                        ag.get("scratchpad", ""),
                    )
                for credential in db_payload.get("agent_ad_credentials", []):
                    await conn.execute(
                        """
                        INSERT INTO agent_ad_credentials
                        (agent_id, ad_username, encrypted_password, updated_at)
                        VALUES ($1,$2,$3,$4::timestamptz)
                        ON CONFLICT (agent_id) DO UPDATE SET
                          ad_username = EXCLUDED.ad_username,
                          encrypted_password = EXCLUDED.encrypted_password,
                          updated_at = EXCLUDED.updated_at
                        """,
                        credential["agent_id"],
                        credential["ad_username"],
                        credential["encrypted_password"],
                        _parse_iso_dt(credential.get("updated_at")),
                    )
                for ch in db_payload.get("channels", []):
                    await conn.execute(
                        """
                        INSERT INTO channels (id, type, name, participants, last_activity_at, message_count)
                        VALUES ($1,$2,$3,$4::jsonb,$5::timestamptz,$6)
                        ON CONFLICT (id) DO UPDATE SET
                          name = EXCLUDED.name, participants = EXCLUDED.participants,
                          last_activity_at = EXCLUDED.last_activity_at, message_count = EXCLUDED.message_count
                        """,
                        ch["id"], ch["type"], ch["name"], json.dumps(ch["participants"]),
                        _parse_iso_dt(ch.get("last_activity_at")), int(ch.get("message_count", 0)),
                    )
                for o in db_payload.get("os_command_logs", []):
                    await conn.execute(
                        """
                        INSERT INTO os_command_logs
                        (id, agent_id, agent_name, os_type, purpose, command, exit_code,
                         stdout_snippet, stderr_snippet, storage_used_bytes, step_number, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(o["id"]), o["agent_id"], o["agent_name"], o["os_type"],
                        o.get("purpose", ""), o["command"], int(o["exit_code"]),
                        o.get("stdout_snippet", ""), o.get("stderr_snippet", ""),
                        int(o.get("storage_used_bytes", 0)), int(o.get("step_number", 1)),
                        _parse_iso_dt(o.get("created_at")),
                    )
                for m in db_payload.get("messages", []):
                    await conn.execute(
                        """
                        INSERT INTO messages
                        (id, channel_id, sender_id, sender_name, content, reasoning, plan_note,
                         subtext, provider_used, model_used, os_action_id, is_event, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(m["id"]), m["channel_id"], m["sender_id"], m["sender_name"],
                        m["content"], m.get("reasoning", ""), m.get("plan_note", ""),
                        m.get("subtext", ""), m.get("provider_used", "gemini"),
                        m.get("model_used", ""), m.get("os_action_id"),
                        bool(m.get("is_event", False)), _parse_iso_dt(m.get("created_at")),
                    )
                for mem_row in db_payload.get("agent_memories", []):
                    emb = mem_row.get("embedding")
                    if isinstance(emb, list):
                        emb = "[" + ",".join(f"{float(x):.6f}" for x in emb) + "]"
                    await conn.execute(
                        """
                        INSERT INTO agent_memories
                        (id, source_message_id, summary_text, witnesses, embedding, importance, memory_kind,
                         decay_score, recall_count, consolidated, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4::jsonb,$5::vector,$6,$7,$8,$9,$10,$11::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(mem_row["id"]), mem_row.get("source_message_id"),
                        mem_row["summary_text"], json.dumps(mem_row["witnesses"]),
                        emb if isinstance(emb, str) else None,
                        int(mem_row.get("importance", 6)), mem_row.get("memory_kind", "episodic"),
                        float(mem_row.get("decay_score", 1.0)), int(mem_row.get("recall_count", 0)),
                        bool(mem_row.get("consolidated", False)),
                        _parse_iso_dt(mem_row.get("created_at")),
                    )
                for rel in db_payload.get("relationships", []):
                    await conn.execute(
                        """
                        INSERT INTO relationships
                        (pair_key, agent_a, agent_b, affinity, trust, romance, status, vibe,
                         last_interaction_note, dm_count, updated_at)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::timestamptz)
                        ON CONFLICT (pair_key) DO UPDATE SET
                          affinity = EXCLUDED.affinity, trust = EXCLUDED.trust,
                          romance = EXCLUDED.romance, status = EXCLUDED.status,
                          vibe = EXCLUDED.vibe, last_interaction_note = EXCLUDED.last_interaction_note,
                          dm_count = EXCLUDED.dm_count, updated_at = EXCLUDED.updated_at
                        """,
                        rel["pair_key"], rel["agent_a"], rel["agent_b"],
                        int(rel["affinity"]), int(rel.get("trust", 30)), int(rel.get("romance", 0)),
                        rel.get("status", "stranger"), rel["vibe"],
                        rel.get("last_interaction_note", ""), int(rel.get("dm_count", 0)),
                        _parse_iso_dt(rel.get("updated_at")),
                    )
                for ev in db_payload.get("life_events", []):
                    await conn.execute(
                        """
                        INSERT INTO life_events (id, event_type, actor_ids, title, description, metadata, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3::jsonb,$4,$5,$6::jsonb,$7::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(ev["id"]), ev["event_type"], json.dumps(ev.get("actor_ids", [])),
                        ev["title"], ev.get("description", ""), json.dumps(ev.get("metadata", {})),
                        _parse_iso_dt(ev.get("created_at")),
                    )
                for sev in db_payload.get("shared_file_events", []):
                    await conn.execute(
                        """
                        INSERT INTO shared_file_events
                        (id, action, file_path, author_id, author_name, size_bytes, sha256, summary, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(sev["id"]), sev["action"], sev["file_path"],
                        sev.get("author_id", "colony"), sev.get("author_name", "Colony"),
                        int(sev.get("size_bytes", 0)), sev.get("sha256", ""),
                        sev.get("summary", ""), _parse_iso_dt(sev.get("created_at")),
                    )
                for kf in db_payload.get("knowledge_facts", []):
                    await conn.execute(
                        """
                        INSERT INTO knowledge_facts
                        (id, subject, predicate, object, category, status, confidence, source_agent_id, created_at, updated_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::timestamptz,$10::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(kf["id"]), kf["subject"], kf["predicate"], kf["object"],
                        kf.get("category", "general"), kf.get("status", "active"),
                        float(kf.get("confidence", 0.8)), kf.get("source_agent_id"),
                        _parse_iso_dt(kf.get("created_at")), _parse_iso_dt(kf.get("updated_at")),
                    )
                for at in db_payload.get("agent_tools", []):
                    await conn.execute(
                        """
                        INSERT INTO agent_tools
                        (tool_path, name, author_id, description, usage_example, schema_info,
                         success_count, fail_count, verified, last_tested_at, updated_at)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::timestamptz,$11::timestamptz)
                        ON CONFLICT (tool_path) DO UPDATE SET
                          name = EXCLUDED.name, description = EXCLUDED.description,
                          usage_example = EXCLUDED.usage_example, success_count = EXCLUDED.success_count,
                          fail_count = EXCLUDED.fail_count, verified = EXCLUDED.verified,
                          updated_at = EXCLUDED.updated_at
                        """,
                        at["tool_path"], at.get("name", "tool"), at.get("author_id", "colony"),
                        at.get("description", ""), at.get("usage_example", ""), at.get("schema_info", ""),
                        int(at.get("success_count", 1)), int(at.get("fail_count", 0)),
                        bool(at.get("verified", True)),
                        _parse_iso_dt(at.get("last_tested_at")), _parse_iso_dt(at.get("updated_at")),
                    )
                for rm in db_payload.get("relationship_memories", []):
                    pair_key = rm.get("pair_key") or "_".join(sorted([str(rm.get("actor_id", "")), str(rm.get("target_id", ""))]))
                    await conn.execute(
                        """
                        INSERT INTO relationship_memories
                        (id, pair_key, actor_id, target_id, event_summary, emotion,
                         affinity_delta, trust_delta, romance_delta, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(rm["id"]), pair_key, rm["actor_id"], rm["target_id"],
                        rm.get("event_summary", ""), rm.get("emotion", "neutral"),
                        int(rm.get("affinity_delta", 0)), int(rm.get("trust_delta", 0)),
                        int(rm.get("romance_delta", 0)), _parse_iso_dt(rm.get("created_at")),
                    )
                for rep in db_payload.get("hamza_reports", []):
                    await conn.execute(
                        """
                        INSERT INTO hamza_reports
                        (id, report_lang, headline, summary, initiative_highlights, social_highlights,
                         os_activity_highlights, messages_analyzed, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5::jsonb,$6::jsonb,$7::jsonb,$8,$9::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(rep["id"]), rep.get("report_lang", "en"), rep["headline"], rep["summary"],
                        json.dumps(rep.get("initiative_highlights", [])),
                        json.dumps(rep.get("social_highlights", [])),
                        json.dumps(rep.get("os_activity_highlights", [])),
                        int(rep.get("messages_analyzed", 0)),
                        _parse_iso_dt(rep.get("created_at")),
                    )
                for ch_msg in db_payload.get("hamza_chats", []):
                    await conn.execute(
                        """
                        INSERT INTO hamza_chats (id, role, content, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(ch_msg["id"]), ch_msg["role"], ch_msg["content"],
                        _parse_iso_dt(ch_msg.get("created_at")),
                    )
                for tbl in (
                    "messages", "os_command_logs", "agent_memories",
                    "life_events", "shared_file_events", "knowledge_facts",
                    "relationship_memories", "hamza_reports", "hamza_chats",
                ):
                    await conn.execute(
                        f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                        f"GREATEST(1, COALESCE((SELECT MAX(id) FROM {tbl}), 1)), true)"
                    )
        return

    _mem.clear_all()
    for ag in db_payload.get("agents", []):
        _mem.agents[ag["id"]] = ag
    for ch in db_payload.get("channels", []):
        _mem.channels[ch["id"]] = ch
    _mem.messages.extend(db_payload.get("messages", []))
    _mem.os_logs.extend(db_payload.get("os_command_logs", []))
    _mem.memories.extend(db_payload.get("agent_memories", []))
    for r in db_payload.get("relationships", []):
        _mem.relationships[r["pair_key"]] = r
    _mem.life_events.extend(db_payload.get("life_events", []))
    _mem.shared_file_events.extend(db_payload.get("shared_file_events", []))
    _mem.knowledge_facts.extend(db_payload.get("knowledge_facts", []))
    for t in db_payload.get("agent_tools", []):
        _mem.agent_tools[t["tool_path"]] = t
    _mem.relationship_memories.extend(db_payload.get("relationship_memories", []))
    _mem.hamza_reports.extend(db_payload.get("hamza_reports", []))
    _mem.hamza_chats.extend(db_payload.get("hamza_chats", []))


async def _create_pg_dump_bytes() -> Optional[bytes]:
    if get_db_backend() != "postgresql_19":
        return None
    cmds = [
        ["docker", "exec", "nogoros_pg19", "pg_dump", "-U", settings.pg_user, "-d", settings.pg_db, "-Fc"],
        ["pg_dump", settings.database_url, "-Fc"],
    ]
    for argv in cmds:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=60.0)
            if proc.returncode == 0 and out:
                return out
        except Exception:
            continue
    return None


async def _restore_native_pg_dump(dump_bytes: bytes) -> bool:
    if get_db_backend() != "postgresql_19":
        return False
    cmds = [
        ["docker", "exec", "-i", "nogoros_pg19", "pg_restore", "-U", settings.pg_user, "-d", settings.pg_db, "--clean", "--if-exists"],
        ["pg_restore", "-d", settings.database_url, "--clean", "--if-exists"],
    ]
    for argv in cmds:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, _ = await asyncio.wait_for(proc.communicate(input=dump_bytes), timeout=90.0)
            if proc.returncode == 0:
                return True
        except Exception:
            continue
    return False


def _format_agent_log(agent_name: str, agent_id: str, os_logs: List[Dict[str, Any]], msgs: List[Dict[str, Any]]) -> str:
    lines: List[str] = [
        f"=== {agent_name} ({agent_id}) — Workstation & Activity Log ===",
        f"Updated: {_utc_now().isoformat()}",
        "",
        "--- Workstation / Script Execution Logs ---",
    ]
    if not os_logs:
        lines.append("(no commands executed yet)")
    else:
        for o in os_logs:
            ts = o.get("created_at", "")
            purpose = o.get("purpose", "") or "command"
            cmd = o.get("command", "")
            code = o.get("exit_code", 0)
            lines.append(f"[{ts}] (exit={code}) {purpose}")
            lines.append(f"  $ {cmd}")
            out = (o.get("stdout_snippet") or "").strip()
            err = (o.get("stderr_snippet") or "").strip()
            if out:
                lines.append(f"  STDOUT: {out}")
            if err:
                lines.append(f"  STDERR: {err}")

    lines.extend(["", "--- Key Messages & Activity ---"])
    if not msgs:
        lines.append("(no messages yet)")
    else:
        for m in msgs:
            ts = m.get("created_at", "")
            ch = m.get("channel_id", "")
            content = (m.get("content") or "").replace("\n", " ").strip()
            lines.append(f"[{ts}] [{ch}] {content}")
    lines.append("")
    return "\n".join(lines)


class FixedLayoutBackupManager:
    """
    Clean, fixed-layout backup manager (local + Cloudflare R2):
      - dumps/latest.dump + prev_1.dump .. prev_3.dump (strictly max 4 .dump files)
      - agent_scripts_latest.tar.gz (single overwritten workspace + /shared archive)
      - logs/<AgentName>.log (single logs/ folder with one file per agent)
      - windows_server/win2025_core_state_latest.tar.gz + prev_1 + manifest
      - stalwart_backup/stalwart_latest.tar.gz (when mounted)
      - latest_pointer.json (compact metadata pointer)
    Automatically deletes legacy full_cycle_*/diff_cycle_*/timestamped archives.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._scheduler_task: Optional[asyncio.Task] = None
        self._broadcaster: Optional[Callable[[str, dict], None]] = None
        self.last_backup_info: Optional[Dict[str, Any]] = None

    def bind_broadcaster(self, fn: Callable[[str, dict], None]) -> None:
        self._broadcaster = fn

    def _emit(self, event: str, payload: dict) -> None:
        if self._broadcaster:
            self._broadcaster(event, payload)

    def _root_dir(self) -> Path:
        settings.backup_local_dir.mkdir(parents=True, exist_ok=True)
        return settings.backup_local_dir

    def _dumps_dir(self) -> Path:
        d = self._root_dir() / "dumps"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _logs_dir(self) -> Path:
        d = self._root_dir() / "logs"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _windows_backup_dir(self) -> Path:
        d = self._root_dir() / WIN_BACKUP_SUBDIR
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _pointer_path(self) -> Path:
        return self._root_dir() / POINTER_NAME

    def get_local_pointer(self) -> Optional[Dict[str, Any]]:
        fp = self._pointer_path()
        if fp.exists():
            try:
                return json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def start_scheduler(self) -> None:
        if not settings.backup_enabled:
            return
        if self._scheduler_task is None or self._scheduler_task.done():
            self._scheduler_task = asyncio.create_task(self._loop_forever())

    def stop_scheduler(self) -> None:
        if self._scheduler_task and not self._scheduler_task.done():
            self._scheduler_task.cancel()
        self._scheduler_task = None

    async def _loop_forever(self) -> None:
        interval_sec = settings.backup_diff_interval_hours * 3600
        await asyncio.sleep(90)
        while True:
            try:
                await self.run_backup()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[Backup Scheduler Warning] {exc}")
            await asyncio.sleep(interval_sec)

    def _cleanup_legacy_local_files(self) -> List[str]:
        """Removes legacy full_cycle_*, diff_cycle_*, extra tarballs, extra dumps, and stray log subdirs."""
        removed: List[str] = []
        root = self._root_dir()
        for entry in list(root.iterdir()):
            if entry.is_file() and entry.name not in (SCRIPTS_ARCHIVE_NAME, POINTER_NAME):
                entry.unlink(missing_ok=True)
                removed.append(entry.name)

        dumps_dir = self._dumps_dir()
        for entry in list(dumps_dir.iterdir()):
            if entry.is_file() and entry.name not in ALLOWED_DUMP_NAMES:
                entry.unlink(missing_ok=True)
                removed.append(f"dumps/{entry.name}")
            elif entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(f"dumps/{entry.name}/")

        logs_dir = self._logs_dir()
        for entry in list(logs_dir.iterdir()):
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(f"logs/{entry.name}/")

        win_dir = self._windows_backup_dir()
        for entry in list(win_dir.iterdir()):
            if entry.is_file() and entry.name not in ALLOWED_WIN_BACKUP_FILES:
                entry.unlink(missing_ok=True)
                removed.append(f"{WIN_BACKUP_SUBDIR}/{entry.name}")
            elif entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(f"{WIN_BACKUP_SUBDIR}/{entry.name}/")
        return removed

    def _rotate_local_windows_backups(self) -> None:
        win_dir = self._windows_backup_dir()
        prev_1 = win_dir / WIN_PREV_ARCHIVE_NAME
        latest = win_dir / WIN_ARCHIVE_NAME
        if prev_1.exists():
            prev_1.unlink(missing_ok=True)
        if latest.exists():
            latest.replace(prev_1)

    def _rotate_local_dumps(self) -> None:
        dumps_dir = self._dumps_dir()
        p3 = dumps_dir / "prev_3.dump"
        p2 = dumps_dir / "prev_2.dump"
        p1 = dumps_dir / "prev_1.dump"
        latest = dumps_dir / LATEST_DUMP_NAME

        if p3.exists():
            p3.unlink(missing_ok=True)
        if p2.exists():
            p2.replace(p3)
        if p1.exists():
            p1.replace(p2)
        if latest.exists():
            latest.replace(p1)

    async def _rotate_and_sync_r2(
        self,
        dump_bytes: bytes,
        scripts_bytes: bytes,
        log_files: Dict[str, bytes],
        pointer_bytes: bytes,
        win_archive_bytes: Optional[bytes] = None,
        win_manifest_bytes: Optional[bytes] = None,
    ) -> Tuple[bool, str]:
        if not r2_client.is_configured:
            return False, ""
        try:
            # Rotate existing previous dumps on R2 before uploading new latest.dump
            for src_name, dst_name in (
                ("prev_2.dump", "prev_3.dump"),
                ("prev_1.dump", "prev_2.dump"),
                (LATEST_DUMP_NAME, "prev_1.dump"),
            ):
                try:
                    data = await r2_client.get_bytes(f"dumps/{src_name}")
                    await r2_client.put_bytes(
                        f"dumps/{dst_name}", data, "application/octet-stream"
                    )
                except Exception:
                    pass

            await r2_client.put_bytes(
                f"dumps/{LATEST_DUMP_NAME}", dump_bytes, "application/octet-stream"
            )
            await r2_client.put_bytes(
                SCRIPTS_ARCHIVE_NAME, scripts_bytes, "application/gzip"
            )
            for fname, content in log_files.items():
                await r2_client.put_bytes(
                    f"logs/{fname}", content, "text/plain; charset=utf-8"
                )

            # Sync dedicated windows_server/ folder at R2 bucket root respecting R2 size cap
            win_allowed: set[str] = set()
            if win_archive_bytes is not None and win_manifest_bytes is not None:
                cap_bytes = int(settings.r2_max_total_size_gb * (1024**3))
                base_bytes = (
                    len(dump_bytes) + len(scripts_bytes) + sum(len(v) for v in log_files.values())
                    + len(pointer_bytes) + len(win_archive_bytes) + len(win_manifest_bytes)
                )
                keep_prev = (base_bytes + len(win_archive_bytes)) <= cap_bytes
                if keep_prev:
                    try:
                        prev_win = await r2_client.get_bytes(
                            f"{WIN_BACKUP_SUBDIR}/{WIN_ARCHIVE_NAME}"
                        )
                        await r2_client.put_bytes(
                            f"{WIN_BACKUP_SUBDIR}/{WIN_PREV_ARCHIVE_NAME}",
                            prev_win,
                            "application/gzip",
                        )
                        win_allowed.add(f"{WIN_BACKUP_SUBDIR}/{WIN_PREV_ARCHIVE_NAME}")
                    except Exception:
                        pass

                await r2_client.put_bytes(
                    f"{WIN_BACKUP_SUBDIR}/{WIN_ARCHIVE_NAME}",
                    win_archive_bytes,
                    "application/gzip",
                )
                await r2_client.put_bytes(
                    f"{WIN_BACKUP_SUBDIR}/{WIN_MANIFEST_NAME}",
                    win_manifest_bytes,
                    "application/json",
                )
                win_allowed.add(f"{WIN_BACKUP_SUBDIR}/{WIN_ARCHIVE_NAME}")
                win_allowed.add(f"{WIN_BACKUP_SUBDIR}/{WIN_MANIFEST_NAME}")
            elif win_manifest_bytes is not None:
                # Hook failed and we preserved previous archive(s) — still sync manifest and keep existing archives
                await r2_client.put_bytes(
                    f"{WIN_BACKUP_SUBDIR}/{WIN_MANIFEST_NAME}",
                    win_manifest_bytes,
                    "application/json",
                )
                win_allowed.update(
                    f"{WIN_BACKUP_SUBDIR}/{wf}" for wf in ALLOWED_WIN_BACKUP_FILES
                )

            # Upload Stalwart Mail Server backup (best-effort so it never blocks core R2 sync)
            stalwart_allowed: set[str] = set()
            stalwart_key = f"{STALWART_BACKUP_SUBDIR}/{STALWART_ARCHIVE_NAME}"
            try:
                stalwart_bytes = await asyncio.to_thread(_build_stalwart_archive_bytes)
                if stalwart_bytes:
                    await r2_client.put_bytes(
                        stalwart_key, stalwart_bytes, "application/gzip"
                    )
                    stalwart_allowed.add(stalwart_key)
            except Exception as exc:
                print(f"[Backup Warning] Stalwart R2 upload skipped: {exc}")
                stalwart_allowed.add(stalwart_key)

            await r2_client.put_bytes(
                POINTER_NAME, pointer_bytes, "application/json"
            )

            # Enforce strict cleanup: remove any legacy/extra objects (including old backups/ prefix)
            allowed_keys = {
                POINTER_NAME,
                SCRIPTS_ARCHIVE_NAME,
                *(f"dumps/{d}" for d in ALLOWED_DUMP_NAMES),
                *(f"logs/{fn}" for fn in log_files.keys()),
                *win_allowed,
                *stalwart_allowed,
            }
            existing = await r2_client.list_objects(prefix="")
            for obj in existing:
                if obj["key"] not in allowed_keys:
                    await r2_client.delete_object(obj["key"])

            return True, ""
        except Exception as exc:
            return False, str(exc)[:220]

    async def _build_dump_bytes(
        self, db_payload: Dict[str, Any]
    ) -> Tuple[bytes, str, Dict[str, int]]:
        row_counts = {k: len(v) for k, v in db_payload.items()}

        pg_bytes = await _create_pg_dump_bytes()
        if pg_bytes:
            return pg_bytes, "pg_dump_fc", row_counts

        # Clean fallback dump format when PostgreSQL or pg_dump isn't available locally
        def _compress_json() -> bytes:
            raw = json.dumps(db_payload, ensure_ascii=False).encode("utf-8")
            return JSON_DUMP_MAGIC + gzip.compress(raw, compresslevel=6)

        return await asyncio.to_thread(_compress_json), "json_gzip_dump", row_counts

    async def _write_per_agent_logs(
        self, db_payload: Dict[str, Any]
    ) -> Dict[str, bytes]:
        logs_dir = self._logs_dir()
        all_os_logs = db_payload.get("os_command_logs", [])
        all_msgs = db_payload.get("messages", [])

        valid_names = set()
        log_bytes_map: Dict[str, bytes] = {}
        for ag in AGENTS:
            fname = _safe_log_filename(ag.name, ag.id)
            valid_names.add(fname)
            ag_os = [o for o in all_os_logs if o.get("agent_id") == ag.id]
            ag_msgs = [m for m in all_msgs if m.get("sender_id") == ag.id]
            text = _format_agent_log(ag.name, ag.id, ag_os, ag_msgs)
            data = text.encode("utf-8")
            _atomic_write_bytes(logs_dir / fname, data)
            log_bytes_map[fname] = data

        for entry in list(logs_dir.iterdir()):
            if entry.is_file() and entry.name not in valid_names:
                entry.unlink(missing_ok=True)
        return log_bytes_map

    async def run_backup(self, mode: str = "standard") -> Dict[str, Any]:
        async with self._lock:
            now = _utc_now()
            removed_legacy = self._cleanup_legacy_local_files()

            # Export DB payload once and reuse for both dump and per-agent logs
            db_payload = await _export_full_db_payload()

            # 1. Database dump: rotate strictly to latest.dump + prev_1..prev_3.dump (max 4)
            dump_bytes, dump_format, row_counts = await self._build_dump_bytes(db_payload)
            dump_sha = _sha256_bytes(dump_bytes)
            self._rotate_local_dumps()
            dumps_dir = self._dumps_dir()
            _atomic_write_bytes(dumps_dir / LATEST_DUMP_NAME, dump_bytes)

            # 2. Single workspace/scripts archive (atomically overwritten in place)
            scripts_bytes, files_packed = await asyncio.to_thread(_build_scripts_archive_bytes)
            scripts_sha = _sha256_bytes(scripts_bytes)
            _atomic_write_bytes(self._root_dir() / SCRIPTS_ARCHIVE_NAME, scripts_bytes)

            # 3. Per-agent logs inside one logs/ folder
            log_files = await self._write_per_agent_logs(db_payload)

            # 3b. Dedicated Windows Server 2025 Core backup (windows_server/)
            win_meta: Optional[Dict[str, Any]] = None
            win_archive_bytes: Optional[bytes] = None
            win_manifest_bytes: Optional[bytes] = None
            if settings.win_server_enabled and settings.win_server_backup_enabled:
                hook_info = await _run_windows_prebackup_hook()
                staging_zip_path = settings.win_server_storage_dir / WIN_STAGING_ZIP_REL
                hook_ok = (
                    hook_info.get("pulled_zip") is True
                    or settings.habitat_mode != "azure_cluster"
                    or (staging_zip_path.exists() and staging_zip_path.stat().st_size > 0)
                )

                win_dir = self._windows_backup_dir()
                existing_latest = win_dir / WIN_ARCHIVE_NAME
                existing_prev = win_dir / WIN_PREV_ARCHIVE_NAME

                win_files_packed = 0
                win_components: List[str] = []
                if hook_ok:
                    built_bytes, win_files_packed, win_components = await asyncio.to_thread(
                        _build_windows_archive_bytes
                    )
                    if win_files_packed > 0:
                        win_archive_bytes = built_bytes
                        self._rotate_local_windows_backups()
                        _atomic_write_bytes(existing_latest, win_archive_bytes)
                    else:
                        print("[Backup Warning] Windows backup directory had 0 eligible files; keeping previous archive.")
                else:
                    print(f"[Backup Warning] Windows pre-backup hook failed ({hook_info}); preserving previous archive.")

                latest_archive_meta = None
                if existing_latest.exists():
                    latest_bytes = win_archive_bytes if win_archive_bytes is not None else existing_latest.read_bytes()
                    latest_archive_meta = {
                        "file_name": WIN_ARCHIVE_NAME,
                        "local_path": f"{WIN_BACKUP_SUBDIR}/{WIN_ARCHIVE_NAME}",
                        "r2_key": f"{WIN_BACKUP_SUBDIR}/{WIN_ARCHIVE_NAME}",
                        "size_bytes": len(latest_bytes),
                        "sha256": _sha256_bytes(latest_bytes),
                        "files_packed": win_files_packed,
                    }

                prev_win_sha = _sha256_bytes(existing_prev.read_bytes()) if existing_prev.exists() else ""
                win_manifest = {
                    "hostname": settings.win_server_host,
                    "edition": settings.win_server_edition,
                    "headless": False,
                    "desktop_experience": True,
                    "agent_access": "ssh",
                    "updated_at": now.isoformat(),
                    "backup_strategy": "3-2-1 rolling retention + application/VSS-consistent pre-backup PowerShell hook",
                    "captured_scopes": [
                        "AD DS / System State & GPO (wbadmin / Backup-GPO / NTDS registry)",
                        "IIS Configuration (appcmd add backup)",
                        "SQL Server Express (.bak via sqlcmd)",
                        "Stalwart Mail & Service Config Inventory",
                        "Security / System / Sysmon (.evtx)",
                        "C:\\WinServer Workspace",
                    ],
                    "prebackup_hook": hook_info,
                    "archive_updated": win_archive_bytes is not None,
                    "latest_archive": latest_archive_meta,
                    "previous_archive": (
                        {
                            "file_name": WIN_PREV_ARCHIVE_NAME,
                            "local_path": f"{WIN_BACKUP_SUBDIR}/{WIN_PREV_ARCHIVE_NAME}",
                            "r2_key": f"{WIN_BACKUP_SUBDIR}/{WIN_PREV_ARCHIVE_NAME}",
                            "sha256": prev_win_sha,
                        }
                        if prev_win_sha
                        else None
                    ),
                    "components": win_components[:120],
                }
                win_manifest_bytes = json.dumps(win_manifest, ensure_ascii=False, indent=2).encode("utf-8")
                _atomic_write_bytes(win_dir / WIN_MANIFEST_NAME, win_manifest_bytes)
                win_meta = {
                    "dir": f"{WIN_BACKUP_SUBDIR}/",
                    "r2_prefix": f"{WIN_BACKUP_SUBDIR}/",
                    "archive_updated": win_archive_bytes is not None,
                    "prebackup_hook": hook_info,
                    "latest_archive": latest_archive_meta,
                    "previous_archive": win_manifest["previous_archive"],
                    "manifest_file": WIN_MANIFEST_NAME,
                    "manifest_sha256": _sha256_bytes(win_manifest_bytes),
                    "updated_at": now.isoformat(),
                }

            # 4. Enforce final strict cap on local dumps directory (max 4 files)
            present_dumps = [name for name in ALLOWED_DUMP_NAMES if (dumps_dir / name).exists()]
            previous_dumps = [name for name in PREV_DUMP_NAMES if (dumps_dir / name).exists()]
            prev_meta = []
            for name in previous_dumps:
                pdata = (dumps_dir / name).read_bytes()
                prev_meta.append(
                    {
                        "file_name": name,
                        "local_path": f"dumps/{name}",
                        "r2_key": f"dumps/{name}",
                        "size_bytes": len(pdata),
                        "sha256": _sha256_bytes(pdata),
                    }
                )

            pointer = {
                "version": "5.2",
                "layout": "fixed",
                "updated_at": now.isoformat(),
                "db_backend": get_db_backend(),
                "latest_dump": {
                    "file_name": LATEST_DUMP_NAME,
                    "local_path": f"dumps/{LATEST_DUMP_NAME}",
                    "r2_key": f"dumps/{LATEST_DUMP_NAME}",
                    "format": dump_format,
                    "size_bytes": len(dump_bytes),
                    "sha256": dump_sha,
                    "created_at": now.isoformat(),
                },
                "previous_dumps": prev_meta,
                "dump_count": len(present_dumps),
                "scripts_archive": {
                    "file_name": SCRIPTS_ARCHIVE_NAME,
                    "local_path": SCRIPTS_ARCHIVE_NAME,
                    "r2_key": SCRIPTS_ARCHIVE_NAME,
                    "size_bytes": len(scripts_bytes),
                    "sha256": scripts_sha,
                    "files_packed": files_packed,
                    "updated_at": now.isoformat(),
                },
                "logs": {
                    "dir": "logs/",
                    "r2_prefix": "logs/",
                    "agent_count": len(log_files),
                    "files": sorted(log_files.keys()),
                },
                "windows_server": win_meta,
                "row_counts": row_counts,
            }
            pointer_bytes = json.dumps(pointer, ensure_ascii=False, indent=2).encode("utf-8")
            _atomic_write_bytes(self._pointer_path(), pointer_bytes)

            r2_synced, r2_error = await self._rotate_and_sync_r2(
                dump_bytes=dump_bytes,
                scripts_bytes=scripts_bytes,
                log_files=log_files,
                pointer_bytes=pointer_bytes,
                win_archive_bytes=win_archive_bytes,
                win_manifest_bytes=win_manifest_bytes,
            )

            result = {
                "layout": "fixed",
                "dump_file": LATEST_DUMP_NAME,
                "dump_format": dump_format,
                "dump_sha256": dump_sha,
                "dump_count": len(present_dumps),
                "previous_dumps": previous_dumps,
                "scripts_archive": SCRIPTS_ARCHIVE_NAME,
                "scripts_sha256": scripts_sha,
                "files_packed": files_packed,
                "log_files_written": len(log_files),
                "windows_server": win_meta,
                "legacy_removed": removed_legacy,
                "row_counts": row_counts,
                "r2_synced": r2_synced,
                "r2_bucket": settings.r2_bucket_name if r2_client.is_configured else "",
                "r2_error": r2_error,
                "created_at": now.isoformat(),
            }
            self.last_backup_info = result
            self._emit("backup_completed", result)
            return result

    async def _load_bytes(self, source: str, local_rel: str, r2_key: str) -> bytes:
        if source == "r2":
            return await r2_client.get_bytes(r2_key)
        fp = self._root_dir() / local_rel
        if not fp.exists():
            raise FileNotFoundError(f"Backup file not found: {fp}")
        return fp.read_bytes()

    async def _resync_runtime_after_restore(self) -> int:
        if get_db_backend() == "postgresql_19":
            pool = get_pool()
            assert pool is not None
            rows = await pool.fetch(
                "SELECT * FROM agents ORDER BY generation ASC, created_at ASC, id ASC"
            )
            personas = [_row_to_persona(_serialize_row(r)) for r in rows]
        else:
            personas = [_row_to_persona(r) for r in _mem.agents.values()]
        if personas:
            sync_runtime_agents(personas)
        seed_shared_snapshot()
        return len(AGENTS)

    async def restore_latest(
        self, source: str = "r2", include_windows: bool = True
    ) -> Dict[str, Any]:
        """
        Smart verified restore:
        1. Loads pointer metadata (SHA-256 checksums) when available
        2. Restores `dumps/latest.dump` (verifying SHA-256; falls back to `prev_1..prev_3.dump`)
        3. Restores & verifies `agent_scripts_latest.tar.gz` (all agents' workspace/projects/notes + /shared)
        4. Restores & verifies `windows_server/win2025_core_state_latest.tar.gz` (with `prev_1` fallback)
        5. Re-syncs runtime agent registry and /shared snapshot
        """
        async with self._lock:
            ensure_habitat_directories()
            expected_hashes: Dict[str, str] = {}
            expected_scripts_sha = ""
            expected_win_hashes: Dict[str, str] = {}
            try:
                raw_ptr = await self._load_bytes(source, POINTER_NAME, POINTER_NAME)
                ptr = json.loads(raw_ptr.decode("utf-8"))
                ld = ptr.get("latest_dump") or {}
                if ld.get("file_name") and ld.get("sha256"):
                    expected_hashes[ld["file_name"]] = ld["sha256"]
                for pd in ptr.get("previous_dumps") or []:
                    if pd.get("file_name") and pd.get("sha256"):
                        expected_hashes[pd["file_name"]] = pd["sha256"]
                expected_scripts_sha = (ptr.get("scripts_archive") or {}).get("sha256", "")
                ws = ptr.get("windows_server") or {}
                ws_latest = ws.get("latest_archive") or {}
                if ws_latest.get("file_name") and ws_latest.get("sha256"):
                    expected_win_hashes[ws_latest["file_name"]] = ws_latest["sha256"]
                ws_prev = ws.get("previous_archive") or {}
                if ws_prev.get("file_name") and ws_prev.get("sha256"):
                    expected_win_hashes[ws_prev["file_name"]] = ws_prev["sha256"]
            except Exception:
                pass

            dump_restored = ""
            dump_verified = False
            last_err = ""

            for name in ALLOWED_DUMP_NAMES:
                try:
                    raw_dump = await self._load_bytes(
                        source, f"dumps/{name}", f"dumps/{name}"
                    )
                except Exception as exc:
                    last_err = str(exc)
                    continue

                expected_sha = expected_hashes.get(name, "")
                if expected_sha and _sha256_bytes(raw_dump) != expected_sha:
                    last_err = f"SHA-256 mismatch for {name}"
                    continue

                try:
                    if raw_dump.startswith(JSON_DUMP_MAGIC):
                        payload_json = gzip.decompress(raw_dump[len(JSON_DUMP_MAGIC) :]).decode("utf-8")
                        await _apply_full_db_payload(json.loads(payload_json))
                        dump_restored = name
                        dump_verified = bool(expected_sha)
                        break

                    ok = await _restore_native_pg_dump(raw_dump)
                    if ok:
                        dump_restored = name
                        dump_verified = bool(expected_sha)
                        break
                    last_err = f"pg_restore failed for {name}"
                except Exception as exc:
                    last_err = f"Corrupted dump {name}: {exc}"
                    continue

            if not dump_restored:
                raise RuntimeError(f"Unable to restore any database dump ({last_err})")

            scripts_bytes = await self._load_bytes(
                source, SCRIPTS_ARCHIVE_NAME, SCRIPTS_ARCHIVE_NAME
            )
            scripts_verified = False
            if expected_scripts_sha:
                if _sha256_bytes(scripts_bytes) != expected_scripts_sha:
                    raise RuntimeError("SHA-256 mismatch for agent_scripts_latest.tar.gz")
                scripts_verified = True
            files_restored = await asyncio.to_thread(_unpack_scripts_archive, scripts_bytes)

            win_restored = ""
            win_verified = False
            win_files_restored = 0
            if include_windows:
                for wname in ALLOWED_WIN_ARCHIVE_NAMES:
                    try:
                        wbytes = await self._load_bytes(
                            source,
                            f"{WIN_BACKUP_SUBDIR}/{wname}",
                            f"{WIN_BACKUP_SUBDIR}/{wname}",
                        )
                    except Exception:
                        continue
                    exp_wsha = expected_win_hashes.get(wname, "")
                    if exp_wsha and _sha256_bytes(wbytes) != exp_wsha:
                        continue
                    win_files_restored = await asyncio.to_thread(_unpack_windows_archive, wbytes)
                    win_restored = wname
                    win_verified = bool(exp_wsha)
                    break

            agents_synced = await self._resync_runtime_after_restore()

            return {
                "restored_from": source,
                "dump_restored": dump_restored,
                "dump_checksum_verified": dump_verified,
                "scripts_archive_restored": SCRIPTS_ARCHIVE_NAME,
                "scripts_checksum_verified": scripts_verified,
                "files_restored": files_restored,
                "windows_server_restored": win_restored,
                "windows_server_checksum_verified": win_verified,
                "windows_server_files_restored": win_files_restored,
                "agents_synced": agents_synced,
                "restored_at": _utc_now().isoformat(),
            }

    async def get_status(self) -> Dict[str, Any]:
        pointer = self.get_local_pointer()
        r2_objects = []
        r2_total_bytes = 0
        if r2_client.is_configured:
            try:
                r2_objects = await r2_client.list_objects(prefix="")
                r2_total_bytes = sum(o["size"] for o in r2_objects)
            except Exception:
                pass

        return {
            "enabled": settings.backup_enabled,
            "layout": "fixed",
            "interval_hours": settings.backup_diff_interval_hours,
            "r2_configured": r2_client.is_configured,
            "r2_bucket": settings.r2_bucket_name,
            "r2_object_count": len(r2_objects),
            "r2_used_mb": round(r2_total_bytes / (1024 * 1024), 2),
            "r2_cap_gb": settings.r2_max_total_size_gb,
            "latest_dump": pointer.get("latest_dump") if pointer else None,
            "previous_dumps": pointer.get("previous_dumps", []) if pointer else [],
            "dump_count": pointer.get("dump_count", 0) if pointer else 0,
            "scripts_archive": pointer.get("scripts_archive") if pointer else None,
            "logs": pointer.get("logs") if pointer else None,
            "windows_server": pointer.get("windows_server") if pointer else None,
            "updated_at": pointer.get("updated_at") if pointer else None,
        }


backup_manager = FixedLayoutBackupManager()