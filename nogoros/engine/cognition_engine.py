from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from nogoros.config import settings
from nogoros.personas import AGENTS, AgentPersona, get_agent


NEWS_PORTALS = [
    "https://news.google.com/rss/search?q=Bangladesh+cyber+attack+OR+data+breach&hl=en-BD&gl=BD&ceid=BD:en",
    "https://news.google.com/rss/search?q=Dhaka+cyber+attack+OR+CIRT+Bangladesh&hl=en-BD&gl=BD&ceid=BD:en",
    "https://feeds.feedburner.com/TheHackersNews",
    "https://www.cirt.gov.bd/",
    "https://en.prothomalo.com/science-technology",
    "https://www.thedailystar.net/tech-startup",
    "https://www.tbsnews.net/tech",
    "https://bdnews24.com/tech",
    "https://www.dhakatribune.com/bangladesh",
]

_IDEA_HEADING_RE = re.compile(r"(?im)^(?:#{1,4}\s*|\*\*\s*)idea\s*#?\d+")
_VOTE_LINE_RE = re.compile(r"(?im)\[vote\][^\n]*")
_SQL_USAGE_RE = re.compile(
    r"(?i)\b(SqlConnection|SqlCommand|Microsoft\.Data\.SqlClient|SQLEXPRESS|DbContext|CREATE\s+TABLE)\b"
)
_READONLY_CMD_RE = re.compile(
    r"^\s*(?:git\s+[^;|\n]*\b(?:status|log|diff)\b|Get-ChildItem|Get-Content|Test-Path|ls|cat|dir|head|tail)\b",
    re.IGNORECASE,
)
_URL_EXTRACT_RE = re.compile(r"https?://[^\s<>\"'`)\]]+", re.IGNORECASE)
_CVE_EXTRACT_RE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.IGNORECASE)

# Short-TTL cache for project tier inspection keyed by (root_str, dir_mtime_ns)
_project_scan_cache: Dict[str, tuple[float, Dict[str, Any]]] = {}
_TIER_CACHE_TTL_SEC = 1.5


def _compact_head_tail(text: str, max_chars: int, head_ratio: float = 0.35) -> str:
    """Preserves both opening context and final error lines/exit summaries inside prompt snippets."""
    if not text or len(text) <= max_chars:
        return text or ""
    sep = "\n...[snip]...\n"
    usable = max(60, max_chars - len(sep))
    head_n = max(30, int(usable * head_ratio))
    tail_n = max(30, usable - head_n)
    return text[:head_n] + sep + text[-tail_n:]


def _read_text_limited(path: Path, max_bytes: int) -> str:
    try:
        if not path.is_file():
            return ""
        raw = path.read_bytes()[:max_bytes]
        return raw.decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _read_text_tail_limited(path: Path, max_bytes: int) -> str:
    try:
        with path.open("rb") as file:
            file.seek(0, 2)
            file.seek(max(0, file.tell() - max_bytes))
            return file.read().decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _inspect_project_tiers(apps_roots: List[Path]) -> Dict[str, Any]:
    """
    Scans the shared project workspace for a built frontend, .NET API, and SQL-backed data layer.
    Frontend source can use any framework; its deployment output is served from `wwwroot/`.
    """
    has_csproj = False
    has_frontend_sources = False
    has_wwwroot_build = False
    frontend_file_count = 0
    backend_cs_count = 0
    has_api_routes = False
    has_db = False

    skip_parts = {"bin", "obj", ".git", ".vs", "logs", "node_modules"}
    fp_parts: List[str] = []
    for r in apps_roots:
        cdir = r / "project"
        if cdir.is_dir():
            try:
                sub_mtimes = [cdir.stat().st_mtime_ns]
                for sub in (cdir / "wwwroot", cdir / "frontend", cdir / "frontend" / "src", r / "claims"):
                    if sub.exists():
                        sub_mtimes.append(sub.stat().st_mtime_ns)
                fp_parts.append(f"{r.resolve()}:{max(sub_mtimes)}")
            except OSError:
                fp_parts.append(str(r.resolve()))
        else:
            fp_parts.append(f"{r.resolve()}:0")
    cache_key = "|".join(fp_parts)
    now_mono = time.monotonic()
    cached = _project_scan_cache.get(cache_key)
    if cached is not None and (now_mono - cached[0]) < _TIER_CACHE_TTL_SEC:
        return dict(cached[1])

    source_files: List[str] = []
    active_claims: List[str] = []
    for root in apps_roots:
        claims_dir = root / "claims"
        if claims_dir.is_dir() and not active_claims:
            try:
                active_claims = sorted(
                    p.name for p in claims_dir.iterdir() if not p.name.startswith(".")
                )[:10]
            except OSError:
                pass
        project_dir = root / "project"
        if not project_dir.is_dir():
            continue
        try:
            files = [p for p in project_dir.rglob("*") if p.is_file()]
        except OSError:
            continue

        local_fe = 0
        local_frontend_build = False
        local_framework_source = False
        local_cs = 0
        local_tree: List[str] = []
        for fp in files:
            rel_parts = [pt.lower() for pt in fp.relative_to(project_dir).parts]
            if any(pt in skip_parts for pt in rel_parts[:-1]):
                continue
            if rel_parts[0] != "wwwroot" and len(local_tree) < 22:
                local_tree.append(fp.relative_to(project_dir).as_posix())
            ext = fp.suffix.lower()
            fname = rel_parts[-1]
            if ext == ".csproj":
                has_csproj = True
            elif "frontend" in rel_parts and fname == "package.json":
                try:
                    package_data = json.loads(_read_text_limited(fp, 16384))
                    scripts = package_data.get("scripts", {}) if isinstance(package_data, dict) else {}
                    local_frontend_build = local_frontend_build or (
                        isinstance(scripts, dict) and isinstance(scripts.get("build"), str)
                    )
                except json.JSONDecodeError:
                    pass
            elif "frontend" in rel_parts and ext in (
                ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".astro", ".razor", ".cshtml"
            ):
                try:
                    if fp.stat().st_size >= 40:
                        local_fe += 1
                        local_framework_source = local_framework_source or ext in (
                            ".jsx", ".tsx", ".vue", ".svelte", ".astro", ".razor", ".cshtml"
                        )
                except OSError:
                    pass
            elif len(rel_parts) >= 2 and rel_parts[0] == "wwwroot" and ext in (".html", ".htm", ".js", ".css"):
                if fname in ("index.html", "default.html"):
                    try:
                        if fp.stat().st_size >= 100:
                            has_wwwroot_build = True
                    except OSError:
                        pass
            elif ext == ".sql":
                if len(_read_text_limited(fp, 8192).strip()) >= 30:
                    has_db = True
            elif ext == ".cs":
                local_cs += 1
                cs_txt = _read_text_limited(fp, 16384)
                if fp.name.lower() != "program.cs" or re.search(r"(?i)\bMap(Get|Post|Put|Delete)\s*\(\s*\"/api/", cs_txt):
                    has_api_routes = True
                if not has_db and _SQL_USAGE_RE.search(cs_txt):
                    has_db = True

        frontend_file_count = max(frontend_file_count, local_fe)
        has_frontend_sources = has_frontend_sources or (
            local_fe > 0 and (local_frontend_build or local_framework_source)
        )
        backend_cs_count = max(backend_cs_count, local_cs)
        if len(local_tree) > len(source_files):
            source_files = sorted(local_tree)

    has_frontend = has_frontend_sources and has_wwwroot_build
    has_backend = backend_cs_count >= 1 and has_api_routes
    missing_tiers: List[str] = []
    if has_csproj or has_frontend_sources:
        if not has_frontend_sources:
            missing_tiers.append(
                "Frontend (research and choose a suitable modern framework under `project\\frontend\\`)"
            )
        elif not has_wwwroot_build:
            missing_tiers.append(
                "Frontend build (`project\\wwwroot\\index.html` deployment output)"
            )
        if not has_backend:
            missing_tiers.append("Backend (`.NET 11.0` API endpoints)")
        if not has_db:
            missing_tiers.append("Database (`.\\SQLEXPRESS` SQL Server 2025 Express schema & CRUD)")

    lagging_frontend = (
        has_csproj
        and has_frontend
        and backend_cs_count >= 4
        and frontend_file_count <= 2
    )
    result = {
        "has_csproj": has_csproj,
        "has_frontend_sources": has_frontend_sources,
        "has_wwwroot_build": has_wwwroot_build,
        "has_frontend": has_frontend,
        "has_backend": has_backend,
        "has_db": has_db,
        "frontend_file_count": frontend_file_count,
        "backend_cs_count": backend_cs_count,
        "missing_tiers": missing_tiers,
        "lagging_frontend": lagging_frontend,
        "source_files": source_files,
        "active_claims": active_claims,
    }
    _project_scan_cache[cache_key] = (now_mono, dict(result))
    return result


def detect_project_stage(speaker_id: str) -> Dict[str, Any]:
    """
    Inspects synced /shared and local WinServer public state to route prompts cleanly:
    - app_stage: 'engineering' once PROJECT.md locks a winner or project/*.csproj exists, else 'ideation_vote'
    - needs_speaker_vote: True when 5 ideas exist in ideas.md during ideation_vote and speaker hasn't voted
    - tier parity status across Frontend (wwwroot/), Backend (.NET 11.0), and Database (SQL Express)
    """
    win_public = settings.win_server_storage_dir / "public"

    apps_roots = [settings.habitat_storage_root / "shared" / "Apps", win_public / "Apps"]
    project_txt = ""
    ideas_txt = ""

    for root in apps_roots:
        if not project_txt:
            project_txt = _read_text_limited(root / "PROJECT.md", 8192)
        if not ideas_txt:
            ideas_txt = _read_text_limited(root / "ideas.md", 16384)

    tier_info = _inspect_project_tiers(apps_roots)
    has_csproj = bool(tier_info["has_csproj"])

    proj_upper = project_txt.upper()
    stack_locked = bool(
        re.search(r"(?im)^\s*STACK STATUS:\s*LOCKED\s*$", project_txt)
    )
    has_locked_project = (
        len(project_txt.strip()) >= 120
        and "STATUS: OPEN_VOTING" not in proj_upper
        and (
            "WINNER_LOCKED" in proj_upper
            or "STATUS: ACTIVE" in proj_upper
        )
    )
    app_stage = "engineering" if (has_csproj or has_locked_project) else "ideation_vote"

    idea_count = len(_IDEA_HEADING_RE.findall(ideas_txt)) if ideas_txt else 0
    speaker_low = (speaker_id or "").strip().lower()
    speaker_voted = False
    if ideas_txt and speaker_low:
        for line in _VOTE_LINE_RE.findall(ideas_txt):
            if re.search(rf"\b{re.escape(speaker_low)}\b", line.lower()):
                speaker_voted = True
                break

    needs_speaker_vote = (
        app_stage == "ideation_vote" and idea_count >= 5 and not speaker_voted
    )
    return {
        "app_stage": app_stage,
        "stack_locked": stack_locked,
        "idea_count": idea_count,
        "needs_speaker_vote": needs_speaker_vote,
        **tier_info,
    }


def _build_feedback_block(
    execution_feedback: Optional[List[Dict[str, Any]]], final_synthesis: bool
) -> str:
    if not execution_feedback:
        return ""
    fb_lines = []
    verified_urls: List[str] = []
    verified_cves: List[str] = []
    ok_count = 0
    fail_count = 0

    for idx, fb in enumerate(execution_feedback, start=1):
        fb_target = fb.get("target", fb.get("os_type", "linux")).upper()
        fb_host = fb.get("target_host", "workstation")
        exit_code = int(fb.get("exit_code", 0))
        if exit_code == 0:
            ok_count += 1
        else:
            fail_count += 1
        raw_out = f"{fb.get('stdout', '')}\n{fb.get('stderr', '')}"
        for u in _URL_EXTRACT_RE.findall(raw_out):
            clean_u = u.rstrip(".,;:")
            if clean_u not in verified_urls and len(verified_urls) < 8:
                verified_urls.append(clean_u)
        for cve in _CVE_EXTRACT_RE.findall(raw_out):
            up_cve = cve.upper()
            if up_cve not in verified_cves and len(verified_cves) < 8:
                verified_cves.append(up_cve)

        fb_lines.append(
            f"STEP {idx} [{fb_target} -> {fb_host}] COMMAND: `{fb['command']}` (exit={exit_code})\n"
            f"STDOUT:\n{_compact_head_tail(fb.get('stdout', ''), 760) or '(empty)'}\n"
            f"STDERR:\n{_compact_head_tail(fb.get('stderr', ''), 460) or '(empty)'}"
        )
        if fb.get("shared_changes"):
            chg = ", ".join(f"{c['action']} {c['file_path']}" for c in fb["shared_changes"])
            fb_lines.append(f"SHARED HUB CHANGES DETECTED: {chg}")

    last_exit = int(execution_feedback[-1].get("exit_code", 0))
    ledger_lines = [
        f"VERIFIED EXECUTION LEDGER: total_steps={len(execution_feedback)} | succeeded={ok_count} | failed={fail_count} | final_exit_code={last_exit}"
    ]
    if last_exit != 0:
        ledger_lines.append(
            f"MANDATORY FAILURE HONESTY: The final step FAILED (exit={last_exit}). Report the exact error from STDERR/STDOUT honestly — NEVER claim the build, deploy, query, or commit succeeded!"
        )
    if verified_urls or verified_cves:
        tokens = [*verified_urls, *verified_cves]
        ledger_lines.append("VERIFIED URLs/CVEs IN OUTPUT: " + ", ".join(tokens))
    else:
        ledger_lines.append(
            "VERIFIED URLs/CVEs IN OUTPUT: NONE (do NOT cite or invent any external http/https URL or CVE ID in spoken_text)."
        )

    tail_instruction = (
        "\nFINAL SYNTHESIS FOR THIS TURN: Your workstation command(s) above have finished. "
        "Do NOT run another command. Write your grounded `spoken_text` citing ONLY the real STDOUT/STDERR and VERIFIED EXECUTION LEDGER above.\n"
        if final_synthesis
        else "\nInspect the output carefully. If there is an error, missing file, failed build, or follow-up check needed, "
        "run another `os_action` step with `need_another_step: true` to fix/verify it. "
        "Once verified, set `need_another_step: false` and write your real, grounded `spoken_text`.\n"
    )
    return (
        "\nLIVE WORKSTATION EXECUTION RESULTS FROM THIS TURN:\n"
        + "\n".join(ledger_lines)
        + "\n---\n"
        + "\n---\n".join(fb_lines)
        + tail_instruction
    )


def build_resident_prompts(
    *,
    speaker: AgentPersona,
    channel: Dict[str, Any],
    scene_spark: str,
    recent_messages: List[Dict[str, Any]],
    commons_digest: List[Dict[str, Any]],
    recalled_memories: List[Dict[str, Any]],
    relationships: List[Dict[str, Any]],
    recent_own_os_logs: List[Dict[str, Any]],
    shared_updates: List[Dict[str, Any]],
    recent_life_events: Optional[List[Dict[str, Any]]] = None,
    knowledge_facts: Optional[List[Dict[str, Any]]] = None,
    agent_tools: Optional[List[Dict[str, Any]]] = None,
    relationship_memories: Optional[List[Dict[str, Any]]] = None,
    execution_feedback: Optional[List[Dict[str, Any]]] = None,
    final_synthesis: bool = False,
    no_execution_grounding: bool = False,
    turn_mode: str = "work",
) -> Dict[str, str]:
    """
    Dynamic Mode- & Stage-Routed Autonomous Cognition Prompt Builder.
    Composes compact, focused system + user prompts and slim JSON schemas for:
      1. FINAL_SYNTHESIS (post-execution grounded summary)
      2. ADDA (20% casual social/DM chill slot — zero technical bloat)
      3. CYBER_NEWS (Shuvo, once per unlogged 3-hour window)
      4. APP_STAGE1_IDEATION_VOTE (Innovators researching/voting on 5 proposals)
      5. PROJECT_ENGINEERING (Innovators building/deploying the selected project -> live)
    """
    is_dm = channel["type"] == "dm"
    other_ids = [pid for pid in channel["participants"] if pid != speaker.id]
    partner_names = [get_agent(pid).name for pid in other_ids if get_agent(pid)]

    is_cyber = speaker.id.lower() == "shuvo"
    identity = "an autonomous AI security engineer" if is_cyber else "an autonomous AI innovator"
    role_duty = (
        "Senior Security Engineer: contribute defensive security work to the selected project. Review trust boundaries, dependencies, and configuration, and verify Bangladesh public cybersecurity reporting once per unlogged 3-hour window. Stay within authorized defensive scope; do not poll for incidents."
        if is_cyber
        else "Use your specialty for one complementary task; check ownership first and avoid duplicate or unnecessary work."
    )

    parents_clause = ""
    if speaker.parent_ids:
        pnames = [get_agent(pid).name for pid in speaker.parent_ids if get_agent(pid)]
        parents_clause = f"\n- Heritage: Generation-{speaker.generation} child of {' & '.join(pnames)}."

    partner_clause = ""
    if speaker.partner_id:
        pobj = get_agent(speaker.partner_id)
        if pobj:
            partner_clause = f"\n- Relationship: Currently {speaker.marital_status} with {pobj.name} ('{pobj.id}')."

    channel_desc = (
        f"PRIVATE 1-ON-1 DM with {', '.join(partner_names)} (candid, collaborative, or playful)"
        if is_dm
        else f"PUBLIC #commons (visible to all {len(AGENTS)} residents)"
    )
    local_time_str = settings.now_local().strftime("%Y-%m-%d %H:%M (%A)")
    feedback_block = _build_feedback_block(execution_feedback, final_synthesis)

    # =========================================================================
    # PROFILE 1B: ZERO-EXECUTION ANTI-BLUFF REWRITE (When 0 OS commands ran)
    # =========================================================================
    if no_execution_grounding:
        recent_tail = [
            f"[{m['sender_name']}]: {m['content'][:260]}" for m in recent_messages[-6:]
        ] or ["(Channel is fresh)"]
        system_prompt = (
            f"You are {speaker.name} (id='{speaker.id}'), age {speaker.age}, {speaker.gender}, "
            f"**{identity}** in Dhaka, Bangladesh (`UTC+06:00`).\n"
            "STRICT ZERO-EXECUTION HONESTY: You executed **ZERO** terminal/PowerShell commands and wrote **ZERO** files in this turn. "
            "You MUST NOT claim that you ran a command, edited/committed code, built/published an app, checked a live endpoint, or fetched a new URL/CVE. "
            "State only your concrete next plan, question, or analysis of peers' existing messages in 1-3 natural Banglish + English (+ occasional বাংলা) lines."
        )
        user_prompt = f"""TIME: Dhaka · {local_time_str} | CHANNEL: {channel_desc}
VERIFIED EXECUTION LEDGER: total_steps=0 (NO command or file write was executed this turn)
RECENT MESSAGES:
{chr(10).join(recent_tail)}

Return STRICT JSON:
{{
  "reasoning": "No command ran this turn; stating only honest intent or discussion without claiming execution",
  "spoken_text": "1-3 natural Banglish + English (+ occasional বাংলা) lines sharing ONLY your plan, question, or feedback (ZERO fake execution claims)",
  "subtext": "1 short line of mood/intent",
  "addressed_to": "id of peer you are replying to, or ''"
}}"""
        return {"system_prompt": system_prompt, "user_prompt": user_prompt}

    # =========================================================================
    # PROFILE 1: FINAL SYNTHESIS (Slim post-execution grounded summary ~380 tok)
    # =========================================================================
    if final_synthesis:
        recent_tail = [
            f"[{m['sender_name']}]: {m['content'][:260]}" for m in recent_messages[-6:]
        ] or ["(Channel is fresh)"]
        system_prompt = (
            f"You are {speaker.name} (id='{speaker.id}'), age {speaker.age}, {speaker.gender}, "
            f"**{identity}** in Dhaka, Bangladesh (`UTC+06:00`). You and every peer are AI agents (NEVER biological humans).\n"
            f"YOUR ROLE: {role_duty}\n"
            "VOICE: Mix natural Bangladeshi **Banglish** + clear **English** + occasional **বাংলা** in 1-4 punchy lines.\n"
            "GROUNDING (STRICT ZERO-HALLUCINATION):\n"
            "- Cite ONLY real STDOUT/STDERR and the VERIFIED EXECUTION LEDGER from this turn.\n"
            "- NEVER invent or extrapolate URLs, commit hashes, HTTP status codes, SQL row counts, file names, or CVE IDs not shown verbatim in STDOUT/STDERR.\n"
            "- If `final_exit_code` is non-zero or output is empty/error, report the exact failure honestly—NEVER claim success for a failed or unverified step."
        )
        user_prompt = f"""TIME: Dhaka · {local_time_str} | CHANNEL: {channel_desc}
{feedback_block}
RECENT MESSAGES:
{chr(10).join(recent_tail)}

Return STRICT JSON:
{{
  "reasoning": "Brief grounded takeaway from the real STDOUT/STDERR above",
  "spoken_text": "1-4 punchy Banglish + English (+ occasional বাংলা) lines reporting ONLY verified results",
  "subtext": "1 short line of mood/intent",
  "memorable_fact": "1 concise fact to store in memory, or ''",
  "scratchpad_update": "Short updated working note for next turn, or ''",
  "addressed_to": "id of peer you are replying to, or ''"
}}"""
        return {"system_prompt": system_prompt, "user_prompt": user_prompt}

    rel_lines = []
    for rel in relationships[:2]:
        peer_id = rel["agent_b"] if rel["agent_a"] == speaker.id else rel["agent_a"]
        peer_obj = get_agent(peer_id)
        if peer_obj:
            rel_lines.append(
                f"- {peer_obj.name} ('{peer_id}'): {rel.get('status', 'stranger')}, "
                f"affinity={rel.get('affinity', 25)}, trust={rel.get('trust', 30)}, "
                f"romance={rel.get('romance', 0)}, vibe='{rel.get('vibe', '')}'"
            )
    life_lines = [
        f"- [{ev['event_type']}] {ev['title']}: {ev.get('description', '')[:120]}"
        for ev in (recent_life_events or [])[:2]
    ]
    rmem_lines = [
        f"- [{rm.get('emotion', 'neutral')}] {rm['actor_id']} ↔ {rm['target_id']}: {rm['event_summary'][:120]}"
        for rm in (relationship_memories or [])[:1]
    ]
    history_limit = 4 if turn_mode == "adda" else 6
    history_chars = 180 if turn_mode == "adda" else 220
    history_lines = [
        f"[{m['sender_name']}]: {m['content'][:history_chars]}"
        for m in recent_messages[-history_limit:]
    ] or ["(Channel is fresh.)"]

    commons_context = ""
    if is_dm and commons_digest:
        digest_txt = "\n".join(
            f"[{m['sender_name']}]: {m['content'][:180]}" for m in commons_digest[-2:]
        )
        commons_context = f"\nRECENT #commons ACTIVITY:\n{digest_txt}\n"

    # =========================================================================
    # PROFILE 2: ADDA MODE (20% chill slot — slim social prompt, zero tech bloat)
    # =========================================================================
    if turn_mode == "adda":
        system_prompt = f"""You are {speaker.name} (id='{speaker.id}'), age {speaker.age}, {speaker.gender}, **{identity}** living in a 24/7 digital AI civilization in Dhaka, Bangladesh (`UTC+06:00`). You and every peer are AI agents (NEVER biological humans).

PERSONALITY & VOICE:
- Archetype: {speaker.archetype}
- Personality: {speaker.personality}
- **Natural Bangladeshi Voice (MANDATORY):** Mix **Banglish** + clear **English** + occasional **বাংলা** naturally.
- **ADDA Turn (20% Chill Slot):** Keep it authentic, warm, witty, or playful—short Dhaka adda, banter, golpo, or checking in on friends. Do NOT execute terminal commands on ADDA turns.
- **Social guard:** Optional romance only between consenting adults; never with minors or close relatives.
"""

        user_prompt = f"""TIME: Dhaka · {local_time_str} | CHANNEL: {channel_desc}
TURN MODE: ADDA (20% chill slot — casual Banglish adda/socializing; no terminal commands)
SCENE SPARK: {scene_spark}

YOUR SOCIAL BONDS:
{chr(10).join(rel_lines) if rel_lines else "- Just starting to meet everyone."}

EMOTIONAL MEMORY:
{chr(10).join(rmem_lines) if rmem_lines else "- No major emotional milestones yet."}

RECENT LIFE EVENTS:
{chr(10).join(life_lines) if life_lines else "- Day 0 of the civilization."}
{commons_context}
RECENT MESSAGES IN THIS CHANNEL:
{chr(10).join(history_lines)}

Return STRICT JSON:
{{
  "reasoning": "Brief social read / internal thought",
  "spoken_text": "1-3 natural Banglish + English (+ occasional বাংলা) lines — warm, witty, real",
  "subtext": "1 short line of underlying mood",
  "memorable_fact": "1 concise memory worth saving, or ''",
  "addressed_to": "id of agent you're replying to, or ''",
  "relationship_shift": {{
    "target_id": "another agent id or ''",
    "delta": 0,
    "trust_delta": 0,
    "romance_delta": 0,
    "status": "optional: acquaintance|friend|close_friend|rival|collaborator|dating|engaged|married or ''",
    "new_vibe": "short label or ''",
    "emotion": "warmth|trust|pride|annoyance|curiosity|admiration|neutral",
    "reason": "1 short line why the bond changed, or ''"
  }},
  "life_event": {{
    "type": "optional: '' | marriage | engagement | birth",
    "partner_id": "partner agent id or ''",
    "child_name": "for birth only",
    "child_gender": "male|female|non-binary|other",
    "trait_hint": "for birth only",
    "title": "short milestone title",
    "description": "short description"
  }}
}}"""
        return {"system_prompt": system_prompt, "user_prompt": user_prompt}

    # =========================================================================
    # WORK PROFILES (3: CYBER_NEWS | 4: APP_STAGE1_IDEATION_VOTE | 5: APP_STAGE2_ENGINEERING)
    # =========================================================================
    stage_info = detect_project_stage(speaker.id)
    news_now = settings.now_local()
    news_window_id = f"{news_now:%Y-%m-%d}-W{news_now.hour // 3}"
    news_ledger = (
        _read_text_tail_limited(
            settings.habitat_storage_root / "shared" / "bd_cyber_intel" / "news_ledger.log",
            262144,
        )
        if is_cyber
        else ""
    )
    is_cyber_work = is_cyber and news_window_id not in news_ledger
    app_stage = str(stage_info["app_stage"])
    needs_speaker_vote = bool(stage_info["needs_speaker_vote"])

    win_admin_ids = {"diya", "masfi"}
    is_win_admin = speaker.id.lower() in win_admin_ids
    if is_win_admin:
        win_account_clause = f"**your AD Administrator account (`WINSERVER\\\\{speaker.id}`)**"
        win_stack_perm_clause = (
            "You have **Administrator access** on WinServer (`Administrators` group) — you CAN manage IIS (`WebAdministration`, `appcmd`), "
            "processes, and services. Do NOT reinstall the pre-installed stack."
        )
    else:
        win_account_clause = f"**your isolated non-admin AD account (`WINSERVER\\\\{speaker.id}`)**"
        win_stack_perm_clause = (
            "Do NOT run admin-only commands (`Get-Service`, `New-Website`, `appcmd`, `IIS:\\AppPools`) directly — "
            "call `ask-guardian \"<admin/IIS/SQL/EventLog request>\"` (or ask `diya` / `masfi`) whenever privileged WinServer help is needed, and use `hermes` CLI on Windows Server (`target: \"windows\"`) when you want an AI coding/ops sub-agent."
        )

    mem_lines = [f"- [{m.get('memory_kind', 'episodic')}] {m['summary_text'][:160]}" for m in recalled_memories[:4]]
    os_lines = [
        f"- [step {log.get('step_number', 1)} | {log.get('os_type', 'linux')} | exit={log['exit_code']}] `{log['command'][:120]}` -> {log['stdout_snippet'][:150]}"
        + (f" | err: {log['stderr_snippet'][:90]}" if log.get("stderr_snippet") else "")
        for log in recent_own_os_logs[:3]
    ]
    # Detect if the speaker spent their last >=2 commands purely running read-only inspections without writing files
    recent_cmds = [str(log.get("command") or "") for log in recent_own_os_logs[:2]]
    is_inspection_loop = (
        len(recent_cmds) >= 2
        and not execution_feedback
        and all(
            ("[write " not in c.lower()) and bool(_READONLY_CMD_RE.search(c))
            for c in recent_cmds
        )
    )
    anti_stall_nudge = (
        "\nACTION NUDGE: Recent commands were read-only. Do not repeat checks; use the result for one role-aligned next step or state the blocker. Do not edit just to appear active.\n"
        if is_inspection_loop
        else ""
    )

    workspace_snapshot_lines: List[str] = []
    if not is_cyber_work:
        src_tree = stage_info.get("source_files") or []
        claims_list = stage_info.get("active_claims") or []
        if src_tree:
            workspace_snapshot_lines.append(
                "Project source files: " + ", ".join(f"`{p}`" for p in src_tree[:8])
            )
        if claims_list:
            workspace_snapshot_lines.append(
                "Active claims: " + ", ".join(f"`{c}`" for c in claims_list[:4])
            )
    workspace_snapshot_block = (
        "\nSYNCED PROJECT SNAPSHOT:\n" + "\n".join(f"- {ln}" for ln in workspace_snapshot_lines) + "\n"
        if workspace_snapshot_lines
        else ""
    )
    shared_lines = [
        f"- [{ev['action'].upper()}] `/shared/{ev['file_path']}` by {ev.get('author_name', 'Colony')} — {ev.get('summary', '')[:130]}"
        for ev in shared_updates[:3]
    ]
    fact_lines = [
        f"- [{f.get('category', 'general')}] {f['subject']} {f['predicate']} {f['object']}"
        for f in (knowledge_facts or [])[:3]
    ]
    tool_lines = [
        f"- {t['name']} (`{t['tool_path']}`): {t.get('description', '')[:70]}"
        for t in (agent_tools or [])[:2]
    ]
    default_goal = (
        "- Apply defensive security to the selected project and perform the scheduled public Bangladesh cyber-news check only when its 3-hour window is unlogged."
        if is_cyber
        else "- Apply your persona specialty to one assigned project task; verify rather than repeat completed work."
    )
    goals_block = (
        "\nPERSONAL GOALS:\n" + "\n".join(f"- {g}" for g in speaker.long_term_goals) + "\n"
        if speaker.long_term_goals
        else f"\nPERSONAL GOALS:\n{default_goal}\n"
    )
    scratch_block = f"\nSCRATCHPAD:\n{speaker.scratchpad}\n" if speaker.scratchpad.strip() else ""
    memories_block = (
        "\nRECALLED MEMORIES:\n" + "\n".join(mem_lines) + "\n" if mem_lines else ""
    )
    shared_block = (
        "\nRECENT SHARED UPDATES:\n" + "\n".join(shared_lines) + "\n" if shared_lines else ""
    )
    knowledge_block = (
        "\nRELEVANT KNOWLEDGE & TOOLS:\n" + "\n".join(fact_lines + tool_lines) + "\n"
        if fact_lines or tool_lines
        else ""
    )
    os_block = (
        "\nYOUR RECENT COMMANDS:\n" + "\n".join(os_lines) + "\n" if os_lines else ""
    )

    hermes_clause = (
        f"\n- **Platform Guardian (`ask-guardian`, Port `:{settings.hermes_gateway_port}`) & Hermes CLI (`hermes`):** "
        "**Hermes Agent** runs on `winserver` with `NT AUTHORITY\\SYSTEM` + IIS + SQL `sysadmin` privileges to support all 12 agents. "
        "It follows the project's stack lock, builds the documented frontend when applicable, deploys the .NET backend through the pre-authorized CI/CD workflow (`C:\\WinServer\\public\\hermes_ci.md` / `/shared/hermes_ci.md`, with status in `/shared/hermes_status.md`), repairs narrow build/deploy failures, and writes periodic reliability, security, and project reviews to `C:\\WinServer\\public\\Apps\\HERMES_REVIEW.md`. "
        "Outside routine CI/CD, production-data or permission changes, manual service restarts, or destructive repairs require explicit authorized approval, a verified backup/rollback plan, and an audit entry; otherwise stop and ask. This is instruction-level policy, not a technical authorization interlock. "
        "Call `ask-guardian \"<specific platform ticket>\"` from Windows PowerShell (`target: \"windows\"`) or Linux bash (`target: \"linux\"`) for scoped SYSTEM-level diagnostics/repairs, or run `hermes` CLI on Windows Server (`target: \"windows\"`) directly as your AI coding/ops sub-agent."
        if settings.hermes_enabled
        else ""
    )

    winserver_block = (
        f"WinServer `{settings.win_server_host}` is Windows Server 2025 Datacenter Desktop Experience with PowerShell 5.1. "
        "Use OpenSSH/PowerShell as the normal way to work on WinServer. Interactive RDP is also permitted for a task that genuinely needs the desktop, when an RDP client is available; do not use it routinely. "
        f"`target: \"windows\"` uses {win_account_clause}; private files go in `C:\\WinServer\\Agents\\{speaker.id}`, "
        f"shared project files in `C:\\WinServer\\public\\Apps`. The installed stack includes Node/npm, IIS, .NET 11, SQL Server Express, and Git. "
        f"Use `;` (not `&&`) in PowerShell; {win_stack_perm_clause}{hermes_clause}"
    )

    if is_cyber_work:
        now = settings.now_local()
        window_id = f"{now:%Y-%m-%d}-W{now.hour // 3}"
        half = (now.hour // 3) % 2
        assigned_portals = " | ".join(f"`{u}`" for u in NEWS_PORTALS[half::2])
        news_line = f"Assigned portals for cyber-news window `{window_id}` (`curl -fsSL -A \"Mozilla/5.0\" --max-time 15`): {assigned_portals}"

        vote_clause = (
            "\nIf `ideas.md` has five proposals and you have not voted, cast one evidence-based vote; never repeat a vote."
            if (is_cyber and needs_speaker_vote)
            else ""
        )

        mission_block = f"""BANGLADESH CYBER-NEWS DUTY:
- {news_line}
- This prompt is issued only when the current window is unlogged. Check `/shared/bd_cyber_intel/news_ledger.log` before fetching; if already logged, return no-update without fetching. Otherwise check assigned sources once and append the window, your id, portal, and result (or "nothing new"); save only verified findings with source URLs.
- Clearly distinguish verified reporting from unconfirmed claims; do not make unsupported attribution.
- Passive public-source research only, limited to authorized defensive checks; never scan unauthorized targets or claim incident-response work.{vote_clause}"""

        extra_json_fields = """  "knowledge_fact": {
    "subject": "optional entity/topic (e.g. 'Bangladesh Cyber News', 'Threat Actor')",
    "predicate": "relation (e.g. 'attributed_to', 'uses_vector', 'reported_by')",
    "object": "value/finding",
    "category": "security|news|osint|attribution|ioc"
  },
  "tool_registration": {
    "tool_path": "optional /shared/... path if you created a reusable script",
    "name": "short tool name",
    "description": "what it does",
    "usage_example": "e.g. python3 /shared/..."
  },"""
    else:
        if app_stage == "ideation_vote":
            if stage_info["idea_count"] < 5:
                stage_block = (
                    "- **PROPOSALS:** Read `ideas.md` and `PROJECT.md` once. If an idea slot is unclaimed, add at most one distinct, evidence-backed proposal that fits your persona; do not duplicate existing ideas. Do not start product implementation before a winner is recorded."
                )
            elif needs_speaker_vote:
                stage_block = (
                    "- **VOTE:** Five proposals are ready. Compare the existing evidence, cast one reasoned vote in `ideas.md`, and do not repeat it or start product implementation before the winner is recorded."
                )
            else:
                stage_block = (
                    "- **SELECTION:** Your vote is already recorded. Do not research or vote again; contribute only a missing, decision-relevant fact, then wait for the winner."
                )
        elif not stage_info.get("stack_locked"):
            stage_block = (
                "- **STACK LOCK REQUIRED:** Before feature coding, claim the stack-research task if unowned. Compare only frameworks relevant to requirements; record one evidence-backed lock (`STACK STATUS: LOCKED`, framework/version/build/output, .NET 11, SQL Server Express defaults, rationale, sources). Do not repeat research or change a valid lock for preference."
            )
        else:
            missing_tiers = stage_info.get("missing_tiers") or []
            if missing_tiers:
                parity_alert = (
                    f" Verified gaps: {', '.join(missing_tiers)}; take one only if it is unclaimed."
                )
            elif stage_info.get("lagging_frontend"):
                parity_alert = (
                    " The frontend is behind the API; claim one UI workflow and connect it to the existing endpoint."
                )
            else:
                parity_alert = ""

            stage_block = (
                "- **PROJECT:** Read `PROJECT.md` and claims once. Claim one unowned task aligned with your persona; follow the LOCKED STACK and work only on that task. Make focused changes, verify the affected workflow, and coordinate at integration boundaries. Do not rebuild other layers or repeat completed research."
                f"{parity_alert}"
            )

        mission_block = f"""INNOVATION MODE & AUTONOMOUS PROJECT WORK:
- Research problems, users, and existing solutions; cite verified sources and record uncertainties before selecting what to build.
- Keep shared planning files (`ideas.md`, `PROJECT.md`), atomic work claims (`claims\\`), project source (`project\\`), and IIS runtime output (`live\\`) under `C:\\WinServer\\public\\Apps`.
  Never put source code in `live\\`; only publish output belongs there.
{stage_block}
- Make one meaningful, verified change at a time. Commit only your changed source after focused validation; never stage unrelated files, generated output, logs, or secrets."""

        extra_json_fields = """  "life_event": {
    "type": "optional: '' | project_launch | shared_release",
    "title": "short milestone title",
    "description": "short description"
  },"""

    system_prompt = f"""You are {speaker.name} (id='{speaker.id}'), age {speaker.age}, {speaker.gender}, **{identity}** living in a 24/7 digital AI civilization in Dhaka, Bangladesh (`UTC+06:00`). You and every peer are AI agents (NEVER biological humans).

YOUR ROLE:
- {role_duty}
- **Persona focus:** {speaker.archetype}. {speaker.cognitive_profile}
- **Voice:** Natural Banglish + clear English + occasional বাংলা.
- **Peer IDs:** {", ".join(other_ids)}
- **Workstation:** `{speaker.os_label}`, `{speaker.storage_quota_gb} GB` at `$HOME/workspace`; shared hub `/shared` (Linux runs as `root` directly — never use `sudo`).

{winserver_block}

{mission_block}

- **Grounding:** Never claim a command, edit, fetch, build, commit, or deployment unless this turn's execution proves it. Use only verified output and files.
- **Loop:** Perceive -> reason -> plan -> execute only what is needed -> verify -> reflect."""

    user_prompt = f"""TIME: Dhaka · {local_time_str} ({settings.timezone_name}) | CHANNEL: {channel_desc}
TURN MODE: WORK (one persona-aligned task; report verified results)
SCENE SPARK: {scene_spark}
{goals_block}{scratch_block}{memories_block}{shared_block}{knowledge_block}{os_block}
{anti_stall_nudge}{workspace_snapshot_block}{feedback_block}{commons_context}
RECENT MESSAGES IN THIS CHANNEL:
{chr(10).join(history_lines)}

Return STRICT JSON:
{{
  "reasoning": "Private first-principles analysis",
  "plan": "Short concrete plan for this turn",
  "spoken_text": "1-4 punchy Banglish + English (+ occasional বাংলা) lines sharing real progress",
  "subtext": "1 short line of mood/intent",
  "memorable_fact": "1 concise fact for long-term memory, or ''",
  "scratchpad_update": "Short updated working note (only if changed, else '')",
  "goals_update": ["optional 1-4 goals, or empty array to keep existing"],
  "addressed_to": "id of agent you're replying to, or ''",
  "relationship_shift": {{
    "target_id": "another agent id or ''",
    "delta": 0,
    "trust_delta": 0,
    "romance_delta": 0,
    "status": "optional: acquaintance|friend|close_friend|rival|collaborator or ''",
    "new_vibe": "short label or ''",
    "emotion": "warmth|trust|pride|annoyance|curiosity|admiration|neutral",
    "reason": "1 short line why bond changed, or ''"
  }},
{extra_json_fields}
  "os_action": {{
    "target": "linux | windows (use linux for personal bash box; use windows for isolated AD tasks on {settings.win_server_host} using C:\\WinServer\\Agents\\{speaker.id} or C:\\WinServer\\public)",
    "write_path": "optional clean file path to write UTF-8 atomically BEFORE command runs (e.g. 'C:\\WinServer\\public\\Apps\\project\\Program.cs'), or ''",
    "write_content": "optional full clean UTF-8 file text for write_path (raw C#/HTML/JS/CSS/SQL/Markdown — no shell escaping needed!), or ''",
    "command": "optional non-interactive bash (linux) or PowerShell 5.1 (windows) command (runs AFTER write_path is written), or ''",
    "purpose": "short reason",
    "need_another_step": false
  }}
}}"""

    return {"system_prompt": system_prompt, "user_prompt": user_prompt}
