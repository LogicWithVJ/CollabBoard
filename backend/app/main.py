"""FastAPI application entrypoint for CollabBoard."""

from __future__ import annotations

import logging
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import Settings, settings as default_settings
from app.models import PdfAttachment
from app.pubsub.broker import PubSubBroker, create_broker
from app.rooms import RoomManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(
    app_settings: Settings | None = None,
    broker_override: PubSubBroker | None = None,
) -> FastAPI:
    """Create and configure the CollabBoard FastAPI application."""
    cfg = app_settings or default_settings

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        broker = broker_override or await create_broker(cfg)
        manager = RoomManager(
            instance_id=cfg.instance_id,
            broker=broker,
            max_ot_history=cfg.max_ot_history,
        )
        app.state.settings = cfg
        app.state.broker = broker
        app.state.room_manager = manager
        await manager.start()
        logger.info(
            "CollabBoard instance %s started (pubsub=%s)",
            cfg.instance_id,
            broker.backend_name,
        )
        try:
            yield
        finally:
            await manager.stop()
            logger.info("CollabBoard instance %s stopped", cfg.instance_id)

    app = FastAPI(
        title="CollabBoard API",
        description="Real-time collaborative whiteboard and code editor over WebSockets + Redis Pub/Sub",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        manager: RoomManager = app.state.room_manager
        return {
            "status": "ok",
            "instance_id": cfg.instance_id,
            "pubsub_backend": manager.broker.backend_name,
            "active_rooms": len(manager.rooms),
        }

    @app.get("/api/rooms")
    async def list_rooms() -> dict[str, Any]:
        manager: RoomManager = app.state.room_manager
        return {
            "instance_id": cfg.instance_id,
            "rooms": await manager.list_rooms_summary(),
        }

    @app.get("/api/rooms/{room_id}")
    async def get_room_snapshot(room_id: str) -> dict[str, Any]:
        manager: RoomManager = app.state.room_manager
        room = await manager.get_or_create_room(room_id)
        async with room.lock:
            snap = room.to_snapshot(cfg.instance_id)
        return snap.model_dump()

    uploads_root = Path(__file__).resolve().parent.parent / "uploads"
    uploads_root.mkdir(parents=True, exist_ok=True)

    def _safe_segment(raw: str) -> str:
        return re.sub(r"[^a-zA-Z0-9._-]", "_", raw)[:64] or "default"

    @app.post("/api/rooms/{room_id}/pdf")
    async def upload_room_pdf(
        room_id: str,
        file: UploadFile = File(...),
        uploaded_by: str = Query(default="Guest"),
    ) -> dict[str, Any]:
        data = await file.read()
        if not data or len(data) > 25 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="PDF must be between 1 byte and 25 MB")
        if not (file.filename or "").lower().endswith(".pdf") and not data.startswith(b"%PDF"):
            raise HTTPException(status_code=400, detail="Only PDF files are supported")

        file_id = f"pdf-{uuid.uuid4().hex[:10]}"
        safe_room = _safe_segment(room_id)
        room_dir = uploads_root / safe_room
        room_dir.mkdir(parents=True, exist_ok=True)
        dest = room_dir / f"{file_id}.pdf"
        dest.write_bytes(data)

        pdf = PdfAttachment(
            file_id=file_id,
            filename=Path(file.filename or "document.pdf").name,
            url=f"/api/rooms/{room_id}/pdf/{file_id}",
            uploaded_by=uploaded_by[:32],
        )
        manager: RoomManager = app.state.room_manager
        saved = await manager.set_room_pdf(room_id, pdf)
        return saved.model_dump()

    @app.get("/api/rooms/{room_id}/pdf/{file_id}")
    async def download_room_pdf(room_id: str, file_id: str) -> FileResponse:
        safe_room = _safe_segment(room_id)
        safe_file = _safe_segment(file_id)
        path = uploads_root / safe_room / f"{safe_file}.pdf"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="PDF not found")
        return FileResponse(path, media_type="application/pdf")

    @app.delete("/api/rooms/{room_id}/pdf")
    async def remove_room_pdf(room_id: str) -> dict[str, str]:
        manager: RoomManager = app.state.room_manager
        await manager.clear_room_pdf(room_id)
        return {"status": "cleared"}

    @app.websocket("/ws/{room_id}")
    async def room_websocket(
        websocket: WebSocket,
        room_id: str,
        client_id: str = Query(default=""),
        user_name: str = Query(default="Guest"),
        color: str = Query(default="#38bdf8"),
    ) -> None:
        manager: RoomManager = app.state.room_manager
        cid = client_id.strip() or f"user-{uuid.uuid4().hex[:8]}"
        clean_name = (user_name.strip() or "Guest")[:32]
        await manager.connect_client(
            room_id=room_id,
            websocket=websocket,
            client_id=cid,
            user_name=clean_name,
            color=color,
        )
        try:
            while True:
                payload = await websocket.receive_json()
                await manager.handle_client_message(room_id, cid, payload)
        except WebSocketDisconnect:
            await manager.disconnect_client(room_id, cid)
        except Exception:
            logger.exception("WebSocket error for client %s in room %s", cid, room_id)
            await manager.disconnect_client(room_id, cid)

    return app


app = create_app()
