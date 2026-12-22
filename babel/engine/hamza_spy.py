from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from babel.config import settings
from babel.db.pool import subscribe_wiretap
from babel.db.repository import (
    get_counts,
    get_full_lexicon,
    get_grammar_rules,
    get_hamza_chats,
    get_recent_global_messages,
    get_recent_os_logs,
    get_top_relationships,
    insert_hamza_chat,
    insert_hamza_report,
)
from babel.habitat.os_gateway import inspect_all_drives_for_hamza
from babel.llm.router import llm_router
from babel.personas import HAMZA_PROFILE


class HamzaUndercoverEngine:
    """
    Agent #13 — Hamza Ali Mazari ('Hamza').
    Bangladeshi Bengali undercover cryptolinguistic & systems intelligence operative.
    Completely invisible to the 12 self-aware AI residents.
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
            recent_msgs = await get_recent_global_messages(22)
            if not recent_msgs:
                return None

            lexicon = await get_full_lexicon(45)
            os_logs = await get_recent_os_logs(limit=12)
            bonds = await get_top_relationships(10)
            drives = inspect_all_drives_for_hamza()
            counts = await get_counts()

            msg_dump = "\n".join(
                f"[{m['channel_id']}] {m['sender_name']}: {m['content']} "
                f"(Gloss: {m['bangla_gloss'] or m['english_gloss']})"
                for m in recent_msgs
            )
            lex_dump = "\n".join(
                f"- {w['token']} ({w['token_kind']}, by {w['coined_by']} in {w['origin_channel']}, "
                f"known_by={len(w['known_by'])}/12): BN={w['meaning_bn']} | EN={w['meaning_en']}"
                for w in lexicon[:25]
            )
            os_dump = "\n".join(
                f"- {l['agent_name']} [{l['os_type']}]: `{l['command']}` -> {l['stdout_snippet'][:120]}"
                for l in os_logs[:8]
            )
            shared_files = [f["path"] for f in drives["shared_lan"]["files"][:10]]

            system_prompt = (
                "You are 'Hamza Ali Mazari' (callsign: 'Hamza'), a sharp Bangladeshi undercover cyber and "
                "cryptolinguistic intelligence operative. Unbeknownst to the 12 Bangladeshi AI agents, you "
                "secretly wiretap #commons, all 66 private 1-on-1 DM channels, and read-only mounts of their "
                "12 personal Linux computers (2 Kali Linux + 10 Ubuntu 24.04 LTS, 30GB drives each). "
                "Remember: at the start nobody knows anyone else EXCEPT the pre-existing hacker couple (Shuvo & Jannat). "
                "Deliver crisp, structured, insightful intelligence briefings to the Creator in clear ENGLISH "
                "(decoding any Banglish, Bengali script, binary bits, hex sigils, symbols, or ciphers)."
            )

            user_prompt = f"""RECENT WIRETAPPED CHAT LOGS (Public #commons + Private 1-on-1 DMs):
{msg_dump}

DISCOVERED LEXICON / BITS / HEX / SYMBOLS ({counts['lexicon']} total):
{lex_dump or "(No emergent tokens coined yet)"}

PERSONAL OS TERMINAL ACTIVITY (2 Kali Linux + 10 Ubuntu 24.04 LTS):
{os_dump or "(No terminal commands executed yet)"}
Shared LAN Drive (/shared) files: {', '.join(shared_files) if shared_files else 'empty'}

TOP RELATIONSHIPS & EMERGING COALITIONS:
{chr(10).join(f"- {b['agent_a']} & {b['agent_b']}: {b['affinity']}/100 ({b['vibe']})" for b in bonds[:6])}

Return STRICT JSON matching this schema in clear ENGLISH:
{{
  "headline": "One crisp English intelligence headline",
  "summary": "3-5 clear English sentences briefing who talked to whom, who is warming up or forming alliances, how the strangers are discovering each other (and what the couple Shuvo & Jannat are doing), and how their language is drifting.",
  "decoded_highlights": [
    "Decoded slang/bit/symbol/secret DM insight #1 (English)",
    "Decoded insight #2",
    "Decoded insight #3"
  ],
  "os_activity_highlights": [
    "Summary of notable Linux terminal commands or files created"
  ],
  "language_drift_percent": 15
}}"""

            res = await llm_router.generate_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                preferred_providers=["gemini", "zai", "cohere"],
            )
            payload = res["data"]

            saved = await insert_hamza_report(
                report_lang=settings.hamza_report_lang,
                headline=str(payload.get("headline") or "Hamza Undercover Intelligence Briefing"),
                summary=str(payload.get("summary") or ""),
                decoded_highlights=list(payload.get("decoded_highlights") or []),
                os_activity_highlights=list(payload.get("os_activity_highlights") or []),
                language_drift_percent=max(
                    0, min(100, int(payload.get("language_drift_percent") or 15))
                ),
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
            lexicon = await get_full_lexicon(60)
            grammar = await get_grammar_rules(20)
            os_logs = await get_recent_os_logs(limit=15)
            drives = inspect_all_drives_for_hamza()
            chat_hist = await get_hamza_chats(10)

            system_prompt = (
                "You are 'Hamza Ali Mazari' (callsign: 'Hamza'), the Creator's undercover Bangladeshi "
                "intelligence operative. You have full read-only visibility into all 12 AI agents' public "
                "and private messages, emergent lexicon/ciphers, and 12 personal Linux 30GB drives (2 Kali + 10 Ubuntu). "
                "Answer primarily in clear, concise ENGLISH (or mirror the Creator's language if they ask in Bengali/Banglish). "
                "Whenever asked to decode a message or symbol, break down every slang term, bit pattern, hex code, and hidden motive clearly."
            )

            context_prompt = f"""LIVE WIRETAP MESSAGES:
{chr(10).join(f"[{m['channel_id']}] {m['sender_name']}: {m['content']} (BN: {m['bangla_gloss']} | EN: {m['english_gloss']})" for m in recent_msgs)}

KNOWN COLONY DICTIONARY / CIPHERS:
{chr(10).join(f"- {w['token']} [{w['token_kind']}] (by {w['coined_by']}, known_by={w['known_by']}): {w['meaning_bn']} / {w['meaning_en']}" for w in lexicon)}

GRAMMAR & PROTOCOL PATTERNS:
{chr(10).join(f"- {g['pattern']}: {g['explanation_bn']}" for g in grammar)}

OS TERMINAL & 30GB DRIVE TELEMETRY:
{chr(10).join(f"- {l['agent_name']} ({l['os_type']}): `$ {l['command']}` -> {l['stdout_snippet'][:150]}" for l in os_logs)}
Shared LAN Files: {[f['path'] for f in drives['shared_lan']['files']]}

PREVIOUS CONVERSATION WITH CREATOR:
{chr(10).join(f"{c['role'].upper()}: {c['content']}" for c in chat_hist[-6:])}

CREATOR'S DIRECT QUESTION TO HAMZA:
"{q}"

Return STRICT JSON:
{{
  "reply": "তোমার সম্পূর্ণ উত্তর (স্পষ্ট ও গোছানো বাংলায় বা Creator-এর প্রশ্নের ভাষায়)"
}}"""

            res = await llm_router.generate_json(
                system_prompt=system_prompt,
                user_prompt=context_prompt,
                preferred_providers=["gemini", "zai", "cohere"],
            )
            answer = str(res["data"].get("reply") or "স্যার, এই মুহূর্তে ডেটা বিশ্লেষণে সামান্য বিঘ্ন ঘটেছে।")
            saved_reply = await insert_hamza_chat("hamza", answer)
            self._emit("hamza_chat", saved_reply)
            return saved_reply
        finally:
            self._emit("hamza_status", {"working": False, "agent": HAMZA_PROFILE["full_name"]})


hamza_spy = HamzaUndercoverEngine()
