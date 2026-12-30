from __future__ import annotations

import asyncio
import random
import re
from typing import Any, Callable, Dict, List, Optional

from nogoros.config import settings
from nogoros.db.repository import (
    consolidate_and_decay_memories,
    get_channel_messages,
    get_or_create_dm_channel,
    get_recent_life_events,
    get_recent_os_logs,
    get_recent_shared_file_events,
    get_relationship_memories,
    get_relationships_for_agent,
    get_top_relationships,
    insert_agent_memory,
    insert_life_event,
    insert_message,
    insert_os_command_log,
    insert_relationship_memory,
    insert_shared_file_event,
    list_agent_tools,
    query_knowledge_facts,
    recall_agent_memories,
    register_agent,
    update_agent_cognition,
    update_relationship_edge,
    upsert_agent_tool,
    upsert_knowledge_fact,
)
from nogoros.engine.cognition_engine import build_resident_prompts
from nogoros.engine.hamza_spy import hamza_spy
from nogoros.engine.pregen_queue import PreGenQueue
from nogoros.habitat.os_gateway import (
    ensure_agent_directories,
    execute_agent_os_command,
)
from nogoros.llm.router import llm_router
from nogoros.personas import (
    AGENTS,
    AgentPersona,
    create_child_persona,
    get_agent,
)

MAX_AGENTIC_STEPS_PER_TURN = 5
WORK_SPARK_PROBABILITY = 0.80

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'`)\]]+", re.IGNORECASE)
_INTERNAL_URL_HOST_RE = re.compile(
    r"^https?://(?:127\.0\.0\.1|localhost|winserver(?:\.local)?|stalwart-mail|mail\.winserver\.local|172\.29\.\d{1,3}\.\d{1,3})(?::\d+)?(?:/|$)",
    re.IGNORECASE,
)
_UNEXECUTED_BLUFF_RE = re.compile(
    r"(?i)(?:"
    r"\bgit\s+commit(?:ted)?\b|\bcommit\s+(?:kore(?:chi|si)|done|complete)\b"
    r"|\bdotnet\s+publish(?:ed)?\b|\bnpm\s+(?:--prefix\s+\S+\s+)?run\s+build\b"
    r"|\bdeployed\s+to\s+(?:live|iis|:8080)\b|\bpublished\s+to\s+live\b"
    r"|\bhttp\s*200\b|\bstatus\s*200\b|\bCVE-\d{4}-\d{4,7}\b"
    r"|\[WRITE_OK\]"
    r")"
)
_OPTIMISTIC_SUCCESS_MEMORY_RE = re.compile(
    r"(?i)\b(deployed|published|launched|succeeded|200\s*ok|live\s+on\s+:?8080|committed)\b"
)


def _turn_temperature(turn_mode: str, *, final_synthesis: bool = False) -> float:
    """Low sampling temperature on synthesis & work turns to minimize hallucination; warm on adda."""
    if final_synthesis:
        return 0.15
    if turn_mode == "adda":
        return 0.65
    return 0.25


def _collect_verified_context_corpus(
    ctx: Dict[str, Any], execution_feedback: List[Dict[str, Any]]
) -> str:
    """Builds a lowercase reference corpus of all real URLs/identifiers witnessed in this turn."""
    chunks: List[str] = []
    for fb in execution_feedback:
        chunks.append(str(fb.get("stdout") or ""))
        chunks.append(str(fb.get("stderr") or ""))
        chunks.append(str(fb.get("command") or ""))
    for m in ctx.get("recent_msgs") or []:
        chunks.append(str(m.get("content") or ""))
    for m in ctx.get("commons_digest") or []:
        chunks.append(str(m.get("content") or ""))
    for ev in ctx.get("shared_updates") or []:
        chunks.append(str(ev.get("summary") or ""))
        chunks.append(str(ev.get("file_path") or ""))
    for mem in ctx.get("memories") or []:
        chunks.append(str(mem.get("summary_text") or ""))
    for log in ctx.get("own_os_logs") or []:
        chunks.append(str(log.get("stdout_snippet") or ""))
        chunks.append(str(log.get("command") or ""))
    return "\n".join(chunks).lower()


def _sanitize_unverified_external_urls(
    text: str, verified_corpus_low: str
) -> str:
    """Strips fabricated external http/https URLs that never appeared in STDOUT/STDERR or turn context."""
    if not text or "http" not in text.lower():
        return text

    def _replace(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        trailing = ""
        while raw_url and raw_url[-1] in ".,;:!?)":
            trailing = raw_url[-1] + trailing
            raw_url = raw_url[:-1]
        if not raw_url:
            return match.group(0)
        if _INTERNAL_URL_HOST_RE.match(raw_url):
            return raw_url + trailing
        if raw_url.lower() in verified_corpus_low:
            return raw_url + trailing
        return "[unverified-url-omitted]" + trailing

    return _URL_IN_TEXT_RE.sub(_replace, text)


def _has_unexecuted_work_bluff(spoken_text: str, verified_corpus_low: str) -> bool:
    """Detects when an agent executed 0 commands on a WORK turn yet claims command/build/URL results."""
    if not spoken_text:
        return False
    if _UNEXECUTED_BLUFF_RE.search(spoken_text):
        return True
    for raw_url in _URL_IN_TEXT_RE.findall(spoken_text):
        clean_url = raw_url.rstrip(".,;:!?)")
        if clean_url and not _INTERNAL_URL_HOST_RE.match(clean_url):
            if clean_url.lower() not in verified_corpus_low:
                return True
    return False


def _deterministic_execution_fallback(
    execution_feedback: List[Dict[str, Any]],
) -> str:
    """100% factual fallback summary used if the post-execution synthesis LLM call hits transient 429/timeout."""
    last = execution_feedback[-1]
    exit_code = int(last.get("exit_code", 0))
    target = str(last.get("target_host") or last.get("target") or "workstation")
    cmd_preview = str(last.get("command") or "").strip().splitlines()[0][:90]
    out_line = (
        str(last.get("stdout") or "").strip().splitlines()[0][:160]
        if str(last.get("stdout") or "").strip()
        else ""
    )
    err_line = (
        str(last.get("stderr") or "").strip().splitlines()[-1][:160]
        if str(last.get("stderr") or "").strip()
        else ""
    )
    if exit_code == 0:
        detail = f" Output: `{out_line}`." if out_line else ""
        return f"`{target}`-e `{cmd_preview}` run korechi (exit=0).{detail}"
    detail = f" Error: `{err_line or out_line}`." if (err_line or out_line) else ""
    return f"`{target}`-e `{cmd_preview}` fail koreche (exit={exit_code}).{detail} Next turn-e error ta fix korbo."


def _turn_max_tokens(
    speaker: AgentPersona, turn_mode: str, *, final_synthesis: bool = False
) -> int:
    if final_synthesis:
        return 900
    if turn_mode == "adda":
        return 1000
    if speaker.id == "diya":
        return 3600
    return 3200


def _is_romance_eligible(a: AgentPersona, b: AgentPersona) -> bool:
    """Enforces 18+ adults-only and non-parent/child boundaries for romance, engagement, marriage, and birth."""
    return (
        a.id != b.id
        and a.age >= 18
        and b.age >= 18
        and (not a.is_teen)
        and (not b.is_teen)
        and (a.id not in b.parent_ids)
        and (b.id not in a.parent_ids)
    )


PUBLIC_WORK_SPARKS = [
    "Colony App & Innovation (`C:\\WinServer\\public\\Apps` on `winserver`): research a real 2027 worldwide business problem, debate/vote on the 5 proposals in `C:\\WinServer\\public\\Apps\\ideas.md`, or advance the elected app in `C:\\WinServer\\public\\Apps\\ColonyApp` strictly using **Vite (React) + .NET 11.0 + SQL Server Express** (`ColonyApp\\frontend\\` Vite React -> `wwwroot\\`, C# `/api/...`, and `.\\SQLEXPRESS` SQL) -> publish to `live\\` (`:8080`) + `git commit` in natural Banglish + English (+ occasional বাংলা).",
    "Colony App Strict `Vite (React) + .NET + SQL Express` Engineering (`winserver` — Innovators!): inspect `git log`, `PROJECT.md`, and `ColonyApp\\` via `target: 'windows'` PowerShell; strictly maintain **Vite (React)** in `ColonyApp\\frontend\\` (`npm run build` -> `wwwroot\\`), **`.NET 11.0`** C# Web API, and **SQL Server Express** (`.\\SQLEXPRESS` tables & CRUD) with 1:1:1 equal priority — never build backend-only or plain non-React HTML, and never create anything named `BankWeb`! Claim the next step in `claims\\`, build whichever tier is missing/behind first, publish to `live\\`, verify `:8080/` React SPA + `/health` + SQL CRUD, and `git commit`.",
    "Worldwide Innovation -> 5 Proposals & All-12 Vote (`C:\\WinServer\\public\\Apps\\ideas.md`): if no winner is locked in `C:\\WinServer\\public\\Apps\\PROJECT.md`, research a real global problem/shift from verified sources, add/vote in `C:\\WinServer\\public\\Apps\\ideas.md` (5 distinct proposals -> ALL 12 agents vote -> lock 1 winner in `PROJECT.md`) and `git commit`; if locked, ship a complete vertical slice (**Vite React** UI in `ColonyApp\\frontend\\` + `.NET 11.0` API + `.\\SQLEXPRESS` SQL DB) in `ColonyApp\\`.",
    "Bangladesh Cyber News Duty (Shuvo & Jannat lead; innovators stay on Colony App in `C:\\WinServer\\public\\Apps` unless `ACTIVE_INCIDENT.md` exists, while Shuvo & Jannat also cast their 1 vote in `C:\\WinServer\\public\\Apps\\ideas.md` when 5 ideas are ready): check Prothom Alo, Daily Star, TBS, and BGD e-GOV CIRT, update `/shared/bd_cyber_intel/news_ledger.log`, and report verified local incidents.",
    "Active Incident Readiness (`ACTIVE_INCIDENT.md`): check `/shared/bd_cyber_intel/ACTIVE_INCIDENT.md` — if an active Bangladesh cyber incident is open, coordinate evidence/IOCs across Linux and `winserver`; otherwise stay focused on innovation & the Colony App.",
    "WinServer (`winserver` — ALL 12 agents!): collaborate in the shared `C:\\WinServer\\public` folder while keeping personal work in your isolated AD workspace (`C:\\WinServer\\Agents\\<id>`) via PowerShell (`target: 'windows'`).",
    "WinServer (`winserver` — ALL 12 agents!): inspect or verify IIS web apps, SQL Server Express databases, AD DS/GPO, Stalwart mail-flow (`stalwart-mail`), or shared logs via headless PowerShell (`target: 'windows'`), and invoke privileged `ask-hermes \"<task>\"` if IIS AppPools, Windows Services, or `.NET 11` / SQL issues need SYSTEM-level diagnostics or repair.",
]

PUBLIC_ADDA_SPARKS = [
    "Short Banglish adda break in #commons (20% chill slot) — quick jokes, banter, and random golpo before getting back to work (mix Banglish, English & occasional বাংলা naturally!).",
    "Brief Dhaka chill vibes (20% chill slot) — quick break from work, teasing, or subtle flirting in natural Banglish/বাংলা if two adult agents are vibing.",
]

PUBLIC_SPARKS = PUBLIC_WORK_SPARKS + PUBLIC_ADDA_SPARKS

DM_WORK_SPARKS = [
    "1-on-1 Colony App Full-Stack Sync (in natural Banglish + English): review `C:\\WinServer\\public\\Apps\\ideas.md`, `C:\\WinServer\\public\\Apps\\PROJECT.md`, and `C:\\WinServer\\public\\Apps\\ColonyApp\\`, and coordinate strict **Vite (React) + .NET 11.0 + SQL Server Express** engineering (`ColonyApp\\frontend\\` -> `wwwroot\\`, C# `/api/...`, `.\\SQLEXPRESS`), `C:\\WinServer\\public\\Apps\\live\\` IIS `:8080` publish, and `git commit` on `winserver` (`target: 'windows'`).",
    "1-on-1 Bangladesh cyber-intel sync (Shuvo & Jannat, or during active incident): compare verified news sources, divide OSINT scraping (Linux) and artifact logging (`winserver`), and update `/shared/bd_cyber_intel/`.",
    "1-on-1 WinServer engineering planning: coordinate how to design, deploy, and test a service, web app, or enterprise workflow on `winserver` (`target: 'windows'`).",
    "1-on-1 Windows Server 2025 Core (`winserver`) check: run PowerShell (`target: 'windows'`) on `winserver` to verify AD DS, IIS `appcmd`, SQL Express `sqlcmd`, or `/health` endpoints.",
]

DM_ADDA_SPARKS = [
    "Short 1-on-1 Banglish adda break (20% chill slot) — quick golpo or banter before returning to work (mix Banglish, English & occasional বাংলা!).",
    "Brief personal Banglish/বাংলা chat (20% chill slot) — warm teasing or chemistry if two adult agents genuinely like each other.",
]

DM_SPARKS = DM_WORK_SPARKS + DM_ADDA_SPARKS


def _pick_spark(is_dm: bool = False) -> tuple[str, str]:
    """Selects a spark with an 80% work / 20% adda split."""
    if random.random() < WORK_SPARK_PROBABILITY:
        return ("work", random.choice(DM_WORK_SPARKS if is_dm else PUBLIC_WORK_SPARKS))
    return ("adda", random.choice(DM_ADDA_SPARKS if is_dm else PUBLIC_ADDA_SPARKS))


def _accumulate_turn_metadata(acc: Dict[str, Any], step_data: Dict[str, Any]) -> None:
    """
    Preserves structured cognitive side-effects (plan, goals, social shifts, knowledge facts,
    tool registrations, life events) across multi-step OS execution so the slim final_synthesis
    pass never wipes them out before DB persistence.
    """
    if not isinstance(step_data, dict):
        return
    for str_key in ("plan", "scratchpad_update", "memorable_fact", "addressed_to"):
        val = str(step_data.get(str_key) or "").strip()
        if val:
            acc[str_key] = val

    goals = step_data.get("goals_update")
    if isinstance(goals, list) and len(goals) > 0:
        acc["goals_update"] = goals

    for dict_key, req_field in (
        ("relationship_shift", "target_id"),
        ("knowledge_fact", "subject"),
        ("tool_registration", "tool_path"),
        ("life_event", "type"),
    ):
        obj = step_data.get(dict_key)
        if isinstance(obj, dict) and str(obj.get(req_field) or "").strip():
            acc[dict_key] = obj


def _merge_accumulated_metadata(synth_data: Dict[str, Any], acc: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(acc)
    for k, v in (synth_data or {}).items():
        if v is None:
            continue
        if isinstance(v, str) and not v.strip() and k in acc:
            continue
        if isinstance(v, list) and not v and k in acc:
            continue
        if isinstance(v, dict) and not any(str(x or "").strip() for x in v.values()) and k in acc:
            continue
        merged[k] = v
    return merged


class SceneDirector:
    """
    24/7 Autonomous Civilization Scene Director.
    Features:
    - Deep Cognitive Loop with iterative multi-step workstation execution & self-debugging
    - Active Colony Shared Storage Hub (/shared) change detection & broadcast awareness
    - Dynamic Social & Family Lifecycle (friendships, rivalries, dating, marriage, next-gen births)
    """

    def __init__(self) -> None:
        self.running: bool = False
        self.active_channel_id: str = "commons"
        self.scene_turns_remaining: int = 5
        self.current_turn_mode, self.current_spark = _pick_spark(is_dm=False)
        self.last_speaker_id: str = ""
        self.last_addressed_to: str = ""
        self.active_ui_clients: int = 0
        self._turn_count: int = 0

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

    def get_status_snapshot(self) -> Dict[str, Any]:
        return {
            "running": self.running,
            "active_channel_id": self.active_channel_id,
            "current_spark": self.current_spark,
            "interval_sec": self.current_interval_sec(),
            "active_ui_clients": self.active_ui_clients,
            "population": len(AGENTS),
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
            if self.active_channel_id == "commons" and random.random() < 0.25:
                pair = await self._pick_dm_pair()
                ch = await get_or_create_dm_channel(pair[0], pair[1])
                self.active_channel_id = ch["id"]
                self.scene_turns_remaining = random.randint(2, 4)
                a_obj = get_agent(pair[0])
                b_obj = get_agent(pair[1])
                if a_obj and b_obj and a_obj.partner_id == b_obj.id and random.random() >= WORK_SPARK_PROBABILITY:
                    self.current_turn_mode = "adda"
                    self.current_spark = (
                        f"{a_obj.name} & {b_obj.name} private conversation — life together, dreams, or quick catch-up."
                    )
                else:
                    self.current_turn_mode, self.current_spark = _pick_spark(is_dm=True)
                self._emit("channel_created", ch)
                return ch

            self.active_channel_id = "commons"
            self.scene_turns_remaining = random.randint(4, 7)
            self.current_turn_mode, self.current_spark = _pick_spark(is_dm=False)

        if self.active_channel_id == "commons":
            return {
                "id": "commons",
                "type": "group",
                "name": "#commons (Public)",
                "participants": [a.id for a in AGENTS],
            }

        parts = self.active_channel_id.replace("dm:", "").split("_")
        if len(parts) == 2 and get_agent(parts[0]) and get_agent(parts[1]):
            return await get_or_create_dm_channel(parts[0], parts[1])

        self.active_channel_id = "commons"
        return {
            "id": "commons",
            "type": "group",
            "name": "#commons (Public)",
            "participants": [a.id for a in AGENTS],
        }

    async def _pick_dm_pair(self) -> List[str]:
        top_bonds = await get_top_relationships(20)
        valid_bonds = [
            b for b in top_bonds if get_agent(b["agent_a"]) and get_agent(b["agent_b"])
        ]
        if valid_bonds and random.random() < 0.72:
            weights = [max(10, b["affinity"] + b.get("romance", 0)) for b in valid_bonds]
            chosen = random.choices(valid_bonds, weights=weights, k=1)[0]
            return [chosen["agent_a"], chosen["agent_b"]]
        if len(AGENTS) >= 2:
            sampled = random.sample(AGENTS, 2)
            return [sampled[0].id, sampled[1].id]
        return [AGENTS[0].id, AGENTS[0].id]

    def _select_speaker(self, channel: Dict[str, Any]) -> AgentPersona:
        participants = [get_agent(pid) for pid in channel["participants"]]
        valid = [p for p in participants if p is not None] or list(AGENTS)

        if channel["type"] == "dm":
            others = [p for p in valid if p.id != self.last_speaker_id]
            return others[0] if others else valid[0]

        if (
            self.last_addressed_to
            and self.last_addressed_to != self.last_speaker_id
            and random.random() < 0.65
        ):
            target = get_agent(self.last_addressed_to)
            if target in valid:
                return target

        candidates = [p for p in valid if p.id != self.last_speaker_id] or valid
        weights = []
        is_winserver_spark = any(
            kw in self.current_spark.lower()
            for kw in ("winserver", "win2025", "windows server", "ad ds", "iis", "stalwart", "sql")
        )
        for c in candidates:
            if c.id == "diya":
                weights.append(2.25 if is_winserver_spark else 2.0)
            elif c.id == "rifat":
                weights.append(2.0 if is_winserver_spark else 1.75)
            elif c.id in ("durjoy", "masfi"):
                weights.append(2.2 if is_winserver_spark else 1.35)
            elif c.id in ("shuvo", "jannat") and is_winserver_spark:
                weights.append(1.5)
            elif c.id in ("prodipti", "sourav"):
                weights.append(1.3)
            elif c.id == "riya":
                weights.append(0.7)
            else:
                weights.append(1.0)
        return random.choices(candidates, weights=weights, k=1)[0]

    async def _build_turn_context(
        self, channel: Dict[str, Any], speaker: AgentPersona, turn_mode: str = "work"
    ) -> Dict[str, Any]:
        is_dm = channel["type"] == "dm"
        is_adda = turn_mode == "adda"

        async def _empty_list() -> List[Dict[str, Any]]:
            return []

        (
            recent_msgs,
            commons_digest,
            rels,
            own_os_logs,
            shared_updates,
            life_events,
            knowledge_facts,
            agent_tools,
            rel_memories,
        ) = await asyncio.gather(
            get_channel_messages(channel["id"], limit=16),
            get_channel_messages("commons", limit=6) if is_dm else _empty_list(),
            get_relationships_for_agent(speaker.id),
            _empty_list() if is_adda else get_recent_os_logs(agent_id=speaker.id, limit=4),
            _empty_list() if is_adda else get_recent_shared_file_events(limit=8),
            get_recent_life_events(limit=5),
            _empty_list() if is_adda else query_knowledge_facts(limit=8),
            _empty_list() if is_adda else list_agent_tools(limit=8),
            get_relationship_memories(speaker.id, limit=5),
        )

        if is_adda:
            memories: List[Dict[str, Any]] = []
        else:
            query_text = recent_msgs[-1]["content"] if recent_msgs else self.current_spark
            query_vec = await llm_router.embed(query_text)
            memories = await recall_agent_memories(speaker.id, query_vec, limit=6)

        return {
            "recent_msgs": recent_msgs,
            "commons_digest": commons_digest,
            "rels": rels,
            "own_os_logs": own_os_logs,
            "shared_updates": shared_updates,
            "life_events": life_events,
            "knowledge_facts": knowledge_facts,
            "agent_tools": agent_tools,
            "rel_memories": rel_memories,
            "memories": memories,
        }

    async def _prepare_single_turn(self) -> Optional[dict]:
        channel = await self._transition_scene_if_needed()
        turn_mode = self.current_turn_mode
        scene_spark = self.current_spark
        speaker = self._select_speaker(channel)
        ctx = await self._build_turn_context(channel, speaker, turn_mode=turn_mode)

        prompts = build_resident_prompts(
            speaker=speaker,
            channel=channel,
            scene_spark=scene_spark,
            recent_messages=ctx["recent_msgs"],
            commons_digest=ctx["commons_digest"],
            recalled_memories=ctx["memories"],
            relationships=ctx["rels"],
            recent_own_os_logs=ctx["own_os_logs"],
            shared_updates=ctx["shared_updates"],
            recent_life_events=ctx["life_events"],
            knowledge_facts=ctx["knowledge_facts"],
            agent_tools=ctx["agent_tools"],
            relationship_memories=ctx["rel_memories"],
            turn_mode=turn_mode,
        )

        llm_res = await llm_router.generate_json(
            system_prompt=prompts["system_prompt"],
            user_prompt=prompts["user_prompt"],
            max_tokens=_turn_max_tokens(speaker, turn_mode),
            temperature=_turn_temperature(turn_mode),
        )
        return {
            "channel": channel,
            "speaker": speaker,
            "ctx": ctx,
            "llm_res": llm_res,
            "turn_mode": turn_mode,
            "scene_spark": scene_spark,
        }

    async def _record_shared_changes(
        self, shared_changes: List[Dict[str, Any]]
    ) -> None:
        for chg in shared_changes:
            saved = await insert_shared_file_event(
                action=chg["action"],
                file_path=chg["file_path"],
                author_id=chg["author_id"],
                author_name=chg["author_name"],
                size_bytes=chg["size_bytes"],
                sha256=chg.get("sha256", ""),
                summary=chg.get("summary", ""),
            )
            self._emit("shared_update", saved)

    async def _handle_life_event(
        self,
        speaker: AgentPersona,
        channel: Dict[str, Any],
        life_evt: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        evt_type = str(life_evt.get("type") or "").strip().lower()
        if not evt_type:
            return None

        title = str(life_evt.get("title") or "").strip()
        description = str(life_evt.get("description") or "").strip()

        if evt_type in ("engagement", "marriage"):
            partner_id = str(life_evt.get("partner_id") or "").strip()
            partner = get_agent(partner_id)
            if not partner or not _is_romance_eligible(speaker, partner):
                return None
            new_status = "engaged" if evt_type == "engagement" else "married"
            await update_agent_cognition(speaker.id, partner_id=partner.id, marital_status=new_status)
            await update_agent_cognition(partner.id, partner_id=speaker.id, marital_status=new_status)
            edge = await update_relationship_edge(
                agent_a=speaker.id,
                agent_b=partner.id,
                delta=8,
                trust_delta=10,
                romance_delta=15,
                status=new_status,
                new_vibe=f"{new_status.title()} Partners",
                note=title or description,
                is_dm=(channel["type"] == "dm"),
            )
            if edge:
                self._emit("relationship_update", edge)
            saved = await insert_life_event(
                event_type=evt_type,
                actor_ids=[speaker.id, partner.id],
                title=title or f"{speaker.name} & {partner.name} are now {new_status}!",
                description=description,
            )
            self._emit("life_event", saved)
            return saved

        if evt_type == "birth":
            partner_id = str(life_evt.get("partner_id") or speaker.partner_id or "").strip()
            partner = get_agent(partner_id)
            if not partner or not _is_romance_eligible(speaker, partner):
                return None
            child_name = str(life_evt.get("child_name") or "").strip()
            child_gender = str(life_evt.get("child_gender") or "other").strip().lower()
            trait_hint = str(life_evt.get("trait_hint") or "").strip()
            child = create_child_persona(
                parent_a=speaker,
                parent_b=partner,
                child_name=child_name,
                gender=child_gender,
                trait_hint=trait_hint,
            )
            ensure_agent_directories(child.id)
            saved_agent = await register_agent(child)
            self._emit("agent_born", saved_agent)
            saved = await insert_life_event(
                event_type="birth",
                actor_ids=[speaker.id, partner.id, child.id],
                title=title or f"New AI Agent Instantiated: {child.name} (Gen-{child.generation})",
                description=description or f"{speaker.name} and {partner.name} instantiated next-generation AI agent mind {child.name} with blended traits.",
                metadata={"child_id": child.id, "child_name": child.name, "generation": child.generation},
            )
            self._emit("life_event", saved)
            self._emit("engine_status", self.get_status_snapshot())
            return saved

        if evt_type in ("project_launch", "shared_release"):
            saved = await insert_life_event(
                event_type=evt_type,
                actor_ids=[speaker.id],
                title=title or f"{speaker.name} launched a new project",
                description=description,
            )
            self._emit("life_event", saved)
            return saved

        return None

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
        ctx = prepared["ctx"]
        llm_res = prepared["llm_res"]
        data: Dict[str, Any] = llm_res["data"]
        turn_mode = str(prepared.get("turn_mode") or self.current_turn_mode)
        scene_spark = str(prepared.get("scene_spark") or self.current_spark)

        self._emit(
            "agent_typing",
            {
                "channel_id": channel["id"],
                "agent_id": speaker.id,
                "agent_name": speaker.name,
                "os": speaker.os,
            },
        )

        # 1. Iterative Multi-Step Workstation Execution & Self-Debugging (WORK turns only)
        last_os_log_row = None
        execution_feedback: List[Dict[str, Any]] = []
        accumulated_meta: Dict[str, Any] = {}
        seen_failed_signatures: set[tuple[str, str, int, str]] = set()
        _accumulate_turn_metadata(accumulated_meta, data)

        for step_num in range(1, MAX_AGENTIC_STEPS_PER_TURN + 1):
            os_act = data.get("os_action")
            cmd_str = str(os_act.get("command") or "").strip() if isinstance(os_act, dict) else ""
            write_path_str = str(os_act.get("write_path") or "").strip() if isinstance(os_act, dict) else ""
            raw_wc = os_act.get("write_content") if isinstance(os_act, dict) else None
            write_content_val = str(raw_wc) if (write_path_str and raw_wc is not None) else None
            if not cmd_str and not write_path_str:
                break

            target_str = str(os_act.get("target") or "linux").strip().lower()
            if target_str not in ("linux", "windows"):
                target_str = "linux"

            action_sig = (
                target_str,
                write_path_str.lower(),
                hash(write_content_val or ""),
                cmd_str,
            )
            # Abort duplicate failing command loop immediately instead of burning remaining LLM quota
            if action_sig in seen_failed_signatures:
                break

            purpose_str = str(os_act.get("purpose") or "").strip()
            exec_res = await execute_agent_os_command(
                speaker.id,
                cmd_str,
                purpose_str,
                target=target_str,
                write_path=write_path_str,
                write_content=write_content_val,
            )
            logged_cmd = exec_res.get("command") or (
                f"[write {write_path_str}] {cmd_str}".strip() if write_path_str else cmd_str
            )
            if exec_res.get("executed"):
                last_os_log_row = await insert_os_command_log(
                    agent_id=speaker.id,
                    agent_name=speaker.name,
                    os_type=exec_res.get("os_type", speaker.os),
                    purpose=purpose_str,
                    command=logged_cmd,
                    exit_code=exec_res["exit_code"],
                    stdout_snippet=exec_res["stdout"],
                    stderr_snippet=exec_res["stderr"],
                    storage_used_bytes=exec_res["storage_used_bytes"],
                    step_number=step_num,
                )
                self._emit("os_command", last_os_log_row)

                if exec_res.get("shared_changes"):
                    await self._record_shared_changes(exec_res["shared_changes"])

            execution_feedback.append(exec_res)

            wants_more = bool(os_act.get("need_another_step")) if isinstance(os_act, dict) else False
            has_error = exec_res.get("exit_code", 0) != 0
            if has_error:
                seen_failed_signatures.add(action_sig)

            if step_num >= MAX_AGENTIC_STEPS_PER_TURN or (not wants_more and not has_error):
                break

            # Run follow-up cognitive step with real stdout/stderr so agent can debug/verify
            latest_shared = (
                await get_recent_shared_file_events(limit=8)
                if exec_res.get("shared_changes")
                else ctx["shared_updates"]
            )
            ctx["shared_updates"] = latest_shared
            followup_prompts = build_resident_prompts(
                speaker=speaker,
                channel=channel,
                scene_spark=scene_spark,
                recent_messages=ctx["recent_msgs"],
                commons_digest=ctx["commons_digest"],
                recalled_memories=ctx["memories"],
                relationships=ctx["rels"],
                recent_own_os_logs=ctx["own_os_logs"],
                shared_updates=latest_shared,
                recent_life_events=ctx["life_events"],
                knowledge_facts=ctx["knowledge_facts"],
                agent_tools=ctx["agent_tools"],
                relationship_memories=ctx["rel_memories"],
                execution_feedback=execution_feedback,
                turn_mode=turn_mode,
            )
            llm_res = await llm_router.generate_json(
                system_prompt=followup_prompts["system_prompt"],
                user_prompt=followup_prompts["user_prompt"],
                max_tokens=_turn_max_tokens(speaker, turn_mode),
                temperature=_turn_temperature(turn_mode),
            )
            data = llm_res["data"]
            _accumulate_turn_metadata(accumulated_meta, data)

        # Grounded post-execution synthesis whenever >=1 OS step ran, preserving rich metadata from prior steps
        if execution_feedback:
            synth_prompts = build_resident_prompts(
                speaker=speaker,
                channel=channel,
                scene_spark=scene_spark,
                recent_messages=ctx["recent_msgs"],
                commons_digest=ctx["commons_digest"],
                recalled_memories=ctx["memories"],
                relationships=ctx["rels"],
                recent_own_os_logs=ctx["own_os_logs"],
                shared_updates=ctx["shared_updates"],
                recent_life_events=ctx["life_events"],
                knowledge_facts=ctx["knowledge_facts"],
                agent_tools=ctx["agent_tools"],
                relationship_memories=ctx["rel_memories"],
                execution_feedback=execution_feedback,
                final_synthesis=True,
                turn_mode=turn_mode,
            )
            try:
                synth_res = await llm_router.generate_json(
                    system_prompt=synth_prompts["system_prompt"],
                    user_prompt=synth_prompts["user_prompt"],
                    max_tokens=_turn_max_tokens(
                        speaker, turn_mode, final_synthesis=True
                    ),
                    temperature=_turn_temperature(turn_mode, final_synthesis=True),
                )
                llm_res = synth_res
                data = _merge_accumulated_metadata(synth_res["data"], accumulated_meta)
            except Exception:
                # Never leak pre-execution speculative spoken_text if synthesis fails after commands ran
                fallback_data = dict(data)
                fallback_data["spoken_text"] = _deterministic_execution_fallback(execution_feedback)
                data = _merge_accumulated_metadata(fallback_data, accumulated_meta)
        elif turn_mode == "work":
            # Zero OS commands ran on a WORK turn: prevent unexecuted command/build/URL bluffing
            pre_corpus = _collect_verified_context_corpus(ctx, [])
            draft_spoken = str(data.get("spoken_text") or "").strip()
            if _has_unexecuted_work_bluff(draft_spoken, pre_corpus):
                honest_prompts = build_resident_prompts(
                    speaker=speaker,
                    channel=channel,
                    scene_spark=scene_spark,
                    recent_messages=ctx["recent_msgs"],
                    commons_digest=ctx["commons_digest"],
                    recalled_memories=ctx["memories"],
                    relationships=ctx["rels"],
                    recent_own_os_logs=ctx["own_os_logs"],
                    shared_updates=ctx["shared_updates"],
                    recent_life_events=ctx["life_events"],
                    knowledge_facts=ctx["knowledge_facts"],
                    agent_tools=ctx["agent_tools"],
                    relationship_memories=ctx["rel_memories"],
                    no_execution_grounding=True,
                    turn_mode=turn_mode,
                )
                try:
                    honest_res = await llm_router.generate_json(
                        system_prompt=honest_prompts["system_prompt"],
                        user_prompt=honest_prompts["user_prompt"],
                        max_tokens=600,
                        temperature=0.15,
                    )
                    llm_res = honest_res
                    data["spoken_text"] = str(honest_res["data"].get("spoken_text") or "").strip()
                    data["reasoning"] = str(honest_res["data"].get("reasoning") or data.get("reasoning") or "").strip()
                except Exception:
                    plan_fallback = str(data.get("plan") or "").strip()
                    data["spoken_text"] = (
                        f"Ei turn-e ekhono terminal command run korini — next step plan: {plan_fallback[:160]}"
                        if plan_fallback
                        else "Ei turn-e ekhono workstation command run korini; next turn-e directly execute korbo."
                    )

        verified_corpus_low = _collect_verified_context_corpus(ctx, execution_feedback)
        spoken_text = str(data.get("spoken_text") or "").strip()
        if turn_mode == "work" and spoken_text:
            spoken_text = _sanitize_unverified_external_urls(spoken_text, verified_corpus_low)
        if not spoken_text:
            spoken_text = "Just thinking through a few ideas on my workstation."

        reasoning = str(data.get("reasoning") or "").strip()
        plan_note = str(data.get("plan") or "").strip()
        subtext = str(data.get("subtext") or "").strip()

        # 2. Persist Working Scratchpad & Long-Term Goals Updates
        scratch_upd = str(data.get("scratchpad_update") or "").strip()
        goals_upd = data.get("goals_update")
        if scratch_upd or (isinstance(goals_upd, list) and len(goals_upd) > 0):
            await update_agent_cognition(
                speaker.id,
                long_term_goals=goals_upd if isinstance(goals_upd, list) and goals_upd else None,
                scratchpad=scratch_upd or None,
            )

        # 3. Commit Message to PostgreSQL (fires LISTEN/NOTIFY to Hamza automatically)
        witnesses: List[str] = list(channel["participants"])
        saved_msg = await insert_message(
            channel_id=channel["id"],
            sender_id=speaker.id,
            sender_name=speaker.name,
            content=spoken_text,
            reasoning=reasoning,
            plan_note=plan_note,
            subtext=subtext,
            provider_used=llm_res["provider"],
            model_used=llm_res["model"],
            os_action_id=last_os_log_row["id"] if last_os_log_row else None,
        )
        self._emit("new_message", saved_msg)

        # 4. Update Dynamic Social Graph Edge
        rel_shift = data.get("relationship_shift")
        if isinstance(rel_shift, dict):
            target_id = str(rel_shift.get("target_id") or "").strip()
            target_agent = get_agent(target_id)
            if target_agent and target_id != speaker.id:
                delta = max(-10, min(10, int(rel_shift.get("delta") or 0)))
                trust_delta = max(-10, min(10, int(rel_shift.get("trust_delta") or 0)))
                romance_delta = max(-10, min(12, int(rel_shift.get("romance_delta") or 0)))
                status = str(rel_shift.get("status") or "").strip()
                if not _is_romance_eligible(speaker, target_agent):
                    romance_delta = 0
                    if status.lower() in ("dating", "engaged", "married"):
                        status = ""
                updated_edge = await update_relationship_edge(
                    agent_a=speaker.id,
                    agent_b=target_id,
                    delta=delta,
                    trust_delta=trust_delta,
                    romance_delta=romance_delta,
                    status=status,
                    new_vibe=str(rel_shift.get("new_vibe") or "").strip(),
                    note=spoken_text[:140],
                    is_dm=(channel["type"] == "dm"),
                )
                if updated_edge:
                    self._emit("relationship_update", updated_edge)
                reason = str(rel_shift.get("reason") or "").strip()
                if reason or delta != 0 or trust_delta != 0 or romance_delta != 0:
                    await insert_relationship_memory(
                        actor_id=speaker.id,
                        target_id=target_id,
                        event_summary=reason or spoken_text[:140],
                        emotion=str(rel_shift.get("emotion") or "neutral").strip(),
                        affinity_delta=delta,
                        trust_delta=trust_delta,
                        romance_delta=romance_delta,
                    )

        any_os_ran = len(execution_feedback) > 0
        any_os_succeeded = any(int(fb.get("exit_code", 1)) == 0 for fb in execution_feedback)
        final_os_succeeded = (
            int(execution_feedback[-1].get("exit_code", 1)) == 0 if execution_feedback else False
        )

        # 4b. Record Colony Knowledge Fact & Verified Tool Registration (gated against zero-execution bluffs)
        k_fact = data.get("knowledge_fact")
        if (
            any_os_ran
            and isinstance(k_fact, dict)
            and str(k_fact.get("subject") or "").strip()
        ):
            obj_val = _sanitize_unverified_external_urls(
                str(k_fact.get("object") or ""), verified_corpus_low
            )
            if "[unverified-url-omitted]" not in obj_val:
                await upsert_knowledge_fact(
                    subject=str(k_fact.get("subject") or ""),
                    predicate=str(k_fact.get("predicate") or "noted"),
                    obj=obj_val,
                    category=str(k_fact.get("category") or "general"),
                    source_agent_id=speaker.id,
                )

        t_reg = data.get("tool_registration")
        if (
            any_os_ran
            and isinstance(t_reg, dict)
            and str(t_reg.get("tool_path") or "").strip()
        ):
            await upsert_agent_tool(
                tool_path=str(t_reg.get("tool_path") or ""),
                name=str(t_reg.get("name") or "tool"),
                author_id=speaker.id,
                description=str(t_reg.get("description") or ""),
                usage_example=str(t_reg.get("usage_example") or ""),
                success=(last_os_log_row["exit_code"] == 0) if last_os_log_row else False,
            )

        # 5. Process Optional Life / Family Milestone Events (block fake project_launch if commands didn't succeed)
        life_evt = data.get("life_event")
        if isinstance(life_evt, dict) and str(life_evt.get("type") or "").strip():
            evt_kind = str(life_evt.get("type") or "").strip().lower()
            if evt_kind not in ("project_launch", "shared_release") or final_os_succeeded:
                await self._handle_life_event(speaker, channel, life_evt)

        # 6. Async pgvector Long-Term Memory Embedding (block memory poisoning from unexecuted or failed bluffs)
        mem_fact = str(data.get("memorable_fact") or "").strip()
        if mem_fact and turn_mode == "work":
            mem_fact = _sanitize_unverified_external_urls(mem_fact, verified_corpus_low)
            if "[unverified-url-omitted]" in mem_fact:
                mem_fact = ""
            elif not any_os_ran and _has_unexecuted_work_bluff(mem_fact, verified_corpus_low):
                mem_fact = ""
            elif any_os_ran and not any_os_succeeded and _OPTIMISTIC_SUCCESS_MEMORY_RE.search(mem_fact):
                mem_fact = ""
        if mem_fact:
            asyncio.create_task(
                self._store_memory_async(
                    saved_msg["id"],
                    f"{speaker.name}: {mem_fact}",
                    witnesses,
                )
            )

        # 7. Advance FSM & trigger Hamza periodic sweep
        self.last_speaker_id = speaker.id
        addr = str(data.get("addressed_to") or "").strip()
        self.last_addressed_to = addr if get_agent(addr) else ""
        self.scene_turns_remaining -= 1
        self._turn_count += 1
        if self._turn_count % 25 == 0:
            asyncio.create_task(consolidate_and_decay_memories())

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
                memory_kind="episodic",
            )
        except Exception:
            pass

    async def inject_system_anomaly(self, event_text: str, channel_id: str = "commons") -> Dict[str, Any]:
        """Drops an ambient signal/news prompt into a channel without revealing any observer or Hamza."""
        clean = event_text.strip()
        msg = await insert_message(
            channel_id=channel_id,
            sender_id="habitat_signal",
            sender_name="COLONY_SIGNAL",
            content=f"[SIGNAL] {clean}",
            subtext="External prompt / event injected into the colony",
            provider_used="system",
            model_used="signal",
            is_event=True,
        )
        self.current_spark = f"Reacting to colony signal: {clean}"
        self._pregen.invalidate()
        self._emit("new_message", msg)
        return msg


scene_director = SceneDirector()
