"""Tests for Whiteboard LWW-Element-Set CRDT with Lamport clocks."""

from __future__ import annotations

from app.models import WhiteboardElement
from app.sync.whiteboard_crdt import WhiteboardCRDT


def test_lww_converges_regardless_of_delivery_order() -> None:
    board_a = WhiteboardCRDT()
    board_b = WhiteboardCRDT()

    el_alice = WhiteboardElement(
        id="rect-1", kind="rect", x=10, y=20, width=100, height=60, lamport_ts=5, updated_by="alice"
    )
    el_bob = WhiteboardElement(
        id="rect-1", kind="rect", x=50, y=80, width=100, height=60, lamport_ts=5, updated_by="bob"
    )

    # Order 1: alice then bob
    _, applied1 = board_a.merge_element(el_alice)
    _, applied2 = board_a.merge_element(el_bob)
    assert applied1 is True
    assert applied2 is True  # (5, "bob") > (5, "alice")

    # Order 2: bob then alice
    _, applied3 = board_b.merge_element(el_bob)
    _, applied4 = board_b.merge_element(el_alice)
    assert applied3 is True
    assert applied4 is False  # stale rejected

    assert board_a.elements["rect-1"].x == board_b.elements["rect-1"].x == 50
    assert board_a.elements["rect-1"].updated_by == board_b.elements["rect-1"].updated_by == "bob"


def test_tombstone_prevents_stale_resurrection() -> None:
    board = WhiteboardCRDT()
    el_v1 = WhiteboardElement(id="s1", kind="ellipse", x=0, y=0, lamport_ts=2, updated_by="alice")
    board.merge_element(el_v1)

    tomb, deleted = board.delete_element("s1", client_id="bob", lamport_ts=4)
    assert deleted is True
    assert tomb is not None and tomb.deleted is True
    assert "s1" not in board.active_elements()

    # Late arrival of older update must not resurrect the deleted element
    stale = WhiteboardElement(id="s1", kind="ellipse", x=99, y=99, lamport_ts=3, updated_by="alice")
    winner, applied = board.merge_element(stale)
    assert applied is False
    assert winner.deleted is True
    assert "s1" not in board.active_elements()
