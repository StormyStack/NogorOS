from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from babel.backup.manager import backup_manager
from babel.db.pool import close_db
from babel.db.repository import initialize_repository


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Restore Project Babel from latest.dump (with prev_1..prev_3 fallback) + agent_scripts_latest.tar.gz"
    )
    parser.add_argument(
        "--source",
        choices=["r2", "local"],
        default="r2",
        help="Restore from Cloudflare R2 ('r2') or local backup directory ('local')",
    )
    args = parser.parse_args()

    await initialize_repository()
    res = await backup_manager.restore_latest(source=args.source)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
