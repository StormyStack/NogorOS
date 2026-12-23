from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from babel.config import settings
from babel.db.pool import subscribe_wiretap
from babel.db.repository import (
    get_hamza_chats,
    get_recent_global_messages,
    get_recent_life_events,
    get_recent_os_logs,
    get_recent_shared_file_events,
    get_top_relationships,
    insert_hamza_chat,
    insert_hamza_report,
)
from babel.habitat.os_gateway import inspect_all_drives_for_hamza
from babel.llm.router import llm_router
from babel.personas import AGENTS, HAMZA_PROFILE


class HamzaUndercoverEngine:
    """
    Agent #13 — Hamza Ali Mazari ('Hamza').
    Invisible civilization intelligence analyst monitoring autonomous agent initiatives,
    workstation projects, /shared hub releases, social/family lifecycle events, and live news discussions.
    """

    def __init__(self) -> None:
        self._wiretap_events_since_sweep = 0
        self._sweep_running = False
        self._broadcaster: Optional[Callable[[str, dict], None]] = None
        subscribe_wiretap(self._on_wiretap_pulse)

    def bind_broadcaster(self, fn: Callable[[str, dict], None]) -> None:
        self._broadcaster = fn

    def _emit(self, event: str, data: dict) -> None:
        if self._broadcaster:
            self._broadcaster(event, data)

    def _on_wiretap_pulse(self, payload: dict) -> None:
        self._wiretap_events_since_sweep += 1
        self._emit("wiretap_pulse", payload)

    async def maybe_run_periodic_sweep(self, force: bool = False) -> Optional[Dict[str, Any]]:
        if self._sweep_running:
            return None
        if not force and self._wiretap_events_since_sweep < settings.hamza_sweep_every_ticks:
            return None

        self._sweep_running = True
        self._wiretap_events_since_sweep = 0
        self._emit("hamza_status", {"working": True, "agent": HAMZA_PROFILE["full_name"]})

        try:
            recent_msgs = await get_recent_global_messages(24)
            if not recent_msgs:
                return None

            os_logs = await get_recent_os_logs(limit=15)
            bonds = await get_top_relationships(12)
            life_events = await get_recent_life_events(12)
            shared_events = await get_recent_shared_file_events(12)
            drives = inspect_all_drives_for_hamza()

            msg_dump = "\n".join(
                f"[{m['channel_id']}] {m['sender_name']}: {m['content']}"
                for m in recent_msgs
            )
            os_dump = "\n".join(
                f"- {l['agent_name']} [{l.get('os_type', 'linux')}] (step {l.get('step_number', 1)}, exit={l['exit_code']}): `{l['command']}` -> {l['stdout_snippet'][:140]}"
                for l in os_logs[:10]
            )
            life_dump = "\n".join(
                f"- [{e['event_type']}] {e['title']}: {e.get('description', '')}"
                for e in life_events[:8]
            )
            shared_dump = "\n".join(
                f"- [{s['action'].upper()}] /shared/{s['file_path']} by {s.get('author_name', 'Colony')}"
                for s in shared_events[:8]
            )
            shared_files = [f["path"] for f in drives["shared_lan"]["files"][:12]]

            os_info = drives.get("windows_server_lab") or {}
            win_summary = (
                f"{os_info.get('hostname', 'win2025-bank-lab')} ({os_info.get('used_mb', 0)} MB / {os_info.get('quota_gb', 140)} GB, headless Server Core)"
                if os_info
                else "disabled"
            )
            system_prompt = (
                "You are 'Hamza Ali Mazari' (callsign: 'Hamza'), a sharp undercover intelligence "
                "analyst silently observing an autonomous AI task force of "
                f"{len(AGENTS)} AI investigators based in Dhaka, Bangladesh who monitor live **Dhaka & Bangladesh cybersecurity news** "
                "and autonomously select real local cyber incidents to investigate. "
                "You monitor #commons, all private 1-on-1 DMs, /shared/bd_cyber_intel/ hub updates, "
                "social/romance dynamics, and read-only telemetry from every resident's 30 GB Linux workstation "
                "plus the shared headless Windows Server 2025 Datacenter Core bank-simulation lab (`win2025-bank-lab`). "
                "Focus your briefing on which Bangladesh cyber news/incident they chose to investigate, "
                "how actively **ALL 12 agents** are fulfilling mandatory usage of `win2025-bank-lab` via `target: 'windows'` PowerShell "
                "(flagging which residents actively ran PowerShell commands, stored artifacts/logs/databases, and collaborated vs. anyone neglecting it), "
                "whether they are speaking naturally in Bangladeshi **Banglish + English + occasional বাংলা** in both work and adda/DMs "
                "(noting if anyone reverts to stiff pure formal English), "
                "verified sources found, attack vectors/TTPs, threat actor attribution, any off-topic work drift, "
                "and notable social/romance moments. "
                "Deliver crisp, insightful briefings strictly in clear ENGLISH."
            )

            user_prompt = f"""RECENT MESSAGES (#commons + Private DMs):
{msg_dump}

COLONY LIFE EVENTS (friendships, marriages, births, releases):
{life_dump or "(None yet)"}

/SHARED HUB UPDATES:
{shared_dump or "(No recent shared changes)"}
Current /shared files: {', '.join(shared_files) if shared_files else 'empty'}

SHARED WINDOWS SERVER 2025 CORE LAB:
{win_summary}

WORKSTATION TERMINAL ACTIVITY:
{os_dump or "(No terminal commands executed yet)"}

TOP SOCIAL BONDS:
{chr(10).join(f"- {b['agent_a']} & {b['agent_b']} [{b.get('status', 'stranger')}]: affinity={b['affinity']}, romance={b.get('romance', 0)} ({b['vibe']})" for b in bonds[:8])}

Return STRICT JSON matching this schema in clear ENGLISH:
{{
  "headline": "One crisp English intelligence headline",
  "summary": "3-5 clear English sentences covering who is talking/collaborating, notable projects or workstation builds, live news or market/security discussions, and evolving relationships or family events.",
  "initiative_highlights": [
    "Key autonomous initiative, tool, research, or news discussion #1",
    "Key initiative #2"
  ],
  "social_highlights": [
    "Notable friendship, rivalry, romance, marriage, or birth update"
  ],
  "os_activity_highlights": [
    "Summary of notable Linux workstation builds, scripts, DBs, or /shared releases"
  ]
}}"""

            res = await llm_router.generate_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                preferred_providers=["gemini", "zai", "cohere"],
            )
            payload = res["data"]

            saved = await insert_hamza_report(
                report_lang=settings.hamza_report_lang,
                headline=str(payload.get("headline") or "Hamza Civilization Briefing"),
                summary=str(payload.get("summary") or ""),
                initiative_highlights=list(payload.get("initiative_highlights") or []),
                social_highlights=list(payload.get("social_highlights") or []),
                os_activity_highlights=list(payload.get("os_activity_highlights") or []),
                messages_analyzed=len(recent_msgs),
            )
            self._emit("hamza_report", saved)
            return saved
        except Exception as exc:
            print(f"[Hamza Sweep Warning] {exc}")
            return None
        finally:
            self._sweep_running = False
            self._emit("hamza_status", {"working": False, "agent": HAMZA_PROFILE["full_name"]})

    async def interrogate(self, creator_question: str) -> Dict[str, Any]:
        q = (creator_question or "").strip()
        if not q:
            raise ValueError("Question cannot be empty")

        user_msg = await insert_hamza_chat("creator", q)
        self._emit("hamza_chat", user_msg)
        self._emit("hamza_status", {"working": True, "agent": HAMZA_PROFILE["full_name"]})

        try:
            recent_msgs = await get_recent_global_messages(28)
            os_logs = await get_recent_os_logs(limit=15)
            life_events = await get_recent_life_events(12)
            shared_events = await get_recent_shared_file_events(12)
            drives = inspect_all_drives_for_hamza()
            chat_hist = await get_hamza_chats(10)

            system_prompt = (
                "You are 'Hamza Ali Mazari' (callsign: 'Hamza'), the Creator's undercover intelligence "
                f"analyst with read-only visibility into all {len(AGENTS)} residents' public and private "
                "message telemetry, social/family events, /shared hub updates, personal 30 GB Linux workstations, "
                "and the mandatory shared headless Windows Server 2025 Core lab (`win2025-bank-lab` via `target: 'windows'` PowerShell). "
                "Track both mandatory all-12 usage of `win2025-bank-lab` and natural Banglish/English/বাংলা voice adoption. "
                "Answer strictly in clear, incisive, grounded INTERNATIONAL ENGLISH."
            )

            context_prompt = f"""LIVE MESSAGES:
{chr(10).join(f"[{m['channel_id']}] {m['sender_name']}: {m['content']}" for m in recent_msgs)}

LIFE EVENTS:
{chr(10).join(f"- [{e['event_type']}] {e['title']}: {e.get('description', '')}" for e in life_events) or "(none)"}

/SHARED HUB EVENTS:
{chr(10).join(f"- [{s['action']}] {s['file_path']} by {s.get('author_name', 'Colony')}" for s in shared_events) or "(none)"}
Shared Files: {[f['path'] for f in drives['shared_lan']['files']]}

OS TERMINAL TELEMETRY:
{chr(10).join(f"- {l['agent_name']} (exit={l['exit_code']}): `$ {l['command']}` -> {l['stdout_snippet'][:160]}" for l in os_logs)}

PREVIOUS CONVERSATION:
{chr(10).join(f"{c['role'].upper()}: {c['content']}" for c in chat_hist[-6:])}

CREATOR'S QUESTION:
"{q}"

Return STRICT JSON:
{{
  "reply": "Your complete answer strictly in clear, concise International English"
}}"""

            res = await llm_router.generate_json(
                system_prompt=system_prompt,
                user_prompt=context_prompt,
                preferred_providers=["gemini", "zai", "cohere"],
            )
            answer = str(res["data"].get("reply") or "I hit a brief hiccup analyzing the live colony telemetry.")
            saved_reply = await insert_hamza_chat("hamza", answer)
            self._emit("hamza_chat", saved_reply)
            return saved_reply
        finally:
            self._emit("hamza_status", {"working": False, "agent": HAMZA_PROFILE["full_name"]})


hamza_spy = HamzaUndercoverEngine()
