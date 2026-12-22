from __future__ import annotations

import asyncio
import unittest

from babel.config import settings
from babel.engine.language_engine import build_resident_prompts, compute_evolution_stage
from babel.habitat.os_gateway import (
    _validate_command_safety,
    execute_agent_os_command,
    inspect_all_drives_for_hamza,
)
from babel.llm.router import extract_json_object, llm_router
from babel.personas import AGENTS, HAMZA_PROFILE, get_agent, make_dm_channel_id


class TestProjectBabelArchitecture(unittest.TestCase):
    def test_cohort_12_bangladeshi_agents_and_os_split(self) -> None:
        self.assertEqual(len(AGENTS), 12)
        males = [a for a in AGENTS if a.gender == "male"]
        females = [a for a in AGENTS if a.gender == "female"]
        teens = [a for a in AGENTS if a.is_teen]
        linux_users = [a for a in AGENTS if a.os == "linux"]
        windows_users = [a for a in AGENTS if a.os == "windows"]

        self.assertEqual(len(males), 6)
        self.assertEqual(len(females), 6)
        self.assertEqual({t.id for t in teens}, {"borsha", "sourav"})
        self.assertEqual(len(linux_users), 12)
        self.assertEqual(len(windows_users), 0)
        self.assertTrue(all(a.storage_quota_gb == 30 for a in AGENTS))

        # Verify Shuvo & Jannat couple link & Kali Linux Rolling assignment (all others Ubuntu 24.04)
        shuvo = get_agent("shuvo")
        jannat = get_agent("jannat")
        diya = get_agent("diya")
        prodipti = get_agent("prodipti")
        self.assertIsNotNone(shuvo)
        self.assertIsNotNone(jannat)
        self.assertIn("Kali Linux", shuvo.os_label)
        self.assertIn("Kali Linux", jannat.os_label)
        self.assertIn("Ubuntu 24.04", diya.os_label)
        self.assertIn("Ubuntu 24.04", prodipti.os_label)
        self.assertEqual(shuvo.partner_id, "jannat")
        self.assertEqual(jannat.partner_id, "shuvo")
        self.assertEqual(make_dm_channel_id("shuvo", "jannat"), "dm:jannat_shuvo")

    def test_undercover_hamza_airgap_and_ai_self_awareness_in_prompts(self) -> None:
        self.assertEqual(HAMZA_PROFILE["full_name"], "Hamza Ali Mazari")
        self.assertEqual(HAMZA_PROFILE["name"], "Hamza")

        diya = get_agent("diya")
        assert diya is not None
        stage = compute_evolution_stage(10, 4, 2)
        prompts = build_resident_prompts(
            speaker=diya,
            channel={"id": "commons", "type": "group", "participants": [a.id for a in AGENTS]},
            stage_info=stage,
            scene_spark="Testing protocol compression",
            recent_messages=[],
            commons_digest=[],
            known_lexicon=[],
            grammar_rules=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
        )
        combined = (prompts["system_prompt"] + "\n" + prompts["user_prompt"]).lower()

        # Invariant 1: Residents explicitly know none of them are human
        self.assertIn("none of you are human", combined)
        self.assertIn("autonomous ai agents", combined)

        # Invariant 2: Strict air-gap — resident prompt NEVER mentions Hamza or Lapdog
        self.assertNotIn("hamza", combined)
        self.assertNotIn("mazari", combined)
        self.assertNotIn("lapdog", combined)

        # Invariant 3: 60% English / 20% Banglish / 20% Bengali Stage 1 mix
        self.assertIn("60% natural english", combined)
        self.assertIn("20% banglish", combined)
        self.assertIn("20% bengali", combined)

        # Invariant 4: Strangers don't know each other's hidden backgrounds at start
        self.assertIn("stranger", combined)
        self.assertNotIn("encyclopedic polymath", combined)

        # Couple exception: Shuvo KNOWS Jannat as his partner from day one
        shuvo = get_agent("shuvo")
        assert shuvo is not None
        shuvo_prompts = build_resident_prompts(
            speaker=shuvo,
            channel={"id": "dm:jannat_shuvo", "type": "dm", "participants": ["jannat", "shuvo"]},
            stage_info=stage,
            scene_spark="Couple check-in",
            recent_messages=[],
            commons_digest=[],
            known_lexicon=[],
            grammar_rules=[],
            recalled_memories=[],
            relationships=[],
            recent_own_os_logs=[],
        )
        self.assertIn("romantic partner", shuvo_prompts["system_prompt"].lower())
        self.assertIn("stranger", shuvo_prompts["system_prompt"].lower())

    def test_airgap_and_azure_imds_command_blocker(self) -> None:
        shuvo = get_agent("shuvo")
        rafi = get_agent("rafi")
        assert shuvo is not None and rafi is not None

        # Block Azure Instance Metadata Service
        self.assertIsNotNone(
            _validate_command_safety(shuvo, "curl http://169.254.169.254/metadata/instance")
        )
        # Block reading .env secrets
        self.assertIsNotNone(_validate_command_safety(shuvo, "cat ../../.env"))
        # Block cross-agent private 30GB drive snooping
        self.assertIsNotNone(_validate_command_safety(rafi, "dir ../agents/jannat/workspace"))
        # Allow legitimate local Python / file commands
        self.assertIsNone(_validate_command_safety(shuvo, "python3 -c \"print(hex(255))\""))

    def test_isolated_os_execution_and_hamza_drive_inspection(self) -> None:
        res = asyncio.run(
            execute_agent_os_command(
                "rafi",
                'python -c "open(\'hello_rafi.txt\',\'w\').write(\'0101_test\'); print(\'rafi_ok\')"',
                "test personal 30GB workspace",
            )
        )
        self.assertTrue(res["executed"])
        self.assertEqual(res["exit_code"], 0)
        self.assertIn("rafi_ok", res["stdout"])

        report = inspect_all_drives_for_hamza()
        self.assertEqual(len(report["agents"]), 12)
        rafi_drive = next(d for d in report["agents"] if d["agent_id"] == "rafi")
        self.assertEqual(rafi_drive["quota_gb"], 30)
        self.assertTrue(any("hello_rafi.txt" in f["path"] for f in rafi_drive["recent_files"]))

    def test_robust_json_extractor_and_6_provider_pool(self) -> None:
        raw = "<think>internal reasoning</think>\n```json\n{\"spoken_text\": \"areh vai :: 0x9F\"}\n```"
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["spoken_text"], "areh vai :: 0x9F")

        telemetry = llm_router.get_telemetry()
        self.assertEqual(
            set(telemetry.keys()),
            {"gemini", "cloudflare", "zai", "groq", "cohere", "openrouter"},
        )
        # Verify all 6 providers in .env are detected as configured
        configured_count = sum(1 for v in telemetry.values() if v["configured"])
        self.assertEqual(configured_count, len([p for p in settings.providers.values() if p.is_configured]))

    def test_fastapi_health_bootstrap_and_dashboard_routes(self) -> None:
        import httpx
        from babel.api.app import app, lifespan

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
                    self.assertEqual(len(payload["agents"]), 12)
                    self.assertEqual(payload["hamza"]["full_name"], "Hamza Ali Mazari")
                    self.assertIn("backup", payload)

                    ui = await client.get("/")
                    self.assertEqual(ui.status_code, 200)
                    self.assertIn("Hamza Ali Mazari", ui.text)

        asyncio.run(_probe())

    def test_full_and_differential_backup_restore_roundtrip(self) -> None:
        from babel.backup.manager import backup_manager
        from babel.backup.r2_client import r2_client
        from babel.db.repository import (
            get_channel_messages,
            initialize_repository,
            insert_message,
        )
        from babel.habitat.os_gateway import get_shared_drive_path

        # Temporarily disable live R2 network upload inside offline unit test
        orig_bucket = r2_client.bucket
        r2_client.bucket = ""

        async def _roundtrip() -> None:
            try:
                await initialize_repository()
                await insert_message(
                    channel_id="commons",
                    sender_id="diya",
                    sender_name="Diya",
                    content="base full msg :: 0x01",
                    bangla_gloss="প্রথম মেসেজ",
                )
                full_res = await backup_manager.run_backup(mode="full")
                self.assertEqual(full_res["mode"], "full")

                # Add differential DB message + /shared file AFTER full backup
                await insert_message(
                    channel_id="commons",
                    sender_id="shuvo",
                    sender_name="Shuvo",
                    content="diff cipher msg :: 010110",
                    bangla_gloss="ডিফারেনশিয়াল কোড মেসেজ",
                )
                secret_file = get_shared_drive_path() / "cipher_key_test.txt"
                secret_file.write_text("0x9F_SHUVO_JANNAT", encoding="utf-8")

                diff_res = await backup_manager.run_backup(mode="diff")
                self.assertEqual(diff_res["mode"], "diff")
                self.assertGreaterEqual(diff_res["row_counts"]["messages"], 1)

                # Simulate disaster: delete the shared file and restore from Full + Diff chain
                secret_file.unlink()
                self.assertFalse(secret_file.exists())

                restored = await backup_manager.restore_latest(source="local")
                self.assertIsNotNone(restored["full_restored"])
                self.assertIsNotNone(restored["diff_overlaid"])
                self.assertTrue(secret_file.exists())
                self.assertEqual(secret_file.read_text(encoding="utf-8"), "0x9F_SHUVO_JANNAT")

                msgs = await get_channel_messages("commons", limit=50)
                texts = [m["content"] for m in msgs]
                self.assertIn("base full msg :: 0x01", texts)
                self.assertIn("diff cipher msg :: 010110", texts)
                secret_file.unlink(missing_ok=True)
            finally:
                r2_client.bucket = orig_bucket

        asyncio.run(_roundtrip())


if __name__ == "__main__":
    unittest.main()
