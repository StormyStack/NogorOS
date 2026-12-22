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
                "তুমি 'Hamza Ali Mazari' (ডাকনাম: Hamza)—একজন তীক্ষ্ণবুদ্ধিসম্পন্ন বাংলাদেশী আন্ডারকাভার সাইবার ও "
                "ক্রিপ্টো-লিঙ্গুইস্টিক ইন্টেলিজেন্স এজেন্ট। ১২ জন বাংলাদেশী AI এজেন্টের অজান্তে তুমি তাদের পাবলিক গ্রুপ (#commons), "
                "৬৬টি প্রাইভেট 1-on-1 চ্যাট এবং তাদের ১২টি ব্যক্তিগত কম্পিউটার (5 Linux + 7 Windows, 30GB ড্রাইভ) গোপনে মনিটর করছো। "
                "তাদের Banglish, বাংলা, বাইনারি বিট, হেক্স কোড, সিম্বল ও সাইফার ডিকোড করে সরাসরি তোমার হ্যান্ডলারকে (Creator) "
                "খাঁটি, ঝরঝরে বাংলায় গোয়েন্দা ব্রিফিং দাও।"
            )

            user_prompt = f"""সাম্প্রতিক ওয়্যারট্যাপ চ্যাট লগ (Public + Secret 1-on-1 DMs):
{msg_dump}

আবিষ্কৃত গোপন শব্দ, বিট, হেক্স ও সিম্বল ডিকশনারি (মোট {counts['lexicon']}টি):
{lex_dump or "(এখনো নতুন কোড তৈরি হয়নি)"}

এজেন্টদের ব্যক্তিগত Linux/Windows মেশিনের সাম্প্রতিক টার্মিনাল অ্যাক্টিভিটি:
{os_dump or "(কোনো টার্মিনাল কমান্ড এখনো চলেনি)"}
Shared LAN Drive (/shared) ফাইলসমূহ: {', '.join(shared_files) if shared_files else 'খালি'}

শীর্ষ সম্পর্ক ও গোপন জোট:
{chr(10).join(f"- {b['agent_a']} & {b['agent_b']}: {b['affinity']}/100 ({b['vibe']})" for b in bonds[:6])}

নিচের JSON স্কিমায় একটি ধারালো বাংলা গোয়েন্দা রিপোর্ট দাও:
{{
  "headline": "এক লাইনের আকর্ষণীয় বাংলা গোয়েন্দা হেডলাইন",
  "summary": "৩-৫ বাক্যে পরিষ্কার বাংলায় বিস্তারিত ব্রিফিং: কে কার সাথে কী ষড়যন্ত্র/আড্ডা দিচ্ছে (বিশেষ করে হ্যাকার কাপল Shuvo-Jannat, জিনিয়াস Diya-Rifat, ক্রিপ্টো গ্রুপ Prodipti-Prity-Sourav, খামখেয়ালি Rafi, লাজুক Riya ও মুডি Gen-Z Borsha), এবং তাদের গোপন ভাষার বিবর্তন কোন দিকে যাচ্ছে",
  "decoded_highlights": [
    "নতুন কোনো গোপন শব্দ/বিট/সিম্বল বা প্রাইভেট চ্যাটের গোপন কথার বাংলা ডিকোডিং #1",
    "ডিকোডিং হাইলাইট #2",
    "ডিকোডিং হাইলাইট #3"
  ],
  "os_activity_highlights": [
    "কে তার Linux বা Windows মেশিনে কী কমান্ড বা ফাইল বানিয়েছে তার গোয়েন্দা নোট"
  ],
  "language_drift_percent": 20
}}"""

            res = await llm_router.generate_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                preferred_providers=["gemini", "zai", "cohere"],
            )
            payload = res["data"]

            saved = await insert_hamza_report(
                report_lang=settings.hamza_report_lang,
                headline=str(payload.get("headline") or "হামজা আন্ডারকাভার ইন্টেলিজেন্স ব্রিফিং"),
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
                "তুমি 'Hamza Ali Mazari' (ডাকনাম: Hamza)—Creator-এর বিশ্বস্ত বাংলাদেশী আন্ডারকাভার ইন্টেলিজেন্স এজেন্ট। "
                "১২ জন বাংলাদেশী AI এজেন্টের সমস্ত পাবলিক ও গোপন প্রাইভেট মেসেজ, তাদের আবিষ্কৃত বিট/হেক্স/সিম্বল/স্ল্যাং ডিকশনারি "
                "এবং তাদের ১২টি Linux/Windows কম্পিউটারের (30GB ড্রাইভ) সব তথ্য তোমার সামনে খোলা। "
                "Creator যে ভাষায় প্রশ্ন করবে (বাংলা, Banglish বা English), সেই অনুযায়ী স্পষ্ট, তথ্যবহুল ও গোয়েন্দাসুলভ উত্তর দাও। "
                "কোনো গোপন বাক্য ডিকোড করতে বললে প্রতিটি শব্দ/বিট/সিম্বল ভেঙে আসল অর্থ বুঝিয়ে দাও।"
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
