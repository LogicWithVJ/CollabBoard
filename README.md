# CollabBoard — Real-Time Collaborative Whiteboard & Code Editor

CollabBoard is a multi-user collaborative workspace combining an interactive **Whiteboard Canvas** and a live **Code / Document Editor** synchronized over **FastAPI WebSockets**, **Redis Pub/Sub**, and **React + CodeMirror 6**.

## Architecture

```mermaid
flowchart LR
  U1["Client A (React + CodeMirror + Canvas)"] <-- WebSocket --> N1["FastAPI Node 1 (OT + CRDT)"]
  U2["Client B (React + CodeMirror + Canvas)"] <-- WebSocket --> N2["FastAPI Node 2 (OT + CRDT)"]
  N1 <-- "Redis Pub/Sub (collabboard:room:*)" --> R[("Redis / mini_redis")]
  N2 <-- "Redis Pub/Sub (collabboard:room:*)" --> R
```

### Conflict Resolution & Concurrency Design

1. **Code Editor — Operational Transformation (OT)**:
   - Uses canonical `[Retain, Insert, Delete]` component vectors (`backend/app/sync/ot_text.py` & `frontend/src/sync/otClient.ts`).
   - Clients run a 3-state Jupiter OT machine (`Synchronized`, `AwaitingConfirm`, `AwaitingWithBuffer`) for zero-latency local typing while transforming incoming remote edits against unacknowledged local edits.
   - Across multiple FastAPI instances over Redis Pub/Sub, operations are ordered deterministically by `(lamport_ts, op_id)` with causal rollback & replay so every server node and connected browser converges to the exact same text.

2. **Whiteboard — LWW-Element-Set CRDT with Lamport Clocks**:
   - Each stroke, shape, or sticky note carries `(id, lamport_ts, updated_by, deleted)` (`backend/app/sync/whiteboard_crdt.py`).
   - Concurrent updates merge commutatively and idempotently using strict `(lamport_ts, updated_by)` total ordering, with tombstones preventing stale updates from resurrecting deleted elements.

3. **Horizontal Scaling via Redis Pub/Sub**:
   - Every room state mutation is published to `collabboard:room:<room_id>` tagged with `origin_instance_id`, and periodic snapshots are stored in Redis (`collabboard:snapshot:<room_id>`) so new instances hydrate state on demand.
   - Includes `backend/scripts/mini_redis.py` (a pure-Python RESP2 Redis Pub/Sub + KV server) for zero-dependency multi-instance testing on Windows without Docker, plus `InMemoryPubSubBroker` automatic fallback in single-node dev mode.

## Project Structure

- `backend/app/main.py` — FastAPI app, REST endpoints (`/health`, `/api/rooms`, `/api/rooms/{room_id}`), and WebSocket `/ws/{room_id}`
- `backend/app/rooms.py` — Concurrency-safe `RoomManager` (`asyncio.Lock` per room, WebSocket fanout, Pub/Sub sync)
- `backend/app/sync/ot_text.py` — Operational Transformation engine & distributed reconciliation
- `backend/app/sync/whiteboard_crdt.py` — LWW-Element-Set CRDT for whiteboard elements
- `backend/app/pubsub/broker.py` — `RedisPubSubBroker` (`redis.asyncio`) & `InMemoryPubSubBroker`
- `backend/tests/` — Unit, fuzz, WebSocket, and multi-instance Redis Pub/Sub tests
- `frontend/src/` — React + TypeScript + Vite + CodeMirror 6 + HTML5 Canvas + Sync Inspector

## Running Locally

### 1. Run Backend Tests
```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -v
```

### 2. Start Multi-Instance Dev Stack (Windows)
```powershell
.\start_dev.ps1
```
Then open:
- **User 1 (Node 1):** http://localhost:5173
- **User 2 (Node 2 via Redis Pub/Sub):** http://localhost:5173/?room=architecture-sync&backend=ws://127.0.0.1:8001&name=Bob (or click **+2nd Tab** in the top bar)

### 3. Docker Compose (Production Redis + 2 Backend Nodes + Frontend)
```bash
docker compose up --build
```
