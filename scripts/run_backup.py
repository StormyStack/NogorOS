from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nogoros.backup.manager import backup_manager
from nogoros.db.pool import close_db
from nogoros.db.repository import initialize_repository


async def main() -> None:
    parser = argparse.ArgumentParser(description="Run NogorOS backup to local storage and Cloudflare R2")
    parser.add_argument("--mode", default="standard", help="Backup mode label (standard, full, diff)")
    args = parser.parse_args()

    await initialize_repository()
    res = await backup_manager.run_backup(mode=args.mode)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
