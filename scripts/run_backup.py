from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nogoros.backup.manager import backup_manager
from nogoros.db.pool import close_db
from nogoros.db.repository import initialize_repository


async def main() -> None:
    await initialize_repository()
    res = await backup_manager.run_backup()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
