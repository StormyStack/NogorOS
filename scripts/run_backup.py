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
    parser = argparse.ArgumentParser(description="Run Project Babel Full or Differential Backup")
    parser.add_argument(
        "--mode",
        choices=["auto", "full", "diff"],
        default="auto",
        help="Backup type: auto (Weekly Full + 6h Diff), full, or diff",
    )
    args = parser.parse_args()

    await initialize_repository()
    res = await backup_manager.run_backup(mode=args.mode)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
