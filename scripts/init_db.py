from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from babel.db.pool import close_db, get_db_backend
from babel.db.repository import initialize_repository


async def main() -> None:
    res = await initialize_repository()
    print(f"[db:init] Backend: {get_db_backend()} -> {res}")
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
