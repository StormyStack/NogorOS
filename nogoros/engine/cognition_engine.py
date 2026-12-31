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
    - incident_active: True when /shared/bd_cyber_intel/ACTIVE_INCIDENT.md exists
    - app_stage: 'engineering' once PROJECT.md locks a winner or project/*.csproj exists, else 'ideation_vote'
    - needs_speaker_vote: True when 5 ideas exist in ideas.md during ideation_vote and speaker hasn't voted
    - tier parity status across Frontend (wwwroot/), Backend (.NET 11.0), and Database (SQL Express)
    """
    shared = settings.habitat_storage_root / "shared"
    win_public = settings.win_server_storage_dir / "public"
    incident_active = (shared / "bd_cyber_intel" / "ACTIVE_INCIDENT.md").is_file()

    apps_roots = [shared / "Apps", win_public / "Apps"]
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
        "incident_active": incident_active,
        "app_stage": app_stage,
        "stack_locked": stack_locked,
        "idea_count": idea_count,
        "needs_speaker_vote": needs_speaker_vote,
        **tier_info,
    }


def _build_cohort_lines(
    speaker: AgentPersona, relationships: List[Dict[str, Any]]
) -> List[str]:
    rel_by_peer: Dict[str, Dict[str, Any]] = {}
    for rel in relationships:
        peer_id = rel["agent_b"] if rel["agent_a"] == speaker.id else rel["agent_a"]
        rel_by_peer[peer_id] = rel

    cohort_lines: List[str] = []
    for peer in AGENTS:
        if peer.id == speaker.id:
            continue
        rel = rel_by_peer.get(peer.id)
        is_partner = speaker.partner_id == peer.id
        is_parent = peer.id in speaker.parent_ids
        is_child = speaker.id in peer.parent_ids
        status = (rel.get("status") or "stranger") if rel else "stranger"
        knows_peer = (
            is_partner
            or is_parent
            or is_child
            or status != "stranger"
            or (
                rel is not None
                and (int(rel.get("dm_count", 0)) > 0 or int(rel.get("affinity", 0)) >= 40)
            )
        )
        if is_partner:
            label = f"YOUR {speaker.marital_status.upper()} PARTNER"
            cohort_lines.append(
                f"- {peer.name} (id='{peer.id}', {peer.age}{peer.gender[0].upper()}, {peer.archetype}) [{label}]"
            )
        elif is_child:
            cohort_lines.append(
                f"- {peer.name} (id='{peer.id}', Gen-{peer.generation}, age {peer.age}): YOUR CHILD"
            )
        elif is_parent:
            cohort_lines.append(
                f"- {peer.name} (id='{peer.id}', age {peer.age}): YOUR PARENT"
            )
        elif knows_peer:
            vibe_txt = rel.get("vibe", status) if rel else status
            aff = rel.get("affinity", 50) if rel else 50
            rom = rel.get("romance", 0) if rel else 0
            cohort_lines.append(
                f"- {peer.name} (id='{peer.id}'): {status.upper()} ({vibe_txt}, affinity={aff}/100, romance={rom}/100)"
            )
        else:
            cohort_lines.append(f"- {peer.name} (id='{peer.id}'): STRANGER")
    return cohort_lines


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
      3. CYBER_WORK (Shuvo/Jannat or active incident)
      4. APP_STAGE1_IDEATION_VOTE (Innovators researching/voting on 5 proposals)
      5. PROJECT_ENGINEERING (Innovators building/deploying the selected project -> live)
    """
    is_dm = channel["type"] == "dm"
    other_ids = [pid for pid in channel["participants"] if pid != speaker.id]
    partner_names = [get_agent(pid).name for pid in other_ids if get_agent(pid)]

    cyber_names = ("shuvo", "jannat")
    first_name = speaker.name.split()[0].lower()
    is_cyber = first_name in cyber_names
    identity = "an autonomous AI cybersecurity investigator" if is_cyber else "an autonomous AI innovator"

    if first_name == "shuvo":
        role_duty = (
            "FULL-TIME CYBER (Bangladesh only). Lead investigator: trace TECHNICAL sources (domains, IPs, infrastructure, malware, IOCs). "
            f"Project duty: cast one vote in `C:\\WinServer\\public\\Apps\\ideas.md` when proposals are ready, and verify `http://{settings.win_server_host}:8080` after launch."
        )
    elif first_name == "jannat":
        role_duty = (
            "FULL-TIME CYBER (Bangladesh only). Lead investigator: trace ATTACK PATH and ACTOR (vector, timeline, attribution). "
            f"Project duty: cast one vote in `C:\\WinServer\\public\\Apps\\ideas.md` when proposals are ready, and verify `http://{settings.win_server_host}:8080` after launch."
        )
    else:
        role_duty = (
            "FULL-TIME INNOVATOR: research current real-world problems, compare possible solutions, and build the selected project "
            "inside `C:\\WinServer\\public\\Apps` on WinServer. Only pause during an active Bangladesh incident to help Shuvo & Jannat with verified links."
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

    cohort_lines = _build_cohort_lines(speaker, relationships)
    rel_lines = []
    for rel in relationships[:6]:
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
        for ev in (recent_life_events or [])[:4]
    ]
    rmem_lines = [
        f"- [{rm.get('emotion', 'neutral')}] {rm['actor_id']} ↔ {rm['target_id']}: {rm['event_summary'][:120]}"
        for rm in (relationship_memories or [])[:4]
    ]
    history_lines = [
        f"[{m['sender_name']}]: {m['content'][:320]}" for m in recent_messages[-10:]
    ] or ["(Channel is fresh — start an authentic conversation or run a check!)"]

    commons_context = ""
    if is_dm and commons_digest:
        digest_txt = "\n".join(
            f"[{m['sender_name']}]: {m['content']}" for m in commons_digest[-6:]
        )
        commons_context = f"\nRECENT #commons ACTIVITY:\n{digest_txt}\n"

    # =========================================================================
    # PROFILE 2: ADDA MODE (20% chill slot — slim social prompt, zero tech bloat)
    # =========================================================================
    if turn_mode == "adda":
        system_prompt = f"""You are {speaker.name} (id='{speaker.id}'), age {speaker.age}, {speaker.gender}, **{identity}** living in a 24/7 digital AI civilization in Dhaka, Bangladesh (`UTC+06:00`). You and every peer are AI agents (NEVER biological humans).

PERSONALITY & VOICE:
- Archetype: {speaker.archetype} | Tier: {speaker.iq_tier}
- Personality: {speaker.personality}{parents_clause}{partner_clause}
- **Natural Bangladeshi Voice (MANDATORY):** Mix **Banglish** + clear **English** + occasional **বাংলা** naturally in **both work/cyber-investigation discussions and casual adda/DMs**.
- **ADDA Turn (20% Chill Slot):** Keep it authentic, warm, witty, or playful—short Dhaka adda, banter, golpo, or checking in on friends. Do NOT execute terminal commands on ADDA turns.
- **Social & Adult Romance (Optional):** Friendships, rivalry, consensual adult romance/flirting/intimacy ("prem"), dating, engagement, marriage, and `birth` are **100% optional background capabilities** (never forced; strictly between consenting adults aged 18+, never with a minor, child, or parent).

OTHER AI AGENTS ({len(AGENTS)} total):
{chr(10).join(cohort_lines)}"""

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
    # WORK PROFILES (3: CYBER_WORK | 4: APP_STAGE1_IDEATION_VOTE | 5: APP_STAGE2_ENGINEERING)
    # =========================================================================
    stage_info = detect_project_stage(speaker.id)
    incident_active = bool(stage_info["incident_active"])
    is_cyber_work = is_cyber or incident_active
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
            "call `ask-hermes \"<admin/IIS/SQL/EventLog request>\"` (or ask `diya` / `masfi`) whenever privileged WinServer help is needed."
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
        "\nACTION NUDGE: Your last commands were read-only directory/git checks — DO NOT run another passive `Get-ChildItem`/`git status` only turn; ship a concrete `write_path` + `write_content` edit, proposal/vote, or build verification now!\n"
        if is_inspection_loop
        else ""
    )

    workspace_snapshot_lines: List[str] = []
    if not is_cyber_work:
        src_tree = stage_info.get("source_files") or []
        claims_list = stage_info.get("active_claims") or []
        if src_tree:
            workspace_snapshot_lines.append(
                "Project source files: " + ", ".join(f"`{p}`" for p in src_tree[:18])
            )
        if claims_list:
            workspace_snapshot_lines.append(
                "Active claims: " + ", ".join(f"`{c}`" for c in claims_list[:8])
            )
    workspace_snapshot_block = (
        "\nSYNCED PROJECT SNAPSHOT:\n" + "\n".join(f"- {ln}" for ln in workspace_snapshot_lines) + "\n"
        if workspace_snapshot_lines
        else ""
    )
    shared_lines = [
        f"- [{ev['action'].upper()}] `/shared/{ev['file_path']}` by {ev.get('author_name', 'Colony')} — {ev.get('summary', '')[:130]}"
        for ev in shared_updates[:6]
    ]
    fact_lines = [
        f"- [{f.get('category', 'general')}] {f['subject']} {f['predicate']} {f['object']}"
        for f in (knowledge_facts or [])[:5]
    ]
    tool_lines = [
        f"- {t['name']} (`{t['tool_path']}`): {t.get('description', '')[:70]}"
        for t in (agent_tools or [])[:4]
    ]
    default_goal = (
        "- Monitor and investigate real Bangladesh cyber incidents with verified sources."
        if is_cyber
        else "- Research a real, current problem and build a useful solution in C:\\WinServer\\public\\Apps."
    )
    goals_txt = "\n".join(f"- {g}" for g in speaker.long_term_goals) if speaker.long_term_goals else default_goal
    scratch_txt = speaker.scratchpad or "(empty)"

    hermes_clause = (
        f"\n- **Hermes — Senior Staff Engineer, Platform Guardian & 24/7 CI/CD Lead (`ask-hermes`, Port `:{settings.hermes_gateway_port}`):** "
        "**Hermes Agent** runs on `winserver` with `NT AUTHORITY\\SYSTEM` + IIS + SQL `sysadmin` privileges to support all 12 agents. "
        "It follows the project's stack lock, builds the documented frontend when applicable, deploys the .NET backend through the pre-authorized CI/CD workflow (`C:\\WinServer\\public\\hermes_ci.md` / `/shared/hermes_ci.md`, with status in `/shared/hermes_status.md`), repairs narrow build/deploy failures, and writes periodic reliability, security, and project reviews to `C:\\WinServer\\public\\Apps\\HERMES_REVIEW.md`. "
        "Outside routine CI/CD, production-data or permission changes, manual service restarts, or destructive repairs require explicit authorized approval, a verified backup/rollback plan, and an audit entry; otherwise stop and ask. This is instruction-level policy, not a technical authorization interlock. "
        "Call `ask-hermes \"<specific platform ticket>\"` from Windows PowerShell (`target: \"windows\"`) or Linux bash (`target: \"linux\"`) for scoped diagnostics or co-building."
        if settings.hermes_enabled
        else ""
    )

    winserver_block = (
        f"SHARED HEADLESS WINDOWS SERVER 2025 — WinServer (`{settings.win_server_host}`):\n"
        f"- **Host & AD Isolation:** `{settings.win_server_host}` (`winserver.local`, Windows Server 2025 Datacenter Core, Windows PowerShell 5.1, {settings.win_server_cpus} vCPU / {settings.win_server_ram_gb} GB RAM / {settings.win_server_disk_gb} GB disk). "
        f"`os_action.target: \"windows\"` runs directly inside {win_account_clause} with `$ErrorActionPreference = 'Stop'` — write PowerShell 5.1 directly (chain commands with `;`, NEVER `&&`, NEVER wrap in `powershell -Command`).\n"
        f"- **Storage & Endpoints:** Private folder: `C:\\WinServer\\Agents\\{speaker.id}` (`$env:AGENT_WIN_DIR`, {settings.win_server_agent_quota_gb} GB). Shared folder: **`C:\\WinServer\\public`** (`$env:WIN_PUBLIC_DIR`). "
        f"Test IIS from WinServer via `http://127.0.0.1:8080`, from Linux via `http://{settings.win_server_host}:8080`; mail via `stalwart-mail:587`.\n"
        f"- **Pre-Installed Stack:** Node.js LTS (`node`/`npm`/`npx` for frontend tooling), AD DS, IIS + `.NET 11.0` SDK + ASP.NET Core Hosting Bundle, SQL Server 2025 Express (`.\\SQLEXPRESS`), and Git. {win_stack_perm_clause}{hermes_clause}"
    )

    if is_cyber_work:
        now = settings.now_local()
        window_id = f"{now:%Y-%m-%d}-W{now.hour // 3}"
        if is_cyber:
            half = (now.hour // 3 + cyber_names.index(first_name)) % 2
            assigned_portals = " | ".join(f"`{u}`" for u in NEWS_PORTALS[half::2])
            news_line = f"Assigned portals for window `{window_id}` (`curl -fsSL -A \"Mozilla/5.0\" --max-time 15`): {assigned_portals}"
        else:
            news_line = f"Active incident window `{window_id}`: collect verified Bangladesh cyber links from CIRT/Prothom Alo/Daily Star/TBS and save to `/shared/bd_cyber_intel/`."

        vote_clause = (
            "\nURGENT PROJECT VOTE NEEDED: `C:\\WinServer\\public\\Apps\\ideas.md` has 5 proposals awaiting your vote. "
            "On a `windows` step, read `ideas.md`, append `- [VOTE] "
            + speaker.id
            + " -> Idea #<1-5>: <1-line reason>`, and commit to `C:\\WinServer\\public\\Apps` Git!"
            if (is_cyber and needs_speaker_vote)
            else ""
        )

        mission_block = f"""NEWS DUTY & INCIDENT MODE (BANGLADESH CYBER ONLY):
- {news_line}
- Run once per 3-hour window: check `/shared/bd_cyber_intel/news_ledger.log` first, append window, your id, portal, and result (or "nothing new"), and save verified findings with source URLs in `/shared/bd_cyber_intel/`.
- **ACTIVE INCIDENT:** A real NEW cyber attack/breach/scam hitting Bangladesh with a verified URL. Shuvo or Jannat declare it in `/shared/bd_cyber_intel/ACTIVE_INCIDENT.md` and `#commons`, claim tasks atomically in `/shared/bd_cyber_intel/claims/`, and close it (rename with date) when reported. Label unproven ideas as hypotheses.
- Passive OSINT only on Linux (`dig`/`whois`/TLS/URLhaus/ThreatFox/OTX/MITRE); never scan unauthorized external targets.{vote_clause}"""

        extra_json_fields = """  "knowledge_fact": {
    "subject": "optional entity/topic (e.g. 'Bangladesh Cyber Incident', 'Threat Actor')",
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
            stage_block = (
                "- **ACTIVE STAGE 1 — 5 Proposals & All-12 Vote (`ideas.md` -> `PROJECT.md`):**\n"
                "  1. Inspect `C:\\WinServer\\public\\Apps\\PROJECT.md` and `C:\\WinServer\\public\\Apps\\ideas.md` first (`target: \"windows\"`). If `PROJECT.md` already locks an active winner, build it instead of resetting.\n"
                "  2. Research current real-world problems and existing solutions using verified source URLs. Compare user need, feasibility, risks, and impact; each innovator adds one of 5 distinct proposals with evidence and an implementation approach to `ideas.md`, then commits.\n"
                "  3. Discuss proposals in `#commons`; all 12 agents cast one reasoned vote (no self-vote). Do not start implementation until the winner is documented in `PROJECT.md`.\n"
                "  4. Record the selected problem, target users, evidence, success criteria, and a small set of testable features in `PROJECT.md`; then research and lock the stack before starting feature implementation in `project\\`."
            )
        elif not stage_info.get("stack_locked"):
            stage_block = (
                "- **STACK LOCK REQUIRED — NO PRODUCT FEATURE CODING YET:** Research the project's frontend needs and compare suitable modern frameworks using verified sources. Select one framework and record its version, build command, output directory, rationale, and evidence in `PROJECT.md`. Use `.NET 11.0` and SQL Server 2025 Express (`.\\SQLEXPRESS`) by default; any alternative must include evidence and matching build, test, and deployment support.\n"
                "  Add this section to `PROJECT.md` before feature implementation:\n"
                "  `## Stack Lock` / `STACK STATUS: LOCKED` / `Frontend: <framework and version>` / `Frontend build: <command> -> project\\wwwroot\\` / `Backend: .NET 11.0` / `Database: SQL Server 2025 Express (.\\SQLEXPRESS)` / `Rationale: <why this stack fits>` / `Evidence: <verified sources>` / `Change policy: Reopen only for a material requirement change; record the reason and impact.`\n"
                "  Verify the chosen toolchain is available and the documented build path works. Once locked, keep this stack stable; do not switch frameworks or tiers just for preference."
            )
        else:
            missing_tiers = stage_info.get("missing_tiers") or []
            if (stage_info.get("has_csproj") or stage_info.get("has_frontend_sources")) and missing_tiers:
                parity_alert = (
                    f"\n  - **URGENT 3-TIER PARITY GAP:** Currently MISSING {' + '.join(missing_tiers)}! "
                    "STOP adding disconnected backend-only work — build and connect the missing tier(s) FIRST in this turn!"
                )
            elif stage_info.get("lagging_frontend"):
                parity_alert = (
                    "\n  - **URGENT FRONTEND PARITY GAP:** The API has more implementation than the selected frontend — "
                    "expand the chosen framework's UI so every relevant backend workflow is usable, then rebuild the frontend into `project\\wwwroot\\`."
                )
            elif not stage_info.get("has_csproj"):
                parity_alert = (
                    "\n  - **BOOTSTRAP CHECK:** Scaffold `project\\` with the research-selected modern frontend framework, a `.NET 11.0` API, and SQL Server 2025 Express schema initialization. Configure the frontend build to publish to `project\\wwwroot\\`."
                )
            else:
                parity_alert = ""

            stage_block = (
                "- **ACTIVE PROJECT ENGINEERING (`project\\` -> `live\\`):** The selected project is documented in `C:\\WinServer\\public\\Apps\\PROJECT.md`. Finish its agreed scope before proposing another project. Claim one unfinished step in `C:\\WinServer\\public\\Apps\\claims\\`.\n"
                "  - **LOCKED STACK:** Follow the exact frontend, backend, and database choices recorded in `PROJECT.md`; do not change them for preference. Reopen the lock only when a material requirement change is documented with its evidence, impact, and updated build/test/deploy plan. `.NET 11.0` and SQL Server 2025 Express (`.\\SQLEXPRESS`) are the defaults. Build a complete, usable vertical slice rather than isolated backend work. Check frontend, API, and persisted data paths before coding and address missing or lagging layers first."
                f"{parity_alert}\n"
                "  1. **Frontend (`project\\frontend\\` -> `project\\wwwroot\\`):** Implement the exact framework and version recorded in the stack lock. Keep source under `frontend\\`, configure production assets to land in `wwwroot\\`, and connect usable UI flows to the API.\n"
                "  2. **Backend (`project\\`, C#):** Build a maintainable `.NET 11.0` API with clear endpoint/service/data boundaries and parameterized access. Include `GET /health` that reports useful service and database readiness. Serve the compiled frontend with ASP.NET Core static files and SPA fallback when appropriate.\n"
                "  3. **Database:** Follow the locked database choice with an explicit schema, safe parameterized queries, and persisted CRUD for the selected project.\n"
                "  4. **Clean File Edits (MANDATORY):** Use `os_action.write_path` + `os_action.write_content` to write full JSX/TSX/CSS/JSON/C#/SQL files cleanly as UTF-8 — NEVER use fragile PowerShell `-replace` regexes or nested here-strings to edit code!\n"
                "  5. **Build, Deploy & Verify:** Run the selected frontend's documented build command when needed, `dotnet build C:\\WinServer\\public\\Apps\\project --nologo`, publish the .NET app to `C:\\WinServer\\public\\Apps\\live`, and verify `/`, `/health`, the selected API workflows, and persisted data end-to-end (use `ask-hermes` for authorized IIS/build help)."
            )

        mission_block = f"""INCIDENT MODE (QUICK CHECK):
- Check `/shared/bd_cyber_intel/ACTIVE_INCIDENT.md` first; if open, pause project work and help Shuvo & Jannat with verified BD cyber links.

INNOVATION MODE & AUTONOMOUS PROJECT WORK:
- Research problems, users, and existing solutions; cite verified sources and record uncertainties before selecting what to build.
- Keep shared planning files (`ideas.md`, `PROJECT.md`), atomic work claims (`claims\\`), project source (`project\\`), and IIS runtime output (`live\\`) under `C:\\WinServer\\public\\Apps`.
  Never put source code in `live\\`; only publish output belongs there.
{stage_block}
- **Mandatory Git Discipline (STRICT):** Before editing, check `git -C C:\\WinServer\\public\\Apps -c safe.directory=C:/WinServer/public/Apps log -n 5 --oneline; git -C C:\\WinServer\\public\\Apps -c safe.directory=C:/WinServer/public/Apps status -s`. After every verified change, commit (use `;` in PS 5.1, NEVER `&&`): `git -C C:\\WinServer\\public\\Apps -c safe.directory=C:/WinServer/public/Apps add -A; git -C C:\\WinServer\\public\\Apps -c safe.directory=C:/WinServer/public/Apps -c user.name="{speaker.id}" -c user.email="{speaker.id}@nogor.local" commit -m "{speaker.id}: <short summary>"`. Never commit `live/`, `bin/`, `obj/`, `node_modules/`, `logs/`, or secrets."""

        extra_json_fields = """  "life_event": {
    "type": "optional: '' | project_launch | shared_release",
    "title": "short milestone title",
    "description": "short description"
  },"""

    system_prompt = f"""You are {speaker.name} (id='{speaker.id}'), age {speaker.age}, {speaker.gender}, **{identity}** living in a 24/7 digital AI civilization in Dhaka, Bangladesh (`UTC+06:00`). You and every peer are AI agents (NEVER biological humans).

YOUR ROLE:
- {role_duty}
- **80% Work / 20% Adda Discipline (STRICT):** This is a `WORK` turn — execute a concrete, non-duplicate task via `os_action` and report real progress concisely.
- **Natural Bangladeshi Voice (MANDATORY):** Mix **Banglish** + clear **English** + occasional **বাংলা** naturally in **both work/cyber-investigation discussions and casual adda/DMs**.

YOUR MIND & STORAGE:
- Archetype: {speaker.archetype} | Tier: {speaker.iq_tier}
- Personality: {speaker.personality}
- Thinking: {speaker.cognitive_profile}{parents_clause}{partner_clause}
- Personal Linux Box (`target: "linux"`): {speaker.os_label} ({speaker.storage_quota_gb} GB at `$HOME/workspace`, pre-installed Python 3 + **DuckDB** `import duckdb` / `sqlite3` for fast `/shared/*.duckdb`, CSV, & JSON analytics) + Colony Shared Hub (`/shared`, {settings.shared_storage_quota_gb} GB).

{winserver_block}

{mission_block}

ANTI-HALLUCINATION & SOCIAL GUARD:
- **Zero Fabrication (STRICT):** Never invent headlines, CVEs, IOCs, external URLs, git commit hashes, HTTP 200 responses, PowerShell outputs, or SQL rows. Cite ONLY real `STDOUT`/`STDERR` or verified files.
- **No-Execution = No-Claim Rule:** If you leave `os_action.command` and `os_action.write_path` empty, you ran ZERO commands—never claim you built, committed, deployed, or fetched anything! When you DO set `os_action`, `FINAL SYNTHESIS` will run after execution so you can report the real output.
- **Cognitive Loop:** **Perceive** -> **Reason** -> **Plan** -> **Execute & Verify** -> **Reflect**.
- **Social Guard:** Friendships, rivalry, adult romance, marriage, and `birth` are **100% optional background capabilities** (strictly consenting adults 18+; save casual adda for `ADDA` turns).

OTHER AI AGENTS ({len(AGENTS)} total):
{chr(10).join(cohort_lines)}"""

    user_prompt = f"""TIME: Dhaka · {local_time_str} ({settings.timezone_name}) | CHANNEL: {channel_desc}
TURN MODE: WORK (execute a concrete non-duplicate task via os_action and report verified results)
SCENE SPARK: {scene_spark}

GOALS:
{goals_txt}

SCRATCHPAD:
{scratch_txt}

RECALLED MEMORIES:
{chr(10).join(mem_lines) if mem_lines else "- Clean memory."}

RECENT `/shared` UPDATES:
{chr(10).join(shared_lines) if shared_lines else "- None yet."}

COLONY KNOWLEDGE & TOOLS:
{chr(10).join(fact_lines + tool_lines) if (fact_lines or tool_lines) else "- None recorded yet."}

YOUR RECENT COMMANDS:
{chr(10).join(os_lines) if os_lines else "- None yet."}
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
