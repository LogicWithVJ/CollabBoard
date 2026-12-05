"""Operational Transformation (OT) engine for collaborative text/code editing.

Uses canonical Jupiter / ot.js component vectors:
- ``int > 0``: retain N characters
- ``int < 0``: delete -N characters
- ``str`` (non-empty): insert string S

Provides ``transform(a, b, left_wins)`` satisfying TP1:
    apply(apply(doc, a), b') == apply(apply(doc, b), a')
and ``OTDocument`` with Lamport-ordered cross-instance reconciliation so
multiple FastAPI instances connected via Redis Pub/Sub always converge.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from app.models import TextSplice

Component = int | str


class OTError(ValueError):
    """Raised when an invalid OT operation or revision is encountered."""


def _is_retain(c: Component) -> bool:
    return isinstance(c, int) and c > 0


def _is_delete(c: Component) -> bool:
    return isinstance(c, int) and c < 0


def _is_insert(c: Component) -> bool:
    return isinstance(c, str) and len(c) > 0


@dataclass
class OTOperation:
    """Normalized sequence of Retain / Insert / Delete components."""

    components: list[Component] = field(default_factory=list)
    base_length: int = 0
    target_length: int = 0

    @classmethod
    def from_components(cls, components: Iterable[Component]) -> "OTOperation":
        op = cls()
        for comp in components:
            if isinstance(comp, int):
                if comp > 0:
                    op.retain(comp)
                elif comp < 0:
                    op.delete(-comp)
            elif isinstance(comp, str):
                if comp:
                    op.insert(comp)
            else:
                raise OTError(f"Unsupported component type: {type(comp)!r}")
        return op

    @classmethod
    def from_splices(cls, doc_len: int, splices: Iterable[TextSplice]) -> "OTOperation":
        """Build a canonical OT operation from positional splices against ``doc_len``."""
        ordered = sorted(splices, key=lambda s: s.pos)
        op = cls()
        cursor = 0
        for sp in ordered:
            if sp.pos < cursor:
                raise OTError(f"Overlapping splices at pos={sp.pos} (cursor={cursor})")
            if sp.pos + sp.delete_count > doc_len:
                raise OTError(
                    f"Splice out of bounds: pos={sp.pos}, del={sp.delete_count}, doc_len={doc_len}"
                )
            if sp.pos > cursor:
                op.retain(sp.pos - cursor)
            if sp.delete_count > 0:
                op.delete(sp.delete_count)
            if sp.insert_text:
                op.insert(sp.insert_text)
            cursor = sp.pos + sp.delete_count
        if doc_len > cursor:
            op.retain(doc_len - cursor)
        return op

    def retain(self, n: int) -> "OTOperation":
        if n <= 0:
            return self
        self.base_length += n
        self.target_length += n
        if self.components and _is_retain(self.components[-1]):
            self.components[-1] = int(self.components[-1]) + n
        else:
            self.components.append(n)
        return self

    def delete(self, n: int) -> "OTOperation":
        if n <= 0:
            return self
        self.base_length += n
        if self.components and _is_delete(self.components[-1]):
            self.components[-1] = int(self.components[-1]) - n
        else:
            self.components.append(-n)
        return self

    def insert(self, text: str) -> "OTOperation":
        if not text:
            return self
        self.target_length += len(text)
        # Keep canonical ordering: inserts before adjacent deletes at the same cursor
        if self.components and _is_insert(self.components[-1]):
            self.components[-1] = str(self.components[-1]) + text
        elif (
            len(self.components) >= 2
            and _is_delete(self.components[-1])
            and _is_insert(self.components[-2])
        ):
            self.components[-2] = str(self.components[-2]) + text
        elif self.components and _is_delete(self.components[-1]):
            last_del = self.components.pop()
            self.components.append(text)
            self.components.append(last_del)
        else:
            self.components.append(text)
        return self

    def is_noop(self) -> bool:
        return all(_is_retain(c) for c in self.components)

    def apply(self, doc: str) -> str:
        """Apply this operation to ``doc`` and return the updated text."""
        if len(doc) != self.base_length:
            raise OTError(
                f"Document length {len(doc)} does not match operation base_length {self.base_length}"
            )
        parts: list[str] = []
        idx = 0
        for comp in self.components:
            if isinstance(comp, int):
                if comp > 0:
                    parts.append(doc[idx : idx + comp])
                    idx += comp
                else:
                    idx += -comp
            else:
                parts.append(comp)
        return "".join(parts)

    def to_splices(self) -> list[TextSplice]:
        """Convert to sequential splices (each applied after the previous)."""
        splices: list[TextSplice] = []
        pos = 0
        i = 0
        comps = self.components
        while i < len(comps):
            c = comps[i]
            if isinstance(c, int) and c > 0:
                pos += c
                i += 1
            elif isinstance(c, str):
                del_count = 0
                if i + 1 < len(comps) and _is_delete(comps[i + 1]):
                    del_count = -int(comps[i + 1])
                    i += 2
                else:
                    i += 1
                splices.append(TextSplice(pos=pos, delete_count=del_count, insert_text=c))
                pos += len(c)
            elif isinstance(c, int) and c < 0:
                splices.append(TextSplice(pos=pos, delete_count=-c, insert_text=""))
                i += 1
            else:
                i += 1
        return splices

    def to_base_changes(self) -> list[dict[str, int | str]]:
        """Convert to CodeMirror-friendly ``{from, to, insert}`` changes in base coordinates."""
        changes: list[dict[str, int | str]] = []
        base_pos = 0
        i = 0
        comps = self.components
        while i < len(comps):
            c = comps[i]
            if isinstance(c, int) and c > 0:
                base_pos += c
                i += 1
            elif isinstance(c, str):
                del_count = 0
                if i + 1 < len(comps) and _is_delete(comps[i + 1]):
                    del_count = -int(comps[i + 1])
                    i += 2
                else:
                    i += 1
                changes.append({"from": base_pos, "to": base_pos + del_count, "insert": c})
                base_pos += del_count
            elif isinstance(c, int) and c < 0:
                del_count = -c
                changes.append({"from": base_pos, "to": base_pos + del_count, "insert": ""})
                base_pos += del_count
                i += 1
            else:
                i += 1
        return changes


def transform(
    op_a: OTOperation, op_b: OTOperation, left_wins: bool = True
) -> tuple[OTOperation, OTOperation]:
    """Transform two concurrent operations sharing the same base document length.

    Returns ``(op_a_prime, op_b_prime)`` satisfying:
        op_b_prime.apply(op_a.apply(doc)) == op_a_prime.apply(op_b.apply(doc))
    When both insert at the same position, ``left_wins=True`` places ``op_a``'s
    inserted text before ``op_b``'s inserted text.
    """
    if op_a.base_length != op_b.base_length:
        raise OTError(
            f"Cannot transform ops with mismatched base_lengths: "
            f"{op_a.base_length} != {op_b.base_length}"
        )

    a_prime = OTOperation()
    b_prime = OTOperation()

    a_comps = list(op_a.components)
    b_comps = list(op_b.components)
    ia = 0
    ib = 0
    a_cur: Component | None = a_comps[0] if a_comps else None
    b_cur: Component | None = b_comps[0] if b_comps else None

    def next_a() -> Component | None:
        nonlocal ia
        ia += 1
        return a_comps[ia] if ia < len(a_comps) else None

    def next_b() -> Component | None:
        nonlocal ib
        ib += 1
        return b_comps[ib] if ib < len(b_comps) else None

    while a_cur is not None or b_cur is not None:
        # Handle inserts first; break insert-insert ties deterministically via left_wins
        if a_cur is not None and _is_insert(a_cur) and (
            b_cur is None or not _is_insert(b_cur) or left_wins
        ):
            s = str(a_cur)
            a_prime.insert(s)
            b_prime.retain(len(s))
            a_cur = next_a()
            continue

        if b_cur is not None and _is_insert(b_cur):
            s = str(b_cur)
            a_prime.retain(len(s))
            b_prime.insert(s)
            b_cur = next_b()
            continue

        if a_cur is None or b_cur is None:
            raise OTError("Internal OT transform error: unexpected end of operation")

        a_len = abs(int(a_cur))
        b_len = abs(int(b_cur))
        min_len = min(a_len, b_len)

        if _is_retain(a_cur) and _is_retain(b_cur):
            a_prime.retain(min_len)
            b_prime.retain(min_len)
        elif _is_delete(a_cur) and _is_delete(b_cur):
            pass  # Both deleted the same characters
        elif _is_delete(a_cur) and _is_retain(b_cur):
            a_prime.delete(min_len)
        elif _is_retain(a_cur) and _is_delete(b_cur):
            b_prime.delete(min_len)
        else:
            raise OTError(f"Unexpected component pair: {a_cur!r}, {b_cur!r}")

        if a_len > min_len:
            a_cur = (a_len - min_len) if _is_retain(a_cur) else -(a_len - min_len)
        else:
            a_cur = next_a()

        if b_len > min_len:
            b_cur = (b_len - min_len) if _is_retain(b_cur) else -(b_len - min_len)
        else:
            b_cur = next_b()

    return a_prime, b_prime


@dataclass
class HistoryRecord:
    """Stored entry in ``OTDocument`` supporting causal transformation & tie-break rollback."""

    op_id: str
    client_id: str
    lamport_ts: int
    raw_base_rev: int
    raw_op: OTOperation
    applied_op: OTOperation
    rev: int
    text_after: str

    @property
    def sort_key(self) -> tuple[int, str]:
        return (self.lamport_ts, self.op_id)


class OTDocument:
    """Server-side OT document with revision log and distributed rollback reconciliation."""

    def __init__(self, initial_text: str = "", initial_rev: int = 0) -> None:
        self.base_rev: int = initial_rev
        self.base_text: str = initial_text
        self.text: str = initial_text
        self.rev: int = initial_rev
        self.records: list[HistoryRecord] = []
        self._seen_op_ids: set[str] = set()

    def reset(self, text: str, rev: int) -> None:
        """Replace document state from an authoritative snapshot."""
        self.base_rev = rev
        self.base_text = text
        self.text = text
        self.rev = rev
        self.records.clear()
        self._seen_op_ids.clear()

    def _text_at_rev(self, target_rev: int) -> str:
        if target_rev == self.base_rev:
            return self.base_text
        idx = target_rev - self.base_rev - 1
        if 0 <= idx < len(self.records):
            return self.records[idx].text_after
        raise OTError(f"Revision {target_rev} is outside available history [{self.base_rev}..{self.rev}]")

    def _transform_against_range(
        self, op: OTOperation, op_id: str, lamport_ts: int, start_idx: int, end_idx: int
    ) -> OTOperation:
        cur = op
        for i in range(start_idx, end_idx):
            hist = self.records[i]
            # Tie-break deterministically by (lamport_ts, op_id)
            left_wins = (lamport_ts, op_id) < hist.sort_key
            cur, _ = transform(cur, hist.applied_op, left_wins=left_wins)
        return cur

    def apply_local_splices(
        self,
        client_id: str,
        op_id: str,
        base_rev: int,
        lamport_ts: int,
        splices: list[TextSplice],
    ) -> tuple[HistoryRecord, bool]:
        """Transform and commit an edit submitted by a locally connected client.

        Returns ``(record, was_transformed)``.
        """
        if base_rev < self.base_rev or base_rev > self.rev:
            raise OTError(
                f"Invalid base_rev={base_rev}; valid window is [{self.base_rev}, {self.rev}]"
            )
        if op_id in self._seen_op_ids:
            raise OTError(f"Duplicate op_id={op_id}")

        base_doc = self._text_at_rev(base_rev)
        raw_op = OTOperation.from_splices(len(base_doc), splices)
        start_idx = base_rev - self.base_rev
        was_transformed = start_idx < len(self.records)
        transformed_op = self._transform_against_range(
            raw_op, op_id, lamport_ts, start_idx, len(self.records)
        )
        new_text = transformed_op.apply(self.text)
        new_rev = self.rev + 1
        rec = HistoryRecord(
            op_id=op_id,
            client_id=client_id,
            lamport_ts=lamport_ts,
            raw_base_rev=base_rev,
            raw_op=raw_op,
            applied_op=transformed_op,
            rev=new_rev,
            text_after=new_text,
        )
        self.records.append(rec)
        self._seen_op_ids.add(op_id)
        self.text = new_text
        self.rev = new_rev
        return rec, was_transformed

    def apply_remote_op(
        self,
        op_id: str,
        client_id: str,
        lamport_ts: int,
        raw_base_rev: int,
        raw_components: list[Component],
    ) -> tuple[HistoryRecord | None, bool]:
        """Reconcile an OT operation broadcast from another server instance via Pub/Sub.

        Returns ``(committed_record_or_none_if_duplicate, requires_resync)``.
        ``requires_resync`` is True when deterministic Lamport tie-breaking placed the
        remote op ahead of previously committed local concurrent ops and rolled forward.
        """
        if op_id in self._seen_op_ids:
            return None, False

        raw_op = OTOperation.from_components(raw_components)
        if raw_base_rev < self.base_rev or raw_base_rev > self.rev:
            raise OTError(
                f"Remote op base_rev={raw_base_rev} outside window [{self.base_rev}, {self.rev}]"
            )

        incoming_key = (lamport_ts, op_id)
        min_idx = raw_base_rev - self.base_rev

        # Find canonical insertion index preserving (lamport_ts, op_id) order among concurrent ops
        insert_idx = len(self.records)
        for i in range(min_idx, len(self.records)):
            if incoming_key < self.records[i].sort_key:
                insert_idx = i
                break

        if insert_idx == len(self.records):
            # Fast path: belongs at the tail
            transformed = self._transform_against_range(
                raw_op, op_id, lamport_ts, min_idx, len(self.records)
            )
            new_text = transformed.apply(self.text)
            new_rev = self.rev + 1
            rec = HistoryRecord(
                op_id=op_id,
                client_id=client_id,
                lamport_ts=lamport_ts,
                raw_base_rev=raw_base_rev,
                raw_op=raw_op,
                applied_op=transformed,
                rev=new_rev,
                text_after=new_text,
            )
            self.records.append(rec)
            self._seen_op_ids.add(op_id)
            self.text = new_text
            self.rev = new_rev
            return rec, False

        # Rollback tail from insert_idx, insert remote op in canonical order, and replay
        displaced = self.records[insert_idx:]
        del self.records[insert_idx:]
        self.rev = self.base_rev + insert_idx
        self.text = self._text_at_rev(self.rev)

        transformed_remote = self._transform_against_range(
            raw_op, op_id, lamport_ts, min_idx, len(self.records)
        )
        self.text = transformed_remote.apply(self.text)
        self.rev += 1
        remote_rec = HistoryRecord(
            op_id=op_id,
            client_id=client_id,
            lamport_ts=lamport_ts,
            raw_base_rev=raw_base_rev,
            raw_op=raw_op,
            applied_op=transformed_remote,
            rev=self.rev,
            text_after=self.text,
        )
        self.records.append(remote_rec)
        self._seen_op_ids.add(op_id)

        for old_rec in displaced:
            start_i = old_rec.raw_base_rev - self.base_rev
            replayed_op = self._transform_against_range(
                old_rec.raw_op, old_rec.op_id, old_rec.lamport_ts, start_i, len(self.records)
            )
            self.text = replayed_op.apply(self.text)
            self.rev += 1
            self.records.append(
                HistoryRecord(
                    op_id=old_rec.op_id,
                    client_id=old_rec.client_id,
                    lamport_ts=old_rec.lamport_ts,
                    raw_base_rev=old_rec.raw_base_rev,
                    raw_op=old_rec.raw_op,
                    applied_op=replayed_op,
                    rev=self.rev,
                    text_after=self.text,
                )
            )

        return remote_rec, True

    def trim_history(self, keep_last: int) -> None:
        """Compact old history entries beyond ``keep_last`` revisions."""
        if len(self.records) <= keep_last:
            return
        drop_count = len(self.records) - keep_last
        cutoff = self.records[drop_count - 1]
        self.base_rev = cutoff.rev
        self.base_text = cutoff.text_after
        del self.records[:drop_count]
