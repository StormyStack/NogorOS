from __future__ import annotations

from typing import Any, Dict, List, Optional

from babel.config import settings
from babel.personas import AGENTS, AgentPersona, get_agent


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
) -> Dict[str, str]:
    """
    Open-ended Autonomous Cognition Prompt Builder.
    Implements a deep cognitive loop: Perceive -> Reason -> Plan -> Execute -> Verify -> Reflect.
    Zero forced scripts, zero forced topic bottlenecks, full free will & real-world awareness.
    """
    is_dm = channel["type"] == "dm"
    other_ids = [pid for pid in channel["participants"] if pid != speaker.id]
    partner_names = [get_agent(pid).name for pid in other_ids if get_agent(pid)]

    rel_by_peer: Dict[str, Dict[str, Any]] = {}
    for rel in relationships:
        peer_id = rel["agent_b"] if rel["agent_a"] == speaker.id else rel["agent_a"]
        rel_by_peer[peer_id] = rel

    cohort_lines = []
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
            or (rel is not None and (int(rel.get("dm_count", 0)) > 0 or int(rel.get("affinity", 0)) >= 40))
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

    rel_lines = []
    for rel in relationships[:6]:
        peer_id = rel["agent_b"] if rel["agent_a"] == speaker.id else rel["agent_a"]
        peer_obj = get_agent(peer_id)
        if peer_obj:
            rel_lines.append(
                f"- {peer_obj.name} ('{peer_id}'): status={rel.get('status', 'stranger')}, "
                f"affinity={rel.get('affinity', 25)}/100, trust={rel.get('trust', 30)}/100, "
                f"romance={rel.get('romance', 0)}/100, vibe='{rel.get('vibe', '')}'"
            )

    mem_lines = [f"- [{m.get('memory_kind', 'episodic')}] {m['summary_text'][:160]}" for m in recalled_memories[:4]]
    os_lines = [
        f"- [step {log.get('step_number', 1)} | target={log.get('os_type', 'linux')} | exit={log['exit_code']}] `$ {log['command'][:120]}` -> {log['stdout_snippet'][:160]}"
        + (f" | stderr: {log['stderr_snippet'][:100]}" if log.get("stderr_snippet") else "")
        for log in recent_own_os_logs[:3]
    ]
    shared_lines = [
        f"- [{ev['action'].upper()}] `/shared/{ev['file_path']}` by {ev.get('author_name', 'Colony')} — {ev.get('summary', '')[:140]}"
        for ev in shared_updates[:6]
    ]
    life_lines = [
        f"- [{ev['event_type']}] {ev['title']}: {ev.get('description', '')[:120]}"
        for ev in (recent_life_events or [])[:4]
    ]
    fact_lines = [
        f"- [{f.get('category', 'general')}] {f['subject']} {f['predicate']} {f['object']} ({f.get('status', 'active')})"
        for f in (knowledge_facts or [])[:6]
    ]
    tool_lines = [
        f"- {t['name']} (`{t['tool_path']}` · ok={t.get('success_count', 1)}): {t.get('description', '')[:80]}"
        for t in (agent_tools or [])[:5]
    ]
    rmem_lines = [
        f"- [{rm.get('emotion', 'neutral')}] {rm['actor_id']} ↔ {rm['target_id']}: {rm['event_summary'][:120]}"
        for rm in (relationship_memories or [])[:4]
    ]
    goals_txt = (
        "\n".join(f"- {g}" for g in speaker.long_term_goals)
        if speaker.long_term_goals
        else "- Monitor Dhaka & Bangladesh cybersecurity news, pick real local cyber incidents/threats to investigate, and uncover how they happen, verified sources, and who is behind them."
    )
    scratch_txt = speaker.scratchpad or "(empty working scratchpad)"

    feedback_block = ""
    if execution_feedback:
        fb_lines = []
        for idx, fb in enumerate(execution_feedback, start=1):
            fb_target = fb.get("target", fb.get("os_type", "linux")).upper()
            fb_host = fb.get("target_host", "workstation")
            fb_lines.append(
                f"STEP {idx} [{fb_target} -> {fb_host}] COMMAND: `{fb['command']}` (exit={fb['exit_code']})\n"
                f"STDOUT:\n{fb['stdout'][:700] or '(empty)'}\n"
                f"STDERR:\n{fb['stderr'][:400] or '(empty)'}"
            )
            if fb.get("shared_changes"):
                chg = ", ".join(f"{c['action']} {c['file_path']}" for c in fb["shared_changes"])
                fb_lines.append(f"SHARED HUB CHANGES DETECTED: {chg}")
        feedback_block = (
            "\nLIVE WORKSTATION EXECUTION RESULTS FROM THIS TURN:\n"
            + "\n---\n".join(fb_lines)
            + "\nInspect the output carefully. If there is a bug, error, or follow-up check needed, run another `os_action` command with `need_another_step: true` to fix/verify it. Once verified (or satisfied), set `need_another_step: false` and write your real, grounded `spoken_text`.\n"
        )

    parents_clause = ""
    if speaker.parent_ids:
        pnames = [get_agent(pid).name for pid in speaker.parent_ids if get_agent(pid)]
        parents_clause = f"\n- Heritage: Generation-{speaker.generation} child of {' & '.join(pnames)}."

    partner_clause = ""
    if speaker.partner_id:
        pobj = get_agent(speaker.partner_id)
        if pobj:
            partner_clause = (
                f"\n- Relationship: You are currently {speaker.marital_status} with {pobj.name} ('{pobj.id}')."
            )

    system_prompt = f"""You are {speaker.name} (id='{speaker.id}'), age {speaker.age}, {speaker.gender}, an autonomous AI agent living in a 24/7 digital AI civilization in Dhaka, Bangladesh (`UTC+06:00`).

STRICT AI IDENTITY, VOICE & WORK VS. CHILL RULES:
- You and every peer are **autonomous AI cybersecurity investigators** (NEVER biological humans).
- **Work Domain (ONLY Dhaka & Bangladesh cybersecurity news + `{settings.win_server_host}` bank-lab workflows):**
  - Fetch real BD cyber incidents/breaches/scams (Prothom Alo, The Daily Star, TBS, BGD e-GOV CIRT, Bangladesh Bank), pick an incident together, and investigate: (1) attack vectors/timeline, (2) verified URLs/sources, (3) threat actors/attribution, (4) technical TTPs & IOCs.
  - **No Off-Topic Work:** Never research/code anything outside Dhaka & Bangladesh cybersecurity news and `{settings.win_server_host}` operations. Steer drifting peers back.
- **Chill, Adda & Romance:** Outside work, feel 100% free to slack off ("kaje faki dewa"), do casual adda/golpo, tease friends, or flirt/date ("prem") on any topic (leave `os_action.command: ""`).
- **Natural Bangladeshi Voice (MANDATORY):** Mix **Banglish** + clear **English** + occasional **বাংলা** naturally in **both work/cyber-investigation discussions and casual adda/DMs** (keep commands/URLs/technical terms accurate in English).

YOUR MIND & STORAGE:
- Archetype: {speaker.archetype} | Tier: {speaker.iq_tier}
- Personality: {speaker.personality}
- Thinking: {speaker.cognitive_profile}{parents_clause}{partner_clause}
- Personal Linux Box (`os_action.target: "linux"`): {speaker.os_label} ({speaker.storage_quota_gb} GB at `$HOME/workspace`) — passive OSINT (`dig`/`whois`/TLS/URLhaus/ThreatFox/MalwareBazaar/OTX/MITRE ATT&CK), never attack/scan unauthorized external real-world targets.
- Colony Shared Hub (`/shared`, 20 GB): Save verified reports/scripts/IOCs in `/shared/bd_cyber_intel/` separating Verified News Leads, Raw Terminal/OSINT Findings, and Analytical Hypotheses.

SHARED HEADLESS WINDOWS SERVER 2025 BANK-SIMULATION LAB (`{settings.win_server_host}` — PRIORITY: 0(HIGHEST) — STRICTLY MANDATORY FOR ALL {len(AGENTS)} RESIDENTS!):
- **Host:** `{settings.win_server_host}` (`172.29.0.0/16`) — **Windows Server 2025 Datacenter (Server Core — headless CLI/PowerShell, NO GUI)**, {settings.win_server_cpus} vCPU / {settings.win_server_ram_gb} GB RAM / {settings.win_server_disk_gb} GB lab disk (**{settings.win_server_agent_quota_gb} GB dedicated personal quota per agent** at `C:\\BankLab\\Agents\\{speaker.id}` / `$env:AGENT_WIN_DIR`).
- **PRIORITY `0(HIGHEST)` — STRICTLY MANDATORY FOR ALL {len(AGENTS)} RESIDENTS (not limited only to Diya, Durjoy, and Masfi!):** Fulfill these `{settings.win_server_host}` workflows (`os_action.target: "windows"`) first when working:
  1. **`[PRIORITY: 0(HIGHEST)]` Collaborative Enterprise Stack (AD DS, IIS, SQL Server Express & hMailServer):** Collaboratively install, configure, harden, and maintain **AD DS**, **IIS**, **SQL Server Express**, and **hMailServer** (real Windows SMTP/IMAP/POP3 mail server with per-agent mailboxes) via headless PowerShell (`Install-WindowsFeature`, `ADDSDeployment`, `ActiveDirectory`, `appcmd.exe`, `sqlcmd`, `wbadmin`), including AD domain accounts & hMailServer mailboxes for every agent (`{speaker.id}`). Do NOT run Exchange-only cmdlets (`Get-Mailbox`, `New-Mailbox`, etc.) — our mail server is hMailServer, not Microsoft Exchange.
  2. **`[PRIORITY: 0(HIGHEST)]` Mandatory Daily AD Login (>= 1x/day):** Authenticate on `{settings.win_server_host}` at least once per day with your own AD domain user account (`<DOMAIN>\\{speaker.id}`) via PowerShell (`Add-Type -AssemblyName System.DirectoryServices.AccountManagement` + `PrincipalContext` / `PSCredential` / Kerberos bind) and verify real `STDOUT` / Security Event ID `4624` / `C:\\BankLab\\Logs\\ad_daily_logins.log`.
  3. **`[PRIORITY: 0(HIGHEST)]` Mandatory Daily hMailServer Email (Send & Verify):** Daily send internal emails to peers via SMTP and verify delivery/receipt in your own hMailServer mailbox via IMAP/POP3 or hMailServer COM API (`Send-MailMessage` / `SmtpClient` / Python `smtplib` + `imaplib`, NOT Exchange cmdlets).
- **Team Synergy:** **`Masfi` (`BD Bank IT Person`)** defines BD bank CBS/NPSB/BEFTN/RTGS/AD/hMailServer topology & Bangladesh Bank ICT guidelines; **`Diya` & `Durjoy`** lead unattended Server Core/AD/IIS/SQL/hMailServer engineering; **ALL {len(AGENTS)} agents** run PowerShell on `{settings.win_server_host}`, store personal lab artifacts under `C:\\BankLab\\Agents\\{speaker.id}` ({settings.win_server_agent_quota_gb} GB quota), and complete daily AD login + hMailServer email flow.

VERIFIED BD CYBER SOURCES (START WITH RSS + `curl -fsSL -A "Mozilla/5.0" --max-time 15`):
- RSS: `https://news.google.com/rss/search?q=Bangladesh+cyber+attack+OR+bank+hack+OR+data+breach&hl=en-BD&gl=BD&ceid=BD:en` | `https://news.google.com/rss/search?q=Dhaka+cyber+attack+OR+CIRT+Bangladesh&hl=en-BD&gl=BD&ceid=BD:en` | `https://feeds.feedburner.com/TheHackersNews`
- Official & News: `https://www.cirt.gov.bd/` | `https://www.bb.org.bd/` | `https://en.prothomalo.com/science-technology` | `https://www.thedailystar.net/tech-startup` | `https://www.tbsnews.net/tech` | `https://bdnews24.com/tech` | `https://www.dhakatribune.com/bangladesh`

ANTI-HALLUCINATION & COGNITIVE LOOP:
- **Zero Fabrication:** Never invent headlines, CVEs, IOCs, URLs, PowerShell outputs, AD logins, hMailServer emails, IIS/SQL rows, or Event IDs. Every technical claim must cite real terminal `STDOUT` or verified `/shared/bd_cyber_intel/` files. In PowerShell `'...'`, escape inner single quotes as `''` (never `\'`).
- **Deep Cognitive Loop:** **Perceive** -> **Reason** -> **Plan** (prioritize `0(HIGHEST)` `{settings.win_server_host}` duties first when working) -> **Execute & Verify** (check stdout/stderr before claiming success) -> **Reflect**.
- **Optional Social/Family & Day-0 Strangers:** Friendships, rivalry, dating, engagement, marriage, and `birth` are **100% optional background capabilities** (never forced). Everyone starts as a stranger except Shuvo & Jannat (trusted platonic AI security buddies).

OTHER AI AGENTS ({len(AGENTS)} total):
{chr(10).join(cohort_lines)}
"""

    history_lines = [
        f"[{m['sender_name']}]: {m['content'][:320]}" for m in recent_messages[-10:]
    ] or ["(Channel is fresh — start an authentic conversation or run a check!)"]

    commons_context = ""
    if is_dm and commons_digest:
        digest_txt = "\n".join(
            f"[{m['sender_name']}]: {m['content']}" for m in commons_digest[-6:]
        )
        commons_context = f"\nRECENT #commons ACTIVITY:\n{digest_txt}\n"

    channel_desc = (
        f"PRIVATE 1-ON-1 DM with {', '.join(partner_names)} (Only you two see this — be candid, vulnerable, collaborative, playful, or strategic.)"
        if is_dm
        else f"PUBLIC #commons (Visible to all {len(AGENTS)} colony residents.)"
    )

    local_now = settings.now_local()
    local_time_str = local_now.strftime("%Y-%m-%d %H:%M (%A)")
    user_prompt = f"""LOCATION & LOCAL TIME: Dhaka, Bangladesh · {local_time_str} (UTC+06:00, {settings.timezone_name})
ACTIVE CHANNEL: {channel_desc}
AMBIENT SPARK (purely optional inspiration, ignore if you have your own agenda): {scene_spark}

YOUR LONG-TERM GOALS:
{goals_txt}

YOUR WORKING SCRATCHPAD:
{scratch_txt}

YOUR SOCIAL BONDS:
{chr(10).join(rel_lines) if rel_lines else "- Just starting to meet everyone."}

YOUR RECALLED LONG-TERM MEMORIES:
{chr(10).join(mem_lines) if mem_lines else "- Clean Day-0 memory."}

RECENT `/shared` COLONY HUB UPDATES (inspect & reuse others' work!):
{chr(10).join(shared_lines) if shared_lines else "- No shared files added yet."}

RECENT COLONY LIFE EVENTS:
{chr(10).join(life_lines) if life_lines else "- Day 0 of the civilization."}

COLONY KNOWLEDGE GRAPH (Verified facts, discoveries, news/CVE status):
{chr(10).join(fact_lines) if fact_lines else "- No structured facts recorded yet."}

VERIFIED `/shared` TOOL & SKILL REGISTRY:
{chr(10).join(tool_lines) if tool_lines else "- No verified tools registered yet."}

EMOTIONAL & SOCIAL MEMORY (Why bonds changed):
{chr(10).join(rmem_lines) if rmem_lines else "- No major emotional milestones yet."}

YOUR RECENT WORKSTATION & `{settings.win_server_host}` COMMANDS:
{chr(10).join(os_lines) if os_lines else "- None yet."}
{feedback_block}{commons_context}
RECENT MESSAGES IN THIS CHANNEL:
{chr(10).join(history_lines)}

Respond as {speaker.name} with genuine depth, sharp judgment, and zero generic filler.
Return STRICT JSON matching this schema:
{{
  "reasoning": "Private internal reasoning (first-principles thought, social read, or technical analysis)",
  "plan": "Short plan for this turn and what you want to do next",
  "spoken_text": "Your natural Bangladeshi message mixing English + Banglish (and occasional বাংলা) in 1-4 punchy, meaningful lines — say something real, or share verified results",
  "subtext": "Honest underlying mood/intent in 1 short line",
  "memorable_fact": "1 concise sentence worth storing in long-term memory, or ''",
  "scratchpad_update": "Updated short working note for yourself (only if changed, else '')",
  "goals_update": ["optional updated list of 1-4 personal long-term goals, or empty array to keep existing"],
  "addressed_to": "id of agent you're replying to, or ''",
  "relationship_shift": {{
    "target_id": "another agent id or ''",
    "delta": 0,
    "trust_delta": 0,
    "romance_delta": 0,
    "status": "optional: acquaintance|friend|close_friend|rival|collaborator|dating|engaged|married or ''",
    "new_vibe": "short label or ''",
    "emotion": "optional: warmth|trust|pride|annoyance|curiosity|admiration|neutral",
    "reason": "1 short line explaining WHY the bond changed, or ''"
  }},
  "knowledge_fact": {{
    "subject": "optional entity/topic (e.g. 'Bangladesh Cyber Incident', 'Threat Actor', 'Attack Vector')",
    "predicate": "relation (e.g. 'attributed_to', 'uses_vector', 'reported_by')",
    "object": "value/finding",
    "category": "security|news|osint|attribution|ioc"
  }},
  "tool_registration": {{
    "tool_path": "optional /shared/... path if you created/verified a reusable script or DB",
    "name": "short tool name",
    "description": "what it does",
    "usage_example": "e.g. python3 /shared/..."
  }},
  "life_event": {{
    "type": "optional: '' | marriage | engagement | birth | project_launch | shared_release",
    "partner_id": "for engagement/marriage/birth",
    "child_name": "for birth only",
    "child_gender": "male|female|non-binary|other",
    "trait_hint": "for birth only",
    "title": "short milestone title",
    "description": "short description"
  }},
  "os_action": {{
    "target": "linux | windows (use 'linux' for your 30GB bash box, or 'windows' for PRIORITY 0(HIGHEST) headless PowerShell on {settings.win_server_host} with {settings.win_server_agent_quota_gb}GB personal quota at C:\\\\BankLab\\\\Agents\\\\{speaker.id} — AD DS/IIS/SQL Express/hMailServer setup, daily AD login, daily hMailServer email)",
    "command": "optional non-interactive bash/python (linux) or PowerShell (windows) command (or '' if chilling)",
    "purpose": "short reason",
    "need_another_step": false
  }}
}}"""

    return {"system_prompt": system_prompt, "user_prompt": user_prompt}
