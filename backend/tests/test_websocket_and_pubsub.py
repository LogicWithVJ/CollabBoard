"""Integration tests for FastAPI WebSockets and multi-instance Redis Pub/Sub."""

from __future__ import annotations

import asyncio
import socket
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.pubsub.broker import InMemoryPubSubBroker, MemoryBus, RedisPubSubBroker
from app.rooms import RoomManager
from scripts.mini_redis import MiniRedisState, handle_client


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_websocket_two_clients_sync_doc_and_board() -> None:
    bus = MemoryBus()
    app = create_app(
        app_settings=Settings(instance_id="test-node-1", pubsub_mode="memory"),
        broker_override=InMemoryPubSubBroker(bus),
    )

    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/demo-room?client_id=alice&user_name=Alice&color=%2338bdf8"
        ) as ws_a, client.websocket_connect(
            "/ws/demo-room?client_id=bob&user_name=Bob&color=%23f472b6"
        ) as ws_b:
            snap_a = ws_a.receive_json()
            assert snap_a["type"] == "init_snapshot"
            assert snap_a["your_client_id"] == "alice"

            snap_b = ws_b.receive_json()
            assert snap_b["type"] == "init_snapshot"
            assert len(snap_b["participants"]) == 2

            # Alice sees Bob joined
            joined = ws_a.receive_json()
            assert joined["type"] == "user_joined"
            assert joined["participant"]["client_id"] == "bob"

            # Alice edits document
            ws_a.send_json(
                {
                    "type": "doc_op",
                    "op_id": "alice:1",
                    "base_rev": 0,
                    "client_lamport": 1,
                    "splices": [{"pos": 0, "delete_count": 0, "insert_text": "# Synced!\n"}],
                }
            )
            ack_a = ws_a.receive_json()
            assert ack_a["type"] == "doc_ack"
            assert ack_a["rev"] == 1

            op_b = ws_b.receive_json()
            assert op_b["type"] == "doc_op"
            assert op_b["rev"] == 1
            assert op_b["splices"][0]["insert_text"] == "# Synced!\n"

            # Bob draws a rectangle on whiteboard
            ws_b.send_json(
                {
                    "type": "board_upsert",
                    "element": {
                        "id": "rect-100",
                        "kind": "rect",
                        "x": 120,
                        "y": 80,
                        "width": 160,
                        "height": 90,
                        "stroke": "#f472b6",
                        "lamport_ts": 5,
                    },
                }
            )
            board_msg = ws_a.receive_json()
            assert board_msg["type"] == "board_sync_elements"
            assert board_msg["elements"][0]["id"] == "rect-100"

        resp = client.get("/api/rooms/demo-room")
        assert resp.status_code == 200
        body = resp.json()
        assert body["doc_text"].startswith("# Synced!\n")
        assert "rect-100" in body["elements"]


def test_pdf_upload_broadcasts_and_downloads() -> None:
    bus = MemoryBus()
    app = create_app(
        app_settings=Settings(instance_id="test-pdf-node", pubsub_mode="memory"),
        broker_override=InMemoryPubSubBroker(bus),
    )
    sample_pdf = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"

    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/pdf-room?client_id=alice&user_name=Alice"
        ) as ws_a:
            ws_a.receive_json()  # init_snapshot

            upload = client.post(
                "/api/rooms/pdf-room/pdf?uploaded_by=Alice",
                files={"file": ("slides.pdf", sample_pdf, "application/pdf")},
            )
            assert upload.status_code == 200
            meta = upload.json()
            assert meta["filename"] == "slides.pdf"

            ws_msg = ws_a.receive_json()
            assert ws_msg["type"] == "pdf_loaded"
            assert ws_msg["pdf"]["file_id"] == meta["file_id"]

            dl = client.get(meta["url"])
            assert dl.status_code == 200
            assert dl.content == sample_pdf

            cleared = client.delete("/api/rooms/pdf-room/pdf")
            assert cleared.status_code == 200
            assert ws_a.receive_json()["type"] == "pdf_cleared"


@pytest.mark.asyncio
async def test_multi_instance_real_redis_pubsub_sync() -> None:
    """Two independent RoomManager instances connected via real TCP Redis Pub/Sub."""
    port = _free_port()
    redis_state = MiniRedisState()
    server = await asyncio.start_server(
        lambda r, w: handle_client(r, w, redis_state), host="127.0.0.1", port=port
    )
    redis_url = f"redis://127.0.0.1:{port}/0"

    broker1 = RedisPubSubBroker(redis_url=redis_url)
    broker2 = RedisPubSubBroker(redis_url=redis_url)
    mgr1 = RoomManager(instance_id="node-1", broker=broker1)
    mgr2 = RoomManager(instance_id="node-2", broker=broker2)

    try:
        await mgr1.start()
        await mgr2.start()

        room1 = await mgr1.get_or_create_room("cluster-room", hydrate=False)
        room2 = await mgr2.get_or_create_room("cluster-room", hydrate=False)

        # Give psubscribe a moment to register
        await asyncio.sleep(0.05)

        # Simulate concurrent client operations on separate FastAPI instances
        await mgr1.handle_client_message(
            "cluster-room",
            "alice",
            {
                "type": "doc_op",
                "op_id": "alice:1",
                "base_rev": 0,
                "client_lamport": 1,
                "splices": [{"pos": 0, "delete_count": 0, "insert_text": "# From Node 1\n"}],
            },
        )
        await mgr2.handle_client_message(
            "cluster-room",
            "bob",
            {
                "type": "doc_op",
                "op_id": "bob:1",
                "base_rev": 0,
                "client_lamport": 1,
                "splices": [{"pos": 0, "delete_count": 0, "insert_text": "# From Node 2\n"}],
            },
        )
        await mgr1.handle_client_message(
            "cluster-room",
            "alice",
            {
                "type": "board_upsert",
                "element": {
                    "id": "node1-shape",
                    "kind": "sticky",
                    "x": 40,
                    "y": 50,
                    "width": 180,
                    "height": 120,
                    "text": "Hello across Redis!",
                    "lamport_ts": 3,
                },
            },
        )

        # Wait briefly for Pub/Sub delivery
        for _ in range(30):
            if room1.doc.rev == 2 and room2.doc.rev == 2 and "node1-shape" in room2.board.elements:
                break
            await asyncio.sleep(0.05)

        assert room1.doc.rev == 2
        assert room2.doc.rev == 2
        assert room1.doc.text == room2.doc.text
        assert room1.doc.text.startswith("# From Node 1\n# From Node 2\n")
        assert "node1-shape" in room2.board.active_elements()
    finally:
        await mgr1.stop()
        await mgr2.stop()
        server.close()
        await server.wait_closed()
