from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from babel.backup.r2_client import r2_client
from babel.config import settings
from babel.db.pool import get_db_backend, get_pool
from babel.db.repository import _mem, _serialize_row
from babel.habitat.os_gateway import ensure_habitat_directories
from babel.personas import AGENTS

_SKIP_DIRS = {"__pycache__", "node_modules", ".venv", "venv", ".git", "downloads", "temp"}
_MAX_SINGLE_FILE_BYTES = 25 * 1024 * 1024  # 25 MB cap per individual workspace file


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256_file(fp: Path) -> str:
    h = hashlib.sha256()
    with fp.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _collect_crucial_files() -> Dict[str, Tuple[Path, str, int]]:
    """
    Scans crucial stateful directories:
      1. /shared LAN folder
      2. Each of the 12 agents' workspace/ and notes/ folders (skipping heavy temp/cache dirs)
    Returns mapping: logical_rel_path -> (abs_path, sha256_hex, size_bytes)
    """
    ensure_habitat_directories()
    root = settings.habitat_storage_root
    collected: Dict[str, Tuple[Path, str, int]] = {}

    targets: List[Tuple[str, Path]] = [("shared", root / "shared")]
    for ag in AGENTS:
        targets.append((f"agents/{ag.id}/workspace", root / "agents" / ag.id / "workspace"))
        targets.append((f"agents/{ag.id}/notes", root / "agents" / ag.id / "notes"))

    for prefix, base_dir in targets:
        if not base_dir.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fname in filenames:
                fp = Path(dirpath) / fname
                try:
                    st = fp.stat()
                    if st.st_size > _MAX_SINGLE_FILE_BYTES:
                        continue
                    rel = f"{prefix}/{fp.relative_to(base_dir).as_posix()}"
                    collected[rel] = (fp, _sha256_file(fp), st.st_size)
                except OSError:
                    pass
    return collected


async def _export_db_snapshot(base_watermark: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Exports either FULL database state (when base_watermark is None) or DIFFERENTIAL delta rows
    changed/inserted since the parent FULL backup's watermark.
    """
    is_diff = base_watermark is not None
    wm = base_watermark or {}

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            channels = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM channels")]
            grammar = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM grammar_rules")]

            if is_diff:
                base_ts = datetime.fromisoformat(wm["timestamp"])
                messages = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT * FROM messages WHERE id > $1 ORDER BY id ASC",
                        int(wm.get("max_message_id", 0)),
                    )
                ]
                os_logs = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT * FROM os_command_logs WHERE id > $1 ORDER BY id ASC",
                        int(wm.get("max_os_log_id", 0)),
                    )
                ]
                memories = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        """
                        SELECT id, source_message_id, summary_text, witnesses,
                               embedding::text AS embedding, importance, created_at
                        FROM agent_memories WHERE id > $1 ORDER BY id ASC
                        """,
                        int(wm.get("max_memory_id", 0)),
                    )
                ]
                lexicon = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT * FROM lexicon WHERE updated_at >= $1", base_ts
                    )
                ]
                relationships = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT * FROM relationships WHERE updated_at >= $1", base_ts
                    )
                ]
                reports = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT * FROM hamza_reports WHERE id > $1 ORDER BY id ASC",
                        int(wm.get("max_report_id", 0)),
                    )
                ]
                chats = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        "SELECT * FROM hamza_chats WHERE id > $1 ORDER BY id ASC",
                        int(wm.get("max_chat_id", 0)),
                    )
                ]
            else:
                messages = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM messages ORDER BY id ASC")]
                os_logs = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM os_command_logs ORDER BY id ASC")]
                memories = [
                    _serialize_row(r)
                    for r in await conn.fetch(
                        """
                        SELECT id, source_message_id, summary_text, witnesses,
                               embedding::text AS embedding, importance, created_at
                        FROM agent_memories ORDER BY id ASC
                        """
                    )
                ]
                lexicon = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM lexicon")]
                relationships = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM relationships")]
                reports = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM hamza_reports ORDER BY id ASC")]
                chats = [_serialize_row(r) for r in await conn.fetch("SELECT * FROM hamza_chats ORDER BY id ASC")]

            max_msg = int(await conn.fetchval("SELECT COALESCE(MAX(id), 0) FROM messages") or 0)
            max_os = int(await conn.fetchval("SELECT COALESCE(MAX(id), 0) FROM os_command_logs") or 0)
            max_mem = int(await conn.fetchval("SELECT COALESCE(MAX(id), 0) FROM agent_memories") or 0)
            max_rep = int(await conn.fetchval("SELECT COALESCE(MAX(id), 0) FROM hamza_reports") or 0)
            max_chat = int(await conn.fetchval("SELECT COALESCE(MAX(id), 0) FROM hamza_chats") or 0)
    else:
        channels = list(_mem.channels.values())
        grammar = list(_mem.grammar_rules.values())
        if is_diff:
            base_iso = wm["timestamp"]
            messages = [m for m in _mem.messages if m["id"] > int(wm.get("max_message_id", 0))]
            os_logs = [o for o in _mem.os_logs if o["id"] > int(wm.get("max_os_log_id", 0))]
            memories = [m for m in _mem.memories if m["id"] > int(wm.get("max_memory_id", 0))]
            lexicon = [w for w in _mem.lexicon.values() if w["updated_at"] >= base_iso]
            relationships = [r for r in _mem.relationships.values() if r["updated_at"] >= base_iso]
            reports = [r for r in _mem.hamza_reports if r["id"] > int(wm.get("max_report_id", 0))]
            chats = [c for c in _mem.hamza_chats if c["id"] > int(wm.get("max_chat_id", 0))]
        else:
            messages = list(_mem.messages)
            os_logs = list(_mem.os_logs)
            memories = list(_mem.memories)
            lexicon = list(_mem.lexicon.values())
            relationships = list(_mem.relationships.values())
            reports = list(_mem.hamza_reports)
            chats = list(_mem.hamza_chats)

        max_msg = max((m["id"] for m in _mem.messages), default=0)
        max_os = max((o["id"] for o in _mem.os_logs), default=0)
        max_mem = max((m["id"] for m in _mem.memories), default=0)
        max_rep = max((r["id"] for r in _mem.hamza_reports), default=0)
        max_chat = max((c["id"] for c in _mem.hamza_chats), default=0)

    db_payload = {
        "channels": channels,
        "messages": messages,
        "os_command_logs": os_logs,
        "agent_memories": memories,
        "lexicon": lexicon,
        "grammar_rules": grammar,
        "relationships": relationships,
        "hamza_reports": reports,
        "hamza_chats": chats,
    }
    current_watermark = {
        "timestamp": _utc_now().isoformat(),
        "max_message_id": max_msg,
        "max_os_log_id": max_os,
        "max_memory_id": max_mem,
        "max_report_id": max_rep,
        "max_chat_id": max_chat,
    }
    return db_payload, current_watermark


async def _apply_db_payload(db_payload: Dict[str, Any], clear_first: bool = False) -> None:
    """Restores a FULL or DIFFERENTIAL DB payload idempotently into PostgreSQL 19.0 (or memory mirror)."""
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            async with conn.transaction():
                if clear_first:
                    await conn.execute(
                        "TRUNCATE hamza_chats, hamza_reports, agent_memories, messages, "
                        "os_command_logs, lexicon, grammar_rules, relationships, channels RESTART IDENTITY CASCADE"
                    )

                for ch in db_payload.get("channels", []):
                    await conn.execute(
                        """
                        INSERT INTO channels (id, type, name, participants, last_activity_at, message_count)
                        VALUES ($1, $2, $3, $4::jsonb, $5::timestamptz, $6)
                        ON CONFLICT (id) DO UPDATE SET
                          name = EXCLUDED.name,
                          participants = EXCLUDED.participants,
                          last_activity_at = EXCLUDED.last_activity_at,
                          message_count = EXCLUDED.message_count
                        """,
                        ch["id"],
                        ch["type"],
                        ch["name"],
                        json.dumps(ch["participants"]),
                        datetime.fromisoformat(ch["last_activity_at"]),
                        int(ch["message_count"]),
                    )

                for o in db_payload.get("os_command_logs", []):
                    await conn.execute(
                        """
                        INSERT INTO os_command_logs
                        (id, agent_id, agent_name, os_type, purpose, command, exit_code,
                         stdout_snippet, stderr_snippet, storage_used_bytes, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(o["id"]),
                        o["agent_id"],
                        o["agent_name"],
                        o["os_type"],
                        o.get("purpose", ""),
                        o["command"],
                        int(o["exit_code"]),
                        o.get("stdout_snippet", ""),
                        o.get("stderr_snippet", ""),
                        int(o.get("storage_used_bytes", 0)),
                        datetime.fromisoformat(o["created_at"]),
                    )

                for m in db_payload.get("messages", []):
                    await conn.execute(
                        """
                        INSERT INTO messages
                        (id, channel_id, sender_id, sender_name, content, bangla_gloss, english_gloss,
                         subtext, provider_used, model_used, evolution_stage, coined_token, os_action_id, is_event, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(m["id"]),
                        m["channel_id"],
                        m["sender_id"],
                        m["sender_name"],
                        m["content"],
                        m.get("bangla_gloss", ""),
                        m.get("english_gloss", ""),
                        m.get("subtext", ""),
                        m.get("provider_used", "gemini"),
                        m.get("model_used", ""),
                        int(m.get("evolution_stage", 1)),
                        m.get("coined_token"),
                        m.get("os_action_id"),
                        bool(m.get("is_event", False)),
                        datetime.fromisoformat(m["created_at"]),
                    )

                for mem_row in db_payload.get("agent_memories", []):
                    emb = mem_row.get("embedding")
                    if isinstance(emb, list):
                        emb = "[" + ",".join(f"{float(x):.6f}" for x in emb) + "]"
                    await conn.execute(
                        """
                        INSERT INTO agent_memories
                        (id, source_message_id, summary_text, witnesses, embedding, importance, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1, $2, $3, $4::jsonb, $5::vector, $6, $7::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(mem_row["id"]),
                        mem_row.get("source_message_id"),
                        mem_row["summary_text"],
                        json.dumps(mem_row["witnesses"]),
                        emb if isinstance(emb, str) else None,
                        int(mem_row.get("importance", 6)),
                        datetime.fromisoformat(mem_row["created_at"]),
                    )

                for w in db_payload.get("lexicon", []):
                    await conn.execute(
                        """
                        INSERT INTO lexicon
                        (token, normalized, token_kind, meaning_bn, meaning_en, etymology,
                         coined_by, origin_channel, known_by, usage_count, created_at, updated_at)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11::timestamptz,$12::timestamptz)
                        ON CONFLICT (normalized) DO UPDATE SET
                          meaning_bn = EXCLUDED.meaning_bn,
                          meaning_en = EXCLUDED.meaning_en,
                          known_by = EXCLUDED.known_by,
                          usage_count = EXCLUDED.usage_count,
                          updated_at = EXCLUDED.updated_at
                        """,
                        w["token"],
                        w["normalized"],
                        w.get("token_kind", "slang"),
                        w.get("meaning_bn", ""),
                        w.get("meaning_en", ""),
                        w.get("etymology", ""),
                        w["coined_by"],
                        w["origin_channel"],
                        json.dumps(w["known_by"]),
                        int(w.get("usage_count", 1)),
                        datetime.fromisoformat(w["created_at"]),
                        datetime.fromisoformat(w["updated_at"]),
                    )

                for g in db_payload.get("grammar_rules", []):
                    await conn.execute(
                        """
                        INSERT INTO grammar_rules (pattern, explanation_bn, explanation_en, discovered_at)
                        VALUES ($1, $2, $3, $4::timestamptz)
                        ON CONFLICT (pattern) DO UPDATE SET
                          explanation_bn = EXCLUDED.explanation_bn,
                          explanation_en = EXCLUDED.explanation_en
                        """,
                        g["pattern"],
                        g.get("explanation_bn", ""),
                        g.get("explanation_en", ""),
                        datetime.fromisoformat(g["discovered_at"]),
                    )

                for rel in db_payload.get("relationships", []):
                    await conn.execute(
                        """
                        INSERT INTO relationships
                        (pair_key, agent_a, agent_b, affinity, vibe, last_interaction_note, dm_count, updated_at)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8::timestamptz)
                        ON CONFLICT (pair_key) DO UPDATE SET
                          affinity = EXCLUDED.affinity,
                          vibe = EXCLUDED.vibe,
                          last_interaction_note = EXCLUDED.last_interaction_note,
                          dm_count = EXCLUDED.dm_count,
                          updated_at = EXCLUDED.updated_at
                        """,
                        rel["pair_key"],
                        rel["agent_a"],
                        rel["agent_b"],
                        int(rel["affinity"]),
                        rel["vibe"],
                        rel.get("last_interaction_note", ""),
                        int(rel.get("dm_count", 0)),
                        datetime.fromisoformat(rel["updated_at"]),
                    )

                for rep in db_payload.get("hamza_reports", []):
                    await conn.execute(
                        """
                        INSERT INTO hamza_reports
                        (id, report_lang, headline, summary, decoded_highlights, os_activity_highlights,
                         language_drift_percent, messages_analyzed, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4,$5::jsonb,$6::jsonb,$7,$8,$9::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(rep["id"]),
                        rep.get("report_lang", "bn"),
                        rep["headline"],
                        rep["summary"],
                        json.dumps(rep.get("decoded_highlights", [])),
                        json.dumps(rep.get("os_activity_highlights", [])),
                        int(rep.get("language_drift_percent", 0)),
                        int(rep.get("messages_analyzed", 0)),
                        datetime.fromisoformat(rep["created_at"]),
                    )

                for ch_msg in db_payload.get("hamza_chats", []):
                    await conn.execute(
                        """
                        INSERT INTO hamza_chats (id, role, content, created_at)
                        OVERRIDING SYSTEM VALUE
                        VALUES ($1,$2,$3,$4::timestamptz)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        int(ch_msg["id"]),
                        ch_msg["role"],
                        ch_msg["content"],
                        datetime.fromisoformat(ch_msg["created_at"]),
                    )

                # Reset identity sequences cleanly above max restored IDs
                for tbl in ("messages", "os_command_logs", "agent_memories", "hamza_reports", "hamza_chats"):
                    await conn.execute(
                        f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                        f"GREATEST(1, COALESCE((SELECT MAX(id) FROM {tbl}), 1)), true)"
                    )
    else:
        if clear_first:
            _mem.channels.clear()
            _mem.messages.clear()
            _mem.os_logs.clear()
            _mem.memories.clear()
            _mem.lexicon.clear()
            _mem.grammar_rules.clear()
            _mem.relationships.clear()
            _mem.hamza_reports.clear()
            _mem.hamza_chats.clear()

        for ch in db_payload.get("channels", []):
            _mem.channels[ch["id"]] = ch
        existing_msg_ids = {m["id"] for m in _mem.messages}
        for m in db_payload.get("messages", []):
            if m["id"] not in existing_msg_ids:
                _mem.messages.append(m)
        existing_os_ids = {o["id"] for o in _mem.os_logs}
        for o in db_payload.get("os_command_logs", []):
            if o["id"] not in existing_os_ids:
                _mem.os_logs.append(o)
        existing_mem_ids = {m["id"] for m in _mem.memories}
        for m in db_payload.get("agent_memories", []):
            if m["id"] not in existing_mem_ids:
                _mem.memories.append(m)
        for w in db_payload.get("lexicon", []):
            _mem.lexicon[w["normalized"]] = w
        for g in db_payload.get("grammar_rules", []):
            _mem.grammar_rules[g["pattern"]] = g
        for r in db_payload.get("relationships", []):
            _mem.relationships[r["pair_key"]] = r
        existing_rep_ids = {r["id"] for r in _mem.hamza_reports}
        for r in db_payload.get("hamza_reports", []):
            if r["id"] not in existing_rep_ids:
                _mem.hamza_reports.append(r)
        existing_chat_ids = {c["id"] for c in _mem.hamza_chats}
        for c in db_payload.get("hamza_chats", []):
            if c["id"] not in existing_chat_ids:
                _mem.hamza_chats.append(c)


class DifferentialBackupManager:
    """
    Manages Weekly FULL + 6-Hour DIFFERENTIAL backups locally in the VM
    and mirrors every archive + latest_pointer.json to Cloudflare R2 (<8GB auto-pruned).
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

    def _local_state_path(self) -> Path:
        settings.backup_local_dir.mkdir(parents=True, exist_ok=True)
        return settings.backup_local_dir / "latest_pointer.json"

    def get_local_pointer(self) -> Optional[Dict[str, Any]]:
        fp = self._local_state_path()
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
        # Wait 90s after boot before taking initial check/backup, then run every 6 hours
        await asyncio.sleep(90)
        while True:
            try:
                await self.run_backup(mode="auto")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[Backup Scheduler Warning] {exc}")
            await asyncio.sleep(interval_sec)

    def _decide_mode(self, requested_mode: str, pointer: Optional[Dict[str, Any]]) -> str:
        if requested_mode in ("full", "diff"):
            if requested_mode == "diff" and (not pointer or not pointer.get("active_full")):
                return "full"
            return requested_mode

        # Auto mode: FULL if none exists, or if active FULL is >= 7 days old (or Sunday & >= 20h old)
        if not pointer or not pointer.get("active_full"):
            return "full"

        full_ts = datetime.fromisoformat(pointer["active_full"]["created_at"])
        age_hours = (_utc_now() - full_ts).total_seconds() / 3600.0
        day_name = _utc_now().strftime("%a").lower()

        if age_hours >= 168.0 or (day_name == settings.backup_full_day_of_week and age_hours >= 22.0):
            return "full"
        return "diff"

    async def _create_pg_dump_bytes(self) -> Optional[bytes]:
        """Creates a native PostgreSQL custom-format .dump file via pg_dump -Fc (works in Docker or host)."""
        if get_db_backend() != "postgresql_19":
            return None
        cmds = [
            ["docker", "exec", "babel_pg19", "pg_dump", "-U", settings.pg_user, "-d", settings.pg_db, "-Fc"],
            ["pg_dump", settings.database_url, "-Fc"],
        ]
        for argv in cmds:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=60.0)
                if proc.returncode == 0 and out:
                    return out
            except Exception:
                continue
        return None

    async def run_backup(self, mode: str = "auto") -> Dict[str, Any]:
        async with self._lock:
            settings.backup_local_dir.mkdir(parents=True, exist_ok=True)
            pointer = self.get_local_pointer()
            actual_mode = self._decide_mode(mode, pointer)

            now = _utc_now()
            stamp = now.strftime("%Y%m%dT%H%M%SZ")
            current_files = _collect_crucial_files()

            if actual_mode == "full":
                cycle_id = f"cycle_{stamp}"
                db_payload, watermark = await _export_db_snapshot(base_watermark=None)
                base_file_hashes = {rel: sha for rel, (_, sha, _) in current_files.items()}
                files_to_pack = list(current_files.keys())
                deleted_files: List[str] = []
                archive_name = f"full_{cycle_id}.tar.gz"
            else:
                assert pointer is not None
                active_full = pointer["active_full"]
                cycle_id = active_full["cycle_id"]
                db_payload, watermark = await _export_db_snapshot(
                    base_watermark=active_full["watermark"]
                )
                base_hashes: Dict[str, str] = active_full.get("file_hashes", {})
                files_to_pack = [
                    rel
                    for rel, (_, sha, _) in current_files.items()
                    if base_hashes.get(rel) != sha
                ]
                deleted_files = [rel for rel in base_hashes if rel not in current_files]
                base_file_hashes = base_hashes
                archive_name = f"diff_{cycle_id}_{stamp}.tar.gz"

            manifest = {
                "version": "4.0",
                "mode": actual_mode,
                "cycle_id": cycle_id,
                "archive_name": archive_name,
                "created_at": now.isoformat(),
                "db_backend": get_db_backend(),
                "watermark": watermark,
                "files_packed_count": len(files_to_pack),
                "deleted_files": deleted_files,
                "row_counts": {k: len(v) for k, v in db_payload.items()},
            }

            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
                manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
                ti_m = tarfile.TarInfo("manifest.json")
                ti_m.size = len(manifest_bytes)
                tar.addfile(ti_m, io.BytesIO(manifest_bytes))

                db_bytes = json.dumps(db_payload, ensure_ascii=False).encode("utf-8")
                ti_d = tarfile.TarInfo("db_state.json")
                ti_d.size = len(db_bytes)
                tar.addfile(ti_d, io.BytesIO(db_bytes))

                for rel in files_to_pack:
                    abs_fp, _, _ = current_files[rel]
                    tar.add(str(abs_fp), arcname=f"files/{rel}")

            archive_bytes = buf.getvalue()
            local_archive_path = settings.backup_local_dir / archive_name
            local_archive_path.write_bytes(archive_bytes)

            # Update latest_pointer.json
            new_pointer: Dict[str, Any] = pointer or {"history": []}
            if actual_mode == "full":
                new_pointer["active_full"] = {
                    "cycle_id": cycle_id,
                    "archive_name": archive_name,
                    "r2_key": f"backups/{archive_name}",
                    "size_bytes": len(archive_bytes),
                    "created_at": now.isoformat(),
                    "watermark": watermark,
                    "file_hashes": base_file_hashes,
                }
                new_pointer["latest_diff"] = None
            else:
                new_pointer["latest_diff"] = {
                    "cycle_id": cycle_id,
                    "archive_name": archive_name,
                    "r2_key": f"backups/{archive_name}",
                    "size_bytes": len(archive_bytes),
                    "created_at": now.isoformat(),
                    "files_packed_count": len(files_to_pack),
                    "row_counts": manifest["row_counts"],
                }

            # Optional native PostgreSQL .dump file (pg_dump -Fc) stored locally & synced to Cloudflare R2
            dump_bytes = await self._create_pg_dump_bytes()
            dump_name = f"babel_{stamp}.dump" if dump_bytes else ""
            if dump_bytes:
                dumps_dir = settings.backup_local_dir / "dumps"
                dumps_dir.mkdir(parents=True, exist_ok=True)
                (dumps_dir / dump_name).write_bytes(dump_bytes)
                new_pointer["latest_dump"] = {
                    "file_name": dump_name,
                    "r2_key": f"backups/dumps/{dump_name}",
                    "latest_r2_key": "backups/dumps/latest.dump",
                    "size_bytes": len(dump_bytes),
                    "created_at": now.isoformat(),
                }

            new_pointer["updated_at"] = now.isoformat()
            history = list(new_pointer.get("history", []))
            history.append(
                {
                    "mode": actual_mode,
                    "cycle_id": cycle_id,
                    "archive_name": archive_name,
                    "dump_file": dump_name or None,
                    "size_bytes": len(archive_bytes),
                    "created_at": now.isoformat(),
                }
            )
            new_pointer["history"] = history[-40:]
            pointer_bytes = json.dumps(new_pointer, ensure_ascii=False, indent=2).encode("utf-8")
            self._local_state_path().write_bytes(pointer_bytes)

            # Mirror to Cloudflare R2 & enforce <8GB retention cap
            r2_synced = False
            dump_r2_synced = False
            r2_error = ""
            if r2_client.is_configured:
                try:
                    await r2_client.put_bytes(
                        f"backups/{archive_name}", archive_bytes, "application/gzip"
                    )
                    if dump_bytes:
                        await r2_client.put_bytes(
                            f"backups/dumps/{dump_name}",
                            dump_bytes,
                            "application/octet-stream",
                        )
                        await r2_client.put_bytes(
                            "backups/dumps/latest.dump",
                            dump_bytes,
                            "application/octet-stream",
                        )
                        dump_r2_synced = True
                    await r2_client.put_bytes(
                        "backups/latest_pointer.json", pointer_bytes, "application/json"
                    )
                    await self._prune_retention(new_pointer)
                    r2_synced = True
                except Exception as exc:
                    r2_error = str(exc)[:220]

            result = {
                "mode": actual_mode,
                "cycle_id": cycle_id,
                "archive_name": archive_name,
                "dump_file": dump_name or None,
                "dump_size_kb": round(len(dump_bytes) / 1024, 2) if dump_bytes else 0,
                "dump_r2_synced": dump_r2_synced,
                "size_bytes": len(archive_bytes),
                "size_kb": round(len(archive_bytes) / 1024, 2),
                "files_packed": len(files_to_pack),
                "row_counts": manifest["row_counts"],
                "r2_synced": r2_synced,
                "r2_bucket": settings.r2_bucket_name if r2_client.is_configured else "",
                "r2_error": r2_error,
                "created_at": now.isoformat(),
            }
            self.last_backup_info = result
            self._emit("backup_completed", result)
            return result

    async def _prune_retention(self, pointer: Dict[str, Any]) -> None:
        """Keeps last N full cycles locally & on Cloudflare R2, strictly capping R2 under R2_MAX_TOTAL_SIZE_GB."""
        objs = await r2_client.list_objects(prefix="backups/")
        archives = [o for o in objs if o["key"].endswith(".tar.gz")]

        # Identify distinct cycles sorted oldest -> newest
        cycles: List[str] = []
        for a in archives:
            name = a["key"].split("/")[-1]
            parts = name.replace(".tar.gz", "").split("_")
            if len(parts) >= 3:
                cid = f"{parts[1]}_{parts[2]}"
                if cid not in cycles:
                    cycles.append(cid)

        keep_cycles = set(cycles[-settings.backup_retention_full_cycles :])
        active_cid = pointer.get("active_full", {}).get("cycle_id")
        if active_cid:
            keep_cycles.add(active_cid)

        # Delete archives belonging to expired cycles (both R2 and local VM disk)
        remaining: List[Dict[str, Any]] = []
        for a in archives:
            name = a["key"].split("/")[-1]
            if not any(cid in name for cid in keep_cycles):
                await r2_client.delete_object(a["key"])
                local_fp = settings.backup_local_dir / name
                if local_fp.exists():
                    local_fp.unlink(missing_ok=True)
            else:
                remaining.append(a)

        # Keep the newest 14 timestamped .dump files (plus latest.dump) on R2 & locally
        dumps = [
            o for o in objs if o["key"].startswith("backups/dumps/") and o["key"].endswith(".dump")
            and not o["key"].endswith("/latest.dump")
        ]
        if len(dumps) > 14:
            for old_dump in dumps[:-14]:
                await r2_client.delete_object(old_dump["key"])
                local_dump = settings.backup_local_dir / "dumps" / old_dump["key"].split("/")[-1]
                if local_dump.exists():
                    local_dump.unlink(missing_ok=True)

        # Hard ceiling guard (< 8 GB default) so Cloudflare R2 never exceeds 10 GB Free Tier
        max_bytes = int(settings.r2_max_total_size_gb * (1024**3))
        total_bytes = sum(x["size"] for x in remaining)
        active_keys = {
            pointer.get("active_full", {}).get("r2_key"),
            (pointer.get("latest_diff") or {}).get("r2_key"),
        }
        for old in remaining:
            if total_bytes <= max_bytes:
                break
            if old["key"] not in active_keys:
                await r2_client.delete_object(old["key"])
                total_bytes -= old["size"]

    async def restore_latest(self, source: str = "r2") -> Dict[str, Any]:
        """
        One-command disaster recovery:
        1. Fetches latest_pointer.json (from Cloudflare R2 or local VM disk)
        2. Applies the active FULL base archive (DB + /shared + 12 agent workspaces)
        3. Overlays the latest 6-hour DIFFERENTIAL archive on top!
        """
        async with self._lock:
            ensure_habitat_directories()
            if source == "r2":
                ptr_raw = await r2_client.get_bytes("backups/latest_pointer.json")
                pointer = json.loads(ptr_raw.decode("utf-8"))
            else:
                pointer = self.get_local_pointer()
                if not pointer:
                    raise RuntimeError("No local latest_pointer.json found in BACKUP_LOCAL_DIR")

            active_full = pointer.get("active_full")
            if not active_full:
                raise RuntimeError("Backup pointer has no active_full snapshot")

            # Step 1: Restore FULL base archive
            full_bytes = await self._load_archive_bytes(source, active_full["archive_name"])
            full_manifest = await self._unpack_and_restore_archive(full_bytes, clear_first=True)

            # Step 2: Overlay latest DIFFERENTIAL archive if one exists for the same cycle
            latest_diff = pointer.get("latest_diff")
            diff_applied = None
            if latest_diff and latest_diff.get("cycle_id") == active_full["cycle_id"]:
                diff_bytes = await self._load_archive_bytes(source, latest_diff["archive_name"])
                diff_manifest = await self._unpack_and_restore_archive(diff_bytes, clear_first=False)
                diff_applied = diff_manifest["archive_name"]

            return {
                "restored_from": source,
                "full_restored": full_manifest["archive_name"],
                "diff_overlaid": diff_applied,
                "restored_at": _utc_now().isoformat(),
            }

    async def _load_archive_bytes(self, source: str, archive_name: str) -> bytes:
        if source == "r2":
            return await r2_client.get_bytes(f"backups/{archive_name}")
        fp = settings.backup_local_dir / archive_name
        if not fp.exists():
            raise FileNotFoundError(f"Local backup archive missing: {fp}")
        return fp.read_bytes()

    async def _unpack_and_restore_archive(
        self, archive_bytes: bytes, clear_first: bool
    ) -> Dict[str, Any]:
        root = settings.habitat_storage_root
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
            manifest = json.loads(tar.extractfile("manifest.json").read().decode("utf-8"))
            db_payload = json.loads(tar.extractfile("db_state.json").read().decode("utf-8"))

            await _apply_db_payload(db_payload, clear_first=clear_first)

            for member in tar.getmembers():
                if not member.isfile() or not member.name.startswith("files/"):
                    continue
                rel = member.name[len("files/") :]
                # Prevent path traversal
                dest = (root / rel).resolve()
                if not str(dest).startswith(str(root.resolve())):
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tar.extractfile(member)
                if extracted:
                    dest.write_bytes(extracted.read())

            for del_rel in manifest.get("deleted_files", []):
                target = (root / del_rel).resolve()
                if str(target).startswith(str(root.resolve())) and target.exists():
                    target.unlink(missing_ok=True)

        return manifest

    async def get_status(self) -> Dict[str, Any]:
        pointer = self.get_local_pointer()
        r2_objects = []
        r2_total_bytes = 0
        if r2_client.is_configured:
            try:
                r2_objects = await r2_client.list_objects(prefix="backups/")
                r2_total_bytes = sum(o["size"] for o in r2_objects)
            except Exception:
                pass

        return {
            "enabled": settings.backup_enabled,
            "diff_interval_hours": settings.backup_diff_interval_hours,
            "full_day_of_week": settings.backup_full_day_of_week,
            "r2_configured": r2_client.is_configured,
            "r2_bucket": settings.r2_bucket_name,
            "r2_object_count": len(r2_objects),
            "r2_used_mb": round(r2_total_bytes / (1024 * 1024), 2),
            "r2_cap_gb": settings.r2_max_total_size_gb,
            "active_full": pointer.get("active_full") if pointer else None,
            "latest_diff": pointer.get("latest_diff") if pointer else None,
            "recent_history": (pointer.get("history", [])[-8:] if pointer else []),
        }


backup_manager = DifferentialBackupManager()
