from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nogoros.config import settings
from nogoros.db.pool import close_db, get_db_backend, get_pool, init_pg_pool
from nogoros.db.repository import initialize_repository, reset_repository_state
from nogoros.habitat.os_gateway import ensure_habitat_directories, seed_shared_snapshot


def wipe_local_storage() -> None:
    """Deletes all previous storage/, backups, habitat workspaces, and shared files."""
    storage_root = settings.habitat_storage_root.parent
    targets = [settings.habitat_storage_root, settings.backup_local_dir]
    if storage_root.name == "storage":
        targets.append(storage_root)

    seen = set()
    for target in targets:
        resolved = target.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.exists():
            shutil.rmtree(resolved, ignore_errors=True)
            print(f"[reset] Cleared {resolved}")

    ensure_habitat_directories()
    seed_shared_snapshot()
    print("[reset] Re-initialized clean Day-0 habitat directories and /shared hub.")


async def drop_legacy_tables_if_pg() -> None:
    if get_db_backend() != "postgresql_19":
        return
    pool = get_pool()
    assert pool is not None
    async with pool.acquire() as conn:
        await conn.execute(
            """
            DROP TABLE IF EXISTS
              lexicon, grammar_rules, hamza_chats, hamza_reports,
              mail_accounts, relationship_memories, agent_tools, knowledge_facts,
              shared_file_events, life_events, agent_memories,
              messages, os_command_logs, relationships, channels, agent_ad_credentials, agents, settings
            CASCADE;
            """
        )
        print("[reset] Dropped all legacy & existing PostgreSQL tables.")


async def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize or cleanly reset NogorOS to Day-0.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Full Day-0 wipe: drop/truncate all DB tables, wipe storage/ & backups, and re-seed fresh state.",
    )
    args = parser.parse_args()

    if args.reset:
        wipe_local_storage()
        await init_pg_pool()
        await drop_legacy_tables_if_pg()
        if get_db_backend() == "postgresql_19":
            res = await initialize_repository()
        else:
            res = await reset_repository_state()
        print(f"[db:reset] Clean Day-0 slate ready! Backend: {get_db_backend()} -> {res}")
    else:
        res = await initialize_repository()
        ensure_habitat_directories()
        seed_shared_snapshot()
        print(f"[db:init] Backend: {get_db_backend()} -> {res}")

    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
