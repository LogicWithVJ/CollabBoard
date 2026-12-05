import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  Code2,
  Columns2,
  Copy,
  ExternalLink,
  PenTool,
  Share2,
} from "lucide-react";
import { CodeEditorPane, type CodeEditorHandle } from "./components/CodeEditorPane";
import { LobbyModal } from "./components/LobbyModal";
import { WhiteboardCanvas } from "./components/WhiteboardCanvas";
import { OTOp, OTClientState } from "./sync/otClient";
import type {
  BoardTool,
  CursorState,
  PdfAttachment,
  ViewMode,
  WhiteboardElement,
} from "./types";

const RANDOM_NAMES = ["Alex", "Maya", "Sam", "Clara", "Noah", "Riya"];
const RANDOM_COLORS = ["#7c3aed", "#2563eb", "#0d9488", "#ec4899", "#f59e0b"];

function generateClientId(): string {
  return `cli-${Math.random().toString(36).slice(2, 9)}`;
}

export default function App() {
  const params = useMemo(() => new URLSearchParams(window.location.search), []);
  const initialRoomParam = params.get("room") || "";
  const initialNameParam =
    params.get("name") ||
    RANDOM_NAMES[Math.floor(Math.random() * RANDOM_NAMES.length)];
  const backendOverride = params.get("backend") || "";

  const [session, setSession] = useState<{
    roomId: string;
    userName: string;
    color: string;
  } | null>(() =>
    initialRoomParam
      ? {
          roomId: initialRoomParam,
          userName: initialNameParam,
          color:
            params.get("color") ||
            RANDOM_COLORS[Math.floor(Math.random() * RANDOM_COLORS.length)],
        }
      : null
  );

  const clientIdRef = useRef<string>(generateClientId());
  const wsRef = useRef<WebSocket | null>(null);
  const editorRef = useRef<CodeEditorHandle | null>(null);
  const otClientRef = useRef<OTClientState>(new OTClientState(clientIdRef.current));
  const lamportRef = useRef<number>(0);

  const [viewMode, setViewMode] = useState<ViewMode>("board");
  const [shareOpen, setShareOpen] = useState<boolean>(false);
  const [connStatus, setConnStatus] = useState<
    "disconnected" | "connecting" | "connected"
  >("disconnected");
  const [language, setLanguage] = useState<string>("python");
  const [initialDocText, setInitialDocText] = useState<string>("");
  const [elements, setElements] = useState<Record<string, WhiteboardElement>>({});
  const [pdf, setPdf] = useState<PdfAttachment | null>(null);
  const [participants, setParticipants] = useState<Record<string, CursorState>>({});
  const [copied, setCopied] = useState<boolean>(false);

  const apiBase = useMemo(() => {
    if (!backendOverride) return "";
    return backendOverride.replace(/^ws(s?):/, "http$1:");
  }, [backendOverride]);

  const nextLamport = useCallback((): number => {
    lamportRef.current += 1;
    return lamportRef.current;
  }, []);

  const syncLamport = useCallback((remoteTs: number) => {
    if (remoteTs > lamportRef.current) {
      lamportRef.current = remoteTs;
    }
  }, []);

  const sendWs = useCallback((msg: Record<string, unknown>) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(msg));
    }
  }, []);

  useEffect(() => {
    if (!session) return;

    let cancelled = false;
    let reconnectTimer: number | undefined;
    let pingTimer: number | undefined;

    const connect = () => {
      if (cancelled) return;
      setConnStatus("connecting");
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const base =
        backendOverride ||
        import.meta.env.VITE_WS_BASE ||
        `${proto}//${window.location.host}`;
      const qs = new URLSearchParams({
        client_id: clientIdRef.current,
        user_name: session.userName,
        color: session.color,
      });
      const url = `${base}/ws/${encodeURIComponent(session.roomId)}?${qs.toString()}`;
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => {
        if (cancelled) return;
        setConnStatus("connected");
        pingTimer = window.setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "ping", ts: Date.now() }));
          }
        }, 15000);
      };

      ws.onmessage = (evt) => {
        const msg = JSON.parse(evt.data);
        switch (msg.type) {
          case "init_snapshot": {
            setLanguage(msg.language || "python");
            setInitialDocText(msg.doc_text || "");
            syncLamport(msg.lamport_clock || 0);
            otClientRef.current.reset(msg.doc_rev || 0);
            editorRef.current?.resetDocument(msg.doc_text || "");
            setElements(msg.elements || {});
            setPdf(msg.pdf || null);
            const pMap: Record<string, CursorState> = {};
            for (const p of msg.participants || []) {
              pMap[p.client_id] = p;
            }
            setParticipants(pMap);
            break;
          }

          case "doc_ack": {
            syncLamport(msg.lamport_ts || 0);
            const nextPending = otClientRef.current.serverAck(msg.rev);
            if (nextPending) {
              sendWs({
                type: "doc_op",
                op_id: nextPending.opId,
                base_rev: nextPending.baseRev,
                client_lamport: nextLamport(),
                splices: nextPending.splices,
              });
            }
            break;
          }

          case "doc_op": {
            syncLamport(msg.lamport_ts || 0);
            const remoteOp = OTOp.fromComponents(msg.components || []);
            const transformedForView = otClientRef.current.applyRemote(
              remoteOp,
              msg.rev
            );
            editorRef.current?.applyRemoteOp(transformedForView);
            break;
          }

          case "doc_resync": {
            syncLamport(msg.lamport_clock || 0);
            otClientRef.current.reset(msg.doc_rev || 0);
            editorRef.current?.resetDocument(msg.doc_text || "");
            break;
          }

          case "board_sync_elements": {
            syncLamport(msg.lamport_clock || 0);
            const incomingList: WhiteboardElement[] = msg.elements || [];
            setElements((prev) => {
              const next = { ...prev };
              for (const el of incomingList) {
                const cur = next[el.id];
                if (
                  !cur ||
                  el.lamport_ts > cur.lamport_ts ||
                  (el.lamport_ts === cur.lamport_ts && el.updated_by >= cur.updated_by)
                ) {
                  if (el.deleted) {
                    delete next[el.id];
                  } else {
                    next[el.id] = el;
                  }
                }
              }
              return next;
            });
            break;
          }

          case "cursor_update": {
            const c: CursorState | undefined = msg.cursor;
            if (!c) return;
            setParticipants((prev) => ({ ...prev, [c.client_id]: c }));
            break;
          }

          case "user_joined": {
            const p: CursorState | undefined = msg.participant;
            if (!p) return;
            setParticipants((prev) => ({ ...prev, [p.client_id]: p }));
            break;
          }

          case "user_left": {
            const cid = String(msg.client_id || "");
            setParticipants((prev) => {
              const copy = { ...prev };
              delete copy[cid];
              return copy;
            });
            break;
          }

          case "language_change": {
            if (msg.language) setLanguage(msg.language);
            break;
          }

          case "pdf_loaded": {
            if (msg.pdf) setPdf(msg.pdf);
            break;
          }

          case "pdf_cleared": {
            setPdf(null);
            break;
          }
        }
      };

      ws.onclose = () => {
        if (pingTimer) window.clearInterval(pingTimer);
        if (!cancelled) {
          setConnStatus("disconnected");
          reconnectTimer = window.setTimeout(connect, 1800);
        }
      };
    };

    connect();

    return () => {
      cancelled = true;
      if (pingTimer) window.clearInterval(pingTimer);
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      wsRef.current?.close();
    };
  }, [session, backendOverride, sendWs, syncLamport, nextLamport]);

  const handleLocalDocOp = useCallback(
    (op: OTOp) => {
      const dispatch = otClientRef.current.applyLocal(op);
      if (dispatch) {
        sendWs({
          type: "doc_op",
          op_id: dispatch.opId,
          base_rev: dispatch.baseRev,
          client_lamport: nextLamport(),
          splices: dispatch.splices,
        });
      }
    },
    [nextLamport, sendWs]
  );

  const handleBoardUpsert = useCallback(
    (el: WhiteboardElement, isInterim = false) => {
      setElements((prev) => ({ ...prev, [el.id]: el }));
      sendWs({ type: "board_upsert", element: el, interim: isInterim });
    },
    [sendWs]
  );

  const handleBoardDelete = useCallback(
    (elementId: string) => {
      setElements((prev) => {
        const copy = { ...prev };
        delete copy[elementId];
        return copy;
      });
      sendWs({
        type: "board_delete",
        element_id: elementId,
        lamport_ts: nextLamport(),
      });
    },
    [nextLamport, sendWs]
  );

  const handleBoardClear = useCallback(() => {
    setElements({});
    sendWs({ type: "board_clear", lamport_ts: nextLamport() });
  }, [nextLamport, sendWs]);

  const handleBoardCursorMove = useCallback(
    (x: number, y: number, tool: BoardTool) => {
      sendWs({
        type: "cursor_move",
        board_x: Math.round(x),
        board_y: Math.round(y),
        active_tool: tool,
        active_view: viewMode,
      });
    },
    [sendWs, viewMode]
  );

  const handleCodeCaretMove = useCallback(
    (pos: number, selEnd: number) => {
      sendWs({
        type: "cursor_move",
        code_pos: pos,
        code_selection_end: selEnd,
        active_view: viewMode,
      });
    },
    [sendWs, viewMode]
  );

  const handleLanguageChange = useCallback(
    (nextLang: string) => {
      setLanguage(nextLang);
      sendWs({ type: "language_change", language: nextLang });
    },
    [sendWs]
  );

  const handleUploadPdf = useCallback(
    async (file: File) => {
      if (!session) return;
      const form = new FormData();
      form.append("file", file);
      const res = await fetch(
        `${apiBase}/api/rooms/${encodeURIComponent(
          session.roomId
        )}/pdf?uploaded_by=${encodeURIComponent(session.userName)}`,
        { method: "POST", body: form }
      );
      if (res.ok) {
        const saved: PdfAttachment = await res.json();
        setPdf(saved);
      }
    },
    [apiBase, session]
  );

  const handleClearPdf = useCallback(async () => {
    if (!session) return;
    setPdf(null);
    await fetch(`${apiBase}/api/rooms/${encodeURIComponent(session.roomId)}/pdf`, {
      method: "DELETE",
    });
  }, [apiBase, session]);

  const copyInviteLink = () => {
    if (!session) return;
    const url = new URL(window.location.href);
    url.searchParams.set("room", session.roomId);
    url.searchParams.delete("name");
    navigator.clipboard.writeText(url.toString());
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  const openSecondCollaboratorTab = () => {
    if (!session) return;
    const url = new URL(window.location.href);
    url.searchParams.set("room", session.roomId);
    url.searchParams.set(
      "name",
      RANDOM_NAMES[Math.floor(Math.random() * RANDOM_NAMES.length)]
    );
    window.open(url.toString(), "_blank");
  };

  if (!session) {
    return (
      <LobbyModal
        defaultRoom="design-sprint"
        defaultName={initialNameParam}
        onJoin={(roomId, userName, color) => {
          const url = new URL(window.location.href);
          url.searchParams.set("room", roomId);
          window.history.replaceState({}, "", url.toString());
          setSession({ roomId, userName, color });
        }}
      />
    );
  }

  const participantList = Object.values(participants);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-group">
          <div className="brand">
            <div className="brand-badge">CB</div>
            <span>CollabBoard</span>
          </div>

          <button
            className="board-title-btn"
            title="Switch board"
            onClick={() => {
              wsRef.current?.close();
              setSession(null);
            }}
          >
            <span>{session.roomId}</span>
            <ChevronDown size={14} color="#64748b" />
          </button>
        </div>

        <div className="segmented">
          <button
            className={viewMode === "board" ? "active" : ""}
            onClick={() => setViewMode("board")}
          >
            <PenTool size={14} /> Whiteboard
          </button>
          <button
            className={viewMode === "split" ? "active" : ""}
            onClick={() => setViewMode("split")}
          >
            <Columns2 size={14} /> Split
          </button>
          <button
            className={viewMode === "code" ? "active" : ""}
            onClick={() => setViewMode("code")}
          >
            <Code2 size={14} /> Code
          </button>
        </div>

        <div className="topbar-group">
          <div className="avatars" title={`${participantList.length} online`}>
            {participantList.slice(0, 5).map((p) => (
              <div
                key={p.client_id}
                className="avatar-dot"
                style={{ backgroundColor: p.color }}
                title={p.user_name}
              >
                {p.user_name.slice(0, 2).toUpperCase()}
              </div>
            ))}
          </div>

          <div className="live-badge">
            <span
              className="status-dot"
              style={{
                backgroundColor:
                  connStatus === "connected"
                    ? "#10b981"
                    : connStatus === "connecting"
                    ? "#f59e0b"
                    : "#ef4444",
              }}
            />
            <span>
              {connStatus === "connected"
                ? `${participantList.length} online`
                : connStatus}
            </span>
          </div>

          <button className="btn-share" onClick={() => setShareOpen((o) => !o)}>
            <Share2 size={14} />
            Share
          </button>
        </div>
      </header>

      {shareOpen && (
        <div className="share-popover">
          <div style={{ fontWeight: 600, fontSize: 13.5, color: "#0f172a" }}>
            Share this board
          </div>
          <div style={{ fontSize: 12, color: "#64748b" }}>
            Anyone with this link can draw and edit live with you.
          </div>
          <button className="btn-outline" onClick={copyInviteLink}>
            {copied ? <Check size={14} color="#10b981" /> : <Copy size={14} />}
            {copied ? "Link copied!" : "Copy invite link"}
          </button>
          <button className="btn-outline" onClick={openSecondCollaboratorTab}>
            <ExternalLink size={14} />
            Open in another window
          </button>
        </div>
      )}

      <main className="workspace-main">
        <div className={viewMode === "split" ? "pane-split" : "pane-single"}>
          <div
            style={{
              display: viewMode === "code" ? "none" : "flex",
              flex: 1,
              minWidth: 0,
              minHeight: 0,
            }}
          >
            <WhiteboardCanvas
              elements={elements}
              cursors={participantList}
              myClientId={clientIdRef.current}
              myLamport={nextLamport}
              pdf={pdf}
              apiBase={apiBase}
              onUploadPdf={handleUploadPdf}
              onClearPdf={handleClearPdf}
              onUpsertElement={handleBoardUpsert}
              onDeleteElement={handleBoardDelete}
              onClearBoard={handleBoardClear}
              onCursorMove={handleBoardCursorMove}
            />
          </div>

          <div
            style={{
              display: viewMode === "board" ? "none" : "flex",
              flex: 1,
              minWidth: 0,
              minHeight: 0,
            }}
          >
            <CodeEditorPane
              ref={editorRef}
              initialText={initialDocText}
              language={language}
              cursors={participantList}
              myClientId={clientIdRef.current}
              onLocalOp={handleLocalDocOp}
              onCaretMove={handleCodeCaretMove}
              onLanguageChange={handleLanguageChange}
            />
          </div>
        </div>
      </main>
    </div>
  );
}
