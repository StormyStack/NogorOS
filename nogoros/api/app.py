from __future__ import annotations

import asyncio
import hmac
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from nogoros.api.sse import sse_hub
from nogoros.backup.manager import backup_manager
from nogoros.config import settings
from nogoros.db.pool import close_db, get_db_backend
from nogoros.db.repository import (
    get_channel_messages,
    get_counts,
    get_hamza_chats,
    get_hamza_reports,
    get_or_create_dm_channel,
    get_recent_life_events,
    get_recent_os_logs,
    get_recent_shared_file_events,
    get_top_relationships,
    initialize_repository,
    list_all_agents,
    list_channels,
)
from nogoros.engine.hamza_spy import hamza_spy
from nogoros.engine.scene_director import scene_director
from nogoros.habitat.os_gateway import (
    ensure_habitat_directories,
    inspect_all_drives_for_hamza,
    seed_shared_snapshot,
)
from nogoros.llm.providers import close_http_client
from nogoros.llm.router import llm_router
from nogoros.personas import HAMZA_PROFILE, get_agent


def verify_admin_auth(
    authorization: str = Header(default=""),
    token: str = Query(default=""),
) -> None:
    expected = settings.admin_token
    if not expected:
        return
    bearer = ""
    if authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    supplied = bearer or token.strip()
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid or missing ADMIN_DASHBOARD_TOKEN")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await initialize_repository()
    ensure_habitat_directories()
    seed_shared_snapshot()
    sse_hub.set_count_listener(scene_director.set_ui_client_count)
    scene_director.bind_broadcaster(sse_hub.broadcast)
    backup_manager.bind_broadcaster(sse_hub.broadcast)
    if settings.auto_start_loop:
        scene_director.start()
    backup_manager.start_scheduler()
    yield
    backup_manager.stop_scheduler()
    scene_director.pause()
    await close_http_client()
    await close_db()


app = FastAPI(
    title="NogorOS (নগর) — Autonomous AI Civilization Console",
    version="5.0.0",
    lifespan=lifespan,
)


class AnomalyReq(BaseModel):
    text: str
    channel_id: str = "commons"


class HamzaAskReq(BaseModel):
    question: str


class OpenDmReq(BaseModel):
    agent_a: str
    agent_b: str


class BackupRunReq(BaseModel):
    mode: str = "standard"


class BackupRestoreReq(BaseModel):
    source: str = "r2"


@app.get("/api/health")
async def health() -> dict:
    return {
        "status": "ok",
        "version": "5.0.0",
        "db_backend": get_db_backend(),
        "deployment_mode": settings.deployment_mode,
        "auth_required": bool(settings.admin_token),
        "running": scene_director.running,
    }


@app.get("/api/bootstrap", dependencies=[Depends(verify_admin_auth)])
async def bootstrap() -> dict:
    (
        counts,
        agents,
        channels,
        commons_msgs,
        relationships,
        life_events,
        shared_events,
        os_logs,
        drives,
        reports,
        chats,
        backup_status,
    ) = await asyncio.gather(
        get_counts(),
        list_all_agents(),
        list_channels(),
        get_channel_messages("commons", limit=60),
        get_top_relationships(40),
        get_recent_life_events(30),
        get_recent_shared_file_events(30),
        get_recent_os_logs(limit=40),
        asyncio.to_thread(inspect_all_drives_for_hamza),
        get_hamza_reports(15),
        get_hamza_chats(40),
        backup_manager.get_status(),
    )

    return {
        "agents": agents,
        "hamza": HAMZA_PROFILE,
        "db_backend": get_db_backend(),
        "counts": counts,
        "engine": scene_director.get_status_snapshot(),
        "llm_pool": llm_router.get_telemetry(),
        "channels": channels,
        "initial_messages": commons_msgs,
        "relationships": relationships,
        "life_events": life_events,
        "shared_events": shared_events,
        "os_logs": os_logs,
        "drives": drives,
        "hamza_reports": reports,
        "hamza_chats": chats,
        "backup": backup_status,
    }


@app.get("/api/agents", dependencies=[Depends(verify_admin_auth)])
async def get_agents() -> dict:
    return {"agents": await list_all_agents()}


@app.get("/api/life-events", dependencies=[Depends(verify_admin_auth)])
async def get_life_events(limit: int = 30) -> dict:
    return {"life_events": await get_recent_life_events(min(100, max(1, limit)))}


@app.get("/api/shared", dependencies=[Depends(verify_admin_auth)])
async def get_shared_hub(limit: int = 30) -> dict:
    drives = await asyncio.to_thread(inspect_all_drives_for_hamza)
    return {
        "shared_lan": drives["shared_lan"],
        "events": await get_recent_shared_file_events(min(100, max(1, limit))),
    }


@app.get("/api/channels/{channel_id}/messages", dependencies=[Depends(verify_admin_auth)])
async def channel_messages(channel_id: str, limit: int = 60) -> dict:
    msgs = await get_channel_messages(channel_id, limit=min(200, max(1, limit)))
    return {"channel_id": channel_id, "messages": msgs}


@app.post("/api/channels/dm", dependencies=[Depends(verify_admin_auth)])
async def open_dm(req: OpenDmReq) -> dict:
    if not get_agent(req.agent_a) or not get_agent(req.agent_b) or req.agent_a == req.agent_b:
        raise HTTPException(status_code=400, detail="Provide two distinct valid agent IDs")
    ch = await get_or_create_dm_channel(req.agent_a, req.agent_b)
    msgs = await get_channel_messages(ch["id"], limit=60)
    return {"channel": ch, "messages": msgs}


@app.post("/api/engine/start", dependencies=[Depends(verify_admin_auth)])
async def start_engine() -> dict:
    scene_director.start()
    return scene_director.get_status_snapshot()


@app.post("/api/engine/pause", dependencies=[Depends(verify_admin_auth)])
async def pause_engine() -> dict:
    scene_director.pause()
    return scene_director.get_status_snapshot()


@app.post("/api/engine/step", dependencies=[Depends(verify_admin_auth)])
async def step_engine() -> dict:
    msg = await scene_director.step_once()
    return {"message": msg, "engine": scene_director.get_status_snapshot()}


@app.post("/api/engine/anomaly", dependencies=[Depends(verify_admin_auth)])
async def drop_anomaly(req: AnomalyReq) -> dict:
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Signal text required")
    msg = await scene_director.inject_system_anomaly(req.text, req.channel_id)
    return {"message": msg}


@app.get("/api/habitat/drives", dependencies=[Depends(verify_admin_auth)])
async def habitat_drives() -> dict:
    return {
        "drives": await asyncio.to_thread(inspect_all_drives_for_hamza),
        "os_logs": await get_recent_os_logs(limit=40),
        "shared_events": await get_recent_shared_file_events(limit=30),
        "llm_pool": llm_router.get_telemetry(),
    }


@app.post("/api/hamza/sweep", dependencies=[Depends(verify_admin_auth)])
async def trigger_hamza_sweep() -> dict:
    rep = await hamza_spy.maybe_run_periodic_sweep(force=True)
    return {"report": rep}


@app.post("/api/hamza/ask", dependencies=[Depends(verify_admin_auth)])
async def ask_hamza(req: HamzaAskReq) -> dict:
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="Question required")
    reply = await hamza_spy.interrogate(req.question)
    return {"reply": reply}


@app.get("/api/backup/status", dependencies=[Depends(verify_admin_auth)])
async def get_backup_status() -> dict:
    return await backup_manager.get_status()


@app.post("/api/backup/run", dependencies=[Depends(verify_admin_auth)])
async def trigger_backup(req: BackupRunReq | None = None) -> dict:
    res = await backup_manager.run_backup(mode=(req.mode if req else "standard"))
    return {"result": res, "status": await backup_manager.get_status()}


@app.post("/api/backup/restore", dependencies=[Depends(verify_admin_auth)])
async def trigger_restore(req: BackupRestoreReq) -> dict:
    if req.source not in ("r2", "local"):
        raise HTTPException(status_code=400, detail="source must be r2 or local")
    was_running = scene_director.running
    scene_director.pause()
    try:
        res = await backup_manager.restore_latest(source=req.source)
        return {"restored": res}
    finally:
        if was_running:
            scene_director.start()


@app.get("/api/events", dependencies=[Depends(verify_admin_auth)])
async def sse_events():
    return StreamingResponse(
        sse_hub.subscribe(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


static_dir = settings.root_dir / "static"
static_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
async def serve_dashboard():
    return FileResponse(str(static_dir / "index.html"))
