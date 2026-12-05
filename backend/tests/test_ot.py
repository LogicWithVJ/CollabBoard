"""Tests for Operational Transformation (OT) and distributed rollback reconciliation."""

from __future__ import annotations

import random

from app.models import TextSplice
from app.sync.ot_text import OTDocument, OTOperation, transform


def _random_splices(rng: random.Random, doc_len: int) -> list[TextSplice]:
    choice = rng.choice(["insert", "delete", "replace"])
    if doc_len == 0 or choice == "insert":
        pos = rng.randint(0, doc_len)
        txt = "".join(rng.choices("abcXYZ123\n ", k=rng.randint(1, 5)))
        return [TextSplice(pos=pos, delete_count=0, insert_text=txt)]
    if choice == "delete":
        pos = rng.randint(0, doc_len - 1)
        count = rng.randint(1, min(5, doc_len - pos))
        return [TextSplice(pos=pos, delete_count=count, insert_text="")]
    pos = rng.randint(0, doc_len - 1)
    count = rng.randint(1, min(4, doc_len - pos))
    txt = "".join(rng.choices("pqrs", k=rng.randint(1, 4)))
    return [TextSplice(pos=pos, delete_count=count, insert_text=txt)]


def test_transform_same_position_insert_tie_break() -> None:
    doc = "hello"
    op_a = OTOperation.from_splices(len(doc), [TextSplice(pos=5, insert_text="!")])
    op_b = OTOperation.from_splices(len(doc), [TextSplice(pos=5, insert_text="?")])

    a_prime, b_prime = transform(op_a, op_b, left_wins=True)
    res_ab = b_prime.apply(op_a.apply(doc))
    res_ba = a_prime.apply(op_b.apply(doc))
    assert res_ab == "hello!?"
    assert res_ba == "hello!?"


def test_transform_insert_inside_deleted_range() -> None:
    doc = "abcdef"
    op_del = OTOperation.from_splices(len(doc), [TextSplice(pos=1, delete_count=4)])
    op_ins = OTOperation.from_splices(len(doc), [TextSplice(pos=3, insert_text="XYZ")])

    del_p, ins_p = transform(op_del, op_ins, left_wins=True)
    assert ins_p.apply(op_del.apply(doc)) == del_p.apply(op_ins.apply(doc)) == "aXYZf"


def test_transform_tp1_randomized_fuzz() -> None:
    rng = random.Random(42)
    for _ in range(300):
        doc = "".join(rng.choices("abcdefghij\n ", k=rng.randint(0, 30)))
        op_a = OTOperation.from_splices(len(doc), _random_splices(rng, len(doc)))
        op_b = OTOperation.from_splices(len(doc), _random_splices(rng, len(doc)))
        left_wins = rng.choice([True, False])

        a_prime, b_prime = transform(op_a, op_b, left_wins=left_wins)
        after_ab = b_prime.apply(op_a.apply(doc))
        after_ba = a_prime.apply(op_b.apply(doc))
        assert after_ab == after_ba


def test_distributed_ot_document_reconciles_out_of_order_concurrent_ops() -> None:
    doc_node1 = OTDocument("def greet():\n    pass\n")
    doc_node2 = OTDocument("def greet():\n    pass\n")

    # Concurrent edits at rev=0 on two separate server instances
    rec_a, _ = doc_node1.apply_local_splices(
        client_id="alice",
        op_id="alice:1",
        base_rev=0,
        lamport_ts=1,
        splices=[TextSplice(pos=10, delete_count=0, insert_text="name")],
    )
    rec_b, _ = doc_node2.apply_local_splices(
        client_id="bob",
        op_id="bob:1",
        base_rev=0,
        lamport_ts=1,
        splices=[TextSplice(pos=17, delete_count=4, insert_text="return 'hi'")],
    )

    # Cross-instance delivery over Pub/Sub
    _, resync1 = doc_node1.apply_remote_op(
        op_id=rec_b.op_id,
        client_id=rec_b.client_id,
        lamport_ts=rec_b.lamport_ts,
        raw_base_rev=rec_b.raw_base_rev,
        raw_components=rec_b.raw_op.components,
    )
    _, resync2 = doc_node2.apply_remote_op(
        op_id=rec_a.op_id,
        client_id=rec_a.client_id,
        lamport_ts=rec_a.lamport_ts,
        raw_base_rev=rec_a.raw_base_rev,
        raw_components=rec_a.raw_op.components,
    )

    assert resync1 is False  # "alice:1" < "bob:1", so bob appends after alice
    assert resync2 is True  # node2 rolled back bob:1 and replayed after alice:1
    assert doc_node1.text == doc_node2.text == "def greet(name):\n    return 'hi'\n"
    assert doc_node1.rev == doc_node2.rev == 2
