from __future__ import annotations

import uvicorn

from babel.config import settings

if __name__ == "__main__":
    print(
        f"\n[Project Babel v4.0 — Python FastAPI] Starting on http://{settings.host}:{settings.port}\n"
        "  • 12 Self-Aware Bangladeshi AI Agents (5 Linux root + 7 Windows Admin • 30GB Personal Drives)\n"
        "  • Undercover Intelligence Operative: Hamza Ali Mazari ('Hamza')\n"
    )
    uvicorn.run(
        "babel.api.app:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        log_level="info",
    )
