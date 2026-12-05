import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowUpRight,
  Circle,
  Download,
  Eraser,
  FileDown,
  FileUp,
  Minus,
  MousePointer2,
  Pen,
  Square,
  StickyNote,
  Trash2,
  Type,
  Undo2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import type {
  BoardTool,
  CursorState,
  PdfAttachment,
  Point,
  WhiteboardElement,
} from "../types";
import {
  exportEditedPdf,
  renderPdfPages,
  type RenderedPdfPage,
} from "../utils/pdfHelper";

interface WhiteboardCanvasProps {
  elements: Record<string, WhiteboardElement>;
  cursors: CursorState[];
  myClientId: string;
  myLamport: () => number;
  pdf: PdfAttachment | null;
  apiBase: string;
  onUploadPdf: (file: File) => Promise<void>;
  onClearPdf: () => void;
  onUpsertElement: (el: WhiteboardElement, isInterim?: boolean) => void;
  onDeleteElement: (elementId: string) => void;
  onClearBoard: () => void;
  onCursorMove: (x: number, y: number, tool: BoardTool) => void;
}

const PALETTE = [
  "#111827",
  "#7c3aed",
  "#2563eb",
  "#0d9488",
  "#ec4899",
  "#f59e0b",
  "#ef4444",
];

function uid(): string {
  return `el-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}

function drawArrowHead(
  ctx: CanvasRenderingContext2D,
  from: Point,
  to: Point,
  size: number
): void {
  const angle = Math.atan2(to.y - from.y, to.x - from.x);
  ctx.beginPath();
  ctx.moveTo(to.x, to.y);
  ctx.lineTo(
    to.x - size * Math.cos(angle - Math.PI / 6),
    to.y - size * Math.sin(angle - Math.PI / 6)
  );
  ctx.moveTo(to.x, to.y);
  ctx.lineTo(
    to.x - size * Math.cos(angle + Math.PI / 6),
    to.y - size * Math.sin(angle + Math.PI / 6)
  );
  ctx.stroke();
}

function hitTest(el: WhiteboardElement, wx: number, wy: number): boolean {
  const pad = 10;
  if (el.kind === "pen" || el.kind === "line" || el.kind === "arrow") {
    for (const p of el.points) {
      if (Math.hypot(p.x - wx, p.y - wy) <= Math.max(12, el.stroke_width * 2)) {
        return true;
      }
    }
    if (el.points.length >= 2) {
      const a = el.points[0];
      const b = el.points[el.points.length - 1];
      const minX = Math.min(a.x, b.x) - pad;
      const maxX = Math.max(a.x, b.x) + pad;
      const minY = Math.min(a.y, b.y) - pad;
      const maxY = Math.max(a.y, b.y) + pad;
      if (wx >= minX && wx <= maxX && wy >= minY && wy <= maxY) {
        const len2 = (b.x - a.x) ** 2 + (b.y - a.y) ** 2;
        if (len2 === 0) return false;
        const t = Math.max(
          0,
          Math.min(1, ((wx - a.x) * (b.x - a.x) + (wy - a.y) * (b.y - a.y)) / len2)
        );
        const px = a.x + t * (b.x - a.x);
        const py = a.y + t * (b.y - a.y);
        return Math.hypot(wx - px, wy - py) <= 12;
      }
    }
    return false;
  }
  const minX = Math.min(el.x, el.x + el.width) - pad;
  const maxX = Math.max(el.x, el.x + el.width) + pad;
  const minY = Math.min(el.y, el.y + el.height) - pad;
  const maxY = Math.max(el.y, el.y + el.height) + pad;
  return wx >= minX && wx <= maxX && wy >= minY && wy <= maxY;
}

export const WhiteboardCanvas: React.FC<WhiteboardCanvasProps> = ({
  elements,
  cursors,
  myClientId,
  myLamport,
  pdf,
  apiBase,
  onUploadPdf,
  onClearPdf,
  onUpsertElement,
  onDeleteElement,
  onClearBoard,
  onCursorMove,
}) => {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [tool, setTool] = useState<BoardTool>("pen");
  const [strokeColor, setStrokeColor] = useState<string>(PALETTE[0]);
  const [strokeWidth, setStrokeWidth] = useState<number>(3);
  const [whiteFill, setWhiteFill] = useState<boolean>(false);
  const [zoom, setZoom] = useState<number>(1);
  const [pan, setPan] = useState<Point>({ x: 0, y: 0 });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draftEl, setDraftEl] = useState<WhiteboardElement | null>(null);
  const [undoStack, setUndoStack] = useState<string[]>([]);
  const [pdfPages, setPdfPages] = useState<RenderedPdfPage[]>([]);
  const [pdfBusy, setPdfBusy] = useState<boolean>(false);
  const [editingNote, setEditingNote] = useState<{
    el: WhiteboardElement;
    text: string;
  } | null>(null);

  const dragRef = useRef<{
    mode: "draw" | "move" | "pan" | null;
    startWorld: Point;
    startScreen: Point;
    startPan: Point;
    origEl?: WhiteboardElement;
  }>({
    mode: null,
    startWorld: { x: 0, y: 0 },
    startScreen: { x: 0, y: 0 },
    startPan: { x: 0, y: 0 },
  });

  const lastCursorSentRef = useRef<number>(0);
  const lastInterimSentRef = useRef<number>(0);

  const screenToWorld = useCallback(
    (clientX: number, clientY: number): Point => {
      const rect = canvasRef.current?.getBoundingClientRect();
      if (!rect) return { x: 0, y: 0 };
      return {
        x: (clientX - rect.left - pan.x) / zoom,
        y: (clientY - rect.top - pan.y) / zoom,
      };
    },
    [pan, zoom]
  );

  useEffect(() => {
    let cancelled = false;
    if (!pdf) {
      setPdfPages([]);
      return;
    }
    setPdfBusy(true);
    const fullUrl = pdf.url.startsWith("http") ? pdf.url : `${apiBase}${pdf.url}`;
    renderPdfPages(fullUrl)
      .then((pages) => {
        if (!cancelled) {
          setPdfPages(pages);
          setPan({ x: 0, y: 0 });
          setZoom(1);
        }
      })
      .catch((err) => console.error("Failed to render PDF:", err))
      .finally(() => {
        if (!cancelled) setPdfBusy(false);
      });
    return () => {
      cancelled = true;
    };
  }, [pdf, apiBase]);

  const renderCanvas = useCallback(() => {
    const canvas = canvasRef.current;
    const stage = stageRef.current;
    if (!canvas || !stage) return;
    const dpr = window.devicePixelRatio || 1;
    const width = stage.clientWidth;
    const height = stage.clientHeight;
    if (
      canvas.width !== Math.floor(width * dpr) ||
      canvas.height !== Math.floor(height * dpr)
    ) {
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
    }

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.fillStyle = pdfPages.length > 0 ? "#eef1f6" : "#ffffff";
    ctx.fillRect(0, 0, width, height);

    const gridGap = 28 * zoom;
    const offsetX = ((pan.x % gridGap) + gridGap) % gridGap;
    const offsetY = ((pan.y % gridGap) + gridGap) % gridGap;
    ctx.fillStyle = "rgba(15, 23, 42, 0.1)";
    for (let x = offsetX; x < width; x += gridGap) {
      for (let y = offsetY; y < height; y += gridGap) {
        ctx.fillRect(x, y, 1.4, 1.4);
      }
    }

    ctx.translate(pan.x, pan.y);
    ctx.scale(zoom, zoom);

    // Draw uploaded PDF pages as crisp Canva-style sheets
    for (const page of pdfPages) {
      ctx.save();
      ctx.shadowColor = "rgba(15, 23, 42, 0.14)";
      ctx.shadowBlur = 18;
      ctx.shadowOffsetY = 4;
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(page.x, page.y, page.width, page.height);
      ctx.shadowBlur = 0;
      ctx.shadowOffsetY = 0;
      ctx.drawImage(page.canvas, page.x, page.y, page.width, page.height);
      ctx.strokeStyle = "#cbd5e1";
      ctx.lineWidth = 1 / zoom;
      ctx.strokeRect(page.x, page.y, page.width, page.height);
      ctx.restore();
    }

    const allToDraw = Object.values(elements).filter((e) => !e.deleted);
    if (draftEl) {
      const idx = allToDraw.findIndex((e) => e.id === draftEl.id);
      if (idx >= 0) allToDraw[idx] = draftEl;
      else allToDraw.push(draftEl);
    }
    allToDraw.sort((a, b) => a.lamport_ts - b.lamport_ts);

    for (const el of allToDraw) {
      ctx.save();
      ctx.strokeStyle = el.stroke;
      ctx.lineWidth = el.stroke_width;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";

      if (el.kind === "pen" && el.points.length > 0) {
        ctx.beginPath();
        ctx.moveTo(el.points[0].x, el.points[0].y);
        for (let i = 1; i < el.points.length; i++) {
          ctx.lineTo(el.points[i].x, el.points[i].y);
        }
        ctx.stroke();
      } else if ((el.kind === "line" || el.kind === "arrow") && el.points.length >= 2) {
        const a = el.points[0];
        const b = el.points[el.points.length - 1];
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
        if (el.kind === "arrow") {
          drawArrowHead(ctx, a, b, Math.max(10, el.stroke_width * 4));
        }
      } else if (el.kind === "rect") {
        if (el.fill && el.fill !== "transparent") {
          ctx.fillStyle = el.fill;
          ctx.fillRect(el.x, el.y, el.width, el.height);
        }
        ctx.strokeRect(el.x, el.y, el.width, el.height);
      } else if (el.kind === "ellipse") {
        const cx = el.x + el.width / 2;
        const cy = el.y + el.height / 2;
        ctx.beginPath();
        ctx.ellipse(
          cx,
          cy,
          Math.abs(el.width / 2),
          Math.abs(el.height / 2),
          0,
          0,
          Math.PI * 2
        );
        if (el.fill && el.fill !== "transparent") {
          ctx.fillStyle = el.fill;
          ctx.fill();
        }
        ctx.stroke();
      } else if (el.kind === "sticky") {
        const w = el.width || 180;
        const h = el.height || 120;
        ctx.fillStyle = el.fill !== "transparent" ? el.fill : "#fef08a";
        ctx.shadowColor = "rgba(15, 23, 42, 0.14)";
        ctx.shadowBlur = 14;
        ctx.shadowOffsetY = 4;
        ctx.beginPath();
        ctx.roundRect(el.x, el.y, w, h, 10);
        ctx.fill();
        ctx.shadowBlur = 0;
        ctx.shadowOffsetY = 0;
        ctx.strokeStyle = "rgba(15, 23, 42, 0.12)";
        ctx.lineWidth = 1;
        ctx.stroke();

        ctx.fillStyle = "#1e293b";
        ctx.font = `500 ${el.font_size || 14}px Inter, sans-serif`;
        const lines = (el.text || "Double-click to edit").split("\n");
        lines.forEach((line, i) => {
          ctx.fillText(line, el.x + 14, el.y + 26 + i * 20, w - 28);
        });
      } else if (el.kind === "text") {
        ctx.fillStyle = el.stroke;
        ctx.font = `600 ${el.font_size || 18}px Inter, sans-serif`;
        const lines = (el.text || "Double-click to edit").split("\n");
        lines.forEach((line, i) => {
          ctx.fillText(line, el.x, el.y + 20 + i * 24);
        });
      }

      if (el.id === selectedId) {
        ctx.strokeStyle = "#7c3aed";
        ctx.lineWidth = 1.5 / zoom;
        ctx.setLineDash([5 / zoom, 4 / zoom]);
        const bx =
          el.points.length > 0
            ? Math.min(...el.points.map((p) => p.x)) - 6
            : Math.min(el.x, el.x + el.width) - 6;
        const by =
          el.points.length > 0
            ? Math.min(...el.points.map((p) => p.y)) - 6
            : Math.min(el.y, el.y + el.height) - 6;
        const bw =
          el.points.length > 0
            ? Math.max(...el.points.map((p) => p.x)) - bx + 6
            : Math.abs(el.width) + 12;
        const bh =
          el.points.length > 0
            ? Math.max(...el.points.map((p) => p.y)) - by + 6
            : Math.abs(el.height) + 12;
        ctx.strokeRect(bx, by, bw, bh);
      }

      ctx.restore();
    }

    ctx.restore();
  }, [elements, draftEl, pan, zoom, selectedId, pdfPages]);

  useEffect(() => {
    renderCanvas();
  }, [renderCanvas]);

  useEffect(() => {
    const obs = new ResizeObserver(() => renderCanvas());
    if (stageRef.current) obs.observe(stageRef.current);
    return () => obs.disconnect();
  }, [renderCanvas]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (editingNote) return;
      if ((e.key === "Delete" || e.key === "Backspace") && selectedId) {
        if (
          document.activeElement?.tagName === "INPUT" ||
          document.activeElement?.tagName === "TEXTAREA" ||
          document.activeElement?.closest(".cm-editor")
        ) {
          return;
        }
        onDeleteElement(selectedId);
        setSelectedId(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedId, editingNote, onDeleteElement]);

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (editingNote) return;
    const world = screenToWorld(e.clientX, e.clientY);

    if (e.button === 1 || e.altKey) {
      dragRef.current = {
        mode: "pan",
        startWorld: world,
        startScreen: { x: e.clientX, y: e.clientY },
        startPan: { ...pan },
      };
      return;
    }

    const activeList = Object.values(elements)
      .filter((el) => !el.deleted)
      .reverse();

    if (tool === "eraser") {
      const target = activeList.find((el) => hitTest(el, world.x, world.y));
      if (target) onDeleteElement(target.id);
      return;
    }

    if (tool === "select") {
      const target = activeList.find((el) => hitTest(el, world.x, world.y));
      if (target) {
        setSelectedId(target.id);
        dragRef.current = {
          mode: "move",
          startWorld: world,
          startScreen: { x: e.clientX, y: e.clientY },
          startPan: { ...pan },
          origEl: structuredClone(target),
        };
      } else {
        setSelectedId(null);
        dragRef.current = {
          mode: "pan",
          startWorld: world,
          startScreen: { x: e.clientX, y: e.clientY },
          startPan: { ...pan },
        };
      }
      return;
    }

    if (tool === "sticky" || tool === "text") {
      const el: WhiteboardElement = {
        id: uid(),
        kind: tool,
        x: world.x,
        y: world.y,
        width: 180,
        height: tool === "sticky" ? 120 : 40,
        points: [],
        stroke: strokeColor,
        fill: tool === "sticky" ? "#fef08a" : "transparent",
        stroke_width: strokeWidth,
        text: tool === "sticky" ? "Add a note..." : "Text",
        font_size: tool === "sticky" ? 14 : 18,
        lamport_ts: myLamport(),
        updated_by: myClientId,
        deleted: false,
        version: 1,
      };
      setUndoStack((u) => [...u, el.id]);
      setSelectedId(el.id);
      onUpsertElement(el);
      setEditingNote({ el, text: el.text });
      setTool("select");
      return;
    }

    const newEl: WhiteboardElement = {
      id: uid(),
      kind: tool,
      x: world.x,
      y: world.y,
      width: 0,
      height: 0,
      points:
        tool === "pen" || tool === "line" || tool === "arrow"
          ? [world, world]
          : [],
      stroke: strokeColor,
      fill:
        (tool === "rect" || tool === "ellipse") && whiteFill
          ? "#ffffff"
          : "transparent",
      stroke_width: strokeWidth,
      text: "",
      font_size: 16,
      lamport_ts: myLamport(),
      updated_by: myClientId,
      deleted: false,
      version: 1,
    };
    setSelectedId(null);
    setDraftEl(newEl);
    dragRef.current = {
      mode: "draw",
      startWorld: world,
      startScreen: { x: e.clientX, y: e.clientY },
      startPan: { ...pan },
      origEl: newEl,
    };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const world = screenToWorld(e.clientX, e.clientY);
    const now = performance.now();
    if (now - lastCursorSentRef.current > 35) {
      lastCursorSentRef.current = now;
      onCursorMove(world.x, world.y, tool);
    }

    const drag = dragRef.current;
    if (!drag.mode) return;

    if (drag.mode === "pan") {
      setPan({
        x: drag.startPan.x + (e.clientX - drag.startScreen.x),
        y: drag.startPan.y + (e.clientY - drag.startScreen.y),
      });
      return;
    }

    if (drag.mode === "move" && drag.origEl) {
      const dx = world.x - drag.startWorld.x;
      const dy = world.y - drag.startWorld.y;
      const moved: WhiteboardElement = {
        ...drag.origEl,
        x: drag.origEl.x + dx,
        y: drag.origEl.y + dy,
        points: drag.origEl.points.map((p) => ({ x: p.x + dx, y: p.y + dy })),
        lamport_ts: myLamport(),
        updated_by: myClientId,
        version: drag.origEl.version + 1,
      };
      setDraftEl(moved);
      if (now - lastInterimSentRef.current > 55) {
        lastInterimSentRef.current = now;
        onUpsertElement(moved, true);
      }
      return;
    }

    if (drag.mode === "draw" && drag.origEl) {
      const orig = drag.origEl;
      let next: WhiteboardElement;
      if (orig.kind === "pen") {
        next = {
          ...orig,
          points: [...(draftEl?.points || orig.points), world],
        };
      } else if (orig.kind === "line" || orig.kind === "arrow") {
        next = {
          ...orig,
          points: [drag.startWorld, world],
        };
      } else {
        next = {
          ...orig,
          x: Math.min(drag.startWorld.x, world.x),
          y: Math.min(drag.startWorld.y, world.y),
          width: Math.abs(world.x - drag.startWorld.x),
          height: Math.abs(world.y - drag.startWorld.y),
        };
      }
      setDraftEl(next);
      if (now - lastInterimSentRef.current > 60) {
        lastInterimSentRef.current = now;
        onUpsertElement(next, true);
      }
    }
  };

  const handlePointerUp = () => {
    const drag = dragRef.current;
    if (drag.mode === "draw" && draftEl) {
      const finalized: WhiteboardElement = {
        ...draftEl,
        lamport_ts: myLamport(),
        updated_by: myClientId,
      };
      setUndoStack((u) => [...u, finalized.id]);
      onUpsertElement(finalized, false);
    } else if (drag.mode === "move" && draftEl) {
      const finalized: WhiteboardElement = {
        ...draftEl,
        lamport_ts: myLamport(),
        updated_by: myClientId,
      };
      onUpsertElement(finalized, false);
    }
    setDraftEl(null);
    dragRef.current.mode = null;
  };

  const handleDoubleClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const world = screenToWorld(e.clientX, e.clientY);
    const target = Object.values(elements)
      .filter((el) => !el.deleted && (el.kind === "sticky" || el.kind === "text"))
      .reverse()
      .find((el) => hitTest(el, world.x, world.y));
    if (target) {
      setEditingNote({ el: target, text: target.text });
    }
  };

  const handleWheel = (e: React.WheelEvent<HTMLCanvasElement>) => {
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.08 : 0.92;
      setZoom((z) => Math.min(3, Math.max(0.35, Number((z * factor).toFixed(2)))));
    } else {
      setPan((p) => ({ x: p.x - e.deltaX, y: p.y - e.deltaY }));
    }
  };

  const handleUndo = () => {
    const lastId = undoStack[undoStack.length - 1];
    if (!lastId) return;
    setUndoStack((u) => u.slice(0, -1));
    onDeleteElement(lastId);
  };

  const handleExportPng = () => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const link = document.createElement("a");
    link.download = `collabboard-${Date.now()}.png`;
    link.href = canvas.toDataURL("image/png");
    link.click();
  };

  const handleExportPdf = async () => {
    if (!pdf || pdfPages.length === 0) return;
    setPdfBusy(true);
    try {
      const fullUrl = pdf.url.startsWith("http") ? pdf.url : `${apiBase}${pdf.url}`;
      await exportEditedPdf(
        fullUrl,
        pdf.filename,
        pdfPages,
        Object.values(elements)
      );
    } finally {
      setPdfBusy(false);
    }
  };

  const handleFileChosen = async (file: File | undefined) => {
    if (!file) return;
    setPdfBusy(true);
    try {
      await onUploadPdf(file);
    } finally {
      setPdfBusy(false);
    }
  };

  const commitNoteEdit = () => {
    if (!editingNote) return;
    const updated: WhiteboardElement = {
      ...editingNote.el,
      text: editingNote.text,
      lamport_ts: myLamport(),
      updated_by: myClientId,
      version: editingNote.el.version + 1,
    };
    onUpsertElement(updated);
    setEditingNote(null);
  };

  const railTools: Array<{ id: BoardTool; label: string; icon: React.ReactNode }> = [
    { id: "select", label: "Select", icon: <MousePointer2 size={18} /> },
    { id: "pen", label: "Draw", icon: <Pen size={18} /> },
    { id: "rect", label: "Box", icon: <Square size={18} /> },
    { id: "ellipse", label: "Circle", icon: <Circle size={18} /> },
    { id: "arrow", label: "Arrow", icon: <ArrowUpRight size={18} /> },
    { id: "line", label: "Line", icon: <Minus size={18} /> },
    { id: "sticky", label: "Note", icon: <StickyNote size={18} /> },
    { id: "text", label: "Text", icon: <Type size={18} /> },
    { id: "eraser", label: "Erase", icon: <Eraser size={18} /> },
  ];

  return (
    <div
      className="board-shell"
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        const file = e.dataTransfer.files?.[0];
        if (file && file.name.toLowerCase().endsWith(".pdf")) {
          void handleFileChosen(file);
        }
      }}
    >
      <input
        ref={fileInputRef}
        type="file"
        accept="application/pdf,.pdf"
        style={{ display: "none" }}
        onChange={(e) => {
          void handleFileChosen(e.target.files?.[0]);
          e.target.value = "";
        }}
      />

      <aside className="left-rail">
        <button
          className="rail-btn"
          style={{
            background: "#f3e8ff",
            color: "#7c3aed",
            fontWeight: 600,
          }}
          title="Upload a PDF to edit & annotate"
          onClick={() => fileInputRef.current?.click()}
          disabled={pdfBusy}
        >
          <FileUp size={18} />
          <span>{pdfBusy ? "..." : "PDF"}</span>
        </button>

        <div className="rail-divider" />

        {railTools.map((t) => (
          <button
            key={t.id}
            className={`rail-btn ${tool === t.id ? "active" : ""}`}
            onClick={() => setTool(t.id)}
          >
            {t.icon}
            <span>{t.label}</span>
          </button>
        ))}
      </aside>

      <div ref={stageRef} className="canvas-stage">
        <div className="props-pill">
          {PALETTE.map((c) => (
            <button
              key={c}
              title={`Color ${c}`}
              className={`color-swatch ${strokeColor === c ? "active" : ""}`}
              style={{ backgroundColor: c }}
              onClick={() => setStrokeColor(c)}
            />
          ))}

          <div
            style={{ width: 1, height: 18, background: "#e2e8f0", margin: "0 2px" }}
          />

          <button
            title="Whiteout fill for boxes (cover PDF text)"
            className={`preset-chip ${whiteFill ? "active" : ""}`}
            style={
              whiteFill
                ? { background: "#f3e8ff", color: "#7c3aed", borderColor: "#c4b5fd" }
                : undefined
            }
            onClick={() => setWhiteFill((w) => !w)}
          >
            Whiteout
          </button>

          <select
            title="Brush size"
            className="code-select"
            value={strokeWidth}
            onChange={(e) => setStrokeWidth(Number(e.target.value))}
          >
            <option value={2}>Thin</option>
            <option value={3}>Medium</option>
            <option value={6}>Thick</option>
          </select>

          <button
            title="Undo"
            className="icon-btn"
            onClick={handleUndo}
            disabled={undoStack.length === 0}
          >
            <Undo2 size={16} />
          </button>
          <button title="Download PNG" className="icon-btn" onClick={handleExportPng}>
            <Download size={16} />
          </button>
          {pdf && (
            <>
              <button
                title={`Download edited ${pdf.filename}`}
                className="btn-outline"
                style={{ padding: "4px 10px", fontSize: 12 }}
                onClick={() => void handleExportPdf()}
                disabled={pdfBusy}
              >
                <FileDown size={14} />
                Export PDF
              </button>
              <button
                title="Remove PDF"
                className="icon-btn"
                onClick={onClearPdf}
              >
                <X size={15} />
              </button>
            </>
          )}
          <button
            title="Clear canvas"
            className="icon-btn"
            style={{ color: "#ef4444" }}
            onClick={onClearBoard}
          >
            <Trash2 size={16} />
          </button>
        </div>

        <canvas
          ref={canvasRef}
          style={{
            width: "100%",
            height: "100%",
            display: "block",
            cursor:
              tool === "select"
                ? "default"
                : tool === "eraser"
                ? "cell"
                : "crosshair",
          }}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onDoubleClick={handleDoubleClick}
          onWheel={handleWheel}
        />

        {editingNote && (
          <textarea
            autoFocus
            className="inline-note-editor"
            style={{
              left: editingNote.el.x * zoom + pan.x,
              top: editingNote.el.y * zoom + pan.y,
              width: Math.max(180, editingNote.el.width * zoom),
              height: Math.max(96, editingNote.el.height * zoom),
              background:
                editingNote.el.kind === "sticky" ? "#fef08a" : "#ffffff",
              color: "#0f172a",
            }}
            value={editingNote.text}
            onChange={(e) =>
              setEditingNote({ ...editingNote, text: e.target.value })
            }
            onBlur={commitNoteEdit}
            onKeyDown={(e) => {
              if (
                e.key === "Escape" ||
                (e.key === "Enter" && (e.ctrlKey || e.metaKey))
              ) {
                commitNoteEdit();
              }
            }}
          />
        )}

        {cursors
          .filter(
            (c) =>
              c.client_id !== myClientId &&
              c.board_x !== null &&
              c.board_y !== null
          )
          .map((c) => {
            const sx = (c.board_x ?? 0) * zoom + pan.x;
            const sy = (c.board_y ?? 0) * zoom + pan.y;
            return (
              <div
                key={c.client_id}
                className="remote-board-cursor"
                style={{ left: sx, top: sy }}
              >
                <svg width="16" height="16" viewBox="0 0 16 16" fill={c.color}>
                  <path d="M1 1l13 5.5-5.5 2-2 5.5z" />
                </svg>
                <span
                  style={{
                    marginLeft: 10,
                    marginTop: -4,
                    display: "inline-block",
                    background: c.color,
                    color: "#ffffff",
                    fontSize: 11,
                    fontWeight: 600,
                    padding: "2px 7px",
                    borderRadius: 6,
                    whiteSpace: "nowrap",
                    boxShadow: "0 2px 6px rgba(0,0,0,0.15)",
                  }}
                >
                  {c.user_name}
                </span>
              </div>
            );
          })}

        <div className="board-zoom-hud">
          <button
            className="icon-btn"
            style={{ width: 24, height: 24 }}
            onClick={() =>
              setZoom((z) => Math.max(0.35, Number((z - 0.15).toFixed(2))))
            }
          >
            <ZoomOut size={14} />
          </button>
          <span style={{ minWidth: 42, textAlign: "center", fontWeight: 500 }}>
            {Math.round(zoom * 100)}%
          </span>
          <button
            className="icon-btn"
            style={{ width: 24, height: 24 }}
            onClick={() =>
              setZoom((z) => Math.min(3, Number((z + 0.15).toFixed(2))))
            }
          >
            <ZoomIn size={14} />
          </button>
          <button
            className="icon-btn"
            style={{ width: "auto", height: 24, padding: "0 6px", fontSize: 11 }}
            onClick={() => {
              setZoom(1);
              setPan({ x: 0, y: 0 });
            }}
          >
            Reset
          </button>
        </div>
      </div>
    </div>
  );
};
