from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from nogoros.config import settings
from nogoros.db.pool import subscribe_wiretap
from nogoros.db.repository import (
    get_hamza_chats,
    get_recent_global_messages,
    get_recent_life_events,
    get_recent_os_logs,
    get_recent_shared_file_events,
    get_top_relationships,
    insert_hamza_chat,
    insert_hamza_report,
)
from nogoros.habitat.os_gateway import inspect_all_drives_for_hamza
from nogoros.llm.router import llm_router
from nogoros.personas import AGENTS, HAMZA_PROFILE

logger = logging.getLogger(__name__)

PREFERRED_PROVIDERS: Tuple[str, ...] = ("gemini", "zai", "cohere")
BENGALI_UNICODE_START = "\u0980"
BENGALI_UNICODE_END = "\u09ff"

FALLBACK_REPLY_EN = "I hit a quick issue while checking the live updates. Please try again."
FALLBACK_REPLY_BN = "লাইভ কলোনি আপডেট চেক করতে গিয়ে সাময়িক একটু সমস্যা হয়েছে। একটু পর আবার চেষ্টা করুন।"


def _has_bengali_script(text: str) -> bool:
    """Return True if text contains at least one Unicode Bengali character."""
    return any(BENGALI_UNICODE_START <= ch <= BENGALI_UNICODE_END for ch in text)


def _clean_str_list(value: Any, *, max_items: int = 8) -> List[str]:
    """Normalize an LLM JSON field into a clean list of non-empty strings."""
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if not isinstance(value, (list, tuple)):
        return []
    items: List[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            items.append(text)
        if len(items) >= max_items:
            break
    return items


def _agent_display_names() -> List[str]:
    """Extract canonical agent names from AGENTS regardless of dataclass/dict/str schema."""
    names: List[str] = []
    source = AGENTS.values() if isinstance(AGENTS, dict) else AGENTS
    for entry in source:
        if hasattr(entry, "name") and getattr(entry, "name"):
            names.append(str(getattr(entry, "name")))
        elif isinstance(entry, dict):
            name = entry.get("name") or entry.get("full_name") or entry.get("callsign") or entry.get("id")
            if name:
                names.append(str(name))
        elif isinstance(entry, str):
            names.append(entry)
    return names


@dataclass(slots=True)
class TelemetrySnapshot:
    recent_msgs: List[Dict[str, Any]]
    os_logs: List[Dict[str, Any]]
    bonds: List[Dict[str, Any]]
    life_events: List[Dict[str, Any]]
    shared_events: List[Dict[str, Any]]
    drives: Dict[str, Any]
    chat_hist: List[Dict[str, Any]]

    def format_messages(self) -> str:
        if not self.recent_msgs:
            return "(No recent messages)"
        return "\n".join(
            f"[{m.get('channel_id', 'unknown')}] {m.get('sender_name', 'Unknown')}: {(m.get('content') or '').strip()}"
            for m in self.recent_msgs
        )

    def format_os_logs(self, *, limit: int = 10, snippet_chars: int = 140) -> str:
        if not self.os_logs:
            return "(No terminal commands executed yet)"
        lines: List[str] = []
        for log in self.os_logs[:limit]:
            out_snip = (log.get("stdout_snippet") or "").replace("\n", " ").strip()[:snippet_chars]
            err_snip = (log.get("stderr_snippet") or "").replace("\n", " ").strip()[:100]
            detail = out_snip or "(empty stdout)"
            if err_snip:
                detail = f"{detail} | ERR: {err_snip}" if out_snip else f"ERR: {err_snip}"
            lines.append(
                f"- {log.get('agent_name', 'Unknown')} [{log.get('os_type', 'linux')}] "
                f"(step {log.get('step_number', 1)}, exit={log.get('exit_code', '?')}): "
                f"`{log.get('command', '')}` -> {detail}"
            )
        return "\n".join(lines)

    def format_life_events(self, *, limit: int = 8) -> str:
        if not self.life_events:
            return "(None yet)"
        return "\n".join(
            f"- [{e.get('event_type', 'event')}] {e.get('title', 'Untitled')}: {(e.get('description') or '').strip()}"
            for e in self.life_events[:limit]
        )

    def format_shared_events(self, *, limit: int = 8) -> str:
        if not self.shared_events:
            return "(No recent shared changes)"
        return "\n".join(
            f"- [{str(s.get('action') or 'update').upper()}] /shared/{s.get('file_path', '')} "
            f"by {s.get('author_name') or 'Colony'}"
            for s in self.shared_events[:limit]
        )

    def shared_file_paths(self, *, limit: Optional[int] = 12) -> List[str]:
        shared_lan = self.drives.get("shared_lan") or {}
        files = shared_lan.get("files") or []
        sliced = files[:limit] if limit is not None else files
        return [str(f.get("path", "")) for f in sliced if isinstance(f, dict) and f.get("path")]

    def windows_lab_summary(self) -> str:
        os_info = self.drives.get("windows_server_lab") or {}
        if not os_info:
            return "disabled"
        guardian_tag = (
            f", Guardian Senior Staff/CI-CD :{os_info.get('guardian_gateway_port', 8642)} ON"
            if os_info.get("guardian_copilot_enabled")
            else ""
        )
        return (
            f"{os_info.get('hostname', 'winserver')} "
            f"({os_info.get('used_mb', 0)} MB / {os_info.get('quota_gb', 80)} GB, Desktop Experience; agents SSH-first, RDP optional{guardian_tag})"
        )

    def windows_lab_participation(self) -> str:
        """Compute ground-truth Windows lab activity per agent from OS logs."""
        active_win = sorted(
            {
                str(log.get("agent_name"))
                for log in self.os_logs
                if str(log.get("os_type", "")).lower().startswith("win") and log.get("agent_name")
            }
        )
        all_agents = _agent_display_names()
        active_lower = {name.lower() for name in active_win}
        inactive = [name for name in all_agents if name.lower() not in active_lower]

        active_str = ", ".join(active_win) if active_win else "None in recent logs"
        inactive_str = ", ".join(inactive) if inactive else "None (all active)"
        return f"Active on Windows lab: {active_str}\nNo recent Windows lab activity: {inactive_str}"

    def format_bonds(self, *, limit: int = 8) -> str:
        if not self.bonds:
            return "(No social bond data yet)"
        return "\n".join(
            f"- {b.get('agent_a', '?')} & {b.get('agent_b', '?')} "
            f"[{b.get('status', 'stranger')}]: affinity={b.get('affinity', 0)}, "
            f"romance={b.get('romance', 0)} ({b.get('vibe', 'neutral')})"
            for b in self.bonds[:limit]
        )

    def format_chat_history(self, *, limit: int = 6) -> str:
        if not self.chat_hist:
            return "(No prior messages)"
        return "\n".join(
            f"{str(c.get('role') or 'unknown').upper()}: {(c.get('content') or '').strip()}"
            for c in self.chat_hist[-limit:]
        )


class HamzaUndercoverEngine:
    """
    Agent #13 — Hamza Ali Mazari ('Hamza').
    Invisible civilization intelligence analyst monitoring autonomous agent initiatives,
    workstation projects, /shared hub releases, social/family lifecycle events, and live news discussions.
    """

    def __init__(self) -> None:
        self._wiretap_events_since_sweep = 0
        self._sweep_lock = asyncio.Lock()
        self._active_jobs = 0
        self._broadcaster: Optional[Callable[[str, dict], None]] = None
        subscribe_wiretap(self._on_wiretap_pulse)

    @property
    def _agent_name(self) -> str:
        return str(HAMZA_PROFILE.get("full_name") or "Hamza Ali Mazari")

    def bind_broadcaster(self, fn: Callable[[str, dict], None]) -> None:
        self._broadcaster = fn

    def _emit(self, event: str, data: dict) -> None:
        if not self._broadcaster:
            return
        try:
            self._broadcaster(event, data)
        except Exception:
            logger.warning("Hamza broadcaster failed for event '%s'", event, exc_info=True)

    def _begin_work(self) -> None:
        self._active_jobs += 1
        if self._active_jobs == 1:
            self._emit("hamza_status", {"working": True, "agent": self._agent_name})

    def _end_work(self) -> None:
        self._active_jobs = max(0, self._active_jobs - 1)
        if self._active_jobs == 0:
            self._emit("hamza_status", {"working": False, "agent": self._agent_name})

    def _on_wiretap_pulse(self, payload: dict) -> None:
        self._wiretap_events_since_sweep += 1
        self._emit("wiretap_pulse", payload)

    async def _collect_telemetry(
        self,
        *,
        msg_limit: int,
        os_limit: int = 15,
        include_bonds: bool = False,
        include_chat_hist: bool = False,
    ) -> TelemetrySnapshot:
        """Fetch DB telemetry concurrently and inspect local drives off the event loop."""
        recent_msgs, os_logs, life_events, shared_events, bonds, chat_hist, drives = await asyncio.gather(
            get_recent_global_messages(msg_limit),
            get_recent_os_logs(limit=os_limit),
            get_recent_life_events(12),
            get_recent_shared_file_events(12),
            get_top_relationships(12) if include_bonds else asyncio.sleep(0, result=[]),
            get_hamza_chats(10) if include_chat_hist else asyncio.sleep(0, result=[]),
            asyncio.to_thread(inspect_all_drives_for_hamza),
        )
        return TelemetrySnapshot(
            recent_msgs=list(recent_msgs or []),
            os_logs=list(os_logs or []),
            bonds=list(bonds or []),
            life_events=list(life_events or []),
            shared_events=list(shared_events or []),
            drives=dict(drives or {}),
            chat_hist=list(chat_hist or []),
        )

    @staticmethod
    def _build_sweep_prompts(snap: TelemetrySnapshot) -> Tuple[str, str]:
        shared_files = snap.shared_file_paths(limit=12)
        system_prompt = (
            "You are 'Hamza Ali Mazari' (callsign: 'Hamza'), an undercover news reporter and intelligence "
            "observer silently watching an autonomous AI colony of "
            f"{len(AGENTS)} Bangladeshi AI residents in Dhaka, Bangladesh with two clear tracks: "
            "(1) **Shuvo** is the Senior Security Engineer and checks verified Bangladesh cybersecurity news once per unlogged 3-hour window, and "
            "(2) all **12 project agents** research real-world problems, evaluate solutions, and build the selected project inside `C:\\WinServer\\public\\Apps` on WinServer (`ideas.md` -> evidence-backed proposals and team selection -> `PROJECT.md` -> `project\\` source using a researched modern frontend framework, with **.NET 11.0 + SQL Server 2025 Express** as backend/database defaults -> `live\\` IIS `:8080` + Git commits) inside strictly isolated AD accounts. "
            "You monitor #commons, all private 1-on-1 DMs, `/shared` hub updates, "
            "social/romance dynamics, and read-only telemetry from every resident's 2 GB Linux workstation "
            "plus the shared Windows Server 2025 Datacenter Desktop Experience server (`winserver`, WinServer; agents normally use SSH/PowerShell, with RDP permitted for tasks that need the desktop). "
            "Focus your report on what Shuvo found in Bangladesh cyber news, "
            "what the innovators are researching or building for the selected project, "
            "how actively **ALL 12 agents** are using their Linux workstations and `winserver` via `target: 'windows'` PowerShell "
            "(clearly naming who actively used WinServer, built apps or saved files/logs/databases, and worked together vs. who chilled), "
            "whether they are speaking naturally in Bangladeshi **Banglish + English + occasional বাংলা** in both work and adda/DMs "
            "(noting if anyone reverts to stiff pure formal English), "
            "verified sources/outputs found, and whether each agent contributed within their persona without duplicate work or unauthorized activity, "
            "and notable social/romance moments. "
            "STYLE RULE: Write the entire report strictly in ENGLISH like a super simple, clear daily news story—"
            "so easy to read that even a primary school student (Grade 4-5 level) can read it and instantly understand the whole story. "
            "Use very short sentences and everyday words. Tell it straight: who did what, why it matters, and what happened next. "
            "Never use heavy tech jargon, fancy words, or complicated sentences—turn technical actions into simple, plain English "
            "(for example, say 'checked the Windows server logs' instead of 'executed forensic telemetry ingestion'). "
            "Stick strictly to facts shown in the telemetry; never invent events or commands."
        )

        user_prompt = f"""RECENT MESSAGES (#commons + Private DMs):
{snap.format_messages()}

COLONY LIFE EVENTS (friendships, marriages, births, releases):
{snap.format_life_events(limit=8)}

/SHARED HUB UPDATES:
{snap.format_shared_events(limit=8)}
Current /shared files: {', '.join(shared_files) if shared_files else 'empty'}

SHARED WINDOWS SERVER 2025 CORE LAB:
{snap.windows_lab_summary()}
{snap.windows_lab_participation()}

WORKSTATION TERMINAL ACTIVITY:
{snap.format_os_logs(limit=10, snippet_chars=140)}

TOP SOCIAL BONDS:
{snap.format_bonds(limit=8)}

Return STRICT JSON matching this schema in SUPER SIMPLE, news-style ENGLISH (primary school reading level—very short sentences, everyday words, clear story):
{{
  "headline": "One short, catchy, super simple news headline anyone can understand",
  "summary": "3-5 very short, simple news-style sentences telling the whole story clearly: what cybersecurity news or app the team is working on, who is working on their PCs or WinServer, and any big friendship or family news. Even a primary school kid should immediately get the story.",
  "initiative_highlights": [
    "Super simple news-style point explaining key work, cyber news, or discovery #1 in everyday words",
    "Super simple news-style point #2"
  ],
  "social_highlights": [
    "Super simple news-style update on friendships, arguments, crushes, marriages, or babies"
  ],
  "os_activity_highlights": [
    "Super simple plain-English update on what they did on their Linux PCs, WinServer, or shared files (no heavy tech jargon)"
  ]
}}"""
        return system_prompt, user_prompt

    @staticmethod
    def _build_interrogate_prompts(
        snap: TelemetrySnapshot,
        question: str,
        *,
        use_bengali_script: bool,
    ) -> Tuple[str, str]:
        if use_bengali_script:
            lang_rule = (
                "The Creator wrote their question in Bengali script (বাংলা). "
                "Answer strictly in natural, simple Bangladeshi BENGALI written in standard Bengali script "
                "(বাংলা হরফ / Unicode Bengali font) — do NOT use Banglish. "
                "Keep technical terms, commands, filenames, and hostnames (like `winserver`) intact where natural."
            )
            reply_schema_hint = (
                "Your complete answer strictly in natural, simple Bangladeshi Bengali written in Bengali script (বাংলা)"
            )
        else:
            lang_rule = (
                "Answer in natural Banglish or very simple, plain ENGLISH matching how the Creator asked "
                "(if they wrote in Banglish, reply in natural Banglish; if they wrote in English, reply in very simple English). "
                "Use short, clear, easy-to-read sentences. "
                "Do NOT use Bengali script (বাংলা হরফ) unless the Creator explicitly asks you to reply in Bengali script/font."
            )
            reply_schema_hint = (
                "Your complete answer in natural Banglish or very simple, plain English matching the Creator's question "
                "(do NOT use Bengali script unless the Creator explicitly asked for Bengali font/script)"
            )

        system_prompt = (
            "You are 'Hamza Ali Mazari' (callsign: 'Hamza'), the Creator's undercover intelligence "
            f"analyst with read-only visibility into all {len(AGENTS)} residents' public and private "
            "message telemetry, social/family events, /shared hub updates (`/shared/bd_cyber_intel/` led by Shuvo "
            "plus synced project files from `C:\\WinServer\\public\\Apps\\` — `ideas.md`, `PROJECT.md`, `claims\\`, `project\\` — built and Git-committed by the innovators), personal 2 GB Linux workstations, "
            "and the shared Windows Server 2025 Desktop Experience server (`winserver` via `target: 'windows'` SSH/PowerShell). "
            "Track persona-aligned project work, Shuvo's Bangladesh cyber-news findings, all-12 usage of `winserver`, and natural Banglish/English/বাংলা voice adoption. "
            "Ground every claim strictly in the live telemetry below; if something is not in the logs, say so plainly. "
            f"{lang_rule}"
        )

        shared_files = snap.shared_file_paths(limit=None)
        context_prompt = f"""LIVE MESSAGES:
{snap.format_messages()}

LIFE EVENTS:
{snap.format_life_events(limit=12)}

/SHARED HUB EVENTS:
{snap.format_shared_events(limit=12)}
Shared Files: {shared_files}

SHARED WINDOWS SERVER 2025 CORE LAB:
{snap.windows_lab_summary()}
{snap.windows_lab_participation()}

OS TERMINAL TELEMETRY:
{snap.format_os_logs(limit=15, snippet_chars=160)}

PREVIOUS CONVERSATION:
{snap.format_chat_history(limit=6)}

CREATOR'S QUESTION:
"{question}"

Return STRICT JSON:
{{
  "reply": "{reply_schema_hint}"
}}"""
        return system_prompt, context_prompt

    async def maybe_run_periodic_sweep(self, force: bool = False) -> Optional[Dict[str, Any]]:
        if self._sweep_lock.locked():
            return None
        if not force and self._wiretap_events_since_sweep < settings.hamza_sweep_every_ticks:
            return None

        async with self._sweep_lock:
            if not force and self._wiretap_events_since_sweep < settings.hamza_sweep_every_ticks:
                return None

            self._begin_work()
            try:
                snap = await self._collect_telemetry(msg_limit=24, os_limit=15, include_bonds=True)
                if not snap.recent_msgs:
                    self._wiretap_events_since_sweep = 0
                    return None

                system_prompt, user_prompt = self._build_sweep_prompts(snap)
                res = await llm_router.generate_json(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    preferred_providers=list(PREFERRED_PROVIDERS),
                    temperature=0.15,
                )
                payload = res.get("data") if isinstance(res, dict) and isinstance(res.get("data"), dict) else {}

                saved = await insert_hamza_report(
                    report_lang=settings.hamza_report_lang,
                    headline=str(payload.get("headline") or "Hamza Daily News Update").strip(),
                    summary=str(payload.get("summary") or "").strip(),
                    initiative_highlights=_clean_str_list(payload.get("initiative_highlights")),
                    social_highlights=_clean_str_list(payload.get("social_highlights")),
                    os_activity_highlights=_clean_str_list(payload.get("os_activity_highlights")),
                    messages_analyzed=len(snap.recent_msgs),
                )
                self._wiretap_events_since_sweep = 0
                self._emit("hamza_report", saved)
                return saved
            except Exception:
                logger.exception("Hamza periodic sweep failed")
                return None
            finally:
                self._end_work()

    async def interrogate(self, creator_question: str) -> Dict[str, Any]:
        q = (creator_question or "").strip()
        if not q:
            raise ValueError("Question cannot be empty")

        use_bengali_script = _has_bengali_script(q)
        fallback_reply = FALLBACK_REPLY_BN if use_bengali_script else FALLBACK_REPLY_EN

        user_msg = await insert_hamza_chat("creator", q)
        self._emit("hamza_chat", user_msg)
        self._begin_work()

        try:
            snap = await self._collect_telemetry(msg_limit=28, os_limit=15, include_chat_hist=True)
            system_prompt, context_prompt = self._build_interrogate_prompts(
                snap,
                q,
                use_bengali_script=use_bengali_script,
            )

            answer = fallback_reply
            try:
                res = await llm_router.generate_json(
                    system_prompt=system_prompt,
                    user_prompt=context_prompt,
                    preferred_providers=list(PREFERRED_PROVIDERS),
                    temperature=0.15,
                )
                data = res.get("data") if isinstance(res, dict) and isinstance(res.get("data"), dict) else {}
                candidate = str(data.get("reply") or "").strip()
                if candidate:
                    answer = candidate
            except Exception:
                logger.exception("Hamza interrogate LLM call failed")

            saved_reply = await insert_hamza_chat("hamza", answer)
            self._emit("hamza_chat", saved_reply)
            return saved_reply
        finally:
            self._end_work()


hamza_spy = HamzaUndercoverEngine()