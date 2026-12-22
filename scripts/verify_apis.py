from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from babel.config import settings
from babel.llm.providers import PROVIDER_ADAPTERS, close_http_client, embed_text_768
from babel.llm.router import extract_json_object


async def main() -> None:
    print("=== PROJECT BABEL (PYTHON) — LIVE 6-PROVIDER API CHECK ===")
    for name, adapter in PROVIDER_ADAPTERS.items():
        cfg = settings.providers[name]
        if not cfg.is_configured:
            print(f"[{name.upper():10s}] SKIPPED (not set in .env)")
            continue
        model = cfg.models[0]
        try:
            raw = await adapter(
                "You are a JSON health endpoint.",
                'Return exact JSON: {"status":"alive"}',
                model,
            )
            parsed = extract_json_object(raw)
            print(f"[{name.upper():10s}] PASS ({model}) -> {parsed}")
        except Exception as exc:
            print(f"[{name.upper():10s}] FAIL ({model}) -> {exc}")

    vec = await embed_text_768("Project Babel vector check")
    print(f"[EMBED 768 ] {'PASS' if vec and len(vec) == 768 else 'FAIL'} (len={len(vec) if vec else 0})")
    await close_http_client()


if __name__ == "__main__":
    asyncio.run(main())
