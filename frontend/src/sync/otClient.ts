/**
 * Client-side Operational Transformation (OT) state machine matching backend `ot_text.py`.
 *
 * Implements:
 * - Component vectors (`int > 0` retain, `int < 0` delete, `string` insert)
 * - `compose(a, b)` for buffering rapid keystrokes while an op is in flight
 * - `transform(a, b, leftWins)` for concurrent remote ops
 * - 3-state Jupiter client (`Synchronized` -> `AwaitingConfirm` -> `AwaitingWithBuffer`)
 */

import type { OTComponent, TextSplice } from "../types";

export class OTOp {
  components: OTComponent[] = [];
  baseLength = 0;
  targetLength = 0;

  static fromComponents(components: OTComponent[]): OTOp {
    const op = new OTOp();
    for (const c of components) {
      if (typeof c === "number") {
        if (c > 0) op.retain(c);
        else if (c < 0) op.delete(-c);
      } else if (typeof c === "string" && c.length > 0) {
        op.insert(c);
      }
    }
    return op;
  }

  static fromSplices(docLen: number, splices: TextSplice[]): OTOp {
    const ordered = [...splices].sort((a, b) => a.pos - b.pos);
    const op = new OTOp();
    let cursor = 0;
    for (const sp of ordered) {
      if (sp.pos > cursor) op.retain(sp.pos - cursor);
      if (sp.delete_count > 0) op.delete(sp.delete_count);
      if (sp.insert_text) op.insert(sp.insert_text);
      cursor = sp.pos + sp.delete_count;
    }
    if (docLen > cursor) op.retain(docLen - cursor);
    return op;
  }

  retain(n: number): this {
    if (n <= 0) return this;
    this.baseLength += n;
    this.targetLength += n;
    const last = this.components[this.components.length - 1];
    if (typeof last === "number" && last > 0) {
      this.components[this.components.length - 1] = last + n;
    } else {
      this.components.push(n);
    }
    return this;
  }

  delete(n: number): this {
    if (n <= 0) return this;
    this.baseLength += n;
    const last = this.components[this.components.length - 1];
    if (typeof last === "number" && last < 0) {
      this.components[this.components.length - 1] = last - n;
    } else {
      this.components.push(-n);
    }
    return this;
  }

  insert(str: string): this {
    if (!str) return this;
    this.targetLength += str.length;
    const len = this.components.length;
    const last = this.components[len - 1];
    if (typeof last === "string") {
      this.components[len - 1] = last + str;
    } else if (typeof last === "number" && last < 0) {
      const prev = this.components[len - 2];
      if (typeof prev === "string") {
        this.components[len - 2] = prev + str;
      } else {
        this.components.pop();
        this.components.push(str, last);
      }
    } else {
      this.components.push(str);
    }
    return this;
  }

  isNoop(): boolean {
    return this.components.every((c) => typeof c === "number" && c > 0);
  }

  apply(doc: string): string {
    if (doc.length !== this.baseLength) {
      throw new Error(
        `OT apply mismatch: doc.length=${doc.length} != baseLength=${this.baseLength}`
      );
    }
    const out: string[] = [];
    let idx = 0;
    for (const c of this.components) {
      if (typeof c === "number") {
        if (c > 0) {
          out.push(doc.slice(idx, idx + c));
          idx += c;
        } else {
          idx += -c;
        }
      } else {
        out.push(c);
      }
    }
    return out.join("");
  }

  toSplices(): TextSplice[] {
    const splices: TextSplice[] = [];
    let pos = 0;
    let i = 0;
    while (i < this.components.length) {
      const c = this.components[i];
      if (typeof c === "number" && c > 0) {
        pos += c;
        i += 1;
      } else if (typeof c === "string") {
        const next = this.components[i + 1];
        let delCount = 0;
        if (typeof next === "number" && next < 0) {
          delCount = -next;
          i += 2;
        } else {
          i += 1;
        }
        splices.push({ pos, delete_count: delCount, insert_text: c });
        pos += c.length;
      } else if (typeof c === "number" && c < 0) {
        splices.push({ pos, delete_count: -c, insert_text: "" });
        i += 1;
      } else {
        i += 1;
      }
    }
    return splices;
  }

  toBaseChanges(): Array<{ from: number; to: number; insert: string }> {
    const changes: Array<{ from: number; to: number; insert: string }> = [];
    let basePos = 0;
    let i = 0;
    while (i < this.components.length) {
      const c = this.components[i];
      if (typeof c === "number" && c > 0) {
        basePos += c;
        i += 1;
      } else if (typeof c === "string") {
        const next = this.components[i + 1];
        let delCount = 0;
        if (typeof next === "number" && next < 0) {
          delCount = -next;
          i += 2;
        } else {
          i += 1;
        }
        changes.push({ from: basePos, to: basePos + delCount, insert: c });
        basePos += delCount;
      } else if (typeof c === "number" && c < 0) {
        const delCount = -c;
        changes.push({ from: basePos, to: basePos + delCount, insert: "" });
        basePos += delCount;
        i += 1;
      } else {
        i += 1;
      }
    }
    return changes;
  }
}

function isRetain(c: OTComponent | undefined): c is number {
  return typeof c === "number" && c > 0;
}
function isDelete(c: OTComponent | undefined): c is number {
  return typeof c === "number" && c < 0;
}
function isInsert(c: OTComponent | undefined): c is string {
  return typeof c === "string" && c.length > 0;
}

export function composeOT(opA: OTOp, opB: OTOp): OTOp {
  if (opA.targetLength !== opB.baseLength) {
    throw new Error(
      `Compose mismatch: opA.targetLength=${opA.targetLength} != opB.baseLength=${opB.baseLength}`
    );
  }
  const res = new OTOp();
  const a = [...opA.components];
  const b = [...opB.components];
  let ia = 0;
  let ib = 0;
  let ca: OTComponent | undefined = a[0];
  let cb: OTComponent | undefined = b[0];
  const nextA = () => (ca = a[++ia]);
  const nextB = () => (cb = b[++ib]);

  while (ca !== undefined || cb !== undefined) {
    if (isDelete(ca)) {
      res.delete(-ca);
      nextA();
      continue;
    }
    if (isInsert(cb)) {
      res.insert(cb);
      nextB();
      continue;
    }
    if (ca === undefined || cb === undefined) {
      throw new Error("OT compose unexpected end of components");
    }
    if (isRetain(ca) && isRetain(cb)) {
      const minLen = Math.min(ca, cb);
      res.retain(minLen);
      if (ca > minLen) ca = ca - minLen;
      else nextA();
      if (cb > minLen) cb = cb - minLen;
      else nextB();
    } else if (isInsert(ca) && isDelete(cb)) {
      const minLen = Math.min(ca.length, -cb);
      if (ca.length > minLen) ca = ca.slice(minLen);
      else nextA();
      if (-cb > minLen) cb = -(-cb - minLen);
      else nextB();
    } else if (isInsert(ca) && isRetain(cb)) {
      const minLen = Math.min(ca.length, cb);
      res.insert(ca.slice(0, minLen));
      if (ca.length > minLen) ca = ca.slice(minLen);
      else nextA();
      if (cb > minLen) cb = cb - minLen;
      else nextB();
    } else if (isRetain(ca) && isDelete(cb)) {
      const minLen = Math.min(ca, -cb);
      res.delete(minLen);
      if (ca > minLen) ca = ca - minLen;
      else nextA();
      if (-cb > minLen) cb = -(-cb - minLen);
      else nextB();
    } else {
      throw new Error("Invalid OT compose state");
    }
  }
  return res;
}

export function transformOT(
  opA: OTOp,
  opB: OTOp,
  leftWins = true
): [OTOp, OTOp] {
  if (opA.baseLength !== opB.baseLength) {
    throw new Error(
      `Transform mismatch: ${opA.baseLength} != ${opB.baseLength}`
    );
  }
  const aPrime = new OTOp();
  const bPrime = new OTOp();
  const a = [...opA.components];
  const b = [...opB.components];
  let ia = 0;
  let ib = 0;
  let ca: OTComponent | undefined = a[0];
  let cb: OTComponent | undefined = b[0];
  const nextA = () => (ca = a[++ia]);
  const nextB = () => (cb = b[++ib]);

  while (ca !== undefined || cb !== undefined) {
    if (isInsert(ca) && (!isInsert(cb) || leftWins)) {
      aPrime.insert(ca);
      bPrime.retain(ca.length);
      nextA();
      continue;
    }
    if (isInsert(cb)) {
      aPrime.retain(cb.length);
      bPrime.insert(cb);
      nextB();
      continue;
    }
    if (ca === undefined || cb === undefined) {
      throw new Error("OT transform unexpected end");
    }
    const lenA = Math.abs(ca as number);
    const lenB = Math.abs(cb as number);
    const minLen = Math.min(lenA, lenB);

    if (isRetain(ca) && isRetain(cb)) {
      aPrime.retain(minLen);
      bPrime.retain(minLen);
    } else if (isDelete(ca) && isRetain(cb)) {
      aPrime.delete(minLen);
    } else if (isRetain(ca) && isDelete(cb)) {
      bPrime.delete(minLen);
    }

    if (lenA > minLen) ca = isRetain(ca) ? lenA - minLen : -(lenA - minLen);
    else nextA();

    if (lenB > minLen) cb = isRetain(cb) ? lenB - minLen : -(lenB - minLen);
    else nextB();
  }

  return [aPrime, bPrime];
}

export interface PendingDispatch {
  opId: string;
  baseRev: number;
  splices: TextSplice[];
}

export class OTClientState {
  revision = 0;
  inFlight: { opId: string; op: OTOp } | null = null;
  buffer: OTOp | null = null;
  private counter = 0;
  private clientId: string;

  constructor(clientId: string, initialRev = 0) {
    this.clientId = clientId;
    this.revision = initialRev;
  }

  reset(rev: number): void {
    this.revision = rev;
    this.inFlight = null;
    this.buffer = null;
  }

  applyLocal(op: OTOp): PendingDispatch | null {
    if (op.isNoop()) return null;
    if (!this.inFlight) {
      const opId = `${this.clientId}:${++this.counter}`;
      this.inFlight = { opId, op };
      return {
        opId,
        baseRev: this.revision,
        splices: op.toSplices(),
      };
    }
    this.buffer = this.buffer ? composeOT(this.buffer, op) : op;
    return null;
  }

  serverAck(rev: number): PendingDispatch | null {
    this.revision = rev;
    if (this.buffer && !this.buffer.isNoop()) {
      const opId = `${this.clientId}:${++this.counter}`;
      const nextOp = this.buffer;
      this.inFlight = { opId, op: nextOp };
      this.buffer = null;
      return {
        opId,
        baseRev: this.revision,
        splices: nextOp.toSplices(),
      };
    }
    this.inFlight = null;
    this.buffer = null;
    return null;
  }

  applyRemote(remoteOp: OTOp, newRev: number): OTOp {
    this.revision = newRev;
    if (!this.inFlight) {
      return remoteOp;
    }
    const [inFlightPrime, remotePrime1] = transformOT(
      this.inFlight.op,
      remoteOp,
      false
    );
    this.inFlight = { opId: this.inFlight.opId, op: inFlightPrime };

    if (!this.buffer) {
      return remotePrime1;
    }
    const [bufferPrime, remotePrime2] = transformOT(
      this.buffer,
      remotePrime1,
      false
    );
    this.buffer = bufferPrime;
    return remotePrime2;
  }
}
