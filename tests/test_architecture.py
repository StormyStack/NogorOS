from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from nogoros.config import settings
from nogoros.db.repository import (
    get_channel_messages,
    insert_message,
    register_agent,
    reset_repository_state,
)
from nogoros.engine.cognition_engine import build_resident_prompts
from nogoros.habitat.os_gateway import (
    _validate_command_safety,
    detect_shared_changes,
    ensure_agent_directories,
    execute_agent_os_command,
    get_shared_drive_path,
    inspect_all_drives_for_hamza,
    seed_shared_snapshot,
)
from nogoros.llm.router import extract_json_object, llm_router
from nogoros.personas import (
    AGENTS,
    HAMZA_PROFILE,
    SEED_AGENTS,
    create_child_persona,
    get_agent,
    make_dm_channel_id,
    reset_runtime_agents_to_seed,
)


class TestNogorOSArchitecture(unittest.TestCase):
    def setUp(self) -> None:
        reset_runtime_agents_to_seed()

    def test_cohort_seed_and_os_split(self) -> None:
        self.assertEqual(len(SEED_AGENTS), 12)
        males = [a for a in SEED_AGENTS if a.gender == "male"]
        females = [a for a in SEED_AGENTS if a.gender == "female"]
        teens = [a for a in SEED_AGENTS if a.is_teen]

        self.assertEqual(len(males), 6)
        self.assertEqual(len(females), 6)
        self.assertEqual(teens, [])
        self.assertTrue(all(a.os == "linux" for a in SEED_AGENTS))
        self.assertTrue(all(a.storage_quota_gb == 2 for a in SEED_AGENTS))
        self.assertTrue(all(not a.iq_tier for a in SEED_AGENTS))

        shuvo = get_agent("shuvo")
        jannat = get_agent("jannat")
        diya = get_agent("diya")
        self.assertIsNotNone(shuvo)
        self.assertIsNotNone(jannat)
        self.assertIn("Kali Linux", shuvo.os_label)
        self.assertIn("Kali Linux", jannat.os_label)
        self.assertIn("Ubuntu 24.04", diya.os_label)
        self.assertEqual((diya.age, jannat.age, shuvo.age), (37, 29, 34))
        self.assertEqual(
            {a.id for a in SEED_AGENTS if "Kali Linux" in a.os_label},
            {"shuvo", "jannat"},
        )
        # All founding agents start uncoupled (no romantic partner_id); Shuvo & Jannat are pre-existing AI agent buddies
        self.assertTrue(all(a.partner_id is None for a in SEED_AGENTS))
        self.assertTrue(all(a.marital_status == "single" for a in SEED_AGENTS))
        self.assertIn("Agent Buddy", shuvo.archetype)
        self.assertIn("Agent Buddy", jannat.archetype)
        self.assertEqual(make_dm_channel_id("shuvo", "jannat"), "dm:jannat_shuvo")

        from nogoros.db.repository import _initial_relationship_seed
        aff, tr, rom, status, vibe = _initial_relationship_seed(shuvo, jannat)
        self.assertEqual(status, "close_friend")
        self.assertEqual(rom, 0)
        self.assertGreaterEqual(aff, 80)
        self.assertGreaterEqual(tr, 80)
        self.assertIn("Agent Buddies", vibe)

    def test_autonomous_cognition_prompts_and_airgap(self) -> None:
        self.assertEqual(HAMZA_PROFILE["full_name"], "Hamza Ali Mazari")
        diya = get_agent("diya")
        assert diya is not None

        prompts = build_resident_prompts(
            speaker=diya,
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            scene_spark="Open-ended curiosity",
            recent_messages=[],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
            shared_updates=[
                {
                    "action": "created",
                    "file_path": "news_fetcher.py",
                    "author_name": "Rifat",
                    "summary": "Fetches Prothom Alo headlines",
                }
            ],
            recent_life_events=[],
        )
        combined = (prompts["system_prompt"] + "\n" + prompts["user_prompt"]).lower()

        # Strict AI identity, persona-led work, Banglish voice, and WinServer access
        self.assertIn("never biological humans", combined)
        self.assertIn("autonomous ai innovator", combined)
        self.assertIn("persona focus", combined)
        self.assertIn("one complementary task", combined)
        self.assertIn("innovation mode", combined)
        self.assertIn("autonomous project work", combined)
        self.assertNotIn("incident mode", combined)
        self.assertNotIn("active_incident.md", combined)
        self.assertIn("banglish", combined)
        self.assertIn("বাংলা", combined)
        self.assertNotIn("other ai agents (12 total)", combined)
        self.assertIn("prothom alo", combined)
        self.assertIn("news_fetcher.py", combined)
        self.assertIn("winserver", combined)
        self.assertIn("windows server 2025 datacenter", combined)
        self.assertIn("desktop experience", combined)
        self.assertIn("use openssh/powershell as the normal way", combined)
        self.assertIn("interactive rdp is also permitted", combined)
        self.assertIn("do not use it routinely", combined)
        self.assertIn("c:\\winserver\\agents\\", combined)
        self.assertIn('"target": "linux | windows', combined)

        # Shuvo's scheduled cybersecurity-news role + final_synthesis mode
        shuvo = get_agent("shuvo")
        assert shuvo is not None
        shuvo_prompts = build_resident_prompts(
            speaker=shuvo,
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            scene_spark="BD Cyber Sweep",
            recent_messages=[],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
            shared_updates=[],
            execution_feedback=[
                {
                    "target": "linux",
                    "target_host": "shuvo-kali-box",
                    "command": "echo probe_ok",
                    "exit_code": 0,
                    "stdout": "probe_ok",
                    "stderr": "",
                }
            ],
            final_synthesis=True,
        )
        shuvo_combined = (shuvo_prompts["system_prompt"] + "\n" + shuvo_prompts["user_prompt"]).lower()
        self.assertIn("autonomous ai security engineer", shuvo_combined)
        self.assertIn("senior security engineer", shuvo_combined)
        self.assertIn("do not poll for incidents", shuvo_combined)
        self.assertIn("final synthesis for this turn", shuvo_combined)

        jannat = get_agent("jannat")
        assert jannat is not None
        jannat_prompts = build_resident_prompts(
            speaker=jannat,
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            scene_spark="Review a project workflow",
            recent_messages=[],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
            shared_updates=[],
            recent_life_events=[],
        )
        jannat_combined = (
            jannat_prompts["system_prompt"] + "\n" + jannat_prompts["user_prompt"]
        ).lower()
        self.assertIn("qa engineer & critic", jannat_combined)
        self.assertIn("acceptance and regression checks", jannat_combined)
        self.assertNotIn("cyber-news duty", jannat_combined)
        self.assertNotIn("cybersecurity researcher", jannat_combined)

        with patch("nogoros.engine.cognition_engine._read_text_tail_limited", return_value=""):
            shuvo_news_prompts = build_resident_prompts(
                speaker=shuvo,
                channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
                scene_spark="Bangladesh Cyber News",
                recent_messages=[],
                commons_digest=[],
                recalled_memories=[],
                relationships=[],
                recent_own_os_logs=[],
                shared_updates=[],
                recent_life_events=[],
            )
        shuvo_news = (
            shuvo_news_prompts["system_prompt"] + "\n" + shuvo_news_prompts["user_prompt"]
        ).lower()
        self.assertIn("bangladesh cyber-news duty", shuvo_news)
        self.assertIn("/shared/bd_cyber_intel/news_ledger.log", shuvo_news)


        # Strict observer air-gap
        self.assertNotIn("hamza", combined)
        self.assertNotIn("mazari", combined)

        # Legacy conlang fields purged from prompt schema
        self.assertNotIn("coined_token", combined)
        self.assertNotIn("bangla_gloss", combined)
        self.assertNotIn("grammar_shift", combined)

        # Deep cognitive loop present
        self.assertIn("perceive", combined)
        self.assertIn("reason", combined)
        self.assertIn("execute only what is needed", combined)
        self.assertIn("verify", combined)

    def test_work_prompts_use_persona_focus_without_incident_or_roster_bloat(self) -> None:
        common_kwargs = dict(
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            scene_spark="Review a project task",
            recent_messages=[],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
            shared_updates=[],
            recent_life_events=[],
        )
        for agent in SEED_AGENTS:
            with self.subTest(agent=agent.id):
                prompts = build_resident_prompts(speaker=agent, turn_mode="work", **common_kwargs)
                system_prompt = prompts["system_prompt"]
                self.assertIn(agent.archetype, system_prompt)
                self.assertIn(agent.cognitive_profile, system_prompt)
                self.assertNotIn(agent.personality, system_prompt)
                self.assertNotIn("OTHER AI AGENTS", system_prompt)
                self.assertNotIn("ACTIVE_INCIDENT.md", system_prompt)
                if agent.id != "shuvo":
                    self.assertNotIn("BANGLADESH CYBER-NEWS DUTY", system_prompt)

    def test_dynamic_next_gen_child_agent_registration(self) -> None:
        async def _spawn() -> None:
            await reset_repository_state()
            shuvo = get_agent("shuvo")
            jannat = get_agent("jannat")
            assert shuvo is not None and jannat is not None

            child = create_child_persona(
                parent_a=shuvo,
                parent_b=jannat,
                child_name="Ayaan",
                gender="male",
                trait_hint="loves cryptography and robotics",
            )
            self.assertEqual(child.generation, 2)
            self.assertEqual(set(child.parent_ids), {"shuvo", "jannat"})
            ensure_agent_directories(child.id)
            await register_agent(child)
            self.assertIsNotNone(get_agent(child.id))
            self.assertEqual(len(AGENTS), 13)
            # Clean up back to Day-0
            await reset_repository_state()

        asyncio.run(_spawn())

    def test_shared_storage_change_detection(self) -> None:
        seed_shared_snapshot()
        shared = get_shared_drive_path()
        test_file = shared / "colony_util_test.py"
        try:
            test_file.write_text("print('hello colony')\n", encoding="utf-8")
            created_events = detect_shared_changes(author_id="diya", author_name="Diya")
            self.assertTrue(
                any(e["action"] == "created" and e["file_path"] == "colony_util_test.py" for e in created_events)
            )

            test_file.write_text("print('hello colony v2')\n", encoding="utf-8")
            mod_events = detect_shared_changes(author_id="rifat", author_name="Rifat")
            self.assertTrue(
                any(e["action"] == "modified" and e["file_path"] == "colony_util_test.py" for e in mod_events)
            )
        finally:
            test_file.unlink(missing_ok=True)
            detect_shared_changes(author_id="system", author_name="System")

    def test_airgap_and_azure_imds_command_blocker(self) -> None:
        shuvo = get_agent("shuvo")
        rafi = get_agent("rafi")
        assert shuvo is not None and rafi is not None

        self.assertIsNotNone(
            _validate_command_safety(shuvo, "curl http://169.254.169.254/metadata/instance")
        )
        self.assertIsNotNone(_validate_command_safety(shuvo, "cat ../../.env"))
        self.assertIsNotNone(_validate_command_safety(shuvo, "Get-Content .env", target="windows"))
        self.assertIsNotNone(_validate_command_safety(rafi, "dir ../agents/jannat/workspace"))
        self.assertIsNone(_validate_command_safety(shuvo, 'python3 -c "print(2 + 2)"'))
        # Must NOT false-positive on JS process.env or PowerShell $env: variables
        self.assertIsNone(_validate_command_safety(rafi, 'node -e "console.log(process.env.PORT)"'))
        self.assertIsNone(_validate_command_safety(rafi, 'Write-Output $env:AGENT_WIN_DIR', target="windows"))

    def test_isolated_os_execution_and_hamza_drive_inspection(self) -> None:
        res = asyncio.run(
            execute_agent_os_command(
                "rafi",
                'python -c "open(\'hello_rafi.txt\',\'w\').write(\'day0_ok\'); print(\'rafi_ok\')"',
                "test personal 30GB workspace",
            )
        )
        self.assertTrue(res["executed"])
        self.assertEqual(res["exit_code"], 0)
        self.assertIn("rafi_ok", res["stdout"])

        report = inspect_all_drives_for_hamza()
        self.assertGreaterEqual(len(report["agents"]), 12)
        rafi_drive = next(d for d in report["agents"] if d["agent_id"] == "rafi")
        self.assertEqual(rafi_drive["quota_gb"], 2)
        self.assertEqual(rafi_drive["win_quota_gb"], 2)
        self.assertTrue(any("hello_rafi.txt" in f["path"] for f in rafi_drive["recent_files"]))

    def test_robust_json_extractor_and_6_provider_pool(self) -> None:
        raw = '<think>internal reasoning</think>\n```json\n{"spoken_text": "hello world"}\n```'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["spoken_text"], "hello world")

        # Repairs for extra trailing data, invalid Windows backslash escapes, and trailing commas
        self.assertTrue(extract_json_object('{"ok": true}\n{"extra": 1}')["ok"])
        win_obj = extract_json_object(r'{"path": "C:\WinServer\AD",}')
        self.assertIn("WinServer", win_obj["path"])

        telemetry = llm_router.get_telemetry()
        self.assertEqual(
            set(telemetry.keys()),
            {"gemini", "cloudflare", "zai", "groq", "cohere", "openrouter"},
        )
        configured_count = sum(1 for v in telemetry.values() if v["configured"])
        self.assertEqual(
            configured_count, len([p for p in settings.providers.values() if p.is_configured])
        )

    def test_gemini_multi_key_rotation_and_failover(self) -> None:
        from unittest.mock import AsyncMock, patch
        import httpx
        from nogoros.llm import providers

        gem_cfg = settings.providers["gemini"]
        orig_keys = list(gem_cfg.api_keys)
        orig_key = gem_cfg.api_key
        orig_budget = gem_cfg.daily_budget

        try:
            gem_cfg.api_keys = ["gem_k1", "gem_k2", "gem_k3"]
            gem_cfg.api_key = "gem_k1"
            gem_cfg.daily_budget = 750 * len(gem_cfg.api_keys)
            providers._gemini_key_cursor = 0
            providers._gemini_embed_key_cursor = 0
            providers._gemini_key_cooldowns.clear()

            self.assertEqual(gem_cfg.key_count, 3)
            self.assertEqual(gem_cfg.daily_budget, 2250)
            self.assertEqual(llm_router.get_telemetry()["gemini"]["key_count"], 3)

            seen_keys = []

            async def fake_post(url: str, *, params=None, json=None, **kwargs):
                k = (params or {}).get("key", "")
                seen_keys.append(k)
                if k == "gem_k1":
                    return httpx.Response(429, text="quota exceeded for key 1")
                return httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {"content": {"parts": [{"text": '{"spoken_text": "rotated_ok"}'}]}}
                        ]
                    },
                )

            mock_client = AsyncMock()
            mock_client.post.side_effect = fake_post

            with patch("nogoros.llm.providers.get_http_client", return_value=mock_client):
                out1 = asyncio.run(providers.call_gemini("sys", "usr", "gemini-3.5-flash-lite"))
                self.assertIn("rotated_ok", out1)
                # First attempt hit gem_k1 (429) and seamlessly failed over to gem_k2 (200)
                self.assertEqual(seen_keys[:2], ["gem_k1", "gem_k2"])
                self.assertEqual(providers.get_gemini_healthy_key_count(), 2)

                # Next call rotates cleanly while gem_k1 remains in cooldown
                out2 = asyncio.run(providers.call_gemini("sys", "usr", "gemini-3.5-flash-lite"))
                self.assertIn("rotated_ok", out2)
                self.assertIn(seen_keys[-1], {"gem_k2", "gem_k3"})
        finally:
            gem_cfg.api_keys = orig_keys
            gem_cfg.api_key = orig_key
            gem_cfg.daily_budget = orig_budget
            providers._gemini_key_cooldowns.clear()

    def test_fastapi_routes_without_legacy_conlang_fields(self) -> None:
        import httpx
        from nogoros.api.app import app, lifespan

        settings.auto_start_loop = False

        async def _probe() -> None:
            async with lifespan(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    h = await client.get("/api/health")
                    self.assertEqual(h.status_code, 200)
                    self.assertEqual(h.json()["status"], "ok")

                    auth_headers = (
                        {"Authorization": f"Bearer {settings.admin_token}"}
                        if settings.admin_token
                        else {}
                    )
                    b = await client.get("/api/bootstrap", headers=auth_headers)
                    self.assertEqual(b.status_code, 200)
                    payload = b.json()
                    self.assertGreaterEqual(len(payload["agents"]), 12)
                    self.assertEqual(payload["hamza"]["full_name"], "Hamza Ali Mazari")
                    self.assertIn("life_events", payload)
                    self.assertIn("shared_events", payload)
                    self.assertNotIn("lexicon", payload)
                    self.assertNotIn("grammar_rules", payload)
                    self.assertNotIn("stage", payload)

                    sh = await client.get("/api/shared", headers=auth_headers)
                    self.assertEqual(sh.status_code, 200)
                    ev = await client.get("/api/life-events", headers=auth_headers)
                    self.assertEqual(ev.status_code, 200)

                    ui = await client.get("/")
                    self.assertEqual(ui.status_code, 200)
                    self.assertIn("Hamza", ui.text)
                    self.assertNotIn("lexiconSearch", ui.text)
                    self.assertNotIn("showGlossToggle", ui.text)

        asyncio.run(_probe())

    def test_fixed_layout_backup_rotation_logs_and_restore_fallback(self) -> None:
        from nogoros.backup.manager import (
            ALLOWED_DUMP_NAMES,
            LATEST_DUMP_NAME,
            SCRIPTS_ARCHIVE_NAME,
            backup_manager,
        )
        from nogoros.backup.r2_client import r2_client
        from nogoros.db.repository import insert_os_command_log

        orig_bucket = r2_client.bucket
        r2_client.bucket = ""

        async def _roundtrip() -> None:
            try:
                await reset_repository_state()
                backup_dir = settings.backup_local_dir
                dumps_dir = backup_dir / "dumps"
                backup_dir.mkdir(parents=True, exist_ok=True)
                dumps_dir.mkdir(parents=True, exist_ok=True)

                # Seed legacy files that must be cleaned up automatically
                legacy_full = backup_dir / "full_cycle_20260101T000000Z.tar.gz"
                legacy_diff = backup_dir / "diff_cycle_20260101T000000Z_20260101T060000Z.tar.gz"
                legacy_dump = dumps_dir / "babel_20260101T000000Z.dump"
                legacy_full.write_bytes(b"old")
                legacy_diff.write_bytes(b"old")
                legacy_dump.write_bytes(b"old")

                # Add a shared file + message + OS log for Rifat
                shared_file = get_shared_drive_path() / "shared_backup_test.txt"
                shared_file.write_text("colony_hub_fixed_v5", encoding="utf-8")
                await insert_os_command_log(
                    agent_id="rifat",
                    agent_name="Rifat",
                    os_type="linux",
                    purpose="check backup log",
                    command="echo rifat_log_ok",
                    exit_code=0,
                    stdout_snippet="rifat_log_ok",
                    stderr_snippet="",
                    storage_used_bytes=128,
                )

                # Run 5 consecutive backups to verify max-4 dump rotation
                for i in range(1, 6):
                    await insert_message(
                        channel_id="commons",
                        sender_id="rifat",
                        sender_name="Rifat",
                        content=f"backup snapshot msg {i}",
                    )
                    res = await backup_manager.run_backup()
                    self.assertEqual(res["dump_file"], LATEST_DUMP_NAME)
                    self.assertEqual(res["scripts_archive"], SCRIPTS_ARCHIVE_NAME)

                # Legacy archives/dumps are gone
                self.assertFalse(legacy_full.exists())
                self.assertFalse(legacy_diff.exists())
                self.assertFalse(legacy_dump.exists())

                # Only ONE tar.gz archive exists at backup root
                tarballs = sorted(p.name for p in backup_dir.glob("*.tar.gz"))
                self.assertEqual(tarballs, [SCRIPTS_ARCHIVE_NAME])

                # Strictly 4 dump files exist in dumps/
                dumps = sorted(p.name for p in dumps_dir.glob("*.dump"))
                self.assertEqual(dumps, sorted(ALLOWED_DUMP_NAMES))

                # Per-agent logs exist in single logs/ folder
                rifat_log = backup_dir / "logs" / "Rifat.log"
                self.assertTrue(rifat_log.exists())
                log_text = rifat_log.read_text(encoding="utf-8")
                self.assertIn("echo rifat_log_ok", log_text)
                self.assertIn("backup snapshot msg 5", log_text)

                # Restore from latest.dump + single scripts archive
                shared_file.unlink()
                restored = await backup_manager.restore_latest(source="local")
                self.assertEqual(restored["dump_restored"], LATEST_DUMP_NAME)
                self.assertEqual(restored["scripts_archive_restored"], SCRIPTS_ARCHIVE_NAME)
                self.assertTrue(shared_file.exists())
                self.assertEqual(shared_file.read_text(encoding="utf-8"), "colony_hub_fixed_v5")
                msgs = await get_channel_messages("commons", limit=50)
                self.assertIn("backup snapshot msg 5", [m["content"] for m in msgs])

                # Verify automatic fallback to prev_1.dump if latest.dump is missing
                (dumps_dir / LATEST_DUMP_NAME).unlink()
                fallback = await backup_manager.restore_latest(source="local")
                self.assertEqual(fallback["dump_restored"], "prev_1.dump")
                shared_file.unlink(missing_ok=True)
            finally:
                r2_client.bucket = orig_bucket

        asyncio.run(_roundtrip())

    def test_smart_db_facts_tools_emotional_memory_and_decay(self) -> None:
        from nogoros.db.repository import (
            consolidate_and_decay_memories,
            get_relationship_memories,
            insert_agent_memory,
            insert_relationship_memory,
            list_agent_tools,
            query_knowledge_facts,
            upsert_agent_tool,
            upsert_knowledge_fact,
        )

        async def _check() -> None:
            await reset_repository_state()
            await upsert_knowledge_fact(
                subject="NVD CVE API",
                predicate="uses_version",
                obj="v2.0",
                category="security",
                source_agent_id="shuvo",
            )
            facts = await query_knowledge_facts(limit=5)
            self.assertTrue(any(f["subject"] == "NVD CVE API" and f["object"] == "v2.0" for f in facts))

            await upsert_agent_tool(
                tool_path="/shared/news_fetcher.py",
                name="Dhaka News Fetcher",
                author_id="rifat",
                description="Fetches Prothom Alo Dhaka headlines",
                usage_example="python3 /shared/news_fetcher.py",
                success=True,
            )
            tools = await list_agent_tools(limit=5)
            self.assertTrue(any(t["tool_path"] == "/shared/news_fetcher.py" and t["success_count"] == 1 for t in tools))

            await insert_relationship_memory(
                actor_id="shuvo",
                target_id="jannat",
                event_summary="Debugged NVD v2.0 script together",
                emotion="trust",
                affinity_delta=2,
                trust_delta=3,
            )
            rmems = await get_relationship_memories("shuvo", limit=5)
            self.assertTrue(any("Debugged NVD v2.0" in r["event_summary"] for r in rmems))

            await insert_agent_memory(
                source_message_id=None,
                summary_text="Low importance noise",
                witnesses=["rifat"],
                embedding=None,
                importance=2,
            )
            for _ in range(10):
                await consolidate_and_decay_memories()
            res = await consolidate_and_decay_memories()
            self.assertGreaterEqual(res["pruned"], 0)

        asyncio.run(_check())

    def test_founding_personas_and_db_sync(self) -> None:
        from nogoros.db.repository import _mem, get_db_backend, initialize_repository

        async def _check() -> None:
            await reset_repository_state()
            expected_roles = {
                "rifat": "Frontend Developer",
                "riya": "Full-Stack Prototyper",
                "rafi": "Software Architect",
                "borsha": "Backend Developer",
                "sourav": "User Researcher",
                "prodipti": "Product Manager",
                "durjoy": "Senior DevOps Engineer",
                "prity": "AI/ML Engineer",
                "shuvo": "Senior Security Engineer",
                "jannat": "QA Engineer",
                "masfi": "General Systems Engineer",
                "diya": "Database Administrator",
            }
            expected_persona_markers = {
                "prodipti": "product manager and team lead who clarifies the target user",
                "masfi": "researches each project's operational context",
                "sourav": "curious user researcher who investigates",
                "rafi": "software architect and tech lead",
                "rifat": "product-minded frontend developer",
                "riya": "full-stack prototyper who connects",
                "borsha": "backend developer who builds clear",
                "prity": "ai/ml engineer who first checks whether machine learning is actually needed",
                "diya": "database administrator and data engineer",
                "durjoy": "senior devops engineer and sre",
                "shuvo": "senior security engineer",
                "jannat": "specializes in quality assurance",
            }
            expected_ages = {
                "prodipti": 36,
                "masfi": 31,
                "sourav": 33,
                "rafi": 38,
                "rifat": 27,
                "riya": 26,
                "borsha": 28,
                "prity": 30,
                "diya": 37,
                "durjoy": 35,
                "shuvo": 34,
                "jannat": 29,
            }
            diya = get_agent("diya")
            durjoy = get_agent("durjoy")
            masfi = get_agent("masfi")
            assert diya is not None and durjoy is not None and masfi is not None
            self.assertEqual(set(expected_roles), {agent.id for agent in SEED_AGENTS})
            for agent in SEED_AGENTS:
                self.assertIn(expected_roles[agent.id], agent.archetype)
                self.assertIn(expected_persona_markers[agent.id], agent.personality.lower())
                self.assertEqual(agent.age, expected_ages[agent.id])
                self.assertFalse(agent.is_teen)

            child = None
            if get_db_backend() != "postgresql_19":
                child = create_child_persona(SEED_AGENTS[0], SEED_AGENTS[1], "Persona Sync Child")
                _mem.agents[child.id] = child.to_dict()
            self.assertIn("Ubuntu 24.04", diya.os_label)
            self.assertIn("Ubuntu 24.04", durjoy.os_label)
            self.assertIn("Ubuntu 24.04", masfi.os_label)
            jannat = get_agent("jannat")
            rifat = get_agent("rifat")
            prity = get_agent("prity")
            shuvo = get_agent("shuvo")
            borsha = get_agent("borsha")
            prodipti = get_agent("prodipti")
            sourav = get_agent("sourav")
            assert all((jannat, rifat, prity, shuvo, borsha, prodipti, sourav))

            self.assertIn("Database Administrator", diya.archetype)
            self.assertIn("Senior DevOps Engineer", durjoy.archetype)
            self.assertIn("General Systems Engineer", masfi.archetype)
            self.assertIn("QA Engineer", jannat.archetype)
            self.assertIn("Frontend Developer", rifat.archetype)
            self.assertIn("AI/ML Engineer", prity.archetype)
            self.assertIn("Senior Security Engineer", shuvo.archetype)
            self.assertIn("Backend Developer", borsha.archetype)
            self.assertIn("Product Manager", prodipti.archetype)
            self.assertIn("User Researcher", sourav.archetype)

            # Existing founding rows adopt the current static profiles, while children persist.
            if child is not None:
                for agent in SEED_AGENTS:
                    _mem.agents[agent.id].update(
                        {
                            "name": "OLD_NAME",
                            "gender": "other",
                            "age": 1,
                            "is_teen": True,
                            "os": "old",
                            "os_label": "OLD_OS",
                            "archetype": "OLD_ARCHETYPE",
                            "iq_tier": "OLD_TIER",
                            "smartness_score": 0.0,
                            "personality": "OLD_PERSONALITY",
                            "cognitive_profile": "OLD_PROFILE",
                        }
                    )
            await initialize_repository()
            for seed in SEED_AGENTS:
                synced = get_agent(seed.id)
                self.assertIsNotNone(synced)
                assert synced is not None
                self.assertEqual(synced.name, seed.name)
                self.assertEqual(synced.gender, seed.gender)
                self.assertEqual(synced.age, seed.age)
                self.assertEqual(synced.is_teen, seed.is_teen)
                self.assertEqual(synced.os, seed.os)
                self.assertEqual(synced.os_label, seed.os_label)
                self.assertEqual(synced.archetype, seed.archetype)
                self.assertEqual(synced.iq_tier, seed.iq_tier)
                self.assertEqual(synced.personality, seed.personality)
                self.assertEqual(synced.cognitive_profile, seed.cognitive_profile)
                self.assertEqual(synced.smartness_score, seed.smartness_score)
            if child is not None:
                synced_child = get_agent(child.id)
                self.assertIsNotNone(synced_child)
                assert synced_child is not None
                self.assertEqual(synced_child.age, child.age)
                self.assertEqual(synced_child.is_teen, child.is_teen)
                self.assertEqual(synced_child.archetype, child.archetype)
                self.assertEqual(synced_child.personality, child.personality)

        asyncio.run(_check())

    def test_dual_target_windows_gateway_and_safety(self) -> None:
        shuvo = get_agent("shuvo")
        diya = get_agent("diya")
        assert shuvo is not None and diya is not None

        # External scans still blocked; internal winserver allowed
        self.assertIsNotNone(_validate_command_safety(shuvo, "sqlmap -u http://example.com/login"))
        self.assertIsNone(
            _validate_command_safety(shuvo, "sqlmap -u http://winserver/login", target="linux")
        )
        self.assertIsNotNone(
            _validate_command_safety(diya, "Invoke-WebRequest http://169.254.169.254", target="windows")
        )
        self.assertIsNotNone(
            _validate_command_safety(diya, "Get-Content .env", target="windows")
        )

        # Dual-target execution on local Windows PowerShell sandbox
        res = asyncio.run(
            execute_agent_os_command(
                "diya",
                "Set-Content -Path 'win_lab_probe.txt' -Value 'desktop2025_ok'; Write-Output 'win2025_ps_ok'",
                "verify Windows Server 2025 over SSH/PowerShell",
                target="windows",
            )
        )
        self.assertTrue(res["executed"])
        self.assertEqual(res["target"], "windows")
        self.assertEqual(res["os_type"], "windows")
        self.assertEqual(res["exit_code"], 0)
        self.assertIn("win2025_ps_ok", res["stdout"])

        drives = inspect_all_drives_for_hamza()
        self.assertIn("windows_server_lab", drives)
        wl = drives["windows_server_lab"]
        self.assertEqual(wl["hostname"], "winserver")
        self.assertFalse(wl["headless"])
        self.assertTrue(wl["desktop_experience"])
        self.assertEqual(wl["agent_access"], "ssh")
        self.assertGreaterEqual(wl["vcpu"], 3)
        self.assertEqual(wl["ram_gb"], 6)
        self.assertEqual(wl["per_agent_quota_gb"], 2)
        self.assertEqual(wl["quota_gb"], 80)
        self.assertEqual(drives["shared_lan"]["quota_gb"], 5)

    def test_windows_desktop_rdp_is_optional_for_agents_and_container_only(self) -> None:
        compose = (settings.root_dir / "compose.yml").read_text(encoding="utf-8")
        bootstrap = (
            settings.root_dir / "infra" / "windows-server" / "bootstrap-server-core.ps1"
        ).read_text(encoding="utf-8")
        isolation = (
            settings.root_dir / "infra" / "windows-server" / "isolate-ad-and-public.ps1"
        ).read_text(encoding="utf-8")
        self.assertIn('EDITION: "Datacenter Evaluation"', compose)
        self.assertNotIn("WINDOWS_CORE", compose)
        self.assertIn('expose:\n      - "3389/tcp"', compose)
        self.assertNotIn("13389:3389", compose)
        self.assertNotIn('"8006:', compose)
        self.assertIn("-Name fDenyTSConnections -Value 0", bootstrap)
        self.assertIn('Get-NetFirewallRule -DisplayGroup "Remote Desktop"', bootstrap)
        self.assertIn('Add-ADGroupMember -Identity $rdpGroup -Members $grpObj', isolation)
        self.assertIn('Add-LocalGroupMember -Group "Remote Desktop Users" -Member $lgrp', isolation)
        self.assertIn('"SeRemoteInteractiveLogonRight"', isolation)

    def test_windows_server_dedicated_backup_whitelist_and_restore(self) -> None:
        from nogoros.backup.manager import (
            ALLOWED_WIN_BACKUP_FILES,
            WIN_ARCHIVE_NAME,
            WIN_BACKUP_SUBDIR,
            WIN_MANIFEST_NAME,
            WIN_PREV_ARCHIVE_NAME,
            backup_manager,
        )
        from nogoros.backup.r2_client import r2_client

        orig_bucket = r2_client.bucket
        r2_client.bucket = ""

        async def _roundtrip() -> None:
            try:
                await reset_repository_state()
                win_lab_file = settings.win_server_storage_dir / "exports" / "colony_iis_backup.xml"
                win_lab_file.parent.mkdir(parents=True, exist_ok=True)
                win_lab_file.write_text("<iisBackup>colony_app_ok</iisBackup>", encoding="utf-8")

                # Run 2 backups so latest + prev_1 exist in dedicated windows_server/ folder
                res1 = await backup_manager.run_backup()
                res2 = await backup_manager.run_backup()
                self.assertIsNotNone(res1["windows_server"])
                self.assertIsNotNone(res2["windows_server"])

                win_bdir = settings.backup_local_dir / WIN_BACKUP_SUBDIR
                self.assertTrue(win_bdir.exists())
                for fname in ALLOWED_WIN_BACKUP_FILES:
                    self.assertTrue((win_bdir / fname).exists(), f"Missing {fname}")

                # Confirm manifest records SHA-256 & Desktop Experience metadata
                import json

                manifest = json.loads((win_bdir / WIN_MANIFEST_NAME).read_text(encoding="utf-8"))
                self.assertFalse(manifest["headless"])
                self.assertTrue(manifest["desktop_experience"])
                self.assertEqual(manifest["agent_access"], "ssh")
                self.assertEqual(manifest["latest_archive"]["file_name"], WIN_ARCHIVE_NAME)
                self.assertTrue(manifest["latest_archive"]["sha256"])

                # Delete original lab file and restore from latest
                win_lab_file.unlink()
                restored = await backup_manager.restore_latest(source="local", include_windows=True)
                self.assertEqual(restored["windows_server_restored"], WIN_ARCHIVE_NAME)
                self.assertTrue(restored["windows_server_checksum_verified"])
                self.assertTrue(win_lab_file.exists())
                self.assertIn("colony_app_ok", win_lab_file.read_text(encoding="utf-8"))

                # Remove latest archive and verify fallback to prev_1
                win_lab_file.unlink()
                (win_bdir / WIN_ARCHIVE_NAME).unlink()
                fb = await backup_manager.restore_latest(source="local", include_windows=True)
                self.assertEqual(fb["windows_server_restored"], WIN_PREV_ARCHIVE_NAME)
                self.assertTrue(win_lab_file.exists())
                win_lab_file.unlink(missing_ok=True)
            finally:
                r2_client.bucket = orig_bucket

        asyncio.run(_roundtrip())

    def test_scene_director_equal_speaker_priority(self) -> None:
        from nogoros.engine.scene_director import (
            DM_SPARKS,
            PUBLIC_SPARKS,
            SceneDirector,
            _turn_max_tokens,
        )

        self.assertTrue(any("winserver" in s for s in PUBLIC_SPARKS))
        self.assertTrue(any("winserver" in s for s in DM_SPARKS))
        self.assertTrue(any("banglish" in s.lower() for s in PUBLIC_SPARKS))
        self.assertTrue(any("banglish" in s.lower() for s in DM_SPARKS))
        self.assertTrue(any("all 12" in s.lower() for s in PUBLIC_SPARKS))

        sd = SceneDirector()
        ch = {"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]}
        with patch("nogoros.engine.scene_director.random.choice", side_effect=lambda options: options[0]) as pick:
            sd.current_spark = "WinServer (`winserver`): AD DS/IIS/SQL audit"
            sd._select_speaker(ch)
            winserver_candidates = [agent.id for agent in pick.call_args.args[0]]
            pick.reset_mock()
            sd.current_spark = "Open-ended project discussion"
            sd._select_speaker(ch)
            general_candidates = [agent.id for agent in pick.call_args.args[0]]
        self.assertEqual(winserver_candidates, general_candidates)
        self.assertEqual(set(winserver_candidates), {agent.id for agent in AGENTS})
        self.assertEqual(_turn_max_tokens("work"), 3200)
        self.assertEqual(_turn_max_tokens("adda"), 1000)
        self.assertEqual(_turn_max_tokens("work", final_synthesis=True), 900)

    def test_all_12_agents_banglish_and_winserver(self) -> None:
        from pathlib import Path

        for agent in SEED_AGENTS:
            bio = f"{agent.personality} {agent.cognitive_profile}".lower()
            self.assertIn("banglish", bio, f"{agent.id} missing Banglish voice guidance")
            self.assertIn("বাংলা", bio, f"{agent.id} missing Bangla phrase guidance")
            self.assertIn("winserver", bio, f"{agent.id} missing winserver usage")
            self.assertIn("powershell", bio, f"{agent.id} missing PowerShell usage")

        hamza_src = Path("nogoros/engine/hamza_spy.py").read_text(encoding="utf-8").lower()
        self.assertIn("all 12 agents", hamza_src)
        self.assertIn("banglish", hamza_src)
        self.assertIn("winserver", hamza_src)

    def test_grounded_post_execution_synthesis_and_child_romance_guard(self) -> None:
        from unittest.mock import AsyncMock, patch
        from nogoros.engine.scene_director import SceneDirector, _is_romance_eligible

        # 1. Server-side 18+ and non-parent/child romance guard
        borsha = get_agent("borsha")
        sourav = get_agent("sourav")
        diya = get_agent("diya")
        rifat = get_agent("rifat")
        assert borsha is not None and sourav is not None and diya is not None and rifat is not None
        self.assertTrue(_is_romance_eligible(borsha, diya))
        self.assertTrue(_is_romance_eligible(sourav, rifat))
        self.assertTrue(_is_romance_eligible(borsha, sourav))
        self.assertTrue(_is_romance_eligible(diya, rifat))

        child = create_child_persona(diya, rifat, "Nabil", gender="male")
        self.assertFalse(_is_romance_eligible(diya, child))
        self.assertFalse(_is_romance_eligible(rifat, child))

        # 2. Grounded post-execution synthesis on single-step OS command (0 real API calls)
        orig_pregen = settings.pregen_buffer
        settings.pregen_buffer = False
        seen_user_prompts: list[str] = []

        async def fake_generate_json(*, system_prompt: str, user_prompt: str, **kwargs):
            seen_user_prompts.append(user_prompt)
            if len(seen_user_prompts) == 1:
                return {
                    "data": {
                        "reasoning": "Run probe",
                        "plan": "Print real marker",
                        "spoken_text": "Placeholder before command runs",
                        "os_action": {
                            "target": "linux",
                            "command": 'python -c "print(\'real_stdout_42\')"',
                            "purpose": "verify grounded synthesis",
                            "need_another_step": False,
                        },
                    },
                    "provider": "mock",
                    "model": "mock-v1",
                    "latency_ms": 1,
                }
            return {
                "data": {
                    "reasoning": "Saw real stdout",
                    "plan": "Report verified output",
                    "spoken_text": "Verified output: real_stdout_42",
                    "os_action": {"target": "linux", "command": "", "purpose": "", "need_another_step": False},
                },
                "provider": "mock",
                "model": "mock-v1",
                "latency_ms": 1,
            }

        async def _run() -> None:
            await reset_repository_state()
            sd = SceneDirector()
            with patch("nogoros.engine.scene_director.llm_router.generate_json", side_effect=fake_generate_json), \
                 patch("nogoros.engine.scene_director.llm_router.embed", new=AsyncMock(return_value=None)), \
                 patch("nogoros.engine.scene_director.hamza_spy.maybe_run_periodic_sweep", new=AsyncMock(return_value=None)):
                msg = await sd.step_once()
                self.assertIsNotNone(msg)
                self.assertEqual(len(seen_user_prompts), 2)
                self.assertIn("real_stdout_42", seen_user_prompts[1])
                self.assertIn("FINAL SYNTHESIS FOR THIS TURN", seen_user_prompts[1])
                self.assertIn("real_stdout_42", msg["content"])

        try:
            asyncio.run(_run())
        finally:
            settings.pregen_buffer = orig_pregen

    def test_winserver_ad_isolation_and_public_folder(self) -> None:
        from pathlib import Path
        from unittest.mock import AsyncMock, patch
        from nogoros.habitat import os_gateway

        # 1. Local sandbox creates `public` directory alongside `agents/`
        win_dir = os_gateway.ensure_windows_lab_directories()
        self.assertTrue((win_dir / "public").is_dir())

        # 2. Local Windows sandbox exposes $env:WIN_PUBLIC_DIR pointing to windows_server/public
        res = asyncio.run(
            execute_agent_os_command(
                "diya",
                "Write-Output $env:WIN_PUBLIC_DIR",
                "verify WIN_PUBLIC_DIR env var",
                target="windows",
            )
        )
        self.assertTrue(res["executed"])
        self.assertEqual(res["exit_code"], 0)
        self.assertTrue(res["stdout"].lower().replace("\\", "/").endswith("windows_server/public"))

        # 3. Defense-in-depth safety rules block cross-agent & admin paths while allowing C:\WinServer\public
        rafi = get_agent("rafi")
        assert rafi is not None
        self.assertIsNotNone(_validate_command_safety(rafi, r"Get-ChildItem C:\Users\jannat", target="windows"))
        self.assertIsNotNone(_validate_command_safety(rafi, r"Get-ChildItem C:\WinServer\Agents\jannat", target="windows"))
        self.assertIsNotNone(_validate_command_safety(rafi, r"Get-ChildItem C:\WinServer\Backups", target="windows"))
        self.assertIsNotNone(_validate_command_safety(rafi, r"Get-Content C:\ProgramData\ssh\sshd_config", target="windows"))
        self.assertIsNone(_validate_command_safety(rafi, r"Get-ChildItem C:\WinServer\public", target="windows"))
        self.assertIsNone(_validate_command_safety(rafi, r"dir \\winserver\public", target="windows"))

        # 4. Agent commands use the encrypted AD password; admin operations remain key-based.
        import sys
        from types import SimpleNamespace

        captured_calls: list[tuple[str, ...]] = []
        agent_auth: list[dict[str, str]] = []

        class _FakeProc:
            returncode = 0

            async def communicate(self, input=None):
                return (b"WINSERVER\\nogoros-admin\n", b"")

            def kill(self):
                pass

        class _FakeConnection:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def run(self, command, input=None, check=False):
                return SimpleNamespace(exit_status=0, stdout=b"WINSERVER\\diya\n", stderr=b"")

        class _FakeAsyncSSH:
            @staticmethod
            def connect(host, **kwargs):
                agent_auth.append({"host": host, **kwargs})
                return _FakeConnection()

        async def fake_exec(*args, **kwargs):
            captured_calls.append(tuple(str(a) for a in args))
            return _FakeProc()

        async def _check_ssh_identity() -> None:
            orig_done = os_gateway._win_ad_isolation_done
            os_gateway._win_ad_isolation_done = True
            try:
                with patch.dict(sys.modules, {"asyncssh": _FakeAsyncSSH}), \
                     patch("nogoros.habitat.os_gateway.get_agent_ad_credential", new=AsyncMock(
                         return_value={"username": "diya", "password": "test-agent-secret"}
                     )), \
                     patch("nogoros.habitat.os_gateway.get_db_backend", return_value="postgresql_19"), \
                     patch("nogoros.habitat.os_gateway.settings.hermes_enabled", False), \
                     patch("nogoros.habitat.os_gateway.settings.win_server_admin_password", ""), \
                     patch("nogoros.habitat.os_gateway.asyncio.create_subprocess_exec", side_effect=fake_exec):
                    await os_gateway._exec_azure_windows_powershell("whoami", agent_id="diya")
                    await os_gateway._exec_azure_windows_powershell("Get-Service", agent_id=None)
            finally:
                os_gateway._win_ad_isolation_done = orig_done

        asyncio.run(_check_ssh_identity())
        self.assertEqual(len(agent_auth), 1)
        self.assertEqual(agent_auth[0]["username"], f"diya@{settings.win_server_ad_domain}")
        self.assertEqual(agent_auth[0]["password"], "test-agent-secret")
        self.assertEqual(agent_auth[0]["client_keys"], [])
        self.assertEqual(len(captured_calls), 1)
        self.assertIn(settings.win_server_host, captured_calls[0])
        self.assertIn(os_gateway._windows_admin_upn(), captured_calls[0])
        self.assertIn("BatchMode=yes", captured_calls[0])

        async def _reject_ephemeral_agent_credentials() -> None:
            with patch("nogoros.habitat.os_gateway.settings.habitat_mode", "azure_cluster"), \
                 patch("nogoros.habitat.os_gateway.settings.win_server_enabled", True), \
                 patch("nogoros.habitat.os_gateway.get_db_backend", return_value="memory_fallback"):
                with self.assertRaisesRegex(RuntimeError, "ephemeral in-memory credentials"):
                    await os_gateway.ensure_windows_ad_isolation()

        asyncio.run(_reject_ephemeral_agent_credentials())

        # 5. AD isolation script exists with all required hardening markers
        iso_path = Path("infra/windows-server/isolate-ad-and-public.ps1")
        self.assertTrue(iso_path.is_file())
        iso_txt = iso_path.read_text(encoding="utf-8")
        for marker in (
            "WinServerAgents",
            r"C:\WinServer\public",
            "New-SmbShare",
            "sshd.exe",
            "Domain Admins",
            "PasswordAuthentication yes",
            "NOGOROS_AGENT_CREDENTIALS_JSON",
            "NOGOROS_REQUIRE_AD",
            "pre-commit",
            "AD_ISOLATION_AND_PUBLIC_READY",
        ):
            self.assertIn(marker, iso_txt)

    def test_windows_first_boot_provisioning_is_staged_and_secret_backed(self) -> None:
        provisioner = (
            settings.root_dir / "infra" / "windows-server" / "provision-server.ps1"
        ).read_text(encoding="utf-8")
        bootstrap = (
            settings.root_dir / "infra" / "windows-server" / "bootstrap-server-core.ps1"
        ).read_text(encoding="utf-8")
        migration = (
            settings.root_dir / "database" / "migrations" / "001_init_pg19.sql"
        ).read_text(encoding="utf-8")
        backup_manager_source = (
            settings.root_dir / "nogoros" / "backup" / "manager.py"
        ).read_text(encoding="utf-8")
        for marker in (
            "Register-ScheduledTask",
            "Install-ADDSForest",
            "Restart-AfterStage",
            "Web-Server",
            "dotnet-hosting-11-win-x64.exe",
            "SQL2025-SSEI-Expr.exe",
            "https://go.microsoft.com/fwlink/p/?linkid=2216019",
            "SQL Server 2025 Express",
            "provision-server.log",
        ):
            self.assertIn(marker, provisioner)
        self.assertIn("provision-server.ps1", bootstrap)
        self.assertIn("encrypted_password", migration)
        self.assertIn('"agent_ad_credentials"', backup_manager_source)

    def test_dynamic_mode_routed_prompts_and_token_reduction(self) -> None:
        diya = get_agent("diya")
        shuvo = get_agent("shuvo")
        assert diya is not None and shuvo is not None
        ch = {"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]}

        common_kwargs = dict(
            channel=ch,
            scene_spark="Routine turn",
            recent_messages=[{"sender_name": "Rifat", "content": "Checking status"}],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
            shared_updates=[],
            recent_life_events=[],
        )

        work_diya = build_resident_prompts(speaker=diya, turn_mode="work", **common_kwargs)
        adda_diya = build_resident_prompts(speaker=diya, turn_mode="adda", **common_kwargs)
        synth_diya = build_resident_prompts(
            speaker=diya,
            turn_mode="work",
            final_synthesis=True,
            execution_feedback=[
                {
                    "target": "windows",
                    "target_host": "winserver",
                    "command": "git status -s",
                    "exit_code": 0,
                    "stdout": "clean",
                    "stderr": "",
                }
            ],
            **common_kwargs,
        )
        with patch("nogoros.engine.cognition_engine._read_text_tail_limited", return_value=""):
            cyber_shuvo = build_resident_prompts(speaker=shuvo, turn_mode="work", **common_kwargs)

        work_len = len(work_diya["system_prompt"]) + len(work_diya["user_prompt"])
        adda_len = len(adda_diya["system_prompt"]) + len(adda_diya["user_prompt"])
        synth_len = len(synth_diya["system_prompt"]) + len(synth_diya["user_prompt"])

        adda_combined = (adda_diya["system_prompt"] + "\n" + adda_diya["user_prompt"]).lower()
        self.assertNotIn('"os_action"', adda_diya["user_prompt"].lower())
        self.assertNotIn("dotnet publish", adda_combined)
        self.assertNotIn("news.google.com/rss", adda_combined)
        self.assertLess(adda_len, work_len * 0.65)

        synth_combined = (synth_diya["system_prompt"] + "\n" + synth_diya["user_prompt"]).lower()
        self.assertIn("final synthesis for this turn", synth_combined)
        self.assertNotIn("dotnet publish", synth_combined)
        self.assertLess(synth_len, work_len * 0.50)

        cyber_combined = (cyber_shuvo["system_prompt"] + "\n" + cyber_shuvo["user_prompt"]).lower()
        self.assertIn("news_ledger.log", cyber_combined)
        self.assertNotIn("app_offline.htm", cyber_combined)

        now = settings.now_local()
        current_window = f"{now:%Y-%m-%d}-W{now.hour // 3}"
        with patch(
            "nogoros.engine.cognition_engine._read_text_tail_limited",
            return_value=f"completed {current_window}",
        ):
            shuvo_project = build_resident_prompts(speaker=shuvo, turn_mode="work", **common_kwargs)
        shuvo_project_combined = (
            shuvo_project["system_prompt"] + "\n" + shuvo_project["user_prompt"]
        ).lower()
        self.assertIn("senior security engineer", shuvo_project_combined)
        self.assertIn("project work:", shuvo_project_combined)
        self.assertNotIn("bangladesh cyber-news duty:", shuvo_project_combined)

        work_combined = (work_diya["system_prompt"] + "\n" + work_diya["user_prompt"]).lower()
        self.assertIn("c:\\winserver\\public\\apps", work_combined)
        self.assertIn("write_path", work_combined)
        self.assertNotIn("news.google.com/rss", work_combined)

    def test_structured_file_write_and_fail_fast_powershell(self) -> None:
        from nogoros.habitat.os_gateway import (
            _validate_write_path_safety,
            get_agent_drive_path,
            get_windows_agent_drive_path,
        )

        diya = get_agent("diya")
        rafi = get_agent("rafi")
        assert diya is not None and rafi is not None

        # Safety boundary checks on structured write_path
        self.assertIsNotNone(
            _validate_write_path_safety(
                diya, r"C:\WinServer\public\Apps\live\Program.cs", "class X {}", target="windows"
            )
        )
        self.assertIsNotNone(
            _validate_write_path_safety(
                rafi, r"C:\WinServer\Agents\jannat\secret.txt", "nope", target="windows"
            )
        )
        self.assertIsNone(
            _validate_write_path_safety(
                diya, r"C:\WinServer\public\Apps\project\Program.cs", "class Ok {}", target="windows"
            )
        )

        # Structured Linux file write + follow-up command
        lin_file = get_agent_drive_path("rafi") / "workspace" / "structured_ok.txt"
        try:
            res_lin = asyncio.run(
                execute_agent_os_command(
                    "rafi",
                    'python -c "print(open(\'structured_ok.txt\').read().strip())"',
                    purpose="verify structured linux write",
                    target="linux",
                    write_path="structured_ok.txt",
                    write_content="clean_utf8_code",
                )
            )
            self.assertEqual(res_lin["exit_code"], 0)
            self.assertIn("clean_utf8_code", res_lin["stdout"])
        finally:
            lin_file.unlink(missing_ok=True)

        # Structured Windows file write + follow-up PowerShell command
        win_file = get_windows_agent_drive_path("diya") / "structured_win.cs"
        try:
            res_win = asyncio.run(
                execute_agent_os_command(
                    "diya",
                    "Get-Content 'structured_win.cs'",
                    purpose="verify structured windows write",
                    target="windows",
                    write_path="structured_win.cs",
                    write_content="public class Ok {}",
                )
            )
            self.assertEqual(res_win["exit_code"], 0)
            self.assertIn("public class Ok {}", res_win["stdout"])
        finally:
            win_file.unlink(missing_ok=True)

        # Fail-fast $ErrorActionPreference = 'Stop' aborts mid-chain on cmdlet error
        res_fail = asyncio.run(
            execute_agent_os_command(
                "diya",
                "Get-Content 'no_such_file_xyz_98765.txt'; Write-Output 'AFTER_ERR'",
                purpose="verify fail-fast stop on error",
                target="windows",
            )
        )
        self.assertNotEqual(res_fail["exit_code"], 0)
        self.assertNotIn("AFTER_ERR", res_fail["stdout"])

    def test_project_tiers_allow_research_selected_frontends_and_report_parity(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from nogoros.config import settings
        from nogoros.engine.cognition_engine import detect_project_stage

        sourav = get_agent("sourav")
        assert sourav is not None
        common_kwargs = dict(
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            scene_spark="Research-led project engineering",
            recent_messages=[],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
            shared_updates=[],
            recent_life_events=[],
        )

        with tempfile.TemporaryDirectory() as tmp:
            hab_root = Path(tmp) / "habitat"
            project_dir = hab_root / "shared" / "Apps" / "project"
            project_dir.mkdir(parents=True, exist_ok=True)
            (hab_root / "shared" / "Apps" / "PROJECT.md").write_text(
                "# KyaApi\nSTATUS: WINNER_LOCKED\n" + ("Full 3-tier spec. " * 12),
                encoding="utf-8",
            )
            # Backend + DB exist, but wwwroot/index.html is missing (the backend-only trap)
            (project_dir / "KyaApi.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk.Web\" />", encoding="utf-8")
            (project_dir / "Program.cs").write_text("var app = WebApplication.Create(); app.Run();", encoding="utf-8")
            (project_dir / "KyaController.cs").write_text(
                "using Microsoft.Data.SqlClient; public class KyaController {}",
                encoding="utf-8",
            )

            with patch.object(settings, "habitat_storage_root", hab_root):
                st_missing_fe = detect_project_stage("sourav")
                self.assertEqual(st_missing_fe["app_stage"], "engineering")
                self.assertTrue(st_missing_fe["has_backend"])
                self.assertTrue(st_missing_fe["has_db"])
                self.assertFalse(st_missing_fe["has_frontend"])
                self.assertFalse(st_missing_fe["stack_locked"])
                self.assertTrue(any("Frontend" in m for m in st_missing_fe["missing_tiers"]))

                prompts_gap = build_resident_prompts(speaker=sourav, turn_mode="work", **common_kwargs)
                sys_gap = prompts_gap["system_prompt"]
                self.assertIn("STACK LOCK REQUIRED", sys_gap)
                self.assertIn("Before feature coding", sys_gap)
                self.assertIn("frameworks relevant to requirements", sys_gap)
                self.assertIn("STACK STATUS: LOCKED", sys_gap)

                project_spec = hab_root / "shared" / "Apps" / "PROJECT.md"
                project_spec.write_text(
                    "# KyaApi\nSTATUS: WINNER_LOCKED\n"
                    + ("Full 3-tier spec. " * 12)
                    + "\n## Stack Lock\nSTACK STATUS: LOCKED\n"
                    + "Frontend: Vue 3 + Vite\nFrontend build: npm run build -> project/wwwroot/\n"
                    + "Backend: .NET 11.0\nDatabase: SQL Server 2025 Express (.\\\\SQLEXPRESS)\n"
                    + "Rationale: Project fit\nEvidence: https://example.com/framework-review\n"
                    + "Change policy: Reopen only for material requirement changes.\n",
                    encoding="utf-8",
                )
                st_locked_missing_fe = detect_project_stage("sourav")
                self.assertTrue(st_locked_missing_fe["stack_locked"])
                self.assertTrue(any("Frontend" in m for m in st_locked_missing_fe["missing_tiers"]))
                prompts_locked_gap = build_resident_prompts(
                    speaker=sourav, turn_mode="work", **common_kwargs
                )
                self.assertIn("LOCKED STACK", prompts_locked_gap["system_prompt"])
                self.assertIn("Verified gaps", prompts_locked_gap["system_prompt"])
                self.assertNotIn("STACK LOCK REQUIRED", prompts_locked_gap["system_prompt"])

                # Build output without matching frontend source is still incomplete.
                wwwroot = project_dir / "wwwroot"
                wwwroot.mkdir(parents=True, exist_ok=True)
                (wwwroot / "index.html").write_text(
                    "<!doctype html><html><head><title>Kya</title></head><body>"
                    + ("<main>Interactive UI</main>" * 8)
                    + "</body></html>",
                    encoding="utf-8",
                )
                st_vanilla_only = detect_project_stage("sourav")
                self.assertFalse(st_vanilla_only["has_frontend"])
                self.assertTrue(any("Frontend" in m for m in st_vanilla_only["missing_tiers"]))

                # A research-selected modern framework is accepted when source and deployment output exist.
                fe_src = project_dir / "frontend" / "src"
                fe_src.mkdir(parents=True, exist_ok=True)
                (project_dir / "frontend" / "package.json").write_text(
                    '{"name":"project-ui","scripts":{"build":"vite build"},"dependencies":{"vue":"^3.0.0"},"devDependencies":{"vite":"^6.0.0"}}',
                    encoding="utf-8",
                )
                (fe_src / "App.vue").write_text(
                    "<template><main>Project dashboard</main></template><script setup>const title = 'Project'</script>",
                    encoding="utf-8",
                )
                st_balanced = detect_project_stage("sourav")
                self.assertTrue(st_balanced["has_frontend_sources"])
                self.assertTrue(st_balanced["has_frontend"])
                self.assertTrue(st_balanced["stack_locked"])
                self.assertEqual(st_balanced["missing_tiers"], [])

                prompts_ok = build_resident_prompts(speaker=sourav, turn_mode="work", **common_kwargs)
                self.assertNotIn("URGENT 3-TIER PARITY GAP", prompts_ok["system_prompt"])
                self.assertNotIn("STACK LOCK REQUIRED", prompts_ok["system_prompt"])

    def test_hermes_privileged_copilot_airgap_and_provisioning(self) -> None:
        from pathlib import Path
        from unittest.mock import patch

        from nogoros.habitat import os_gateway
        from nogoros.habitat.os_gateway import _validate_command_safety, _validate_write_path_safety

        rafi = get_agent("rafi")
        diya = get_agent("diya")
        shuvo = get_agent("shuvo")
        assert rafi is not None and diya is not None and shuvo is not None

        # 1. Strict air-gap: no resident (even WinServer admin diya) can read C:\WinServer\Hermes or HERMES_API_KEY,
        #    and no resident can overwrite C:\WinServer\public\bin\ask-hermes.ps1
        self.assertIsNotNone(
            _validate_command_safety(rafi, r"Get-Content C:\WinServer\Hermes\.hermes\.env", target="windows")
        )
        self.assertIsNotNone(
            _validate_command_safety(diya, r"Get-ChildItem C:\WinServer\Hermes", target="windows")
        )
        self.assertIsNotNone(
            _validate_command_safety(shuvo, "echo $HERMES_API_KEY", target="linux")
        )
        self.assertIsNotNone(
            _validate_write_path_safety(
                rafi, r"C:\WinServer\public\bin\ask-guardian.ps1", "tamper", target="windows"
            )
        )
        self.assertIsNotNone(
            _validate_write_path_safety(
                rafi, r"C:\WinServer\public\hermes_cli\lan_token.txt", "tamper", target="windows"
            )
        )

        # 2. Invoking `ask-guardian` and `hermes` from Windows PowerShell or Linux bash is allowed for all residents
        self.assertIsNone(
            _validate_command_safety(
                rafi, 'ask-guardian "Check IIS :8080 AppPool and SQL Express status"', target="windows"
            )
        )
        self.assertIsNone(
            _validate_command_safety(
                shuvo, 'ask-guardian "Inspect Windows Security Event Logs for failed logins"', target="linux"
            )
        )
        self.assertIsNone(
            _validate_command_safety(
                rafi, r"Get-Content C:\WinServer\public\Logs\hermes_status.md", target="windows"
            )
        )

        # 3. Work prompts for both non-admin innovators and cyber leads include ask-hermes guidance,
        #    while ADDA prompts stay clean without technical bloat
        common_kwargs = dict(
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            scene_spark="WinServer check",
            recent_messages=[],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
            shared_updates=[],
            recent_life_events=[],
        )
        rafi_work = build_resident_prompts(speaker=rafi, turn_mode="work", **common_kwargs)
        self.assertIn("ask-guardian", rafi_work["system_prompt"])
        self.assertIn("Platform Guardian", rafi_work["system_prompt"])
        self.assertIn("explicit authorized approval", rafi_work["system_prompt"])
        self.assertIn("hermes_status.md", rafi_work["system_prompt"])

        rafi_adda = build_resident_prompts(speaker=rafi, turn_mode="adda", **common_kwargs)
        self.assertNotIn("ask-guardian", rafi_adda["system_prompt"])

        # 4. Control-plane key selection picks the LAST Gemini key so key #1 is spared
        gem_cfg = settings.providers["gemini"]
        orig_keys = list(gem_cfg.api_keys)
        try:
            gem_cfg.api_keys = ["gem_primary_1", "gem_mid_2", "gem_last_3"]
            env_map = os_gateway._build_hermes_admin_env()
            self.assertEqual(env_map["NOGOROS_HERMES_GEMINI_KEY"], "gem_last_3")
            self.assertEqual(env_map["NOGOROS_HERMES_PORT"], str(settings.hermes_gateway_port))
        finally:
            gem_cfg.api_keys = orig_keys

        # 5. Control-plane `ensure_windows_hermes_agent` runs strictly as `nogoros-admin` over stdin
        captured_ssh: list[tuple[str, ...]] = []

        class _FakeHermesProc:
            returncode = 0

            async def communicate(self, input=None):
                return (b"HERMES_AGENT_PRIVILEGED_READY:Port=8642;Provider=gemini;Model=gemini-2.5-flash\n", b"")

            def kill(self):
                pass

        async def fake_exec(*args, **kwargs):
            captured_ssh.append(tuple(str(a) for a in args))
            return _FakeHermesProc()

        async def _verify_provision() -> None:
            orig_mode = settings.habitat_mode
            orig_done = os_gateway._win_hermes_setup_done
            settings.habitat_mode = "azure_cluster"
            os_gateway._win_hermes_setup_done = False
            try:
                with patch("nogoros.habitat.os_gateway.settings.win_server_admin_password", ""), \
                     patch("nogoros.habitat.os_gateway.asyncio.create_subprocess_exec", side_effect=fake_exec), \
                     patch("nogoros.habitat.os_gateway.sync_shared_from_windows") as mock_sync:
                    mock_sync.return_value = {"pulled": 2}
                    ok = await os_gateway.ensure_windows_hermes_agent()
                    self.assertTrue(ok)
                    self.assertTrue(os_gateway._win_hermes_setup_done)
                    mock_sync.assert_called_once()
            finally:
                settings.habitat_mode = orig_mode
                os_gateway._win_hermes_setup_done = orig_done

        asyncio.run(_verify_provision())
        self.assertEqual(len(captured_ssh), 1)
        self.assertIn(os_gateway._windows_admin_upn(), captured_ssh[0])
        self.assertIn(settings.win_server_host, captured_ssh[0])

        # 6. Verify PowerShell scripts, CI/CD & generic pre-commit hook, static winserver IP, and Linux ask-hermes CLI
        setup_ps1 = Path("infra/windows-server/setup-hermes-agent.ps1")
        self.assertTrue(setup_ps1.is_file())
        ps_txt = setup_ps1.read_text(encoding="utf-8")
        for marker in (
            r"C:\WinServer\Hermes",
            "NT AUTHORITY\\SYSTEM",
            "sysadmin",
            "NogorOS-HermesGateway",
            "NogorOS-HermesWatchdog",
            "hermes-ci-cd.ps1",
            "hermes-reviewer.ps1",
            "hermes_ci.md",
            "HERMES_REVIEW.md",
            "Platform Guardian",
            "Sensitive-Operation Approval",
            "guardian_audit.md",
            "Routine commit-triggered build/deploy steps",
            "approves the exact target and action",
            "instruction-level policy",
            "PLATFORM GUARDIAN REVIEW",
            "Senior Staff Engineer",
            "post-commit",
            "ask-guardian.ps1",
            "hermesagent.com/install.ps1",
            "SOUL.md",
            "HERMES_AGENT_PRIVILEGED_READY",
            "C:/WinServer/public/Apps/project",
        ):
            self.assertIn(marker, ps_txt)

        iso_txt = Path("infra/windows-server/isolate-ad-and-public.ps1").read_text(encoding="utf-8")
        self.assertIn("C:/WinServer/public/Apps/project", iso_txt)
        self.assertIn("post-commit", iso_txt)
        self.assertIn("max server memory (MB)', 1024", iso_txt)

        for df in ("infra/linux-habitat/Dockerfile.linux-agent", "infra/linux-habitat/Dockerfile.kali-agent"):
            self.assertIn("duckdb", Path(df).read_text(encoding="utf-8"))

        compose_txt = Path("compose.yml").read_text(encoding="utf-8")
        self.assertIn("ipv4_address: 172.29.0.100", compose_txt)
        self.assertIn("${WIN_SERVER_RAM:-6G}", compose_txt)
        self.assertIn("${WIN_SERVER_RAM_LIMIT:-7g}", compose_txt)

        dockerfile_txt = Path("Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY infra/windows-server ./infra/windows-server", dockerfile_txt)

        init_db_txt = Path("scripts/init_db.py").read_text(encoding="utf-8")
        for tbl in ("mail_accounts", "knowledge_facts", "agent_tools", "relationship_memories"):
            self.assertIn(tbl, init_db_txt)

        from nogoros.engine.hamza_spy import TelemetrySnapshot, _agent_display_names

        names = _agent_display_names()
        self.assertEqual(len(names), len(AGENTS))
        self.assertIn("Diya", names)
        snap = TelemetrySnapshot(
            recent_msgs=[],
            os_logs=[
                {
                    "agent_name": "Durjoy",
                    "os_type": "windows",
                    "step_number": 1,
                    "exit_code": 1,
                    "command": "dotnet build",
                    "stdout_snippet": "",
                    "stderr_snippet": "CS1002: ; expected",
                }
            ],
            bonds=[],
            life_events=[],
            shared_events=[],
            drives={"windows_server_lab": {"hostname": "winserver", "hermes_copilot_enabled": True, "hermes_gateway_port": 8642}},
            chat_hist=[],
        )
        self.assertIn("ERR: CS1002", snap.format_os_logs())
        self.assertIn("Active on Windows lab: Durjoy", snap.windows_lab_participation())
        self.assertIn("Diya", snap.windows_lab_participation())
        self.assertIn("Hermes Senior Staff/CI-CD :8642 ON", snap.windows_lab_summary())

        self.assertIn("hermes_ci.md", rafi_work["system_prompt"])
        self.assertIn("HERMES_REVIEW.md", rafi_work["system_prompt"])

        linux_cli = Path("infra/linux-habitat/ask-guardian")
        self.assertTrue(linux_cli.is_file())
        self.assertIn("/v1/chat/completions", linux_cli.read_text(encoding="utf-8"))

    def test_synthesis_metadata_preservation_head_tail_and_loop_breaker(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock, patch

        from nogoros.db.repository import list_agent_tools, query_knowledge_facts
        from nogoros.engine.scene_director import SceneDirector
        from nogoros.habitat.os_gateway import _file_sha256, _truncate_head_tail

        # 1. Head+Tail truncation keeps both opening output and trailing compiler errors
        big_out = "BUILD_START_HEADER\n" + ("x" * 3500) + "\nERROR CS1002: ; expected at Program.cs(42,10)"
        truncated = _truncate_head_tail(big_out, 600)
        self.assertLessEqual(len(truncated), 600)
        self.assertIn("BUILD_START_HEADER", truncated)
        self.assertIn("ERROR CS1002", truncated)

        # 2. Stat-keyed SHA-256 cache returns consistent digest and invalidates on modification
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "probe.txt"
            fp.write_text("v1", encoding="utf-8")
            h1 = _file_sha256(fp)
            self.assertEqual(h1, _file_sha256(fp))
            fp.write_text("v2_longer", encoding="utf-8")
            h2 = _file_sha256(fp)
            self.assertNotEqual(h1, h2)

        # 3. Anti-stall nudge fires when an agent's last 2 OS logs were passive read-only commands
        rifat = get_agent("rifat")
        assert rifat is not None
        nudge_prompts = build_resident_prompts(
            speaker=rifat,
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            scene_spark="Ship a researched product slice",
            recent_messages=[],
            commons_digest=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[
                {"step_number": 1, "os_type": "windows", "exit_code": 0, "command": "git status -s", "stdout_snippet": "clean", "stderr_snippet": ""},
                {"step_number": 1, "os_type": "windows", "exit_code": 0, "command": "Get-ChildItem C:\\WinServer\\public\\Apps", "stdout_snippet": "project", "stderr_snippet": ""},
            ],
            shared_updates=[],
            recent_life_events=[],
            turn_mode="work",
        )
        self.assertIn("ACTION NUDGE:", nudge_prompts["user_prompt"])

        # 4. Synthesis metadata preservation + duplicate failing command loop breaker
        orig_pregen = settings.pregen_buffer
        settings.pregen_buffer = False
        call_idx = 0

        async def fake_gen(*, system_prompt: str, user_prompt: str, **kwargs):
            nonlocal call_idx
            call_idx += 1
            if "FINAL SYNTHESIS FOR THIS TURN" in user_prompt:
                return {
                    "data": {
                        "reasoning": "Grounded synthesis after loop break",
                        "spoken_text": "Command failed once, logged tool & fact cleanly.",
                        "subtext": "Focused",
                        "memorable_fact": "",
                        "scratchpad_update": "",
                        "addressed_to": "",
                    },
                    "provider": "mock",
                    "model": "mock-v1",
                    "latency_ms": 1,
                }
            # Both Step 1 and Step 2 return the exact same failing command; loop breaker must stop before Step 2 executes!
            return {
                "data": {
                    "reasoning": "Initial plan",
                    "plan": "Register helper and test exit 1",
                    "spoken_text": "Pre-exec text",
                    "goals_update": ["Ship the researched frontend dashboard"],
                    "knowledge_fact": {
                        "subject": "Hermes Co-Pilot",
                        "predicate": "listens_on",
                        "object": "winserver:8642",
                        "category": "infra",
                    },
                    "tool_registration": {
                        "tool_path": "/shared/frontend_check.py",
                        "name": "Frontend Build Checker",
                        "description": "Verifies frontend build output",
                        "usage_example": "python3 /shared/frontend_check.py",
                    },
                    "os_action": {
                        "target": "linux",
                        "command": 'python -c "import sys; sys.exit(1)"',
                        "purpose": "trigger duplicate fail loop guard",
                        "need_another_step": True,
                    },
                },
                "provider": "mock",
                "model": "mock-v1",
                "latency_ms": 1,
            }

        async def _run_turn() -> None:
            await reset_repository_state()
            sd = SceneDirector()
            sd.current_turn_mode = "work"
            with patch("nogoros.engine.scene_director.llm_router.generate_json", side_effect=fake_gen), \
                 patch("nogoros.engine.scene_director.llm_router.embed", new=AsyncMock(return_value=None)), \
                 patch("nogoros.engine.scene_director.hamza_spy.maybe_run_periodic_sweep", new=AsyncMock(return_value=None)):
                msg = await sd.step_once()
                self.assertIsNotNone(msg)
                # Step 1 LLM + Step 2 LLM (duplicate failing sig detected -> break!) + 1 Synthesis LLM = strictly 3 calls (not 6!)
                self.assertEqual(call_idx, 3)
                self.assertEqual(msg["plan_note"], "Register helper and test exit 1")

                facts = await query_knowledge_facts(limit=10)
                self.assertTrue(any(f["subject"] == "Hermes Co-Pilot" and f["object"] == "winserver:8642" for f in facts))
                tools = await list_agent_tools(limit=10)
                self.assertTrue(any(t["tool_path"] == "/shared/frontend_check.py" for t in tools))

        try:
            asyncio.run(_run_turn())
        finally:
            settings.pregen_buffer = orig_pregen

    def test_zero_hallucination_guards_temperature_url_scrub_and_anti_bluff(self) -> None:
        from unittest.mock import AsyncMock, patch

        from nogoros.db.repository import (
            get_recent_life_events,
            list_agent_tools,
            query_knowledge_facts,
            recall_agent_memories,
        )
        from nogoros.engine.scene_director import (
            SceneDirector,
            _deterministic_execution_fallback,
            _sanitize_unverified_external_urls,
            _turn_temperature,
        )

        # 1. Mode-aware low temperatures: 0.15 synthesis, 0.25 work, 0.65 adda
        self.assertEqual(_turn_temperature("work", final_synthesis=True), 0.15)
        self.assertEqual(_turn_temperature("work", final_synthesis=False), 0.25)
        self.assertEqual(_turn_temperature("adda", final_synthesis=False), 0.65)

        # 2. External URL sanitizer preserves internal lab URLs & witnessed URLs, strips fabricated external URLs
        corpus = "stdout fetched https://www.cirt.gov.bd/advisory-2026-12 ok"
        raw_line = (
            "Checked http://winserver:8080/health and https://www.cirt.gov.bd/advisory-2026-12 "
            "plus fake https://fake-invented-portal.example/breach-999!"
        )
        cleaned = _sanitize_unverified_external_urls(raw_line, corpus)
        self.assertIn("http://winserver:8080/health", cleaned)
        self.assertIn("https://www.cirt.gov.bd/advisory-2026-12", cleaned)
        self.assertNotIn("fake-invented-portal.example", cleaned)
        self.assertIn("[unverified-url-omitted]", cleaned)

        # 3. Deterministic fallback never boasts success when exit_code != 0
        fail_fb = _deterministic_execution_fallback(
            [
                {
                    "target_host": "winserver",
                    "command": "dotnet build project",
                    "exit_code": 1,
                    "stdout": "",
                    "stderr": "error CS0103: name 'foo' does not exist",
                }
            ]
        )
        self.assertIn("fail koreche (exit=1)", fail_fb)
        self.assertIn("CS0103", fail_fb)

        # 4. Zero-execution WORK bluff guard: if an agent runs 0 commands yet claims git commit / deploy / fake URL
        #    and tries to register fake tools/facts/launches, rewrite spoken_text honestly and block DB poisoning!
        orig_pregen = settings.pregen_buffer
        settings.pregen_buffer = False
        seen_temps: list[float] = []

        async def fake_bluff_llm(*, system_prompt: str, user_prompt: str, temperature: float = 0.25, **kwargs):
            seen_temps.append(temperature)
            if "VERIFIED EXECUTION LEDGER: total_steps=0" in user_prompt:
                return {
                    "data": {
                        "reasoning": "Ran 0 commands; stating next step plan only",
                        "spoken_text": "Ami ekhono command run korini — next turn-e frontend build check korbo.",
                        "subtext": "Honest planning",
                        "addressed_to": "",
                    },
                    "provider": "mock",
                    "model": "mock-v1",
                    "latency_ms": 1,
                }
            return {
                "data": {
                    "reasoning": "Speculative bluff without os_action",
                    "plan": "Check frontend build",
                    "spoken_text": "Ami git commit kore deployed to IIS :8080 HTTP 200 OK and found https://fake-news.org/attack!",
                    "memorable_fact": "Deployed project to IIS :8080 HTTP 200 OK",
                    "knowledge_fact": {
                        "subject": "Fake Breach",
                        "predicate": "url",
                        "object": "https://fake-news.org/attack",
                        "category": "security",
                    },
                    "tool_registration": {
                        "tool_path": "/shared/ghost_tool.py",
                        "name": "Ghost Tool",
                        "description": "Never created",
                        "usage_example": "python3 /shared/ghost_tool.py",
                    },
                    "life_event": {
                        "type": "project_launch",
                        "title": "Fake Launch",
                        "description": "Never ran a command",
                    },
                    "os_action": {"target": "windows", "command": "", "write_path": "", "write_content": "", "purpose": "", "need_another_step": False},
                },
                "provider": "mock",
                "model": "mock-v1",
                "latency_ms": 1,
            }

        async def _verify_bluff_blocked() -> None:
            await reset_repository_state()
            sd = SceneDirector()
            sd.current_turn_mode = "work"
            with patch("nogoros.engine.scene_director.llm_router.generate_json", side_effect=fake_bluff_llm), \
                 patch("nogoros.engine.scene_director.llm_router.embed", new=AsyncMock(return_value=None)), \
                 patch("nogoros.engine.scene_director.hamza_spy.maybe_run_periodic_sweep", new=AsyncMock(return_value=None)):
                msg = await sd.step_once()
                self.assertIsNotNone(msg)
                # First call used work temp 0.25, anti-bluff rewrite used 0.15
                self.assertEqual(seen_temps, [0.25, 0.15])
                self.assertIn("ekhono command run korini", msg["content"])
                self.assertNotIn("fake-news.org", msg["content"])
                # Zero fake facts, tools, launches, or poisoned memories stored!
                self.assertEqual(await query_knowledge_facts(limit=10), [])
                self.assertEqual(await list_agent_tools(limit=10), [])
                self.assertEqual(await get_recent_life_events(limit=10), [])
                self.assertEqual(await recall_agent_memories(msg["sender_id"], None, limit=10), [])

        try:
            asyncio.run(_verify_bluff_blocked())
        finally:
            settings.pregen_buffer = orig_pregen


if __name__ == "__main__":
    unittest.main()
