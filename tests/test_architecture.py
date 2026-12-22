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
        self.assertEqual(len(linux_users), 5)
        self.assertEqual(len(windows_users), 7)
        self.assertTrue(all(a.storage_quota_gb == 30 for a in AGENTS))

        # Verify Shuvo & Jannat couple link
        shuvo = get_agent("shuvo")
        jannat = get_agent("jannat")
        self.assertIsNotNone(shuvo)
        self.assertIsNotNone(jannat)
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

                    b = await client.get("/api/bootstrap")
                    self.assertEqual(b.status_code, 200)
                    payload = b.json()
                    self.assertEqual(len(payload["agents"]), 12)
                    self.assertEqual(payload["hamza"]["full_name"], "Hamza Ali Mazari")

                    ui = await client.get("/")
                    self.assertEqual(ui.status_code, 200)
                    self.assertIn("Hamza Ali Mazari", ui.text)

        asyncio.run(_probe())


if __name__ == "__main__":
    unittest.main()
