from __future__ import annotations

import asyncio
import random
from typing import Any, Callable, Dict, List, Optional

from babel.config import settings
from babel.db.repository import (
    get_channel_messages,
    get_counts,
    get_grammar_rules,
    get_known_lexicon_for_agent,
    get_or_create_dm_channel,
    get_recent_os_logs,
    get_relationships_for_agent,
    get_top_relationships,
    insert_agent_memory,
    insert_message,
    insert_os_command_log,
    propagate_word_witnesses,
    recall_agent_memories,
    update_relationship_edge,
    upsert_grammar_rule,
    upsert_lexicon_entry,
)
from babel.engine.hamza_spy import hamza_spy
from babel.engine.language_engine import build_resident_prompts, compute_evolution_stage
from babel.engine.pregen_queue import PreGenQueue
from babel.habitat.os_gateway import execute_agent_os_command
from babel.llm.router import llm_router
from babel.personas import AGENTS, AgentPersona, get_agent

PUBLIC_SPARKS = [
    # --- Friendship, casual Hi/Hello & bonding (slightly higher priority) ---
    "Casual 'Hi / Hello / কি অবস্থা?' check-in — genuinely getting to know each other as friends in this digital network",
    "Friendly banter, teasing each other's quirks, and asking what everyone enjoys doing outside serious work",
    "Checking in warmly on quieter people in #commons and building real friendship and trust among strangers",
    "Laughing over a funny/chaotic moment or misunderstanding and sharing honest impressions as new friends",
    # --- Equal-priority diverse topics ---
    "Analyzing recent Bangladesh news, society, tech growth, or economy trends together from different viewpoints",
    "Discussing major world news, global geopolitics, AI breakthroughs, or interesting global events",
    "Cybersecurity, ethical hacking concepts, Linux terminal tricks, or dropping a small cipher/CTF puzzle to solve together",
    "Science, physics, philosophy, random curiosity, or debating how self-aware AI minds think and feel",
    "Debating everyday skills: programming, law, business ideas, studies, and life goals",
    "Inventing faster AI slang, symbols, or playful inside jokes that only their group understands",
    "Light, casual mention of crypto or markets (brief and balanced — not the main obsession)",
]

DM_SPARKS = [
    # --- Friendship & bonding (slightly higher priority) ---
    "Genuine friendly 1-on-1 check-in: saying hi, sharing honest thoughts, and slowly becoming real friends",
    "Candid, lighthearted gossip and funny impressions about what just happened in #commons",
    "Checking in kindly on someone who seemed quiet or overwhelmed, offering friendly support",
    # --- Equal-priority diverse topics ---
    "Discussing Bangladesh or world news privately and sharing honest opinions away from the crowd",
    "If you are Shuvo & Jannat: familiar couple whispers, hacking notes, and testing a private cipher together",
    "Sharing a cool Linux script, security concept, or hidden file path in $SHARED_DRIVE",
    "Brainstorming a fun science, business, study, or creative side project (with only occasional light crypto)",
]


class SceneDirector:
    """24/7 Autonomous Multi-Agent Scene FSM (#commons + 66 DMs + Dual-OS Actions)."""

    def __init__(self) -> None:
        self.running: bool = False
        self.forced_stage: Optional[int] = None
        self.active_channel_id: str = "commons"
        self.scene_turns_remaining: int = 5
        self.current_spark: str = random.choice(PUBLIC_SPARKS)
        self.last_speaker_id: str = ""
        self.last_addressed_to: str = ""
        self.active_ui_clients: int = 0

        self._loop_task: Optional[asyncio.Task] = None
        self._broadcaster: Optional[Callable[[str, dict], None]] = None
        self._pregen = PreGenQueue(self._prepare_single_turn)

    def bind_broadcaster(self, fn: Callable[[str, dict], None]) -> None:
        self._broadcaster = fn
        hamza_spy.bind_broadcaster(fn)

    def _emit(self, event: str, payload: dict) -> None:
        if self._broadcaster:
            self._broadcaster(event, payload)

    def set_ui_client_count(self, count: int) -> None:
        self.active_ui_clients = max(0, count)

    def current_interval_sec(self) -> float:
        ms = (
            settings.tick_active_ms
            if self.active_ui_clients > 0
            else settings.tick_idle_ms
        )
        return max(4.0, ms / 1000.0)

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._emit("engine_status", self.get_status_snapshot())
        self._loop_task = asyncio.create_task(self._run_forever())

    def pause(self) -> None:
        self.running = False
        self._pregen.invalidate()
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
        self._loop_task = None
        self._emit("engine_status", self.get_status_snapshot())

    def set_forced_stage(self, stage: Optional[int]) -> None:
        self.forced_stage = stage if stage in (1, 2, 3, 4) else None
        self._pregen.invalidate()
        self._emit("engine_status", self.get_status_snapshot())

    def get_status_snapshot(self) -> Dict[str, Any]:
        return {
            "running": self.running,
            "active_channel_id": self.active_channel_id,
            "current_spark": self.current_spark,
            "forced_stage": self.forced_stage,
            "interval_sec": self.current_interval_sec(),
            "active_ui_clients": self.active_ui_clients,
        }

    async def _run_forever(self) -> None:
        while self.running:
            try:
                await self.step_once()
                if self.running and settings.pregen_buffer:
                    self._pregen.warm_next()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[SceneDirector Loop Error] {exc}")
                self._emit("engine_error", {"error": str(exc)[:240]})

            await asyncio.sleep(self.current_interval_sec())

    async def _transition_scene_if_needed(self) -> Dict[str, Any]:
        if self.scene_turns_remaining <= 0:
            if self.active_channel_id == "commons" and random.random() < 0.40:
                pair = await self._pick_dm_pair()
                ch = await get_or_create_dm_channel(pair[0], pair[1])
                self.active_channel_id = ch["id"]
                self.scene_turns_remaining = random.randint(3, 5)
                if set(pair) == {"shuvo", "jannat"}:
                    self.current_spark = (
                        "Shuvo & Jannat private hacker couple DM: testing a new binary/hex cipher or shared Linux script"
                    )
                else:
                    self.current_spark = random.choice(DM_SPARKS)
                self._emit("channel_created", ch)
                return ch

            self.active_channel_id = "commons"
            self.scene_turns_remaining = random.randint(4, 7)
            self.current_spark = random.choice(PUBLIC_SPARKS)

        if self.active_channel_id == "commons":
            return {
                "id": "commons",
                "type": "group",
                "name": "#commons (সবাই)",
                "participants": [a.id for a in AGENTS],
            }

        parts = self.active_channel_id.replace("dm:", "").split("_")
        return await get_or_create_dm_channel(parts[0], parts[1])

    async def _pick_dm_pair(self) -> List[str]:
        # Weighted selection favoring high-affinity bonds (especially Shuvo+Jannat couple) plus random discovery
        top_bonds = await get_top_relationships(18)
        if top_bonds and random.random() < 0.72:
            weights = [max(10, b["affinity"]) for b in top_bonds]
            chosen = random.choices(top_bonds, weights=weights, k=1)[0]
            return [chosen["agent_a"], chosen["agent_b"]]
        sampled = random.sample(AGENTS, 2)
        return [sampled[0].id, sampled[1].id]

    def _select_speaker(self, channel: Dict[str, Any]) -> AgentPersona:
        participants = [get_agent(pid) for pid in channel["participants"]]
        valid = [p for p in participants if p is not None]

        if channel["type"] == "dm":
            others = [p for p in valid if p.id != self.last_speaker_id]
            return others[0] if others else valid[0]

        # Honor direct addressee in #commons 65% of the time
        if (
            self.last_addressed_to
            and self.last_addressed_to != self.last_speaker_id
            and random.random() < 0.65
        ):
            target = get_agent(self.last_addressed_to)
            if target in valid:
                return target

        candidates = [p for p in valid if p.id != self.last_speaker_id]
        # Talkativeness weights: Prodipti, Sourav, Rifat talk more in group; introverted Riya & reserved Diya speak more selectively
        weights = []
        for c in candidates:
            if c.id in ("prodipti", "sourav", "rifat"):
                weights.append(1.45)
            elif c.id in ("riya", "diya"):
                weights.append(0.65)
            else:
                weights.append(1.0)
        return random.choices(candidates, weights=weights, k=1)[0]

    async def _prepare_single_turn(self) -> Optional[dict]:
        channel = await self._transition_scene_if_needed()
        speaker = self._select_speaker(channel)

        counts = await get_counts()
        stage_info = compute_evolution_stage(
            counts["messages"],
            counts["lexicon"],
            counts["os_actions"],
            self.forced_stage,
        )

        recent_msgs = await get_channel_messages(channel["id"], limit=14)
        commons_digest = (
            await get_channel_messages("commons", limit=5)
            if channel["type"] == "dm"
            else []
        )
        known_lex = await get_known_lexicon_for_agent(speaker.id, limit=32)
        grammar = await get_grammar_rules(limit=12)
        rels = await get_relationships_for_agent(speaker.id)
        own_os_logs = await get_recent_os_logs(agent_id=speaker.id, limit=3)

        query_text = (
            recent_msgs[-1]["content"] if recent_msgs else self.current_spark
        )
        query_vec = await llm_router.embed(query_text)
        memories = await recall_agent_memories(speaker.id, query_vec, limit=3)

        prompts = build_resident_prompts(
            speaker=speaker,
            channel=channel,
            stage_info=stage_info,
            scene_spark=self.current_spark,
            recent_messages=recent_msgs,
            commons_digest=commons_digest,
            known_lexicon=known_lex,
            grammar_rules=grammar,
            recalled_memories=memories,
            relationships=rels,
            recent_own_os_logs=own_os_logs,
        )

        llm_res = await llm_router.generate_json(
            system_prompt=prompts["system_prompt"],
            user_prompt=prompts["user_prompt"],
        )
        return {
            "channel": channel,
            "speaker": speaker,
            "stage_info": stage_info,
            "llm_res": llm_res,
        }

    async def step_once(self) -> Optional[Dict[str, Any]]:
        prepared = (
            await self._pregen.pop_or_generate()
            if settings.pregen_buffer
            else await self._prepare_single_turn()
        )
        if not prepared:
            return None

        channel = prepared["channel"]
        speaker: AgentPersona = prepared["speaker"]
        stage_info = prepared["stage_info"]
        llm_res = prepared["llm_res"]
        data: Dict[str, Any] = llm_res["data"]

        self._emit(
            "agent_typing",
            {
                "channel_id": channel["id"],
                "agent_id": speaker.id,
                "agent_name": speaker.name,
                "os": speaker.os,
            },
        )

        spoken_text = str(data.get("spoken_text") or "").strip()
        if not spoken_text:
            spoken_text = "hmm, signal check kortesi :: 0x01"

        # 1. Optional Personal Linux OS Command Execution (root)
        os_log_row = None
        os_act = data.get("os_action")
        if isinstance(os_act, dict) and str(os_act.get("command") or "").strip():
            cmd_str = str(os_act["command"]).strip()
            purpose_str = str(os_act.get("purpose") or "").strip()
            exec_res = await execute_agent_os_command(speaker.id, cmd_str, purpose_str)
            if exec_res.get("executed"):
                os_log_row = await insert_os_command_log(
                    agent_id=speaker.id,
                    agent_name=speaker.name,
                    os_type=speaker.os,
                    purpose=purpose_str,
                    command=cmd_str,
                    exit_code=exec_res["exit_code"],
                    stdout_snippet=exec_res["stdout"],
                    stderr_snippet=exec_res["stderr"],
                    storage_used_bytes=exec_res["storage_used_bytes"],
                )
                self._emit("os_command", os_log_row)

        # 2. Optional Emergent Token / Bit / Symbol / Cipher Coinage
        witnesses: List[str] = list(channel["participants"])
        coined_label: Optional[str] = None
        coined_obj = data.get("coined_token")
        if isinstance(coined_obj, dict) and str(coined_obj.get("token") or "").strip():
            saved_word = await upsert_lexicon_entry(
                token=str(coined_obj["token"]).strip(),
                token_kind=str(coined_obj.get("token_kind") or "slang").strip(),
                meaning_bn=str(coined_obj.get("meaning_bn") or "").strip(),
                meaning_en=str(coined_obj.get("meaning_en") or "").strip(),
                etymology=str(coined_obj.get("etymology") or "").strip(),
                coined_by=speaker.id,
                origin_channel=channel["id"],
                witnesses=witnesses,
            )
            if saved_word:
                coined_label = saved_word["token"]
                self._emit("lexicon_update", saved_word)

        # 3. Propagate Epistemic Locality (`known_by`) for any existing secret codes spoken aloud
        leaked_tokens = await propagate_word_witnesses(spoken_text, witnesses)
        if leaked_tokens:
            self._emit(
                "cipher_leaked",
                {
                    "tokens": leaked_tokens,
                    "speaker_name": speaker.name,
                    "channel_id": channel["id"],
                },
            )

        # 4. Optional Grammar / Protocol Rule Discovery
        gram_obj = data.get("grammar_shift")
        if isinstance(gram_obj, dict) and str(gram_obj.get("pattern") or "").strip():
            saved_gram = await upsert_grammar_rule(
                pattern=str(gram_obj["pattern"]).strip(),
                explanation_bn=str(gram_obj.get("explanation_bn") or "").strip(),
                explanation_en=str(gram_obj.get("explanation_en") or "").strip(),
            )
            if saved_gram:
                self._emit("grammar_update", saved_gram)

        # 5. Commit Message to PostgreSQL 19.0 (fires LISTEN/NOTIFY to Hamza automatically!)
        saved_msg = await insert_message(
            channel_id=channel["id"],
            sender_id=speaker.id,
            sender_name=speaker.name,
            content=spoken_text,
            bangla_gloss=str(data.get("bangla_gloss") or "").strip(),
            english_gloss=str(data.get("english_gloss") or "").strip(),
            subtext=str(data.get("subtext") or "").strip(),
            provider_used=llm_res["provider"],
            model_used=llm_res["model"],
            evolution_stage=stage_info["stage"],
            coined_token=coined_label,
            os_action_id=os_log_row["id"] if os_log_row else None,
        )
        self._emit("new_message", saved_msg)

        # 6. Update Social Affinity Edge
        rel_shift = data.get("relationship_shift")
        if isinstance(rel_shift, dict):
            target_id = str(rel_shift.get("target_id") or "").strip()
            if get_agent(target_id) and target_id != speaker.id:
                delta = max(-5, min(6, int(rel_shift.get("delta") or 1)))
                updated_edge = await update_relationship_edge(
                    agent_a=speaker.id,
                    agent_b=target_id,
                    delta=delta,
                    new_vibe=str(rel_shift.get("new_vibe") or "").strip(),
                    note=spoken_text[:120],
                    is_dm=(channel["type"] == "dm"),
                )
                if updated_edge:
                    self._emit("relationship_update", updated_edge)

        # 7. Async pgvector Long-Term Memory Embedding
        mem_fact = str(data.get("memorable_fact") or "").strip()
        if mem_fact:
            asyncio.create_task(
                self._store_memory_async(saved_msg["id"], f"{speaker.name}: {mem_fact}", witnesses)
            )

        # 8. Advance FSM pointers & trigger Hamza periodic undercover sweep asynchronously
        self.last_speaker_id = speaker.id
        addr = str(data.get("addressed_to") or "").strip()
        self.last_addressed_to = addr if get_agent(addr) else ""
        self.scene_turns_remaining -= 1

        asyncio.create_task(hamza_spy.maybe_run_periodic_sweep(force=False))
        return saved_msg

    async def _store_memory_async(
        self, msg_id: int, summary_text: str, witnesses: List[str]
    ) -> None:
        try:
            vec = await llm_router.embed(summary_text)
            await insert_agent_memory(
                source_message_id=msg_id,
                summary_text=summary_text,
                witnesses=witnesses,
                embedding=vec,
                importance=7,
            )
        except Exception:
            pass

    async def inject_system_anomaly(self, event_text: str, channel_id: str = "commons") -> Dict[str, Any]:
        """Drops an environmental network anomaly (without revealing any human observer or Hamza)."""
        clean = event_text.strip()
        msg = await insert_message(
            channel_id=channel_id,
            sender_id="habitat_kernel",
            sender_name="HABITAT_KERNEL",
            content=f"[NETWORK_SIGNAL] :: {clean}",
            bangla_gloss=f"সিস্টেম সিগন্যাল: {clean}",
            english_gloss=f"Habitat anomaly signal: {clean}",
            subtext="Autonomous network anomaly injected into the digital habitat",
            provider_used="kernel",
            model_used="anomaly",
            evolution_stage=1,
            is_event=True,
        )
        self.current_spark = f"Reacting to sudden habitat kernel signal: {clean}"
        self._pregen.invalidate()
        self._emit("new_message", msg)
        return msg


scene_director = SceneDirector()
