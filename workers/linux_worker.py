"""
Dedicated Linux Habitat Worker (Runs inside each Linux agent's Ubuntu root container).
Provides an authenticated execution endpoint and keeps /home/<agent_id> workspace ready.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
import uvicorn

WORKER_TOKEN = os.getenv("LINUX_WORKER_TOKEN", "babel_internal_linux_worker")
AGENT_ID = os.getenv("AGENT_ID", "linux_agent")
WORKSPACE_DIR = Path(os.getenv("WORKSPACE_DIR", f"/home/{AGENT_ID}/workspace"))
WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title=f"NogorOS Linux Root Worker ({AGENT_ID})")


class ExecRequest(BaseModel):
    command: str


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "os": "linux", "agent_id": AGENT_ID, "uid": os.geteuid() if hasattr(os, "geteuid") else 0}


@app.post("/exec")
async def run_cmd(req: ExecRequest, x_worker_token: str = Header(default="")) -> dict:
    if x_worker_token != WORKER_TOKEN:
        raise HTTPException(status_code=403, detail="Unauthorized worker call")

    proc = await asyncio.create_subprocess_exec(
        "bash",
        "-lc",
        req.command,
        cwd=str(WORKSPACE_DIR),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=14.0)
        return {
            "exit_code": proc.returncode or 0,
            "stdout": out.decode("utf-8", errors="replace").strip()[:2000],
            "stderr": err.decode("utf-8", errors="replace").strip()[:1000],
        }
    except asyncio.TimeoutError:
        proc.kill()
        return {"exit_code": 124, "stdout": "", "stderr": "Linux command timed out (14s)"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "4568")))
