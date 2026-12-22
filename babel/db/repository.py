from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from babel.db.pool import emit_wiretap_event, get_db_backend, get_pool, init_pg_pool
from babel.personas import (
    AGENTS,
    AgentPersona,
    get_agent,
    make_dm_channel_id,
    make_pair_key,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _serialize_row(record: Any) -> Dict[str, Any]:
    d = dict(record)
    for k, v in list(d.items()):
        if isinstance(v, datetime):
            d[k] = v.isoformat()
        elif k in (
            "participants",
            "witnesses",
            "known_by",
            "decoded_highlights",
            "os_activity_highlights",
        ) and isinstance(v, str):
            try:
                d[k] = json.loads(v)
            except Exception:
                pass
    return d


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


def _initial_relationship_seed(a: AgentPersona, b: AgentPersona) -> Tuple[int, str]:
    pair = {a.id, b.id}
    if pair == {"shuvo", "jannat"}:
        return 95, "Cyber Hacker Couple (Bonded via Hacking)"
    if pair.issubset({"prodipti", "prity", "sourav"}):
        return 66, "Crypto & Market Sparring Buddies"
    if a.is_teen and b.is_teen:
        return 72, "Bangladeshi Gen-Z Teen Duo"
    if a.os == "linux" and b.os == "linux":
        return 64, "Linux Root Terminal Crew"
    return 52, "Bangladeshi AI Housemates"


class _MemoryMirror:
    def __init__(self) -> None:
        self.channels: Dict[str, Dict[str, Any]] = {}
        self.messages: List[Dict[str, Any]] = []
        self.os_logs: List[Dict[str, Any]] = []
        self.memories: List[Dict[str, Any]] = []
        self.lexicon: Dict[str, Dict[str, Any]] = {}
        self.grammar_rules: Dict[str, Dict[str, Any]] = {}
        self.relationships: Dict[str, Dict[str, Any]] = {}
        self.hamza_reports: List[Dict[str, Any]] = []
        self.hamza_chats: List[Dict[str, Any]] = []
        self.seq = {"msg": 1, "os": 1, "mem": 1, "gram": 1, "rep": 1, "chat": 1}


_mem = _MemoryMirror()


async def initialize_repository() -> dict:
    info = await init_pg_pool()
    all_ids = [a.id for a in AGENTS]

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO channels (id, type, name, participants, last_activity_at, message_count)
                VALUES ('commons', 'group', '#commons (সবাই)', $1::jsonb, NOW(), 0)
                ON CONFLICT (id) DO NOTHING
                """,
                json.dumps(all_ids),
            )
            for idx, a in enumerate(AGENTS):
                for b in AGENTS[idx + 1 :]:
                    key = make_pair_key(a.id, b.id)
                    first_id, second_id = sorted((a.id, b.id))
                    affinity, vibe = _initial_relationship_seed(a, b)
                    await conn.execute(
                        """
                        INSERT INTO relationships (pair_key, agent_a, agent_b, affinity, vibe)
                        VALUES ($1, $2, $3, $4, $5)
                        ON CONFLICT (pair_key) DO NOTHING
                        """,
                        key,
                        first_id,
                        second_id,
                        affinity,
                        vibe,
                    )
        await get_or_create_dm_channel("shuvo", "jannat")
    else:
        if "commons" not in _mem.channels:
            _mem.channels["commons"] = {
                "id": "commons",
                "type": "group",
                "name": "#commons (সবাই)",
                "participants": all_ids,
                "last_activity_at": _now_iso(),
                "message_count": 0,
            }
        for idx, a in enumerate(AGENTS):
            for b in AGENTS[idx + 1 :]:
                key = make_pair_key(a.id, b.id)
                if key not in _mem.relationships:
                    first_id, second_id = sorted((a.id, b.id))
                    affinity, vibe = _initial_relationship_seed(a, b)
                    _mem.relationships[key] = {
                        "pair_key": key,
                        "agent_a": first_id,
                        "agent_b": second_id,
                        "affinity": affinity,
                        "vibe": vibe,
                        "last_interaction_note": "",
                        "dm_count": 0,
                        "updated_at": _now_iso(),
                    }
        await get_or_create_dm_channel("shuvo", "jannat")

    return info


async def get_or_create_dm_channel(id_a: str, id_b: str) -> Dict[str, Any]:
    a, b = sorted((id_a, id_b))
    channel_id = make_dm_channel_id(a, b)
    ag_a = get_agent(a)
    ag_b = get_agent(b)
    is_couple = {a, b} == {"jannat", "shuvo"}
    name = (
        f"{ag_a.name if ag_a else a} ❤️ {ag_b.name if ag_b else b}"
        if is_couple
        else f"{ag_a.name if ag_a else a} ↔ {ag_b.name if ag_b else b}"
    )
    participants = [a, b]

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO channels (id, type, name, participants, last_activity_at, message_count)
                VALUES ($1, 'dm', $2, $3::jsonb, NOW(), 0)
                ON CONFLICT (id) DO NOTHING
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
    items.sort(
        key=lambda c: (0 if c["id"] == "commons" else 1, c["last_activity_at"]),
    )
    if len(items) > 1:
        commons = [c for c in items if c["id"] == "commons"]
        others = sorted(
            [c for c in items if c["id"] != "commons"],
            key=lambda c: c["last_activity_at"],
            reverse=True,
        )
        return [*commons, *others]
    return items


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
) -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO os_command_logs
            (agent_id, agent_name, os_type, purpose, command, exit_code,
             stdout_snippet, stderr_snippet, storage_used_bytes)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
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
    bangla_gloss: str = "",
    english_gloss: str = "",
    subtext: str = "",
    provider_used: str = "gemini",
    model_used: str = "",
    evolution_stage: int = 1,
    coined_token: Optional[str] = None,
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
                (channel_id, sender_id, sender_name, content, bangla_gloss, english_gloss,
                 subtext, provider_used, model_used, evolution_stage, coined_token, os_action_id, is_event)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
                RETURNING *
                """,
                channel_id,
                sender_id,
                sender_name,
                content,
                bangla_gloss,
                english_gloss,
                subtext,
                provider_used,
                model_used,
                evolution_stage,
                coined_token,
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
        "bangla_gloss": bangla_gloss,
        "english_gloss": english_gloss,
        "subtext": subtext,
        "provider_used": provider_used,
        "model_used": model_used,
        "evolution_stage": evolution_stage,
        "coined_token": coined_token,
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
            "coined_token": coined_token,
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
        l = await pool.fetchval("SELECT COUNT(*)::int FROM lexicon")
        o = await pool.fetchval("SELECT COUNT(*)::int FROM os_command_logs")
        return {"messages": int(m or 0), "lexicon": int(l or 0), "os_actions": int(o or 0)}

    return {
        "messages": len(_mem.messages),
        "lexicon": len(_mem.lexicon),
        "os_actions": len(_mem.os_logs),
    }


async def insert_agent_memory(
    *,
    source_message_id: Optional[int],
    summary_text: str,
    witnesses: List[str],
    embedding: Optional[List[float]],
    importance: int = 6,
) -> Optional[Dict[str, Any]]:
    if not summary_text.strip():
        return None

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        vec_lit = _to_vector_literal(embedding)
        row = await pool.fetchrow(
            """
            INSERT INTO agent_memories (source_message_id, summary_text, witnesses, embedding, importance)
            VALUES ($1, $2, $3::jsonb, $4::vector, $5)
            RETURNING id, summary_text, witnesses, importance, created_at
            """,
            source_message_id,
            summary_text.strip(),
            json.dumps(sorted(set(witnesses))),
            vec_lit,
            importance,
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["mem"],
        "source_message_id": source_message_id,
        "summary_text": summary_text.strip(),
        "witnesses": sorted(set(witnesses)),
        "embedding": embedding,
        "importance": importance,
        "created_at": _now_iso(),
    }
    _mem.seq["mem"] += 1
    _mem.memories.append(entry)
    return entry


async def recall_agent_memories(
    agent_id: str, query_embedding: Optional[List[float]], limit: int = 3
) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        vec_lit = _to_vector_literal(query_embedding)
        if vec_lit:
            rows = await pool.fetch(
                """
                SELECT summary_text, importance, created_at,
                       (1 - (embedding <=> $2::vector)) AS similarity
                FROM agent_memories
                WHERE witnesses ? $1 AND embedding IS NOT NULL
                ORDER BY embedding <=> $2::vector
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
            SELECT summary_text, importance, created_at
            FROM agent_memories
            WHERE witnesses ? $1
            ORDER BY id DESC
            LIMIT $2
            """,
            agent_id,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    eligible = [m for m in _mem.memories if agent_id in m["witnesses"]]
    if query_embedding and any(m.get("embedding") for m in eligible):
        scored = [
            {**m, "similarity": _cosine_sim(m.get("embedding"), query_embedding)}
            for m in eligible
        ]
        scored.sort(key=lambda x: x["similarity"], reverse=True)
        return scored[:limit]
    return list(reversed(eligible[-limit:]))


async def upsert_lexicon_entry(
    *,
    token: str,
    token_kind: str = "slang",
    meaning_bn: str = "",
    meaning_en: str = "",
    etymology: str = "",
    coined_by: str,
    origin_channel: str,
    witnesses: List[str],
) -> Optional[Dict[str, Any]]:
    clean = (token or "").strip()[:64]
    if not clean:
        return None
    normalized = clean.lower()
    unique_witnesses = sorted(set(witnesses))

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO lexicon
            (token, normalized, token_kind, meaning_bn, meaning_en, etymology,
             coined_by, origin_channel, known_by, usage_count)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,1)
            ON CONFLICT (normalized) DO UPDATE SET
              usage_count = lexicon.usage_count + 1,
              meaning_bn = CASE WHEN EXCLUDED.meaning_bn <> '' THEN EXCLUDED.meaning_bn ELSE lexicon.meaning_bn END,
              meaning_en = CASE WHEN EXCLUDED.meaning_en <> '' THEN EXCLUDED.meaning_en ELSE lexicon.meaning_en END,
              known_by = (
                SELECT jsonb_agg(DISTINCT elem)
                FROM jsonb_array_elements_text(lexicon.known_by || EXCLUDED.known_by) AS elem
              ),
              updated_at = NOW()
            RETURNING *
            """,
            clean,
            normalized,
            token_kind,
            meaning_bn,
            meaning_en or meaning_bn or "Emergent colony symbol",
            etymology,
            coined_by,
            origin_channel,
            json.dumps(unique_witnesses),
        )
        return _serialize_row(row)

    existing = _mem.lexicon.get(normalized)
    if existing:
        existing["usage_count"] += 1
        if meaning_bn:
            existing["meaning_bn"] = meaning_bn
        if meaning_en:
            existing["meaning_en"] = meaning_en
        existing["known_by"] = sorted(set([*existing["known_by"], *unique_witnesses]))
        existing["updated_at"] = _now_iso()
        return existing

    created = {
        "token": clean,
        "normalized": normalized,
        "token_kind": token_kind,
        "meaning_bn": meaning_bn,
        "meaning_en": meaning_en or meaning_bn or "Emergent colony symbol",
        "etymology": etymology,
        "coined_by": coined_by,
        "origin_channel": origin_channel,
        "known_by": unique_witnesses,
        "usage_count": 1,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    _mem.lexicon[normalized] = created
    return created


async def propagate_word_witnesses(
    spoken_text: str, witnesses: List[str]
) -> List[str]:
    if not spoken_text or not witnesses:
        return []
    full = await get_full_lexicon(150)
    lowered = spoken_text.lower()
    leaked: List[str] = []

    for item in full:
        if item["normalized"] in lowered:
            prev_len = len(item["known_by"])
            merged = sorted(set([*item["known_by"], *witnesses]))
            if len(merged) > prev_len:
                if get_db_backend() == "postgresql_19":
                    pool = get_pool()
                    assert pool is not None
                    await pool.execute(
                        """
                        UPDATE lexicon
                        SET usage_count = usage_count + 1,
                            known_by = $2::jsonb,
                            updated_at = NOW()
                        WHERE normalized = $1
                        """,
                        item["normalized"],
                        json.dumps(merged),
                    )
                else:
                    item["usage_count"] += 1
                    item["known_by"] = merged
                    item["updated_at"] = _now_iso()

                if prev_len <= 2 and len(merged) >= 10:
                    leaked.append(item["token"])
    return leaked


async def get_known_lexicon_for_agent(
    agent_id: str, limit: int = 36
) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            """
            SELECT token, token_kind, meaning_bn, meaning_en, origin_channel, usage_count
            FROM lexicon
            WHERE known_by ? $1
            ORDER BY usage_count DESC, updated_at DESC
            LIMIT $2
            """,
            agent_id,
            limit,
        )
        return [_serialize_row(r) for r in rows]

    items = [w for w in _mem.lexicon.values() if agent_id in w["known_by"]]
    items.sort(key=lambda w: w["usage_count"], reverse=True)
    return items[:limit]


async def get_full_lexicon(limit: int = 120) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM lexicon ORDER BY updated_at DESC LIMIT $1", limit
        )
        return [_serialize_row(r) for r in rows]

    items = list(_mem.lexicon.values())
    items.sort(key=lambda w: w["updated_at"], reverse=True)
    return items[:limit]


async def upsert_grammar_rule(
    pattern: str, explanation_bn: str = "", explanation_en: str = ""
) -> Optional[Dict[str, Any]]:
    clean = (pattern or "").strip()
    if not clean:
        return None
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO grammar_rules (pattern, explanation_bn, explanation_en)
            VALUES ($1, $2, $3)
            ON CONFLICT (pattern) DO UPDATE SET
              explanation_bn = CASE WHEN EXCLUDED.explanation_bn <> '' THEN EXCLUDED.explanation_bn ELSE grammar_rules.explanation_bn END,
              explanation_en = CASE WHEN EXCLUDED.explanation_en <> '' THEN EXCLUDED.explanation_en ELSE grammar_rules.explanation_en END
            RETURNING *
            """,
            clean,
            explanation_bn,
            explanation_en or explanation_bn,
        )
        return _serialize_row(row)

    row = {
        "id": _mem.seq["gram"],
        "pattern": clean,
        "explanation_bn": explanation_bn,
        "explanation_en": explanation_en or explanation_bn,
        "discovered_at": _now_iso(),
    }
    _mem.seq["gram"] += 1
    _mem.grammar_rules[clean] = row
    return row


async def get_grammar_rules(limit: int = 30) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM grammar_rules ORDER BY id DESC LIMIT $1", limit
        )
        return [_serialize_row(r) for r in rows]

    return list(reversed(list(_mem.grammar_rules.values())[-limit:]))


async def update_relationship_edge(
    *,
    agent_a: str,
    agent_b: str,
    delta: int = 0,
    new_vibe: str = "",
    note: str = "",
    is_dm: bool = False,
) -> Optional[Dict[str, Any]]:
    if not agent_a or not agent_b or agent_a == agent_b:
        return None
    key = make_pair_key(agent_a, agent_b)
    first, second = sorted((agent_a, agent_b))

    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO relationships (pair_key, agent_a, agent_b, affinity, vibe, last_interaction_note, dm_count)
            VALUES ($1, $2, $3, GREATEST(5, LEAST(99, 52 + $4)), COALESCE(NULLIF($5,''), 'Colony Peers'), $6, CASE WHEN $7 THEN 1 ELSE 0 END)
            ON CONFLICT (pair_key) DO UPDATE SET
              affinity = GREATEST(5, LEAST(99, relationships.affinity + $4)),
              vibe = CASE WHEN $5 <> '' THEN $5 ELSE relationships.vibe END,
              last_interaction_note = CASE WHEN $6 <> '' THEN $6 ELSE relationships.last_interaction_note END,
              dm_count = relationships.dm_count + CASE WHEN $7 THEN 1 ELSE 0 END,
              updated_at = NOW()
            RETURNING *
            """,
            key,
            first,
            second,
            int(delta),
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
            "affinity": 52,
            "vibe": "Colony Peers",
            "last_interaction_note": "",
            "dm_count": 0,
        },
    )
    cur["affinity"] = max(5, min(99, cur["affinity"] + int(delta)))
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
            ORDER BY affinity DESC
            """,
            agent_id,
        )
        return [_serialize_row(r) for r in rows]

    rels = [
        r
        for r in _mem.relationships.values()
        if r["agent_a"] == agent_id or r["agent_b"] == agent_id
    ]
    rels.sort(key=lambda r: r["affinity"], reverse=True)
    return rels


async def get_top_relationships(limit: int = 22) -> List[Dict[str, Any]]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        rows = await pool.fetch(
            "SELECT * FROM relationships ORDER BY affinity DESC, dm_count DESC LIMIT $1",
            limit,
        )
        return [_serialize_row(r) for r in rows]

    rels = list(_mem.relationships.values())
    rels.sort(key=lambda r: (r["affinity"], r["dm_count"]), reverse=True)
    return rels[:limit]


async def insert_hamza_report(
    *,
    report_lang: str,
    headline: str,
    summary: str,
    decoded_highlights: List[Any],
    os_activity_highlights: List[Any],
    language_drift_percent: int,
    messages_analyzed: int,
) -> Dict[str, Any]:
    if get_db_backend() == "postgresql_19":
        pool = get_pool()
        assert pool is not None
        row = await pool.fetchrow(
            """
            INSERT INTO hamza_reports
            (report_lang, headline, summary, decoded_highlights, os_activity_highlights,
             language_drift_percent, messages_analyzed)
            VALUES ($1,$2,$3,$4::jsonb,$5::jsonb,$6,$7)
            RETURNING *
            """,
            report_lang,
            headline,
            summary,
            json.dumps(decoded_highlights),
            json.dumps(os_activity_highlights),
            int(language_drift_percent),
            int(messages_analyzed),
        )
        return _serialize_row(row)

    entry = {
        "id": _mem.seq["rep"],
        "report_lang": report_lang,
        "headline": headline,
        "summary": summary,
        "decoded_highlights": decoded_highlights,
        "os_activity_highlights": os_activity_highlights,
        "language_drift_percent": int(language_drift_percent),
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
