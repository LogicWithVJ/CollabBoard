"""Concurrency-safe RoomManager coordinating WebSockets, OT, CRDT, and Redis Pub/Sub."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import WebSocket

from app.models import (
    CursorState,
    PdfAttachment,
    PubSubEnvelope,
    RoomSnapshot,
    TextSplice,
    WhiteboardElement,
)
from app.pubsub.broker import PubSubBroker
from app.sync.ot_text import OTDocument, OTError
from app.sync.whiteboard_crdt import WhiteboardCRDT

logger = logging.getLogger(__name__)


def default_starter_code(room_id: str) -> str:
    return (
        f"# {room_id} — Shared Notes & Code\n\n"
        "def hello_team(name: str) -> str:\n"
        f'    return f"Hello, {{name}}! Welcome to {room_id}."\n'
    )


class RoomState:
    """In-memory state for an active collaborative room on this server instance."""

    def __init__(self, room_id: str, initial_text: str | None = None) -> None:
        self.room_id = room_id
        self.lock = asyncio.Lock()
        self.language: str = "python"
        self.doc = OTDocument(
            initial_text=default_starter_code(room_id) if initial_text is None else initial_text,
            initial_rev=0,
        )
        self.board = WhiteboardCRDT()
        self.pdf: PdfAttachment | None = None
        self.lamport_clock: int = 0
        self.local_clients: dict[str, tuple[WebSocket, CursorState]] = {}
        self.remote_participants: dict[str, CursorState] = {}
        self.created_at: float = time.time()
        self.last_activity: float = time.time()

    def all_participants(self) -> list[CursorState]:
        combined: dict[str, CursorState] = dict(self.remote_participants)
        for cid, (_, cursor) in self.local_clients.items():
            combined[cid] = cursor
        return list(combined.values())

    def to_snapshot(self, instance_id: str) -> RoomSnapshot:
        return RoomSnapshot(
            room_id=self.room_id,
            language=self.language,
            doc_text=self.doc.text,
            doc_rev=self.doc.rev,
            lamport_clock=self.lamport_clock,
            elements=self.board.active_elements(),
            pdf=self.pdf,
            participants=self.all_participants(),
            instance_id=instance_id,
        )

    def to_persisted_payload(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "language": self.language,
            "doc_text": self.doc.text,
            "doc_rev": self.doc.rev,
            "lamport_clock": self.lamport_clock,
            "elements": {k: v.model_dump() for k, v in self.board.elements.items()},
            "pdf": self.pdf.model_dump() if self.pdf else None,
        }


class RoomManager:
    """Manages active rooms, WebSocket fanout, and cross-instance Pub/Sub sync."""

    def __init__(
        self,
        instance_id: str,
        broker: PubSubBroker,
        max_ot_history: int = 2000,
    ) -> None:
        self.instance_id = instance_id
        self.broker = broker
        self.max_ot_history = max_ot_history
        self.rooms: dict[str, RoomState] = {}
        self._rooms_lock = asyncio.Lock()

    async def start(self) -> None:
        await self.broker.start(self._handle_pubsub_event)

    async def stop(self) -> None:
        await self.broker.stop()

    async def get_or_create_room(
        self, room_id: str, hydrate: bool = True
    ) -> RoomState:
        async with self._rooms_lock:
            existing = self.rooms.get(room_id)
            if existing is not None:
                return existing
            room = RoomState(room_id=room_id)
            self.rooms[room_id] = room

        if hydrate:
            persisted = await self.broker.load_snapshot(room_id)
            if persisted:
                import json

                try:
                    data = json.loads(persisted)
                    async with room.lock:
                        room.language = data.get("language", room.language)
                        room.doc.reset(
                            data.get("doc_text", room.doc.text),
                            int(data.get("doc_rev", 0)),
                        )
                        room.lamport_clock = max(
                            room.lamport_clock, int(data.get("lamport_clock", 0))
                        )
                        raw_els = data.get("elements", {})
                        parsed = {
                            k: WhiteboardElement.model_validate(v)
                            for k, v in raw_els.items()
                        }
                        room.board.load_snapshot(parsed, room.lamport_clock)
                        if data.get("pdf"):
                            room.pdf = PdfAttachment.model_validate(data["pdf"])
                except Exception:
                    logger.exception("Failed to hydrate snapshot for room %s", room_id)

            # Ask sibling instances for live state & active remote participants
            await self._publish(
                "room_sync_request",
                room_id,
                {"requester_instance_id": self.instance_id},
            )
        return room

    async def list_rooms_summary(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for room_id, room in list(self.rooms.items()):
            summaries.append(
                {
                    "room_id": room_id,
                    "language": room.language,
                    "doc_rev": room.doc.rev,
                    "lamport_clock": room.lamport_clock,
                    "element_count": len(room.board.active_elements()),
                    "participant_count": len(room.all_participants()),
                    "local_connections": len(room.local_clients),
                    "last_activity": room.last_activity,
                }
            )
        return summaries

    async def connect_client(
        self,
        room_id: str,
        websocket: WebSocket,
        client_id: str,
        user_name: str,
        color: str,
    ) -> RoomState:
        await websocket.accept()
        room = await self.get_or_create_room(room_id)
        cursor = CursorState(
            client_id=client_id,
            user_name=user_name,
            color=color,
            instance_id=self.instance_id,
            last_seen=time.time(),
        )

        async with room.lock:
            room.local_clients[client_id] = (websocket, cursor)
            room.remote_participants.pop(client_id, None)
            room.last_activity = time.time()
            snapshot = room.to_snapshot(self.instance_id)

        await self._send_ws(
            websocket,
            {
                "type": "init_snapshot",
                "your_client_id": client_id,
                "pubsub_backend": self.broker.backend_name,
                **snapshot.model_dump(),
            },
        )

        join_msg = {
            "type": "user_joined",
            "participant": cursor.model_dump(),
        }
        await self._broadcast_local(room, join_msg, exclude_client_id=client_id)
        await self._publish("user_joined", room_id, {"participant": cursor.model_dump()})
        return room

    async def disconnect_client(self, room_id: str, client_id: str) -> None:
        room = self.rooms.get(room_id)
        if room is None:
            return
        async with room.lock:
            removed = room.local_clients.pop(client_id, None)
            room.last_activity = time.time()
        if removed is not None:
            leave_msg = {"type": "user_left", "client_id": client_id}
            await self._broadcast_local(room, leave_msg)
            await self._publish("user_left", room_id, {"client_id": client_id})
            await self._persist_snapshot(room)

    async def handle_client_message(
        self, room_id: str, client_id: str, data: dict[str, Any]
    ) -> None:
        room = self.rooms.get(room_id)
        if room is None:
            return
        msg_type = data.get("type")

        if msg_type == "ping":
            ws_pair = room.local_clients.get(client_id)
            if ws_pair:
                await self._send_ws(
                    ws_pair[0],
                    {
                        "type": "pong",
                        "ts": data.get("ts"),
                        "instance_id": self.instance_id,
                    },
                )
            return

        if msg_type == "doc_op":
            await self._on_client_doc_op(room, client_id, data)
        elif msg_type == "doc_resync_request":
            async with room.lock:
                ws_pair = room.local_clients.get(client_id)
                if ws_pair:
                    await self._send_ws(
                        ws_pair[0],
                        {
                            "type": "doc_resync",
                            "doc_text": room.doc.text,
                            "doc_rev": room.doc.rev,
                            "lamport_clock": room.lamport_clock,
                            "reason": "client_requested",
                        },
                    )
        elif msg_type == "board_upsert":
            await self._on_client_board_upsert(room, client_id, [data["element"]])
        elif msg_type == "board_batch_upsert":
            await self._on_client_board_upsert(room, client_id, data.get("elements", []))
        elif msg_type == "board_delete":
            await self._on_client_board_delete(room, client_id, data)
        elif msg_type == "board_clear":
            await self._on_client_board_clear(room, client_id, data)
        elif msg_type == "cursor_move":
            await self._on_client_cursor_move(room, client_id, data)
        elif msg_type == "language_change":
            await self._on_client_language_change(room, client_id, data)

    async def _on_client_doc_op(
        self, room: RoomState, client_id: str, data: dict[str, Any]
    ) -> None:
        op_id = str(data.get("op_id", ""))
        base_rev = int(data.get("base_rev", 0))
        client_lamport = int(data.get("client_lamport", 0))
        raw_splices = data.get("splices", [])
        splices = [TextSplice.model_validate(s) for s in raw_splices]

        async with room.lock:
            room.last_activity = time.time()
            room.lamport_clock = max(room.lamport_clock, client_lamport) + 1
            ws_pair = room.local_clients.get(client_id)
            try:
                rec, was_transformed = room.doc.apply_local_splices(
                    client_id=client_id,
                    op_id=op_id,
                    base_rev=base_rev,
                    lamport_ts=room.lamport_clock,
                    splices=splices,
                )
            except OTError as exc:
                logger.warning("OT error from %s (%s); sending resync", client_id, exc)
                if ws_pair:
                    await self._send_ws(
                        ws_pair[0],
                        {
                            "type": "doc_resync",
                            "doc_text": room.doc.text,
                            "doc_rev": room.doc.rev,
                            "lamport_clock": room.lamport_clock,
                            "reason": str(exc),
                        },
                    )
                return

            room.doc.trim_history(self.max_ot_history)

            if ws_pair:
                await self._send_ws(
                    ws_pair[0],
                    {
                        "type": "doc_ack",
                        "op_id": rec.op_id,
                        "rev": rec.rev,
                        "lamport_ts": rec.lamport_ts,
                        "was_transformed": was_transformed,
                        "instance_id": self.instance_id,
                    },
                )

            broadcast_payload = {
                "type": "doc_op",
                "op_id": rec.op_id,
                "client_id": client_id,
                "rev": rec.rev,
                "lamport_ts": rec.lamport_ts,
                "was_transformed": was_transformed,
                "components": rec.applied_op.components,
                "splices": [s.model_dump() for s in rec.applied_op.to_splices()],
                "origin_instance_id": self.instance_id,
            }
            pubsub_payload = {
                "op_id": rec.op_id,
                "client_id": client_id,
                "lamport_ts": rec.lamport_ts,
                "raw_base_rev": rec.raw_base_rev,
                "raw_components": rec.raw_op.components,
                "rev": rec.rev,
            }

        await self._broadcast_local(room, broadcast_payload, exclude_client_id=client_id)
        await self._publish("doc_op", room.room_id, pubsub_payload)
        await self._persist_snapshot(room)

    async def _on_client_board_upsert(
        self, room: RoomState, client_id: str, raw_elements: list[dict[str, Any]]
    ) -> None:
        if not raw_elements:
            return
        applied_elements: list[dict[str, Any]] = []
        rejected_winners: list[dict[str, Any]] = []

        async with room.lock:
            room.last_activity = time.time()
            for raw in raw_elements:
                el = WhiteboardElement.model_validate(raw)
                el.updated_by = client_id
                if el.lamport_ts <= 0:
                    room.lamport_clock += 1
                    el.lamport_ts = room.lamport_clock
                else:
                    room.lamport_clock = max(room.lamport_clock, el.lamport_ts)
                room.board.lamport_clock = max(room.board.lamport_clock, room.lamport_clock)
                winner, applied = room.board.merge_element(el)
                if applied:
                    applied_elements.append(winner.model_dump())
                else:
                    rejected_winners.append(winner.model_dump())
            clock = room.lamport_clock

        if rejected_winners:
            ws_pair = room.local_clients.get(client_id)
            if ws_pair:
                await self._send_ws(
                    ws_pair[0],
                    {
                        "type": "board_sync_elements",
                        "elements": rejected_winners,
                        "lamport_clock": clock,
                        "conflict_resolved": True,
                    },
                )

        if applied_elements:
            msg = {
                "type": "board_sync_elements",
                "elements": applied_elements,
                "lamport_clock": clock,
                "conflict_resolved": False,
                "origin_instance_id": self.instance_id,
            }
            await self._broadcast_local(room, msg, exclude_client_id=client_id)
            await self._publish(
                "board_sync_elements",
                room.room_id,
                {"elements": applied_elements, "lamport_clock": clock},
            )
            await self._persist_snapshot(room)

    async def _on_client_board_delete(
        self, room: RoomState, client_id: str, data: dict[str, Any]
    ) -> None:
        element_id = str(data.get("element_id", ""))
        if not element_id:
            return
        client_lamport = int(data.get("lamport_ts", 0))

        async with room.lock:
            room.last_activity = time.time()
            lamport_ts = (
                max(room.lamport_clock, client_lamport)
                if client_lamport > 0
                else room.lamport_clock + 1
            )
            room.lamport_clock = max(room.lamport_clock, lamport_ts)
            tombstone, applied = room.board.delete_element(
                element_id=element_id, client_id=client_id, lamport_ts=lamport_ts
            )
            clock = room.lamport_clock

        if applied and tombstone is not None:
            payload = {
                "elements": [tombstone.model_dump()],
                "lamport_clock": clock,
            }
            await self._broadcast_local(
                room,
                {"type": "board_sync_elements", **payload, "origin_instance_id": self.instance_id},
                exclude_client_id=client_id,
            )
            await self._publish("board_sync_elements", room.room_id, payload)
            await self._persist_snapshot(room)

    async def _on_client_board_clear(
        self, room: RoomState, client_id: str, data: dict[str, Any]
    ) -> None:
        client_lamport = int(data.get("lamport_ts", 0))
        async with room.lock:
            room.last_activity = time.time()
            lamport_ts = (
                max(room.lamport_clock, client_lamport)
                if client_lamport > 0
                else room.lamport_clock + 1
            )
            room.lamport_clock = max(room.lamport_clock, lamport_ts)
            tombstones = room.board.clear_all(client_id=client_id, lamport_ts=lamport_ts)
            clock = room.lamport_clock

        if tombstones:
            serialized = [t.model_dump() for t in tombstones]
            await self._broadcast_local(
                room,
                {
                    "type": "board_sync_elements",
                    "elements": serialized,
                    "lamport_clock": clock,
                    "origin_instance_id": self.instance_id,
                },
                exclude_client_id=client_id,
            )
            await self._publish(
                "board_sync_elements",
                room.room_id,
                {"elements": serialized, "lamport_clock": clock},
            )
            await self._persist_snapshot(room)

    async def _on_client_cursor_move(
        self, room: RoomState, client_id: str, data: dict[str, Any]
    ) -> None:
        async with room.lock:
            pair = room.local_clients.get(client_id)
            if pair is None:
                return
            _, cursor = pair
            cursor.board_x = data.get("board_x", cursor.board_x)
            cursor.board_y = data.get("board_y", cursor.board_y)
            cursor.active_tool = data.get("active_tool", cursor.active_tool)
            cursor.code_pos = data.get("code_pos", cursor.code_pos)
            cursor.code_selection_end = data.get(
                "code_selection_end", cursor.code_selection_end
            )
            if "active_view" in data and data["active_view"] in ("split", "board", "code"):
                cursor.active_view = data["active_view"]
            cursor.last_seen = time.time()
            cursor_dump = cursor.model_dump()

        await self._broadcast_local(
            room,
            {"type": "cursor_update", "cursor": cursor_dump},
            exclude_client_id=client_id,
        )
        await self._publish("cursor_update", room.room_id, {"cursor": cursor_dump})

    async def _on_client_language_change(
        self, room: RoomState, client_id: str, data: dict[str, Any]
    ) -> None:
        language = str(data.get("language", "python"))[:32]
        async with room.lock:
            room.language = language
            room.last_activity = time.time()
        await self._broadcast_local(
            room,
            {"type": "language_change", "language": language, "client_id": client_id},
            exclude_client_id=client_id,
        )
        await self._publish(
            "language_change",
            room.room_id,
            {"language": language, "client_id": client_id},
        )
        await self._persist_snapshot(room)

    async def set_room_pdf(self, room_id: str, pdf: PdfAttachment) -> PdfAttachment:
        room = await self.get_or_create_room(room_id)
        async with room.lock:
            room.last_activity = time.time()
            room.lamport_clock += 1
            pdf.lamport_ts = room.lamport_clock
            room.pdf = pdf
        msg = {"type": "pdf_loaded", "pdf": pdf.model_dump()}
        await self._broadcast_local(room, msg)
        await self._publish("pdf_loaded", room_id, {"pdf": pdf.model_dump()})
        await self._persist_snapshot(room)
        return pdf

    async def clear_room_pdf(self, room_id: str) -> None:
        room = await self.get_or_create_room(room_id)
        async with room.lock:
            room.last_activity = time.time()
            room.pdf = None
        await self._broadcast_local(room, {"type": "pdf_cleared"})
        await self._publish("pdf_cleared", room_id, {})
        await self._persist_snapshot(room)

    async def _handle_pubsub_event(self, envelope: PubSubEnvelope) -> None:
        if envelope.origin_instance_id == self.instance_id:
            return

        room = self.rooms.get(envelope.room_id)
        if room is None:
            return

        etype = envelope.event_type
        payload = envelope.payload

        if etype == "doc_op":
            async with room.lock:
                room.last_activity = time.time()
                room.lamport_clock = max(room.lamport_clock, int(payload["lamport_ts"]))
                try:
                    rec, requires_resync = room.doc.apply_remote_op(
                        op_id=payload["op_id"],
                        client_id=payload["client_id"],
                        lamport_ts=int(payload["lamport_ts"]),
                        raw_base_rev=int(payload["raw_base_rev"]),
                        raw_components=payload["raw_components"],
                    )
                except OTError as exc:
                    logger.warning("Cross-instance OT error: %s", exc)
                    return

                if rec is None:
                    return

                if requires_resync:
                    msg = {
                        "type": "doc_resync",
                        "doc_text": room.doc.text,
                        "doc_rev": room.doc.rev,
                        "lamport_clock": room.lamport_clock,
                        "reason": "distributed_tie_break_reconcile",
                        "origin_instance_id": envelope.origin_instance_id,
                    }
                else:
                    msg = {
                        "type": "doc_op",
                        "op_id": rec.op_id,
                        "client_id": rec.client_id,
                        "rev": rec.rev,
                        "lamport_ts": rec.lamport_ts,
                        "was_transformed": rec.rev != int(payload.get("rev", rec.rev)),
                        "components": rec.applied_op.components,
                        "splices": [s.model_dump() for s in rec.applied_op.to_splices()],
                        "origin_instance_id": envelope.origin_instance_id,
                    }
            await self._broadcast_local(room, msg)

        elif etype == "board_sync_elements":
            applied_list: list[dict[str, Any]] = []
            async with room.lock:
                room.last_activity = time.time()
                remote_clock = int(payload.get("lamport_clock", 0))
                room.lamport_clock = max(room.lamport_clock, remote_clock)
                for raw_el in payload.get("elements", []):
                    el = WhiteboardElement.model_validate(raw_el)
                    winner, applied = room.board.merge_element(el)
                    if applied:
                        applied_list.append(winner.model_dump())
                clock = room.lamport_clock

            if applied_list:
                await self._broadcast_local(
                    room,
                    {
                        "type": "board_sync_elements",
                        "elements": applied_list,
                        "lamport_clock": clock,
                        "conflict_resolved": False,
                        "origin_instance_id": envelope.origin_instance_id,
                    },
                )

        elif etype == "cursor_update":
            cursor = CursorState.model_validate(payload["cursor"])
            async with room.lock:
                if cursor.client_id not in room.local_clients:
                    room.remote_participants[cursor.client_id] = cursor
            await self._broadcast_local(
                room, {"type": "cursor_update", "cursor": cursor.model_dump()}
            )

        elif etype == "user_joined":
            participant = CursorState.model_validate(payload["participant"])
            async with room.lock:
                if participant.client_id not in room.local_clients:
                    room.remote_participants[participant.client_id] = participant
            await self._broadcast_local(
                room, {"type": "user_joined", "participant": participant.model_dump()}
            )

        elif etype == "user_left":
            cid = str(payload["client_id"])
            async with room.lock:
                room.remote_participants.pop(cid, None)
            await self._broadcast_local(room, {"type": "user_left", "client_id": cid})

        elif etype == "language_change":
            lang = str(payload["language"])
            async with room.lock:
                room.language = lang
            await self._broadcast_local(
                room,
                {
                    "type": "language_change",
                    "language": lang,
                    "client_id": payload.get("client_id", ""),
                },
            )

        elif etype == "pdf_loaded":
            pdf = PdfAttachment.model_validate(payload["pdf"])
            async with room.lock:
                if room.pdf is None or pdf.lamport_ts >= room.pdf.lamport_ts:
                    room.pdf = pdf
                    room.lamport_clock = max(room.lamport_clock, pdf.lamport_ts)
            await self._broadcast_local(
                room,
                {"type": "pdf_loaded", "pdf": pdf.model_dump()},
            )

        elif etype == "pdf_cleared":
            async with room.lock:
                room.pdf = None
            await self._broadcast_local(room, {"type": "pdf_cleared"})

        elif etype == "room_sync_request":
            async with room.lock:
                if not room.local_clients and room.doc.rev == 0 and not room.board.elements:
                    return
                sync_data = room.to_persisted_payload()
                sync_data["local_participants"] = [
                    c.model_dump() for _, c in room.local_clients.values()
                ]
            await self._publish("room_sync_response", room.room_id, sync_data)

        elif etype == "room_sync_response":
            resync_doc = False
            synced_elements: list[dict[str, Any]] = []
            async with room.lock:
                for p in payload.get("local_participants", []):
                    cs = CursorState.model_validate(p)
                    if cs.client_id not in room.local_clients:
                        room.remote_participants[cs.client_id] = cs
                remote_rev = int(payload.get("doc_rev", 0))
                if remote_rev > room.doc.rev and room.doc.rev == 0:
                    room.doc.reset(payload.get("doc_text", room.doc.text), remote_rev)
                    room.language = payload.get("language", room.language)
                    resync_doc = True
                room.lamport_clock = max(
                    room.lamport_clock, int(payload.get("lamport_clock", 0))
                )
                for raw_el in payload.get("elements", {}).values():
                    el = WhiteboardElement.model_validate(raw_el)
                    winner, applied = room.board.merge_element(el)
                    if applied and not winner.deleted:
                        synced_elements.append(winner.model_dump())

            if resync_doc:
                await self._broadcast_local(
                    room,
                    {
                        "type": "doc_resync",
                        "doc_text": room.doc.text,
                        "doc_rev": room.doc.rev,
                        "lamport_clock": room.lamport_clock,
                        "reason": "peer_instance_hydration",
                    },
                )
            if synced_elements:
                await self._broadcast_local(
                    room,
                    {
                        "type": "board_sync_elements",
                        "elements": synced_elements,
                        "lamport_clock": room.lamport_clock,
                    },
                )

    async def _publish(
        self, event_type: str, room_id: str, payload: dict[str, Any]
    ) -> None:
        envelope = PubSubEnvelope(
            event_type=event_type,
            room_id=room_id,
            origin_instance_id=self.instance_id,
            payload=payload,
            timestamp=time.time(),
        )
        await self.broker.publish(envelope)

    async def _persist_snapshot(self, room: RoomState) -> None:
        import json

        async with room.lock:
            raw = json.dumps(room.to_persisted_payload())
        try:
            await self.broker.save_snapshot(room.room_id, raw)
        except Exception:
            logger.exception("Failed to save snapshot for room %s", room.room_id)

    async def _broadcast_local(
        self,
        room: RoomState,
        message: dict[str, Any],
        exclude_client_id: str | None = None,
    ) -> None:
        targets = [
            (cid, ws)
            for cid, (ws, _) in list(room.local_clients.items())
            if cid != exclude_client_id
        ]
        if not targets:
            return
        await asyncio.gather(
            *(self._send_ws(ws, message) for _, ws in targets),
            return_exceptions=True,
        )

    @staticmethod
    async def _send_ws(websocket: WebSocket, message: dict[str, Any]) -> None:
        try:
            await websocket.send_json(message)
        except Exception:
            pass
