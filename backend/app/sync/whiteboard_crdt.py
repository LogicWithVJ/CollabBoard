"""Last-Writer-Wins (LWW) Element-Set CRDT with Lamport clocks for the whiteboard.

Every whiteboard shape/stroke/note is identified by a globally unique ``id`` and
versioned by ``(lamport_ts, updated_by)``. Because ``(lamport_ts, client_id)`` forms
a strict total order across all clients and server instances, merging concurrent
updates or tombstones (deletes) is commutative, associative, and idempotent.
"""

from __future__ import annotations

from app.models import WhiteboardElement


def _order_key(el: WhiteboardElement) -> tuple[int, str]:
    return (el.lamport_ts, el.updated_by)


class WhiteboardCRDT:
    """Conflict-free replicated whiteboard state using LWW-Element-Set semantics."""

    def __init__(self) -> None:
        self.elements: dict[str, WhiteboardElement] = {}
        self.lamport_clock: int = 0

    def tick(self, remote_ts: int = 0) -> int:
        """Advance local Lamport clock past ``remote_ts`` and return new timestamp."""
        self.lamport_clock = max(self.lamport_clock, remote_ts) + 1
        return self.lamport_clock

    def merge_element(self, incoming: WhiteboardElement) -> tuple[WhiteboardElement, bool]:
        """Merge an incoming element mutation using strict LWW ``(lamport_ts, updated_by)``.

        Returns ``(winning_element, was_applied)``. If an existing state has a higher
        ``(lamport_ts, updated_by)``, the incoming stale update is rejected cleanly.
        """
        self.lamport_clock = max(self.lamport_clock, incoming.lamport_ts)
        existing = self.elements.get(incoming.id)
        if existing is None or _order_key(incoming) > _order_key(existing):
            copied = incoming.model_copy(deep=True)
            self.elements[incoming.id] = copied
            return copied, True
        return existing, False

    def delete_element(
        self, element_id: str, client_id: str, lamport_ts: int
    ) -> tuple[WhiteboardElement | None, bool]:
        """Tombstone an element so concurrent edits with lower timestamps stay deleted."""
        self.lamport_clock = max(self.lamport_clock, lamport_ts)
        existing = self.elements.get(element_id)
        if existing is None:
            tombstone = WhiteboardElement(
                id=element_id,
                kind="rect",
                lamport_ts=lamport_ts,
                updated_by=client_id,
                deleted=True,
                version=1,
            )
            self.elements[element_id] = tombstone
            return tombstone, True

        if (lamport_ts, client_id) > _order_key(existing):
            tombstone = existing.model_copy(
                update={
                    "deleted": True,
                    "lamport_ts": lamport_ts,
                    "updated_by": client_id,
                    "version": existing.version + 1,
                }
            )
            self.elements[element_id] = tombstone
            return tombstone, True
        return existing, False

    def clear_all(self, client_id: str, lamport_ts: int) -> list[WhiteboardElement]:
        """Tombstone all currently active elements at ``lamport_ts``."""
        self.lamport_clock = max(self.lamport_clock, lamport_ts)
        tombstones: list[WhiteboardElement] = []
        for el_id, el in list(self.elements.items()):
            if not el.deleted and (lamport_ts, client_id) > _order_key(el):
                tomb = el.model_copy(
                    update={
                        "deleted": True,
                        "lamport_ts": lamport_ts,
                        "updated_by": client_id,
                        "version": el.version + 1,
                    }
                )
                self.elements[el_id] = tomb
                tombstones.append(tomb)
        return tombstones

    def active_elements(self) -> dict[str, WhiteboardElement]:
        """Return non-deleted elements for initial UI rendering."""
        return {k: v for k, v in self.elements.items() if not v.deleted}

    def load_snapshot(self, elements: dict[str, WhiteboardElement], lamport_clock: int) -> None:
        """Merge a full snapshot from another instance or Redis persistence."""
        self.lamport_clock = max(self.lamport_clock, lamport_clock)
        for el in elements.values():
            self.merge_element(el)
