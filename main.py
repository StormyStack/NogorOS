from __future__ import annotations

import uvicorn

from babel.config import settings

if __name__ == "__main__":
    print(
        f"\n[Project Babel v5.0 — Autonomous AI Civilization] Starting on http://{settings.host}:{settings.port}\n"
        "  • Founding 12 Self-Aware AI Residents (2 Kali + 10 Ubuntu 24.04 • 30 GB Drives • Dynamic Next-Gen)\n"
        "  • Active /shared Colony Hub · Deep AGI Cognition · Live News Awareness\n"
        "  • Observer: Hamza Ali Mazari ('Hamza')\n"
    )
    uvicorn.run(
        "babel.api.app:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        log_level="info",
    )
