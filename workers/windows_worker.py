"""
Dedicated Windows Habitat Multi-Agent Worker (Runs inside Windows Server KVM / Azure Windows node).
Isolates each of the 7 Windows AI agents (Durjoy, Prodipti, Prity, Borsha, Sourav, Riya, Rafi)
into their own 30GB personal drive (D:\\Drives\\<agent_id>\\workspace) + Z:\\Commons shared LAN drive.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
import uvicorn

WORKER_TOKEN = os.getenv("WINDOWS_WORKER_TOKEN", "babel_internal_win_worker")
DRIVES_ROOT = Path(os.getenv("WINDOWS_DRIVES_ROOT", r"D:\Drives"))
SHARED_ROOT = Path(os.getenv("WINDOWS_SHARED_ROOT", r"Z:\Commons"))

WINDOWS_AGENTS = {"durjoy", "prodipti", "prity", "borsha", "sourav", "riya", "rafi"}

app = FastAPI(title="Babel Windows Administrator Habitat Worker")


class WinExecRequest(BaseModel):
    agent_id: str
    command: str


@app.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "os": "windows",
        "supported_agents": sorted(WINDOWS_AGENTS),
        "drives_root": str(DRIVES_ROOT),
    }


@app.post("/exec")
async def exec_powershell(
    req: WinExecRequest, x_worker_token: str = Header(default="")
) -> dict:
    if x_worker_token != WORKER_TOKEN:
        raise HTTPException(status_code=403, detail="Invalid worker token")
    if req.agent_id not in WINDOWS_AGENTS:
        raise HTTPException(status_code=400, detail=f"{req.agent_id} is not assigned to Windows")

    agent_home = DRIVES_ROOT / req.agent_id / "workspace"
    agent_home.mkdir(parents=True, exist_ok=True)
    SHARED_ROOT.mkdir(parents=True, exist_ok=True)

    shell_bin = "pwsh" if shutil.which("pwsh") else "powershell"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "TEMP": str(DRIVES_ROOT / req.agent_id / "temp"),
        "USERPROFILE": str(DRIVES_ROOT / req.agent_id),
        "PERSONAL_DRIVE": str(DRIVES_ROOT / req.agent_id),
        "SHARED_DRIVE": str(SHARED_ROOT),
    }
    Path(env["TEMP"]).mkdir(parents=True, exist_ok=True)

    proc = await asyncio.create_subprocess_exec(
        shell_bin,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        req.command,
        cwd=str(agent_home),
        env=env,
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
        return {"exit_code": 124, "stdout": "", "stderr": "PowerShell command timed out (14s)"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "4567")))
