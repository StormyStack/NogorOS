from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from nogoros.config import settings
from nogoros.db.pool import emit_wiretap_event, get_db_backend, get_pool, init_pg_pool
from nogoros.personas import (
    AGENTS,
    SEED_AGENTS,
    AgentPersona,
    get_agent,
    make_dm_channel_id,
    make_pair_key,
    reset_runtime_agents_to_seed,
    sync_runtime_agents,
    upsert_runtime_agent,
)

_JSON_COLS = (
    "participants",
    "witnesses",
    "parent_ids",
    "long_term_goals",
    "actor_ids",
    "metadata",
    "initiative_highlights",
    "social_highlights",
    "os_activity_highlights",
)


def _now_iso() -> str:
    return settings.now_local().isoformat()


def _serialize_row(record: Any) -> Dict[str, Any]:
    d = dict(record)
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            if v.tzinfo is None:
                v = v.replace(tzinfo=timezone.utc)
            d[k] = v.astimezone(settings.local_tz).isoformat()
        elif k in _JSON_COLS and isinstance(v, str):
            try:
                d[k] = json.loads(v)
            except Exception:
                pass
    return d


def _row_to_persona(row: Dict[str, Any]) -> AgentPersona:
    return AgentPersona(
        id=row["id"],
        name=row["name"],
        gender=row["gender"],
        age=int(row["age"]),
        is_teen=bool(row.get("is_teen", False)),
        avatar=row.get("avatar", "🤖"),
        color=row.get("color", "#38bdf8"),
        os=row.get("os", "linux"),
        os_label=row.get("os_label", "Ubuntu 24.04 LTS (root)"),
        storage_quota_gb=int(row.get("storage_quota_gb", settings.agent_storage_quota_gb)),
        iq_tier=row.get("iq_tier", "Autonomous Mind"),
        smartness_score=float(row.get("smartness_score", 8.5)),
        archetype=row.get("archetype", ""),
        partner_id=row.get("partner_id"),
        personality=row.get("personality", ""),
        cognitive_profile=row.get("cognitive_profile", ""),
        generation=int(row.get("generation", 1)),
        parent_ids=list(row.get("parent_ids") or []),
        marital_status=row.get("marital_status", "single"),
        long_term_goals=list(row.get("long_term_goals") or []),
        scratchpad=row.get("scratchpad", ""),
    )


def _to_vector_literal(vec: Optional[List[float]]) -> Optional[str]:
    if not vec or len(vec) != 768:
        return None
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def _cosine_sim(a: Optional[List[float]], b: Optional[List[float]]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb or 1.0)


def _initial_relationship_seed(a: AgentPersona, b: AgentPersona) -> Tuple[int, int, int, str, str]:
    """Returns (affinity, trust, romance, status, vibe)."""
    pair = {a.id, b.id}
    if pair == {"shuvo", "jannat"}:
        return 85, 90, 0, "close_friend", "Pre-existing AI Agent Buddies (Security & CTF Partners)"
    return 25, 30, 0, "stranger", "Stranger (Never Met)"


class _MemoryMirror:
    def __init__(self) -> None:
        self.agents: Dict[str, Dict[str, Any]] = {}
        self.channels: Dict[str, Dict[str, Any]] = {}
        self.messages: List[Dict[str, Any]] = []
        self.os_logs: List[Dict[str, Any]] = []
        self.memories: List[Dict[str, Any]] = []
        self.relationships: Dict[str, Dict[str, Any]] = {}
        self.life_events: List[Dict[str, Any]] = []
        self.shared_file_events: List[Dict[str, Any]] = []
        self.knowledge_facts: List[Dict[str, Any]] = []
        self.agent_tools: Dict[str, Dict[str, Any]] = {}
        self.relationship_memories: List[Dict[str, Any]] = []
        self.hamza_reports: List[Dict[str, Any]] = []
        self.hamza_chats: List[Dict[str, Any]] = []
        self.seq = {"msg": 1, "os": 1, "mem": 1, "evt": 1, "sh": 1, "fact": 1, "rmem": 1, "rep": 1, "chat": 1}

    def clear_all(self) -> None:
        self.agents.clear()
        self.channels.clear()
        self.messages.clear()
        self.os_logs.clear()
        self.memories.clear()
        self.relationships.clear()
        self.life_events.clear()
        self.shared_file_events.clear()
        self.knowledge_facts.clear()
        self.agent_tools.clear()
        self.relationship_memories.clear()
        self.hamza_reports.clear()
        self.hamza_chats.clear()
        self.seq = {"msg": 1, "os": 1, "mem": 1, "evt": 1, "sh": 1, "fact": 1, "rmem": 1, "rep": 1, "chat": 1}


_mem = _MemoryMirror()


async def reset_repository_state() -> dict:
    """Wipes all database tables (or memory mirror) and re-seeds a clean Day-0 slate."""
    _mem.clear_all()
    reset_runtime_agents_to_seed()

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            await conn.execute(
                """
                TRUNCATE hamza_chats, hamza_reports, mail_accounts, shared_file_events, life_events,
                         relationship_memories, agent_tools, knowledge_facts,
                         agent_memories, messages, os_command_logs, relationships,
                         channels, agents, settings
                RESTART IDENTITY CASCADE
                """
            )
    return await initialize_repository()


async def initialize_repository() -> dict:
    info = await init_pg_pool()

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            # Seed founding agents only if registry is empty (preserving next-gen children on restart)
            existing_count = int(await conn.fetchval("SELECT COUNT(*)::int FROM agents") or 0)
            if existing_count == 0:
                for a in SEED_AGENTS:
                    await _insert_agent_pg(conn, a)
            else:
                # Ensure founding agents use their unique /static/avatars/<id>.svg portraits
                # and sync updated role definitions for diya, durjoy, and masfi even when rows exist.
                sync_persona_ids = {"diya", "durjoy", "masfi"}
                for a in SEED_AGENTS:
                    await conn.execute(
                        """
                        UPDATE agents
                        SET storage_quota_gb = $2,
                            avatar = CASE
                              WHEN avatar IS NULL OR avatar NOT LIKE '/static/avatars/%' THEN $3
                              ELSE avatar
                            END,
                            updated_at = NOW()
                        WHERE id = $1 AND (storage_quota_gb <> $2 OR avatar IS NULL OR avatar NOT LIKE '/static/avatars/%')
                        """,
                        a.id,
                        int(settings.agent_storage_quota_gb),
                        a.avatar,
                    )
                    if a.id in sync_persona_ids:
                        await conn.execute(
                            """
                            UPDATE agents
                            SET archetype = $2,
                                iq_tier = $3,
                                smartness_score = $4,
                                personality = $5,
                                cognitive_profile = $6,
                                updated_at = NOW()
                            WHERE id = $1
                            """,
                            a.id,
                            a.archetype,
                            a.iq_tier,
                            float(a.smartness_score),
                            a.personality,
                            a.cognitive_profile,
                        )

            rows = await conn.fetch("SELECT * FROM agents ORDER BY generation ASC, created_at ASC, id ASC")
            personas = [_row_to_persona(_serialize_row(r)) for r in rows]
            sync_runtime_agents(personas)
            all_ids = [a.id for a in AGENTS]

            await conn.execute(
                """
                INSERT INTO channels (id, type, name, participants, last_activity_at, message_count)
                VALUES ('commons', 'group', '#commons (Public)', $1::jsonb, NOW(), 0)
                ON CONFLICT (id) DO UPDATE SET participants = $1::jsonb
                """,
                json.dumps(all_ids),
            )
            for idx, a in enumerate(AGENTS):
                for b in AGENTS[idx + 1 :]:
                    key = make_pair_key(a.id, b.id)
                    first_id, second_id = sorted((a.id, b.id))
                    affinity, trust, romance, status, vibe = _initial_relationship_seed(a, b)
                    await conn.execute(
                        """
                        INSERT INTO relationships (pair_key, agent_a, agent_b, affinity, trust, romance, status, vibe)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                        ON CONFLICT (pair_key) DO NOTHING
                        """,
                        key,
                        first_id,
                        second_id,
                        affinity,
                        trust,
                        romance,
                        status,
                        vibe,
                    )
        await get_or_create_dm_channel("shuvo", "jannat")
    else:
        if not _mem.agents:
            for a in SEED_AGENTS:
                d = a.to_dict()
                d["created_at"] = _now_iso()
                d["updated_at"] = _now_iso()
                _mem.agents[a.id] = d
        else:
            sync_persona_ids = {"diya", "durjoy", "masfi"}
            for a in SEED_AGENTS:
                if a.id in _mem.agents:
                    _mem.agents[a.id]["storage_quota_gb"] = int(settings.agent_storage_quota_gb)
                if a.id in sync_persona_ids and a.id in _mem.agents:
                    _mem.agents[a.id].update(
                        {
                            "archetype": a.archetype,
                            "iq_tier": a.iq_tier,
                            "smartness_score": float(a.smartness_score),
                            "personality": a.personality,
                            "cognitive_profile": a.cognitive_profile,
                            "updated_at": _now_iso(),
                        }
                    )
        personas = [_row_to_persona(r) for r in _mem.agents.values()]
        sync_runtime_agents(personas)
        all_ids = [a.id for a in AGENTS]

        if "commons" not in _mem.channels:
            _mem.channels["commons"] = {
                "id": "commons",
                "type": "group",
                "name": "#commons (Public)",
                "participants": all_ids,
                "last_activity_at": _now_iso(),
                "message_count": 0,
            }
        else:
            _mem.channels["commons"]["participants"] = all_ids

        for idx, a in enumerate(AGENTS):
            for b in AGENTS[idx + 1 :]:
                key = make_pair_key(a.id, b.id)
                if key not in _mem.relationships:
                    first_id, second_id = sorted((a.id, b.id))
                    affinity, trust, romance, status, vibe = _initial_relationship_seed(a, b)
                    _mem.relationships[key] = {
                        "pair_key": key,
                        "agent_a": first_id,
                        "agent_b": second_id,
                        "affinity": affinity,
                        "trust": trust,
                        "romance": romance,
                        "status": status,
                        "vibe": vibe,
                        "last_interaction_note": "",
                        "dm_count": 0,
                        "updated_at": _now_iso(),
                    }
        await get_or_create_dm_channel("shuvo", "jannat")

    return info


async def _insert_agent_pg(conn: Any, agent: AgentPersona) -> Dict[str, Any]:
    row = await conn.fetchrow(
        """
        INSERT INTO agents
        (id, name, gender, age, is_teen, generation, avatar, color, os, os_label,
         storage_quota_gb, iq_tier, smartness_score, archetype, partner_id, parent_ids,
         marital_status, personality, cognitive_profile, long_term_goals, scratchpad)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16::jsonb,$17,$18,$19,$20::jsonb,$21)
        ON CONFLICT (id) DO NOTHING
        RETURNING *
        """,
        agent.id,
        agent.name,
        agent.gender,
        int(agent.age),
        bool(agent.is_teen),
        int(agent.generation),
        agent.avatar,
        agent.color,
        agent.os,
        agent.os_label,
        int(agent.storage_quota_gb),
        agent.iq_tier,
        float(agent.smartness_score),
        agent.archetype,
        agent.partner_id,
        json.dumps(agent.parent_ids),
        agent.marital_status,
        agent.personality,
        agent.cognitive_profile,
        json.dumps(agent.long_term_goals),
        agent.scratchpad,
    )
    return _serialize_row(row) if row else agent.to_dict()


async def register_agent(agent: AgentPersona) -> Dict[str, Any]:
    """Persists a newly spawned next-generation agent into the DB registry and joins #commons."""
    upsert_runtime_agent(agent)
    all_ids = [a.id for a in AGENTS]

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            saved = await _insert_agent_pg(conn, agent)
            await conn.execute(
                "UPDATE channels SET participants = $1::jsonb WHERE id = 'commons'",
                json.dumps(all_ids),
            )
            for peer in AGENTS:
                if peer.id == agent.id:
                    continue
                is_parent = peer.id in agent.parent_ids
                is_sibling = bool(agent.parent_ids) and bool(set(peer.parent_ids) & set(agent.parent_ids))
                if is_parent:
                    aff, tr, rom, st, vibe = 92, 95, 0, "parent_child", f"Family (Parent ↔ Child)"
                elif is_sibling:
                    aff, tr, rom, st, vibe = 78, 80, 0, "sibling", "Siblings"
                else:
                    aff, tr, rom, st, vibe = 40, 45, 0, "acquaintance", "Colony Newborn"
                key = make_pair_key(agent.id, peer.id)
                first_id, second_id = sorted((agent.id, peer.id))
                await conn.execute(
                    """
                    INSERT INTO relationships (pair_key, agent_a, agent_b, affinity, trust, romance, status, vibe)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                    ON CONFLICT (pair_key) DO NOTHING
                    """,
                    key, first_id, second_id, aff, tr, rom, st, vibe,
                )
        return saved

    d = agent.to_dict()
    d["created_at"] = _now_iso()
    d["updated_at"] = _now_iso()
    _mem.agents[agent.id] = d
    if "commons" in _mem.channels:
        _mem.channels["commons"]["participants"] = all_ids
    for peer in AGENTS:
        if peer.id == agent.id:
            continue
        is_parent = peer.id in agent.parent_ids
        is_sibling = bool(agent.parent_ids) and bool(set(peer.parent_ids) & set(agent.parent_ids))
        if is_parent:
            aff, tr, rom, st, vibe = 92, 95, 0, "parent_child", "Family (Parent ↔ Child)"
        elif is_sibling:
            aff, tr, rom, st, vibe = 78, 80, 0, "sibling", "Siblings"
        else:
            aff, tr, rom, st, vibe = 40, 45, 0, "acquaintance", "Colony Newborn"
        key = make_pair_key(agent.id, peer.id)
        first_id, second_id = sorted((agent.id, peer.id))
        _mem.relationships[key] = {
            "pair_key": key,
            "agent_a": first_id,
            "agent_b": second_id,
            "affinity": aff,
            "trust": tr,
            "romance": rom,
            "status": st,
            "vibe": vibe,
            "last_interaction_note": "",
            "dm_count": 0,
            "updated_at": _now_iso(),
        }
    return d


async def update_agent_cognition(
    agent_id: str,
    *,
    long_term_goals: Optional[List[str]] = None,
    scratchpad: Optional[str] = None,
    partner_id: Optional[str] = None,
    marital_status: Optional[str] = None,
) -> Optional[AgentPersona]:
    agent = get_agent(agent_id)
    if agent is None:
        return None
    if long_term_goals is not None:
        agent.long_term_goals = [str(g).strip()[:200] for g in long_term_goals if str(g).strip()][:8]
    if scratchpad is not None:
        agent.scratchpad = str(scratchpad).strip()[:1200]
    if partner_id is not None:
        agent.partner_id = partner_id or None
    if marital_status is not None and marital_status in ("single", "dating", "engaged", "married"):
        agent.marital_status = marital_status
    upsert_runtime_agent(agent)

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        await pool.execute(
            """
            UPDATE agents
            SET long_term_goals = $2::jsonb,
                scratchpad = $3,
                partner_id = $4,
                marital_status = $5,
                updated_at = NOW()
            WHERE id = $1
            """,
            agent.id,
            json.dumps(agent.long_term_goals),
            agent.scratchpad,
            agent.partner_id,
            agent.marital_status,
        )
    else:
        if agent.id in _mem.agents:
            _mem.agents[agent.id]["long_term_goals"] = list(agent.long_term_goals)
            _mem.agents[agent.id]["scratchpad"] = agent.scratchpad
            _mem.agents[agent.id]["partner_id"] = agent.partner_id
            _mem.agents[agent.id]["marital_status"] = agent.marital_status
            _mem.agents[agent.id]["updated_at"] = _now_iso()
    return agent


async def list_all_agents() -> List[Dict[str, Any]]:
    return [a.to_dict() for a in AGENTS]


async def get_or_create_dm_channel(id_a: str, id_b: str) -> Dict[str, Any]:
    a, b = sorted((id_a, id_b))
    channel_id = make_dm_channel_id(a, b)
    ag_a = get_agent(a)
    ag_b = get_agent(b)
    is_couple = bool(ag_a and ag_b and ag_a.partner_id == b and ag_b.partner_id == a)
    sep = "❤️" if is_couple else "↔"
    name = f"{ag_a.name if ag_a else a} {sep} {ag_b.name if ag_b else b}"
    participants = [a, b]

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO channels (id, type, name, participants, last_activity_at, message_count)
                VALUES ($1, 'dm', $2, $3::jsonb, NOW(), 0)
                ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name
                """,
                channel_id,
                name,
                json.dumps(participants),
            )
            row = await conn.fetchrow("SELECT * FROM channels WHERE id = $1", channel_id)
            return _serialize_row(row)

    if channel_id not in _mem.channels:
        _mem.channels[channel_id] = {
            "id": channel_id,
            "type": "dm",
            "name": name,
            "participants": participants,
            "last_activity_at": _now_iso(),
            "message_count": 0,
        }
    else:
        _mem.channels[channel_id]["name"] = name
    return _mem.channels[channel_id]


async def list_channels() -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT * FROM channels
            ORDER BY CASE WHEN id = 'commons' THEN 0 ELSE 1 END, last_activity_at DESC
            """
        )
        return [_serialize_row(r) for r in rows]

    items = list(_mem.channels.values())
    commons = [c for c in items if c["id"] == "commons"]
    others = sorted(
        [c for c in items if c["id"] != "commons"],
        key=lambda c: c["last_activity_at"],
        reverse=True,
    )
    return [*commons, *others]


async def insert_os_command_log(
    *,
    agent_id: str,
    agent_name: str,
    os_type: str,
    purpose: str,
    command: str,
    exit_code: int,
    stdout_snippet: str,
    stderr_snippet: str,
    storage_used_bytes: int,
    step_number: int = 1,
) -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO os_command_logs
            (agent_id, agent_name, os_type, purpose, command, exit_code,
             stdout_snippet, stderr_snippet, storage_used_bytes, step_number)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
            RETURNING *
            """,
            agent_id,
            agent_name,
            os_type,
            purpose,
            command,
            exit_code,
            stdout_snippet,
            stderr_snippet,
            storage_used_bytes,
            int(step_number),
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["os"],
        "agent_id": agent_id,
        "agent_name": agent_name,
        "os_type": os_type,
        "purpose": purpose,
        "command": command,
        "exit_code": exit_code,
        "stdout_snippet": stdout_snippet,
        "stderr_snippet": stderr_snippet,
        "storage_used_bytes": storage_used_bytes,
        "step_number": int(step_number),
        "created_at": _now_iso(),
    }
    _mem.seq["os"] += 1
    _mem.os_logs.append(entry)
    emit_wiretap_event(
        {
            "event": "os_command",
            "os_log_id": entry["id"],
            "agent_id": agent_id,
            "os_type": os_type,
        }
    )
    return entry


async def get_recent_os_logs(
    agent_id: Optional[str] = None, limit: int = 35
) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        if agent_id:
            rows = await pool.fetch(
                "SELECT * FROM os_command_logs WHERE agent_id = $1 ORDER BY id DESC LIMIT $2",
                agent_id,
                limit,
            )
        else:
            rows = await pool.fetch(
                "SELECT * FROM os_command_logs ORDER BY id DESC LIMIT $1", limit
            )
        return [_serialize_row(r) for r in rows]

    logs = _mem.os_logs
    if agent_id:
        logs = [x for x in logs if x["agent_id"] == agent_id]
    return list(reversed(logs[-limit:]))


async def insert_message(
    *,
    channel_id: str,
    sender_id: str,
    sender_name: str,
    content: str,
    reasoning: str = "",
    plan_note: str = "",
    subtext: str = "",
    provider_used: str = "gemini",
    model_used: str = "",
    os_action_id: Optional[int] = None,
    is_event: bool = False,
) -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO messages
                (channel_id, sender_id, sender_name, content, reasoning, plan_note,
                 subtext, provider_used, model_used, os_action_id, is_event)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                RETURNING *
                """,
                channel_id,
                sender_id,
                sender_name,
                content,
                reasoning,
                plan_note,
                subtext,
                provider_used,
                model_used,
                os_action_id,
                is_event,
            )
            await conn.execute(
                """
                UPDATE channels
                SET last_activity_at = NOW(), message_count = message_count + 1
                WHERE id = $1
                """,
                channel_id,
            )
            return _serialize_row(row)

    entry = {
        "id": _mem.seq["msg"],
        "channel_id": channel_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "content": content,
        "reasoning": reasoning,
        "plan_note": plan_note,
        "subtext": subtext,
        "provider_used": provider_used,
        "model_used": model_used,
        "os_action_id": os_action_id,
        "is_event": is_event,
        "created_at": _now_iso(),
    }
    _mem.seq["msg"] += 1
    _mem.messages.append(entry)
    if channel_id in _mem.channels:
        _mem.channels[channel_id]["last_activity_at"] = entry["created_at"]
        _mem.channels[channel_id]["message_count"] += 1

    emit_wiretap_event(
        {
            "event": "message",
            "message_id": entry["id"],
            "channel_id": channel_id,
            "sender_id": sender_id,
            "is_event": is_event,
        }
    )
    return entry


async def get_channel_messages(
    channel_id: str, limit: int = 50
) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT * FROM (
              SELECT * FROM messages WHERE channel_id = $1 ORDER BY id DESC LIMIT $2
            ) sub ORDER BY id ASC
            """,
            channel_id,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    return [m for m in _mem.messages if m["channel_id"] == channel_id][-limit:]


async def get_recent_global_messages(limit: int = 25) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT * FROM (
              SELECT * FROM messages ORDER BY id DESC LIMIT $1
            ) sub ORDER BY id ASC
            """,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    return _mem.messages[-limit:]


async def get_counts() -> Dict[str, int]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        m = await pool.fetchval("SELECT COUNT(*)::int FROM messages")
        o = await pool.fetchval("SELECT COUNT(*)::int FROM os_command_logs")
        a = await pool.fetchval("SELECT COUNT(*)::int FROM agents")
        e = await pool.fetchval("SELECT COUNT(*)::int FROM life_events")
        s = await pool.fetchval("SELECT COUNT(*)::int FROM shared_file_events")
        return {
            "messages": int(m or 0),
            "os_actions": int(o or 0),
            "agents": int(a or len(AGENTS)),
            "life_events": int(e or 0),
            "shared_events": int(s or 0),
        }

    return {
        "messages": len(_mem.messages),
        "os_actions": len(_mem.os_logs),
        "agents": len(AGENTS),
        "life_events": len(_mem.life_events),
        "shared_events": len(_mem.shared_file_events),
    }


async def insert_agent_memory(
    *,
    source_message_id: Optional[int],
    summary_text: str,
    witnesses: List[str],
    embedding: Optional[List[float]],
    importance: int = 6,
    memory_kind: str = "episodic",
) -> Optional[Dict[str, Any]]:
    if not summary_text.strip():
        return None

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        vec_lit = _to_vector_literal(embedding)
        row = await pool.fetchrow(
            """
            INSERT INTO agent_memories
              (source_message_id, summary_text, witnesses, embedding, importance, memory_kind)
            VALUES ($1, $2, $3::jsonb, $4::vector, $5, $6)
            RETURNING id, summary_text, witnesses, importance, memory_kind, created_at
            """,
            source_message_id,
            summary_text.strip(),
            json.dumps(sorted(set(witnesses))),
            vec_lit,
            importance,
            memory_kind,
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["mem"],
        "source_message_id": source_message_id,
        "summary_text": summary_text.strip(),
        "witnesses": sorted(set(witnesses)),
        "embedding": embedding,
        "importance": importance,
        "memory_kind": memory_kind,
        "created_at": _now_iso(),
    }
    _mem.seq["mem"] += 1
    _mem.memories.append(entry)
    return entry


async def recall_agent_memories(
    agent_id: str, query_embedding: Optional[List[float]], limit: int = 6
) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        vec_lit = _to_vector_literal(query_embedding)
        if vec_lit:
            rows = await pool.fetch(
                """
                SELECT summary_text, importance, memory_kind, created_at,
                       (1 - (embedding <=> $2::vector)) AS similarity
                FROM agent_memories
                WHERE witnesses ? $1 AND embedding IS NOT NULL
                ORDER BY (embedding <=> $2::vector) - (importance * 0.015)
                LIMIT $3
                """,
                agent_id,
                vec_lit,
                limit,
            )
            if rows:
                return [_serialize_row(r) for r in rows]

        rows = await pool.fetch(
            """
            SELECT summary_text, importance, memory_kind, created_at
            FROM agent_memories
            WHERE witnesses ? $1
            ORDER BY importance DESC, id DESC
            LIMIT $2
            """,
            agent_id,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    eligible = [m for m in _mem.memories if agent_id in m["witnesses"]]
    if query_embedding and any(m.get("embedding") for m in eligible):
        scored = [
            {
                **m,
                "similarity": _cosine_sim(m.get("embedding"), query_embedding)
                + (m.get("importance", 5) * 0.015),
            }
            for m in eligible
        ]
        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return scored[:limit]
    return list(reversed(eligible[-limit:]))


_VALID_REL_STATUSES = {
    "stranger", "acquaintance", "friend", "close_friend",
    "rival", "collaborator", "dating", "engaged", "married",
    "parent_child", "sibling",
}


async def update_relationship_edge(
    *,
    agent_a: str,
    agent_b: str,
    delta: int = 0,
    trust_delta: int = 0,
    romance_delta: int = 0,
    status: str = "",
    new_vibe: str = "",
    note: str = "",
    is_dm: bool = False,
) -> Optional[Dict[str, Any]]:
    if not agent_a or not agent_b or agent_a == agent_b:
        return None
    key = make_pair_key(agent_a, agent_b)
    first, second = sorted((agent_a, agent_b))
    clean_status = status.strip().lower() if status else ""
    if clean_status not in _VALID_REL_STATUSES:
        clean_status = ""

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO relationships
              (pair_key, agent_a, agent_b, affinity, trust, romance, status, vibe, last_interaction_note, dm_count)
            VALUES (
              $1, $2, $3,
              GREATEST(1, LEAST(100, 30 + $4)),
              GREATEST(1, LEAST(100, 30 + $5)),
              GREATEST(0, LEAST(100, $6)),
              COALESCE(NULLIF($7,''), 'acquaintance'),
              COALESCE(NULLIF($8,''), 'Acquaintance'),
              $9,
              CASE WHEN $10 THEN 1 ELSE 0 END
            )
            ON CONFLICT (pair_key) DO UPDATE SET
              affinity = GREATEST(1, LEAST(100, relationships.affinity + $4)),
              trust = GREATEST(1, LEAST(100, relationships.trust + $5)),
              romance = GREATEST(0, LEAST(100, relationships.romance + $6)),
              status = CASE WHEN $7 <> '' THEN $7 ELSE relationships.status END,
              vibe = CASE WHEN $8 <> '' THEN $8 ELSE relationships.vibe END,
              last_interaction_note = CASE WHEN $9 <> '' THEN $9 ELSE relationships.last_interaction_note END,
              dm_count = relationships.dm_count + CASE WHEN $10 THEN 1 ELSE 0 END,
              updated_at = NOW()
            RETURNING *
            """,
            key,
            first,
            second,
            int(delta),
            int(trust_delta),
            int(romance_delta),
            clean_status,
            new_vibe,
            note,
            is_dm,
        )
        return _serialize_row(row)

    cur = _mem.relationships.get(
        key,
        {
            "pair_key": key,
            "agent_a": first,
            "agent_b": second,
            "affinity": 30,
            "trust": 30,
            "romance": 0,
            "status": "acquaintance",
            "vibe": "Acquaintance",
            "last_interaction_note": "",
            "dm_count": 0,
        },
    )
    cur["affinity"] = max(1, min(100, int(cur["affinity"]) + int(delta)))
    cur["trust"] = max(1, min(100, int(cur.get("trust", 30)) + int(trust_delta)))
    cur["romance"] = max(0, min(100, int(cur.get("romance", 0)) + int(romance_delta)))
    if clean_status:
        cur["status"] = clean_status
    if new_vibe:
        cur["vibe"] = new_vibe
    if note:
        cur["last_interaction_note"] = note
    if is_dm:
        cur["dm_count"] += 1
    cur["updated_at"] = _now_iso()
    _mem.relationships[key] = cur
    return cur


async def get_relationships_for_agent(agent_id: str) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT * FROM relationships
            WHERE agent_a = $1 OR agent_b = $1
            ORDER BY affinity DESC, romance DESC
            """,
            agent_id,
        )
        return [_serialize_row(r) for r in rows]

    rels = [
        r
        for r in _mem.relationships.values()
        if r["agent_a"] == agent_id or r["agent_b"] == agent_id
    ]
    rels.sort(key=lambda r: (r["affinity"], r.get("romance", 0)), reverse=True)
    return rels


async def get_top_relationships(limit: int = 25) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM relationships ORDER BY affinity DESC, romance DESC, dm_count DESC LIMIT $1",
            limit,
        )
        return [_serialize_row(r) for r in rows]

    rels = list(_mem.relationships.values())
    rels.sort(key=lambda r: (r["affinity"], r.get("romance", 0), r["dm_count"]), reverse=True)
    return rels[:limit]


async def insert_life_event(
    *,
    event_type: str,
    actor_ids: List[str],
    title: str,
    description: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    meta = metadata or {}
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO life_events (event_type, actor_ids, title, description, metadata)
            VALUES ($1, $2::jsonb, $3, $4, $5::jsonb)
            RETURNING *
            """,
            event_type,
            json.dumps(actor_ids),
            title,
            description,
            json.dumps(meta),
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["evt"],
        "event_type": event_type,
        "actor_ids": list(actor_ids),
        "title": title,
        "description": description,
        "metadata": meta,
        "created_at": _now_iso(),
    }
    _mem.seq["evt"] += 1
    _mem.life_events.append(entry)
    return entry


async def get_recent_life_events(limit: int = 25) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM life_events ORDER BY id DESC LIMIT $1", limit
        )
        return [_serialize_row(r) for r in rows]

    return list(reversed(_mem.life_events[-limit:]))


async def insert_shared_file_event(
    *,
    action: str,
    file_path: str,
    author_id: str,
    author_name: str,
    size_bytes: int,
    sha256: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO shared_file_events
              (action, file_path, author_id, author_name, size_bytes, sha256, summary)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING *
            """,
            action,
            file_path,
            author_id,
            author_name,
            int(size_bytes),
            sha256,
            summary,
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["sh"],
        "action": action,
        "file_path": file_path,
        "author_id": author_id,
        "author_name": author_name,
        "size_bytes": int(size_bytes),
        "sha256": sha256,
        "summary": summary,
        "created_at": _now_iso(),
    }
    _mem.seq["sh"] += 1
    _mem.shared_file_events.append(entry)
    return entry


async def get_recent_shared_file_events(limit: int = 20) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM shared_file_events ORDER BY id DESC LIMIT $1", limit
        )
        return [_serialize_row(r) for r in rows]

    return list(reversed(_mem.shared_file_events[-limit:]))


async def insert_hamza_report(
    *,
    report_lang: str,
    headline: str,
    summary: str,
    initiative_highlights: List[Any],
    social_highlights: List[Any],
    os_activity_highlights: List[Any],
    messages_analyzed: int,
) -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO hamza_reports
            (report_lang, headline, summary, initiative_highlights, social_highlights,
             os_activity_highlights, messages_analyzed)
            VALUES ($1,$2,$3,$4::jsonb,$5::jsonb,$6::jsonb,$7)
            RETURNING *
            """,
            report_lang,
            headline,
            summary,
            json.dumps(initiative_highlights),
            json.dumps(social_highlights),
            json.dumps(os_activity_highlights),
            int(messages_analyzed),
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["rep"],
        "report_lang": report_lang,
        "headline": headline,
        "summary": summary,
        "initiative_highlights": initiative_highlights,
        "social_highlights": social_highlights,
        "os_activity_highlights": os_activity_highlights,
        "messages_analyzed": int(messages_analyzed),
        "created_at": _now_iso(),
    }
    _mem.seq["rep"] += 1
    _mem.hamza_reports.append(entry)
    return entry


async def get_hamza_reports(limit: int = 15) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM hamza_reports ORDER BY id DESC LIMIT $1", limit
        )
        return [_serialize_row(r) for r in rows]

    return list(reversed(_mem.hamza_reports[-limit:]))


async def insert_hamza_chat(role: str, content: str) -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            "INSERT INTO hamza_chats (role, content) VALUES ($1, $2) RETURNING *",
            role,
            content,
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["chat"],
        "role": role,
        "content": content,
        "created_at": _now_iso(),
    }
    _mem.seq["chat"] += 1
    _mem.hamza_chats.append(entry)
    return entry


async def get_hamza_chats(limit: int = 40) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT * FROM (
              SELECT * FROM hamza_chats ORDER BY id DESC LIMIT $1
            ) sub ORDER BY id ASC
            """,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    return _mem.hamza_chats[-limit:]


async def consolidate_and_decay_memories() -> Dict[str, int]:
    """Decays old low-importance memories and prunes faded noise."""
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent_memories
                SET decay_score = GREATEST(0.05, decay_score * CASE WHEN importance >= 8 THEN 0.98 ELSE 0.85 END),
                    consolidated = TRUE
                WHERE created_at < NOW() - INTERVAL '6 hours'
                """
            )
            deleted = await conn.fetchval(
                """
                WITH del AS (
                  DELETE FROM agent_memories
                  WHERE decay_score < 0.20 AND importance < 5 AND recall_count = 0
                  RETURNING id
                )
                SELECT COUNT(*)::int FROM del
                """
            )
            return {"pruned": int(deleted or 0)}

    before = len(_mem.memories)
    kept = []
    for m in _mem.memories:
        imp = int(m.get("importance", 5))
        decay = float(m.get("decay_score", 1.0)) * (0.98 if imp >= 8 else 0.85)
        m["decay_score"] = round(max(0.05, decay), 3)
        m["consolidated"] = True
        if not (m["decay_score"] < 0.20 and imp < 5 and int(m.get("recall_count", 0)) == 0):
            kept.append(m)
    _mem.memories = kept
    return {"pruned": before - len(kept)}


async def upsert_knowledge_fact(
    *,
    subject: str,
    predicate: str,
    obj: str,
    category: str = "general",
    status: str = "active",
    confidence: float = 0.9,
    source_agent_id: str = "colony",
    embedding: Optional[List[float]] = None,
) -> Optional[Dict[str, Any]]:
    s = (subject or "").strip()[:120]
    p = (predicate or "").strip()[:80]
    o = (obj or "").strip()[:240]
    if not (s and p and o):
        return None

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        vec_lit = _to_vector_literal(embedding)
        row = await pool.fetchrow(
            """
            INSERT INTO knowledge_facts
              (subject, predicate, object, category, status, confidence, source_agent_id, embedding)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8::vector)
            ON CONFLICT (subject, predicate, object) DO UPDATE SET
              status = EXCLUDED.status,
              confidence = GREATEST(knowledge_facts.confidence, EXCLUDED.confidence),
              source_agent_id = EXCLUDED.source_agent_id,
              embedding = COALESCE(EXCLUDED.embedding, knowledge_facts.embedding),
              updated_at = NOW()
            RETURNING id, subject, predicate, object, category, status, confidence, source_agent_id, created_at, updated_at
            """,
            s, p, o, category[:40], status[:30], float(confidence), source_agent_id, vec_lit,
        )
        return _serialize_row(row)

    for f in _mem.knowledge_facts:
        if f["subject"] == s and f["predicate"] == p and f["object"] == o:
            f["status"] = status
            f["confidence"] = max(float(f["confidence"]), float(confidence))
            f["updated_at"] = _now_iso()
            return f
    entry = {
        "id": _mem.seq["fact"],
        "subject": s,
        "predicate": p,
        "object": o,
        "category": category[:40],
        "status": status[:30],
        "confidence": float(confidence),
        "source_agent_id": source_agent_id,
        "embedding": embedding,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    _mem.seq["fact"] += 1
    _mem.knowledge_facts.append(entry)
    return entry


async def query_knowledge_facts(limit: int = 12) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT id, subject, predicate, object, category, status, confidence, source_agent_id, updated_at
            FROM knowledge_facts
            ORDER BY updated_at DESC, confidence DESC
            LIMIT $1
            """,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    return list(reversed(_mem.knowledge_facts[-limit:]))


async def upsert_agent_tool(
    *,
    tool_path: str,
    name: str,
    author_id: str,
    description: str = "",
    usage_example: str = "",
    schema_info: str = "",
    success: bool = True,
) -> Optional[Dict[str, Any]]:
    tp = (tool_path or "").strip()[:200]
    nm = (name or "").strip()[:80]
    if not tp or not nm:
        return None

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO agent_tools
              (tool_path, name, author_id, description, usage_example, schema_info,
               success_count, fail_count, verified, last_tested_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, CASE WHEN $7 THEN 1 ELSE 0 END, CASE WHEN $7 THEN 0 ELSE 1 END, $7, NOW(), NOW())
            ON CONFLICT (tool_path) DO UPDATE SET
              name = EXCLUDED.name,
              description = CASE WHEN EXCLUDED.description <> '' THEN EXCLUDED.description ELSE agent_tools.description END,
              usage_example = CASE WHEN EXCLUDED.usage_example <> '' THEN EXCLUDED.usage_example ELSE agent_tools.usage_example END,
              schema_info = CASE WHEN EXCLUDED.schema_info <> '' THEN EXCLUDED.schema_info ELSE agent_tools.schema_info END,
              success_count = agent_tools.success_count + CASE WHEN $7 THEN 1 ELSE 0 END,
              fail_count = agent_tools.fail_count + CASE WHEN $7 THEN 0 ELSE 1 END,
              verified = $7,
              last_tested_at = NOW(),
              updated_at = NOW()
            RETURNING *
            """,
            tp, nm, author_id, description[:300], usage_example[:240], schema_info[:240], bool(success),
        )
        return _serialize_row(row)

    cur = _mem.agent_tools.get(
        tp,
        {
            "tool_path": tp,
            "name": nm,
            "author_id": author_id,
            "description": description[:300],
            "usage_example": usage_example[:240],
            "schema_info": schema_info[:240],
            "success_count": 0,
            "fail_count": 0,
            "verified": bool(success),
        },
    )
    if description:
        cur["description"] = description[:300]
    if usage_example:
        cur["usage_example"] = usage_example[:240]
    if schema_info:
        cur["schema_info"] = schema_info[:240]
    cur["success_count"] += 1 if success else 0
    cur["fail_count"] += 0 if success else 1
    cur["verified"] = bool(success)
    cur["last_tested_at"] = _now_iso()
    cur["updated_at"] = _now_iso()
    _mem.agent_tools[tp] = cur
    return cur


async def list_agent_tools(limit: int = 12) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM agent_tools ORDER BY verified DESC, success_count DESC, updated_at DESC LIMIT $1",
            limit,
        )
        return [_serialize_row(r) for r in rows]

    tools = list(_mem.agent_tools.values())
    tools.sort(key=lambda t: (t["verified"], t["success_count"]), reverse=True)
    return tools[:limit]


async def insert_relationship_memory(
    *,
    actor_id: str,
    target_id: str,
    event_summary: str,
    emotion: str = "neutral",
    affinity_delta: int = 0,
    trust_delta: int = 0,
    romance_delta: int = 0,
) -> Optional[Dict[str, Any]]:
    if not actor_id or not target_id or not event_summary.strip():
        return None
    pk = make_pair_key(actor_id, target_id)
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO relationship_memories
              (pair_key, actor_id, target_id, event_summary, emotion, affinity_delta, trust_delta, romance_delta)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING *
            """,
            pk, actor_id, target_id, event_summary.strip()[:260], emotion[:30],
            int(affinity_delta), int(trust_delta), int(romance_delta),
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["rmem"],
        "pair_key": pk,
        "actor_id": actor_id,
        "target_id": target_id,
        "event_summary": event_summary.strip()[:260],
        "emotion": emotion[:30],
        "affinity_delta": int(affinity_delta),
        "trust_delta": int(trust_delta),
        "romance_delta": int(romance_delta),
        "created_at": _now_iso(),
    }
    _mem.seq["rmem"] += 1
    _mem.relationship_memories.append(entry)
    return entry


async def get_relationship_memories(agent_id: str, limit: int = 8) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT * FROM relationship_memories
            WHERE actor_id = $1 OR target_id = $1
            ORDER BY id DESC LIMIT $2
            """,
            agent_id,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    items = [
        m for m in _mem.relationship_memories
        if m["actor_id"] == agent_id or m["target_id"] == agent_id
    ]
    return list(reversed(items[-limit:]))
