import React from "react";
import { Activity, X } from "lucide-react";
import type { SyncEventLog } from "../types";

interface SyncInspectorProps {
  open: boolean;
  onClose: () => void;
  instanceId: string;
  pubsubBackend: string;
  docRev: number;
  lamportClock: number;
  elementCount: number;
  otPendingState: string;
  logs: SyncEventLog[];
}

export const SyncInspector: React.FC<SyncInspectorProps> = ({
  open,
  onClose,
  instanceId,
  pubsubBackend,
  docRev,
  lamportClock,
  elementCount,
  otPendingState,
  logs,
}) => {
  if (!open) return null;

  return (
    <aside className="inspector-drawer">
      <div className="inspector-header">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <Activity size={15} color="#38bdf8" />
          <span>Sync & Concurrency Inspector</span>
        </div>
        <button className="tool-btn" onClick={onClose} title="Close Inspector">
          <X size={15} />
        </button>
      </div>

      <div className="inspector-metrics">
        <div className="metric-card">
          <div className="metric-label">Server Instance</div>
          <div className="metric-value" style={{ fontSize: 12 }}>
            {instanceId || "connecting..."}
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-label">Pub/Sub Bus</div>
          <div className="metric-value" style={{ color: "#34d399" }}>
            {pubsubBackend || "—"}
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-label">OT Doc Rev</div>
          <div className="metric-value">
            v{docRev}{" "}
            <span style={{ fontSize: 11, color: "#94a3b8" }}>({otPendingState})</span>
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-label">Lamport / Shapes</div>
          <div className="metric-value">
            L={lamportClock} · {elementCount} el
          </div>
        </div>
      </div>

      <div
        style={{
          padding: "8px 12px 4px",
          fontSize: 11,
          fontWeight: 600,
          color: "#94a3b8",
          textTransform: "uppercase",
          letterSpacing: "0.05em",
        }}
      >
        Live Event Stream
      </div>

      <div className="inspector-logs">
        {logs.length === 0 ? (
          <div style={{ fontSize: 12, color: "#64748b", padding: 8 }}>
            Edit code or draw on the canvas to observe OT transforms, CRDT merges, and
            Redis Pub/Sub broadcasts.
          </div>
        ) : (
          logs.map((item) => (
            <div key={item.id} className="log-item">
              <div className="log-top">
                <span className={`log-tag tag-${item.kind}`}>{item.kind}</span>
                <span style={{ fontSize: 10, color: "#64748b" }}>{item.timestamp}</span>
              </div>
              <div style={{ color: "#e2e8f0", fontWeight: 500 }}>{item.summary}</div>
              {item.detail && (
                <div
                  style={{
                    color: "#94a3b8",
                    fontSize: 11,
                    marginTop: 2,
                    fontFamily: "ui-monospace, monospace",
                    wordBreak: "break-word",
                  }}
                >
                  {item.detail}
                </div>
              )}
            </div>
          ))
        )}
      </div>
    </aside>
  );
};
