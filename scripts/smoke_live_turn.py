from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from babel.db.pool import close_db
from babel.db.repository import initialize_repository
from babel.engine.hamza_spy import hamza_spy
from babel.engine.scene_director import scene_director
from babel.llm.providers import close_http_client


async def main() -> None:
    await initialize_repository()
    msg = await scene_director.step_once()
    assert msg is not None
    print(f"[LIVE AGENT TURN] {msg['sender_name']} via {msg['provider_used']} ({msg['model_used']}):")
    print(f"  Spoken : {msg['content']}")
    print(f"  Bangla : {msg['bangla_gloss']}")
    if msg.get("coined_token"):
        print(f"  Coined : {msg['coined_token']}")

    rep = await hamza_spy.maybe_run_periodic_sweep(force=True)
    if rep:
        print(f"\n[HAMZA BRIEFING] {rep['headline']}")
        print(f"  Summary: {rep['summary'][:220]}...")

    await close_http_client()
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
