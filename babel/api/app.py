from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from babel.api.sse import sse_hub
from babel.backup.manager import backup_manager
from babel.config import settings
from babel.db.pool import close_db, get_db_backend
from babel.db.repository import (
    get_channel_messages,
    get_counts,
    get_full_lexicon,
    get_grammar_rules,
    get_hamza_chats,
    get_hamza_reports,
    get_or_create_dm_channel,
    get_recent_os_logs,
    get_top_relationships,
    initialize_repository,
    list_channels,
)
from babel.engine.hamza_spy import hamza_spy
from babel.engine.language_engine import compute_evolution_stage
from babel.engine.scene_director import scene_director
from babel.habitat.os_gateway import (
    ensure_habitat_directories,
    inspect_all_drives_for_hamza,
)
from babel.llm.providers import close_http_client
from babel.llm.router import llm_router
from babel.personas import AGENTS, HAMZA_PROFILE, get_agent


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
    if supplied != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing ADMIN_DASHBOARD_TOKEN")


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_habitat_directories()
    await initialize_repository()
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
    title="Project Babel v4.0 — 12 Bangladeshi AI Agents & Hamza Surveillance Console",
    version="4.0.0",
    lifespan=lifespan,
)


class StageUpdateReq(BaseModel):
    stage: Optional[int] = None


class AnomalyReq(BaseModel):
    text: str
    channel_id: str = "commons"


class HamzaAskReq(BaseModel):
    question: str


class OpenDmReq(BaseModel):
    agent_a: str
    agent_b: str


class BackupRunReq(BaseModel):
    mode: str = "auto"


class BackupRestoreReq(BaseModel):
    source: str = "r2"


@app.get("/api/health")
async def health() -> dict:
    return {
        "status": "ok",
        "version": "4.0.0",
        "db_backend": get_db_backend(),
        "deployment_mode": settings.deployment_mode,
        "auth_required": bool(settings.admin_token),
        "running": scene_director.running,
    }


@app.get("/api/bootstrap", dependencies=[Depends(verify_admin_auth)])
async def bootstrap() -> dict:
    counts = await get_counts()
    stage = compute_evolution_stage(
        counts["messages"],
        counts["lexicon"],
        counts["os_actions"],
        scene_director.forced_stage,
    )
    channels = await list_channels()
    commons_msgs = await get_channel_messages("commons", limit=60)
    lexicon = await get_full_lexicon(120)
    grammar = await get_grammar_rules(30)
    relationships = await get_top_relationships(25)
    os_logs = await get_recent_os_logs(limit=35)
    drives = inspect_all_drives_for_hamza()
    reports = await get_hamza_reports(15)
    chats = await get_hamza_chats(40)

    return {
        "agents": [a.to_dict() for a in AGENTS],
        "hamza": HAMZA_PROFILE,
        "db_backend": get_db_backend(),
        "counts": counts,
        "stage": stage,
        "engine": scene_director.get_status_snapshot(),
        "llm_pool": llm_router.get_telemetry(),
        "channels": channels,
        "initial_messages": commons_msgs,
        "lexicon": lexicon,
        "grammar_rules": grammar,
        "relationships": relationships,
        "os_logs": os_logs,
        "drives": drives,
        "hamza_reports": reports,
        "hamza_chats": chats,
        "backup": await backup_manager.get_status(),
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


@app.post("/api/engine/stage", dependencies=[Depends(verify_admin_auth)])
async def force_stage(req: StageUpdateReq) -> dict:
    scene_director.set_forced_stage(req.stage)
    counts = await get_counts()
    stage = compute_evolution_stage(
        counts["messages"],
        counts["lexicon"],
        counts["os_actions"],
        scene_director.forced_stage,
    )
    return {"stage": stage, "engine": scene_director.get_status_snapshot()}


@app.post("/api/engine/anomaly", dependencies=[Depends(verify_admin_auth)])
async def drop_anomaly(req: AnomalyReq) -> dict:
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Anomaly text required")
    msg = await scene_director.inject_system_anomaly(req.text, req.channel_id)
    return {"message": msg}


@app.get("/api/habitat/drives", dependencies=[Depends(verify_admin_auth)])
async def habitat_drives() -> dict:
    return {
        "drives": inspect_all_drives_for_hamza(),
        "os_logs": await get_recent_os_logs(limit=40),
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
async def trigger_backup(req: BackupRunReq) -> dict:
    if req.mode not in ("auto", "full", "diff"):
        raise HTTPException(status_code=400, detail="mode must be auto, full, or diff")
    res = await backup_manager.run_backup(mode=req.mode)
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
