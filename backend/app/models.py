"""Pydantic schemas for CollabBoard state, operations, and WebSocket protocol."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Point(BaseModel):
    """2D canvas coordinate."""

    x: float
    y: float


ElementKind = Literal["pen", "line", "arrow", "rect", "ellipse", "text", "sticky"]


class WhiteboardElement(BaseModel):
    """CRDT-replicated whiteboard shape, stroke, or note."""

    id: str
    kind: ElementKind
    x: float = 0.0
    y: float = 0.0
    width: float = 0.0
    height: float = 0.0
    points: list[Point] = Field(default_factory=list)
    stroke: str = "#38bdf8"
    fill: str = "transparent"
    stroke_width: float = 2.5
    text: str = ""
    font_size: float = 16.0
    lamport_ts: int = 0
    updated_by: str = ""
    deleted: bool = False
    version: int = 1


class TextSplice(BaseModel):
    """Single positional edit relative to a document state."""

    pos: int = Field(ge=0)
    delete_count: int = Field(default=0, ge=0)
    insert_text: str = ""


class CursorState(BaseModel):
    """Live presence and pointer/caret coordinates for a connected user."""

    client_id: str
    user_name: str
    color: str
    instance_id: str = ""
    board_x: float | None = None
    board_y: float | None = None
    active_tool: str | None = None
    code_pos: int | None = None
    code_selection_end: int | None = None
    active_view: Literal["split", "board", "code"] = "split"
    last_seen: float = 0.0


class CommittedOTEntry(BaseModel):
    """Canonical committed OT operation in the document revision log."""

    op_id: str
    client_id: str
    lamport_ts: int
    base_rev: int
    rev: int
    components: list[int | str]
    summary: str = ""


class PdfAttachment(BaseModel):
    """Uploaded PDF document attached to a collaborative room."""

    file_id: str
    filename: str
    url: str
    uploaded_by: str = ""
    lamport_ts: int = 0


class RoomSnapshot(BaseModel):
    """Full synchronized room state sent on join or cross-instance recovery."""

    room_id: str
    language: str = "python"
    doc_text: str = ""
    doc_rev: int = 0
    lamport_clock: int = 0
    elements: dict[str, WhiteboardElement] = Field(default_factory=dict)
    pdf: PdfAttachment | None = None
    participants: list[CursorState] = Field(default_factory=list)
    instance_id: str = ""


class PubSubEnvelope(BaseModel):
    """Message envelope published over Redis Pub/Sub between server instances."""

    event_type: str
    room_id: str
    origin_instance_id: str
    payload: dict[str, Any]
    timestamp: float
